"""Typed calls to the Firewalla.

Read-only calls: :meth:`Firewalla.ntp_status` (``ntp-ctl status``), :meth:`Firewalla.setup_status`
(``--status --json`` of the NTS script), :meth:`Firewalla.read_env`, :meth:`Firewalla.backups`.
Changing calls are only :meth:`Firewalla.install` (stage, validate, install, optionally apply) and
:meth:`Firewalla.verify_sources` (read-only, but slow). Command strings contain validated paths,
fixed flags and a random stage name; the env text travels on stdin.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shlex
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
BACKUP_RE = re.compile(r"^ntpd-rs\.env\.bak-[0-9]{8}-[0-9]{6}(-[0-9]+)?$")
_NTP_SCRIPT = (
    'echo "$(date +%s)"; echo "##NTP"; '
    'timeout 10 ntp-ctl --config "$1" "$2" 2>&1 || '
    '{ echo "##SUDO"; timeout 10 sudo -n ntp-ctl --config "$1" "$2" 2>&1; }'
)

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


def backend_for(kind: str) -> Backend | None:
    """The backend for a daemon kind, or ``None`` when this version does not know it."""
    return NtpdRs() if kind in {"", "ntpd-rs"} else None


class Firewalla:
    """The calls nts-top makes, over one :class:`Remote`."""

    def __init__(self, cfg: Config, remote: Remote | None = None) -> None:
        self.cfg = cfg
        self.remote = remote if remote is not None else Remote(cfg)
        self.backend: Backend = NtpdRs()

    # ------------------------------------------------------------------ helpers

    def _sudo_script(self, *args: str) -> str:
        return shlex.join(["sudo", "-n", self.cfg.nts_script, *args])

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

    def _read_cache(self) -> tuple[int | None, str, float, bool] | None:
        try:
            p = self._cache_path()
            if time.time() - p.stat().st_mtime > min(CACHE_TTL, self.cfg.poll_seconds / 2):
                return None
            d = json.loads(p.read_text(encoding="utf-8")[:MAX_JSON])
            return (d["fw"], str(d["text"]), float(d["rtt"]), bool(d["sudo"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_cache(self, fw: int | None, text: str, rtt: float, sudo: bool) -> None:
        try:
            self.cfg.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self._cache_path().with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"fw": fw, "text": text, "rtt": rtt, "sudo": sudo}))
            tmp.replace(self._cache_path())
        except OSError:
            pass  # the cache only saves SSH calls; never fail a poll over it

    def ntp_status(self, *, force: bool = False) -> NtpStatus:
        """``ntp-ctl status`` parsed. Several open pages share one answer for a few seconds."""
        cached = None if force else self._read_cache()
        if cached is not None:
            fw, text, rtt, sudo = cached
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
            t0 = time.monotonic()
            rc, out, err = self.remote.run_rc(cmd, timeout=30)
            rtt = time.monotonic() - t0
            if rc != 0 and not out:
                raise FwError(self._explain(rc, out, err))
            head, _, rest = out.partition("##NTP\n")
            try:
                fw = int(head.strip().splitlines()[0])
            except (ValueError, IndexError):
                fw = None
            sudo = "##SUDO\n" in rest
            text = rest.split("##SUDO\n", 1)[1] if sudo else rest
            self._write_cache(fw, text, rtt, sudo)
        try:
            sync, sources, servers = self.backend.parse_status(text)
        except ParseError as exc:
            raise FwError(f"ntp-ctl status not understood ({exc})", "parse") from exc
        return NtpStatus(
            sync=sync,
            sources=sources,
            servers=servers,
            fw_time=fw,
            local_time=time.time(),
            rtt=rtt,
            used_sudo=sudo,
        )

    # ------------------------------------------------------------------ setup status

    def setup_status(self) -> SetupStatus:
        """The NTS script's ``--status --json``."""
        rc, out, err = self.remote.run_rc(self._sudo_script("--status", "--json"), timeout=60)
        if rc != 0:
            if "Unknown option" in err or "unknown option" in err.lower():
                raise ScriptTooOld(
                    "the NTS script on the Firewalla is too old for --status "
                    "(update install_and_enforce_ntpd-rs.sh)",
                    "too_old",
                )
            raise FwError(self._explain(rc, out, err))
        try:
            doc = json.loads(out[:MAX_JSON])
        except ValueError as exc:
            raise FwError("the script's --status output is not JSON") from exc
        if not isinstance(doc, dict):
            raise FwError("the script's --status output is not a JSON object")
        st = SetupStatus.from_json(doc)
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
        return st

    # ------------------------------------------------------------------ env file

    def read_env(self) -> EnvFile:
        """The live env file, as bytes decoded without loss."""
        path = self.cfg.nts_env_file
        rc, out, err = self.remote.run_rc(f"cat -- {shlex.quote(path)}", timeout=30, exact=True)
        if rc != 0:
            raise FwError(f"cannot read {path}: {self._explain(rc, out, err)}")
        text = out
        if len(envfile.encode(text)) > MAX_ENV:
            raise FwError("the env file is unexpectedly large")
        return EnvFile(text=text, sha256=envfile.sha256(text), path=path)

    def backups(self) -> list[Backup]:
        """Backups next to the env file, newest first."""
        d = self.cfg.env_dir
        base = os.path.basename(self.cfg.nts_env_file)
        cmd = (
            f"find {shlex.quote(d)} -maxdepth 1 -type f -name {shlex.quote(base + '.bak-*')} "
            "-printf '%T@ %s %f\\n'"
        )
        rc, out, err = self.remote.run_rc(cmd, timeout=30)
        if rc != 0:
            raise FwError(self._explain(rc, out, err))
        found: list[Backup] = []
        for line in out.splitlines():
            parts = line.split(" ", 2)
            if len(parts) != 3 or not BACKUP_RE.fullmatch(parts[2]):
                continue
            try:
                found.append(
                    Backup(parts[2], f"{d}/{parts[2]}", int(float(parts[0])), int(parts[1]))
                )
            except ValueError:
                continue
        found.sort(key=lambda b: b.mtime, reverse=True)
        return found[: self.cfg.env_backups_shown]

    # ------------------------------------------------------------------ changing calls

    def _stage(self, text: str) -> str:
        """Write ``text`` to a private stage file next to the env file; return its path."""
        stage = f"{self.cfg.env_dir}/.ntstop-stage.{secrets.token_hex(6)}"
        data = envfile.encode(text)
        if len(data) > MAX_ENV:
            raise FwError("the env file is too large")
        rc, out, err = self.remote.run_rc(
            f"umask 077; cat > {shlex.quote(stage)}", data=data, timeout=30
        )
        if rc != 0:
            raise FwError(f"cannot stage the file: {self._explain(rc, out, err)}")
        return stage

    def _unstage(self, stage: str) -> None:
        # A leftover stage file is harmless (pi-owned, 0600), so failures are ignored.
        with contextlib.suppress(RemoteError):
            self.remote.run_rc(f"rm -f -- {shlex.quote(stage)}", timeout=15)

    def validate(self, text: str) -> Validation:
        """Ask the script to validate ``text`` (nothing is installed)."""
        stage = self._stage(text)
        try:
            rc, out, err = self.remote.run_rc(
                self._sudo_script("--validate", "--env", stage, "--json"), timeout=60
            )
        finally:
            self._unstage(stage)
        if rc != 0:
            if "unknown option" in err.lower():
                raise ScriptTooOld("the NTS script is too old for --validate", "too_old")
            raise FwError(self._explain(rc, out, err))
        try:
            doc = json.loads(out[:MAX_JSON])
        except ValueError as exc:
            raise FwError("the script's --validate output is not JSON") from exc
        if not isinstance(doc, dict):
            raise FwError("the script's --validate output is not a JSON object")
        return Validation(
            ok=bool(doc.get("ok")),
            errors=tuple(str(x) for x in doc.get("errors") or []),
            warnings=tuple(str(x) for x in doc.get("warnings") or []),
            config=EnvConfig.from_json(doc.get("config")),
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

        Every line the script prints goes to ``emit(line, is_stderr)``.
        """
        stage = ""
        try:
            if install_path is None:
                stage = self._stage(text)
            src = install_path or stage
            args = ["--install-env", src, "--expect-sha", expect_sha]
            if apply:
                args.append("--apply")
            result: dict[str, object] = {}

            def on_line(line: str, is_err: bool) -> None:
                if not is_err and line.startswith("{"):
                    try:
                        parsed = json.loads(line)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, dict):
                        result.update(parsed)
                emit(line, is_err)

            rc, _tail = self.remote.stream(
                self._sudo_script(*args), self.cfg.apply_timeout, on_line
            )
        finally:
            if stage:
                self._unstage(stage)
        installed = bool(result.get("installed"))
        backup = result.get("backup")
        return InstallResult(
            installed=installed,
            changed=bool(result.get("changed")),
            backup=str(backup) if isinstance(backup, str) else None,
            applied=apply,
            apply_ok=rc == 0,
            rc=rc,
        )

    def verify_sources(self, emit: Emit) -> int:
        """Run ``--verify-sources`` (read-only); returns the script's exit code (3 = problems)."""
        rc, _ = self.remote.stream(
            self._sudo_script("--verify-sources"), self.cfg.apply_timeout, emit
        )
        return rc
