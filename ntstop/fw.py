"""Typed calls to the Firewalla.

Read-only calls: :meth:`Firewalla.ntp_status` (``ntp-ctl status``), :meth:`Firewalla.setup_status`
(``--status --json`` of the NTS script), :meth:`Firewalla.read_env`, :meth:`Firewalla.backups`.
Changing calls are only :meth:`Firewalla.install` (stage, validate, install, optionally apply) and
:meth:`Firewalla.verify_sources` (read-only, but slow). Command strings contain validated paths,
fixed flags and a random stage name; the env text travels on stdin.

Every public method raises :class:`FwError` (never :class:`~ntstop.remote.RemoteError`), so callers
handle one exception type. :meth:`Firewalla.install` runs detached on the Firewalla: losing the SSH
connection (a closed browser tab, a container restart, the watch timeout) stops only the watching,
never the root script half way through an apply.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shlex
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ntstop import envfile
from ntstop.backends.base import Backend, ParseError
from ntstop.backends.ntpdrs import NtpdRs
from ntstop.config import Config
from ntstop.model import (
    SUPPORTED_API,
    Backup,
    EnvConfig,
    EnvFile,
    NtpStatus,
    SetupStatus,
    Validation,
)
from ntstop.remote import Remote, RemoteError

MAX_JSON = 1024 * 1024
MAX_ENV = 256 * 1024
CACHE_TTL = 15.0
CACHE_VERSION = 2
STAGE_PREFIX = ".ntstop-stage."
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
# Remote clock before and after ntp-ctl: the midpoint is compared with the local midpoint.
_NTP_SCRIPT = (
    'date +%s.%N; echo "##NTP"; '
    'timeout 10 ntp-ctl --config "$1" "$2" 2>&1 || '
    '{ echo "##SUDO"; timeout 10 sudo -n ntp-ctl --config "$1" "$2" 2>&1; }; '
    'rc=$?; echo; echo "##END $(date +%s.%N)"; exit "$rc"'
)
# Writes stdin to the stage file ($2, in dir $1) and prints its sha256; removes our own stage
# files that an interrupted run left behind (older than an hour).
_STAGE_SCRIPT = (
    "umask 077; "
    f"find \"$1\" -maxdepth 1 -type f -name '{STAGE_PREFIX}*' -mmin +60 -delete 2>/dev/null; "
    'cat > "$2" && sha256sum < "$2"'
)
# Stages stdin (when a stage path is given) and checks its hash, then runs the NTS script in its
# own session with output to a file, and streams that file. If the SSH connection dies, only
# `tail` goes with it: the script finishes on its own and removes the stage file. Script stderr
# lines come back prefixed with "##E " (one stream keeps their order).
_INSTALL_SCRIPT = r"""set -u
dir=$1 stage=$2 want=$3; shift 3
if [ -n "$stage" ]; then
  umask 077
  find "$dir" -maxdepth 1 -type f -name '.ntstop-stage.*' -mmin +60 -delete 2>/dev/null
  if ! cat > "$stage"; then
    rm -f -- "$stage"; echo "##E nts-top: cannot write $stage; nothing was installed"; exit 97
  fi
  got=$(sha256sum < "$stage" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then
    rm -f -- "$stage"
    echo "##E nts-top: the copy on the Firewalla does not match what was sent; not installed"
    exit 98
  fi
fi
find /tmp -maxdepth 1 -type f -name 'ntstop-run.*' -mmin +1440 -delete 2>/dev/null
if ! log=$(mktemp /tmp/ntstop-run.XXXXXX); then
  [ -z "$stage" ] || rm -f -- "$stage"; echo "##E nts-top: mktemp failed"; exit 97
fi
setsid bash -c '
  stage=$1 log=$2; shift 2
  exec 3>>"$log"
  sudo -n "$@" 2>&1 1>&3 | sed -u "s/^/##E /" >&3
  rc=${PIPESTATUS[0]}
  [ -z "$stage" ] || rm -f -- "$stage"
  exit "$rc"
' ntstop-run "$stage" "$log" "$@" </dev/null >/dev/null 2>&1 &
pid=$!
tail -n +1 --pid="$pid" -f -- "$log" 2>/dev/null
wait "$pid"; rc=$?
rm -f -- "$log"
exit "$rc"
"""
EXIT_STAGE_FAILED = 97
EXIT_STAGE_MISMATCH = 98
EXIT_MISSING = 3

Emit = Callable[[str, bool], None]


class FwError(Exception):
    """A Firewalla call failed; the message is safe to show in the UI."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


class ScriptTooOld(FwError):
    """The installed NTS script has no machine interface (or a newer one than this knows)."""


@dataclass(frozen=True, slots=True)
class InstallResult:
    """Outcome of :meth:`Firewalla.install`."""

    installed: bool
    changed: bool
    backup: str | None
    applied: bool  # False when apply was not requested
    apply_ok: bool
    rc: int
    lost: bool = False  # the connection ended first; the script may still be running
    error: str = ""  # why, when it did not finish normally


def _epoch(text: str) -> float | None:
    """``date +%s.%N`` output as seconds (whole seconds when ``%N`` is not supported)."""
    t = text.strip()
    for candidate in (t, t.split(".", 1)[0]):
        try:
            return float(candidate)
        except ValueError:
            continue
    return None


def _json_object(out: str, what: str) -> dict[str, object]:
    """The JSON object a script call printed; tolerates stray lines (a chatty login script)."""
    text = out[:MAX_JSON]
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
        decoder = json.JSONDecoder()
        for m in re.finditer(r"^[ \t]*\{", text, re.MULTILINE):
            try:
                doc, _end = decoder.raw_decode(text, m.end() - 1)
            except ValueError:
                continue
            break
        if doc is None:
            raise FwError(f"the script's {what} output is not JSON") from None
    if not isinstance(doc, dict):
        raise FwError(f"the script's {what} output is not a JSON object")
    return doc


def validation_mismatch(text: str, validation: Validation) -> list[str]:
    """Where the script's parse of ``text`` differs from what the editor thinks the file says.

    An empty list means they agree. A difference means the file has a layout the editor does not
    understand (``source``, a function, an indexed assignment): installing it could drop or add
    entries the user never saw, so the caller must refuse.
    """
    cfg = validation.config
    if cfg is None:
        return ["the script did not report what it parsed"]
    doc = envfile.EnvDoc(text)
    problems: list[str] = []
    for name, got in (
        ("NTPD_RS_NTS_SERVERS", cfg.servers),
        ("NTPD_RS_NTS_POOLS", cfg.pools),
        ("NTPD_RS_INTERCEPT_EXEMPT", cfg.exempt),
    ):
        want = tuple(doc.enabled(name))
        if want != got:
            problems.append(f"{name}: the editor sees {list(want)}, the script parsed {list(got)}")
    return problems


def backend_for(kind: str) -> Backend | None:
    """The backend for a daemon kind, or ``None`` when this version does not know it."""
    return NtpdRs() if kind in {"", "ntpd-rs"} else None


class Firewalla:
    """The calls nts-top makes, over one :class:`Remote`."""

    def __init__(self, cfg: Config, remote: Remote | None = None) -> None:
        self.cfg = cfg
        self.remote = remote if remote is not None else Remote(cfg)
        self.backend: Backend = NtpdRs()
        self.features: frozenset[str] = frozenset()  # script extras, from --status
        # The script names backups after the env file.
        name = re.escape(os.path.basename(cfg.nts_env_file))
        self._backup_re = re.compile(rf"{name}\.bak-[0-9]{{8}}-[0-9]{{6}}(-[0-9]+)?")

    # ------------------------------------------------------------------ helpers

    def _sudo_script(self, *args: str) -> str:
        return shlex.join(["sudo", "-n", self.cfg.nts_script, *args])

    def _run(
        self, cmd: str, data: bytes | None = None, timeout: float = 30.0, *, exact: bool = False
    ) -> tuple[int, str, str]:
        """:meth:`Remote.run_rc`, with connection failures as :class:`FwError`."""
        try:
            return self.remote.run_rc(cmd, data, timeout, exact=exact)
        except RemoteError as exc:
            raise FwError(f"SSH to the Firewalla failed ({exc})", exc.kind) from exc

    def _stream(self, cmd: str, timeout: float, on_line: Emit) -> tuple[int, str]:
        """:meth:`Remote.stream`, with connection failures as :class:`FwError`."""
        try:
            return self.remote.stream(cmd, timeout, on_line)
        except RemoteError as exc:
            raise FwError(f"SSH to the Firewalla failed ({exc})", exc.kind) from exc

    @staticmethod
    def _explain(rc: int, out: str, err: str) -> str:
        text = (err or out).strip().splitlines()
        last = text[-1] if text else f"exit {rc}"
        if "password is required" in err or "a terminal is required" in err:
            return "sudo needs a password for this user on the Firewalla (sudo -n failed)"
        return last[:300]

    # ------------------------------------------------------------------ time status

    def _cache_path(self) -> Path:
        return self.cfg.run_dir / "ntp-status.json"

    def _read_cache(self) -> tuple[float | None, float, str, float, bool] | None:
        """A shared answer younger than the TTL, by ``CLOCK_MONOTONIC``.

        The monotonic clock is system-wide, so every process in the container agrees on it, and
        unlike the file's mtime it does not move when the wall clock is stepped (this tool watches
        clocks; it must not trust one for its own freshness).
        """
        try:
            d = json.loads(self._cache_path().read_text(encoding="utf-8")[:MAX_JSON])
            if d.get("v") != CACHE_VERSION:
                return None
            age = time.monotonic() - float(d["mono"])
            if not 0 <= age <= min(CACHE_TTL, self.cfg.poll_seconds / 2):
                return None
            fw = None if d["fw"] is None else float(d["fw"])
            return (fw, float(d["local"]), str(d["text"]), float(d["rtt"]), bool(d["sudo"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _write_cache(
        self, fw: float | None, local: float, text: str, rtt: float, sudo: bool
    ) -> None:
        entry = {
            "v": CACHE_VERSION,
            "mono": time.monotonic(),
            "fw": fw,
            "local": local,
            "text": text,
            "rtt": rtt,
            "sudo": sudo,
        }
        tmp = ""
        try:
            self.cfg.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=self.cfg.run_dir, prefix=".ntp-status.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(entry, f)
            os.replace(tmp, self._cache_path())
        except OSError:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            # the cache only saves SSH calls; never fail a poll over it

    def ntp_status(self, *, force: bool = False, timeout: float = 30.0) -> NtpStatus:
        """``ntp-ctl status`` parsed. Several open pages share one answer for a few seconds."""
        cached = None if force else self._read_cache()
        if cached is not None:
            fw, local, text, rtt, sudo = cached
        else:
            cmd = shlex.join(
                [
                    "sh",
                    "-c",
                    _NTP_SCRIPT,
                    "sh",
                    self.cfg.ntp_ctl_config,
                    *self.backend.status_args(),
                ]
            )
            wall0 = time.time()
            t0 = time.monotonic()
            rc, out, err = self._run(cmd, timeout=timeout)
            rtt = time.monotonic() - t0
            local = wall0 + rtt / 2
            if rc != 0 and not out:
                raise FwError(self._explain(rc, out, err))
            head, _, rest = out.partition("##NTP\n")
            head_lines = [ln for ln in head.splitlines() if ln.strip()]
            start = _epoch(head_lines[-1]) if head_lines else None
            body, marker, tail = rest.rpartition("##END ")
            if not marker:  # older output shape or cut short: no end stamp
                body, tail = rest, ""
            end = _epoch(tail.splitlines()[0]) if tail.strip() else None
            fw = (start + end) / 2 if start is not None and end is not None else start
            sudo = "##SUDO\n" in body
            text = body.split("##SUDO\n", 1)[1] if sudo else body
            self._write_cache(fw, local, text, rtt, sudo)
        try:
            sync, sources, servers = self.backend.parse_status(text)
        except ParseError as exc:
            raise FwError(f"ntp-ctl status not understood ({exc})", "parse") from exc
        return NtpStatus(
            sync=sync,
            sources=sources,
            servers=servers,
            fw_time=fw,
            local_time=local,
            rtt=rtt,
            used_sudo=sudo,
        )

    # ------------------------------------------------------------------ setup status

    def setup_status(self) -> SetupStatus:
        """The NTS script's ``--status --json``."""
        rc, out, err = self._run(self._sudo_script("--status", "--json"), timeout=60)
        if rc != 0:
            if "Unknown option" in err or "unknown option" in err.lower():
                raise ScriptTooOld(
                    "the NTS script on the Firewalla is too old for --status "
                    "(update install_and_enforce_ntpd-rs.sh)",
                    "too_old",
                )
            raise FwError(self._explain(rc, out, err))
        st = SetupStatus.from_json(_json_object(out, "--status"))
        if st.api > SUPPORTED_API:
            raise ScriptTooOld(
                f"the NTS script speaks API {st.api}; this nts-top understands {SUPPORTED_API} "
                "(update nts-top)",
                "too_new",
            )
        be = backend_for(st.daemon_kind)
        if be is None:
            raise FwError(f"unsupported time daemon: {st.daemon_kind}", "backend")
        self.backend = be
        self.features = frozenset(st.features)
        return st

    # ------------------------------------------------------------------ env file

    def _read_text(self, path: str) -> str | None:
        """A file on the Firewalla, decoded without loss; ``None`` when it does not exist."""
        # One byte over the cap is enough to refuse; never pull an unbounded file into memory.
        script = f'[ -e "$1" ] || exit {EXIT_MISSING}; head -c {MAX_ENV + 1} -- "$1"'
        rc, out, err = self._run(shlex.join(["sh", "-c", script, "sh", path]), exact=True)
        if rc == EXIT_MISSING:
            return None
        if rc != 0:
            raise FwError(f"cannot read {path}: {self._explain(rc, out, err)}")
        if len(envfile.encode(out)) > MAX_ENV:
            raise FwError(f"{os.path.basename(path)} is unexpectedly large")
        return out

    def read_env(self) -> EnvFile:
        """The live env file. A missing file reads as empty with hash ``none``: the first save
        creates it (the script's ``--expect-sha none``)."""
        path = self.cfg.nts_env_file
        text = self._read_text(path)
        if text is None:
            return EnvFile(text="", sha256="none", path=path, exists=False)
        return EnvFile(text=text, sha256=envfile.sha256(text), path=path)

    def read_backup(self, backup: Backup) -> str:
        """The content of a backup (for the diff before a restore)."""
        if not self._backup_re.fullmatch(backup.name):
            raise FwError("not a backup file")
        text = self._read_text(backup.path)
        if text is None:
            raise FwError(f"{backup.name} is gone")
        return text

    def backups(self) -> list[Backup]:
        """Backups next to the env file, newest first."""
        d = self.cfg.env_dir
        base = os.path.basename(self.cfg.nts_env_file)
        cmd = (
            f"find {shlex.quote(d)} -maxdepth 1 -type f -name {shlex.quote(base + '.bak-*')} "
            "-printf '%T@ %s %f\\n'"
        )
        rc, out, err = self._run(cmd, timeout=30)
        if rc != 0:
            raise FwError(self._explain(rc, out, err))
        found: list[Backup] = []
        for line in out.splitlines():
            parts = line.split(" ", 2)
            if len(parts) != 3 or not self._backup_re.fullmatch(parts[2]):
                continue
            try:
                found.append(
                    Backup(parts[2], f"{d}/{parts[2]}", int(float(parts[0])), int(parts[1]))
                )
            except ValueError:
                continue
        # By the stamp in the name: when the backup was made. The mtime is the content's age
        # (`cp -p`), so it does not order backups.
        found.sort(key=lambda b: b.order, reverse=True)
        return found[: self.cfg.env_backups_shown]

    # ------------------------------------------------------------------ changing calls

    def _stage_path(self) -> str:
        return f"{self.cfg.env_dir}/{STAGE_PREFIX}{secrets.token_hex(6)}"

    @staticmethod
    def _stage_bytes(text: str) -> tuple[bytes, str]:
        data = envfile.encode(text)
        if len(data) > MAX_ENV:
            raise FwError("the env file is too large")
        return data, envfile.sha256(text)

    def _stage(self, text: str) -> str:
        """Write ``text`` to a private stage file next to the env file; return its path.

        The stage's sha256 is checked in the same call, so a copy cut short in transit is never
        validated as if it were the file the user edited.
        """
        data, want = self._stage_bytes(text)
        stage = self._stage_path()
        cmd = shlex.join(["sh", "-c", _STAGE_SCRIPT, "sh", self.cfg.env_dir, stage])
        try:
            rc, out, err = self._run(cmd, data=data, timeout=30)
        except FwError:
            self._unstage(stage)
            raise
        if rc != 0:
            self._unstage(stage)
            raise FwError(f"cannot stage the file: {self._explain(rc, out, err)}")
        if out.split()[:1] != [want]:
            self._unstage(stage)
            raise FwError("the staged copy on the Firewalla does not match what was sent")
        return stage

    def _unstage(self, stage: str) -> None:
        # A leftover stage file is harmless (pi-owned, 0600) and swept on the next stage.
        with contextlib.suppress(RemoteError):
            self.remote.run_rc(f"rm -f -- {shlex.quote(stage)}", timeout=15)

    def validate(self, text: str) -> Validation:
        """Ask the script to validate ``text`` (nothing is installed)."""
        stage = self._stage(text)
        try:
            rc, out, err = self._run(
                self._sudo_script("--validate", "--env", stage, "--json"), timeout=60
            )
        finally:
            self._unstage(stage)
        if rc != 0:
            if "unknown option" in err.lower():
                raise ScriptTooOld("the NTS script is too old for --validate", "too_old")
            raise FwError(self._explain(rc, out, err))
        doc = _json_object(out, "--validate")
        cfg = doc.get("config")
        return Validation(
            ok=bool(doc.get("ok")),
            errors=_strs(doc.get("errors")),
            warnings=_strs(doc.get("warnings")),
            config=EnvConfig.from_json(cfg if isinstance(cfg, dict) else None),
        )

    def install(
        self,
        text: str,
        expect_sha: str,
        *,
        apply: bool,
        emit: Emit,
        install_path: str | None = None,
    ) -> InstallResult:
        """Install ``text`` (or the file at ``install_path``, e.g. a backup) and optionally apply.

        Every line the script prints goes to ``emit(line, is_stderr)``. Never raises for a lost
        connection: the result then has ``lost=True`` (the script keeps running on the
        Firewalla), and the caller re-reads the env file to learn what happened.
        """
        if not SHA_RE.fullmatch(expect_sha) and expect_sha != "none":
            raise FwError("internal error: bad expected hash")
        if install_path is None:
            data, want = self._stage_bytes(text)
            stage = self._stage_path()
            src = stage
        else:
            data, want, stage, src = b"", "", "", install_path
        args = ["--install-env", src, "--expect-sha", expect_sha]
        if apply:
            args.append("--apply")
        if "lock-wait" in self.features:  # an older script would refuse the option
            args += ["--lock-wait", str(self.cfg.lock_wait)]
        cmd = shlex.join(
            [
                "bash",
                "-c",
                _INSTALL_SCRIPT,
                "ntstop-install",
                self.cfg.env_dir,
                stage,
                want,
                self.cfg.nts_script,
                *args,
            ]
        )
        result: dict[str, object] = {}
        errors: list[str] = []

        def on_line(line: str, ssh_err: bool) -> None:
            is_err = ssh_err or line.startswith("##E ")
            if line.startswith("##E "):
                line = line[4:]
            if not is_err and line.startswith("{"):
                try:
                    parsed = json.loads(line)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and "installed" in parsed:
                    result.update(parsed)
            if is_err:
                errors[:] = [*errors[-4:], line]
            emit(line, is_err)

        lost, error = False, ""
        rc = -1
        try:
            rc, _tail = self.remote.stream(cmd, self.cfg.apply_timeout, on_line, data=data)
        except RemoteError as exc:
            lost = True
            error = (
                "stopped watching after APPLY_TIMEOUT; the script may still be running"
                if exc.kind == "timeout"
                else f"connection lost ({exc}); the script may still be running"
            )
        if rc in {EXIT_STAGE_FAILED, EXIT_STAGE_MISMATCH} and not result:
            error = errors[-1] if errors else "the file could not be staged"
        elif rc not in {0, -1} and not error:
            error = errors[-1] if errors else f"exit {rc}"
        backup = result.get("backup")
        return InstallResult(
            installed=bool(result.get("installed")),
            changed=bool(result.get("changed")),
            backup=str(backup) if isinstance(backup, str) else None,
            applied=apply,
            apply_ok=rc == 0,
            rc=rc,
            lost=lost,
            error=error,
        )

    def verify_sources(self, emit: Emit) -> int:
        """Run ``--verify-sources`` (read-only); returns the script's exit code (3 = problems)."""
        rc, _ = self._stream(self._sudo_script("--verify-sources"), self.cfg.apply_timeout, emit)
        return rc


def _strs(v: object) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list) else ()
