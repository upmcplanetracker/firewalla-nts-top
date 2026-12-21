"""Remote execution on the Firewalla over OpenSSH.

Every command string is built from validated configuration plus values that were checked against
strict patterns, and quoted with :func:`shlex.quote`. Remote output is never interpolated into
commands; text the user typed reaches the Firewalla only as stdin bytes.

``prefix`` is ``ssh … user@host`` in production; tests substitute ``["bash", "-c"]`` to run the
exact same command strings locally.
"""

from __future__ import annotations

import contextlib
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

from ntstop.config import Config, LanHost

MAX_OUTPUT = 4 * 1024 * 1024  # bytes read from one remote command


class RemoteError(Exception):
    """A remote command could not run. ``kind`` is a short machine-readable reason."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(f"{kind}: {message}")
        self.kind = kind


def _ssh_argv(
    cfg: Config,
    *,
    key: Path,
    known_hosts: Path,
    user: str,
    host: str,
    port: int,
    multiplex: bool,
) -> list[str]:
    """argv prefix for a hardened, non-interactive ssh connection (key only, pinned host key)."""
    argv = [
        "ssh",
        "-F",
        "/dev/null",
        "-i",
        str(key),
        "-p",
        str(port),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        f"ConnectTimeout={cfg.ssh_connect_timeout}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
    ]
    if multiplex:
        argv += [
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={cfg.run_dir}/ssh-%C",
            "-o",
            "ControlPersist=120",
        ]
    else:  # one-off pulls leave no background connection behind
        argv += ["-o", "ControlMaster=no", "-o", "ControlPath=none"]
    return [
        *argv,
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-T",
        f"{user}@{host}",
        "--",
    ]


def ssh_prefix(cfg: Config) -> list[str]:
    """argv prefix for the Firewalla (connection is kept open for reuse)."""
    cfg.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return _ssh_argv(
        cfg,
        key=cfg.fw_ssh_key,
        known_hosts=cfg.fw_known_hosts,
        user=cfg.fw_user,
        host=cfg.fw_host,
        port=cfg.fw_port,
        multiplex=True,
    )


def lan_prefix(cfg: Config, host: LanHost) -> list[str]:
    """argv prefix for one other LAN computer (its own key and known_hosts, no multiplexing)."""
    return _ssh_argv(
        cfg,
        key=cfg.lan_ssh_key,
        known_hosts=cfg.lan_known_hosts,
        user=host.user,
        host=host.host,
        port=host.port,
        multiplex=False,
    )


def _classify(stderr: str) -> str:
    s = stderr.lower()
    if "host key verification failed" in s or "remote host identification" in s:
        return "hostkey"
    if "permission denied" in s or "too many authentication failures" in s:
        return "auth"
    if "timed out" in s:
        return "timeout"
    if any(
        w in s
        for w in (
            "could not resolve",
            "no route",
            "connection refused",
            "network is unreachable",
            "connection reset",
        )
    ):
        return "network"
    return "ssh"


class Remote:
    """Runs commands on the Firewalla."""

    def __init__(self, cfg: Config, prefix: list[str] | None = None) -> None:
        self.cfg = cfg
        self.prefix = prefix if prefix is not None else ssh_prefix(cfg)

    def _is_ssh(self) -> bool:
        return bool(self.prefix) and self.prefix[0] == "ssh"

    def run_rc(
        self,
        cmd: str,
        data: bytes | None = None,
        timeout: float = 30.0,
        *,
        exact: bool = False,
    ) -> tuple[int, str, str]:
        """Run ``cmd``; return ``(exit code, stdout, stderr)`` without treating a non-zero exit
        as an error. ``data`` goes to stdin. Connection failures and timeouts raise
        :class:`RemoteError`. With ``exact``, stdout bytes that are not UTF-8 survive as
        surrogate escapes (so a file's hash can be recomputed from the text)."""
        try:
            proc = subprocess.run(
                [*self.prefix, cmd],
                input=data if data is not None else b"",
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RemoteError("timeout", f"command exceeded {exc.timeout:.0f}s") from exc
        except OSError as exc:
            raise RemoteError("exec", exc.strerror or str(exc)) from exc
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        if proc.returncode == 255 and self._is_ssh():
            last = stderr.splitlines()[-1] if stderr else "ssh failed"
            raise RemoteError(_classify(stderr), last)
        out = proc.stdout[:MAX_OUTPUT].decode("utf-8", "surrogateescape" if exact else "replace")
        return proc.returncode, out, stderr

    def stream(
        self,
        cmd: str,
        timeout: float,
        on_line: Callable[[str, bool], None],
        *,
        data: bytes | None = None,
    ) -> tuple[int, str]:
        """Run ``cmd``; call ``on_line(line, is_stderr)`` for each output line as it arrives, on
        the calling thread. ``data`` goes to stdin. Returns ``(exit code, stderr tail)``; the
        process is killed after ``timeout`` seconds (then :class:`RemoteError` ``timeout``)."""
        try:
            proc = subprocess.Popen(
                [*self.prefix, cmd],
                stdin=subprocess.PIPE if data else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise RemoteError("exec", exc.strerror or str(exc)) from exc
        lines: queue.Queue[tuple[str, bool] | None] = queue.Queue()

        def pump(pipe: IO[bytes], is_err: bool) -> None:
            for raw in pipe:
                lines.put((raw.decode("utf-8", "replace").rstrip("\r\n"), is_err))
            lines.put(None)

        def feed(pipe: IO[bytes], payload: bytes) -> None:
            # A thread, so a large payload cannot deadlock against unread output.
            with contextlib.suppress(OSError):
                pipe.write(payload)
            with contextlib.suppress(OSError):
                pipe.close()

        assert proc.stdout is not None
        assert proc.stderr is not None
        threads = [
            threading.Thread(target=pump, args=(proc.stdout, False), daemon=True),
            threading.Thread(target=pump, args=(proc.stderr, True), daemon=True),
        ]
        for t in threads:
            t.start()
        if data:
            assert proc.stdin is not None
            threading.Thread(target=feed, args=(proc.stdin, data), daemon=True).start()
        try:
            err_tail = _drain(lines, len(threads), time.monotonic() + timeout, timeout, on_line)
            try:
                rc = proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired as exc:  # pipes closed, process still running
                raise RemoteError("timeout", f"command exceeded {timeout:.0f}s") from exc
        finally:
            # Any exit path (timeout, an exception in on_line, the app shutting down) must not
            # leave a local ssh process behind.
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if rc == 255 and self._is_ssh():
            raise RemoteError(_classify("\n".join(err_tail)), err_tail[-1] if err_tail else "ssh")
        return rc, "\n".join(err_tail)


def _drain(
    lines: queue.Queue[tuple[str, bool] | None],
    open_pipes: int,
    deadline: float,
    timeout: float,
    on_line: Callable[[str, bool], None],
) -> list[str]:
    """Hand queued lines to ``on_line`` until every pipe has closed; return the stderr tail.

    Raises :class:`RemoteError` ``timeout`` at ``deadline`` (monotonic)."""
    err_tail: list[str] = []
    count = 0
    while open_pipes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise RemoteError("timeout", f"command exceeded {timeout:.0f}s")
        try:
            item = lines.get(timeout=min(left, 0.5))
        except queue.Empty:
            continue
        if item is None:
            open_pipes -= 1
            continue
        line, is_err = item
        count += 1
        if count > 20000:  # a runaway command must not fill the screen log
            continue
        if is_err:
            err_tail = [*err_tail[-9:], line]
        on_line(line, is_err)
    return err_tail
