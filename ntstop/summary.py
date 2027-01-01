"""A compact, machine-readable view of the Firewalla's time health.

Used by ``ntstop healthcheck --strict`` and by the web server's ``/status.json`` (for dashboard
widgets such as gethomepage's customapi, or an uptime monitor). Read-only: the daemon's status
comes from the shared cache, the NTS script's ``--status`` at most every ``SETUP_POLL_MINUTES``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiohttp import web

from ntstop import __version__, checks, release
from ntstop.config import Config
from ntstop.daemon import NTPD_RS, Daemon
from ntstop.fw import CACHE_TTL, Firewalla, FwError
from ntstop.model import NtpStatus, SetupStatus

SETUP_RETRY = 60.0  # seconds until a failed --status is tried again


def health(ntp: NtpStatus) -> tuple[bool, str]:
    """Strict time health: synchronized and at least ``checks.MIN_SOURCES`` sources answer."""
    if not ntp.sync.synced:
        return False, "not synchronized"
    ok = checks.reachable(ntp)
    if len(ok) < checks.MIN_SOURCES:
        return False, f"only {len(ok)} of {len(ntp.sources)} sources answer"
    return True, "synchronized"


def build(
    cfg: Config,
    ntp: NtpStatus | None,
    setup: SetupStatus | None,
    *,
    ntp_error: str = "",
    setup_error: str = "",
    newest_script: str = "",
    daemon: Daemon | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """The ``/status.json`` document (pure; ``now`` is the epoch for the timestamp)."""
    rows = checks.build(
        ntp,
        setup,
        offset_warn_ms=cfg.offset_warn_ms,
        ntp_error=ntp_error,
        setup_error=setup_error,
        newest_script=newest_script,
        daemon=daemon,
    )
    counts = {level: sum(r.level == level for r in rows) for level in ("pass", "warn", "fail")}
    doc: dict[str, Any] = {
        "name": cfg.fw_name,
        "host": cfg.fw_host,
        "time": datetime.fromtimestamp(now if now is not None else time.time(), cfg.tz).isoformat(
            timespec="seconds"
        ),
        "version": __version__,
        "ok": False,
        "state": ntp_error or "no answer yet",
        "checks": counts,
        "problems": [
            {"key": r.key, "level": r.level, "title": r.title, "detail": r.detail}
            for r in rows
            if r.level in {"warn", "fail"}
        ],
    }
    if ntp is not None:
        ok, state = health(ntp)
        offsets = [s.offset for s in ntp.sources if s.offset is not None]
        worst = max(offsets, key=abs) if offsets else None
        doc.update(
            ok=ok,
            state=state,
            synchronized=ntp.sync.synced,
            stratum=ntp.sync.stratum,
            sources=len(ntp.sources),
            reachable=len(checks.reachable(ntp)),
            nts_sources=sum(s.nts for s in ntp.sources),
            worst_offset_ms=round(worst * 1000, 3) if worst is not None else None,
            skew_s=round(ntp.skew, 3) if ntp.skew is not None else None,
            rtt_ms=round(ntp.rtt * 1000),
            clients_served=sum(s.counters.get("Accepted", 0) for s in ntp.servers),
        )
    if setup is not None:
        doc.update(
            script_version=setup.script_version or None,
            daemon_active=setup.daemon_active,
            daemon=setup.daemon.kind,
            daemon_version=setup.package_version,
            env_valid=setup.env_valid,
            pending_apply=setup.pending,
        )
        if setup.daemon is NTPD_RS:  # the name of daemon_version before there was Statime
            doc["ntpd_rs_version"] = setup.package_version
    return doc


@dataclass(frozen=True, slots=True)
class Measured:
    """The latest answers. With an ``..._error`` the last call failed; ``setup`` may then still
    be the answer from before."""

    ntp: NtpStatus | None = None
    ntp_error: str = ""
    setup: SetupStatus | None = None
    setup_error: str = ""


class StatusService:
    """Measures for ``/status.json`` and the alerts without multiplying SSH calls (thread-safe)."""

    def __init__(self, cfg: Config, fw: Firewalla | None = None) -> None:
        self.cfg = cfg
        self.fw = fw if fw is not None else Firewalla(cfg)
        self._lock = threading.Lock()
        self._setup: SetupStatus | None = None
        self._setup_error = ""
        self._setup_at = float("-inf")  # monotonic
        self._failed: Measured | None = None  # the last measurement without a time status
        self._failed_at = float("-inf")  # monotonic

    def _setup_status(self, max_age: float | None) -> tuple[SetupStatus | None, str]:
        wait = self.cfg.setup_poll_minutes * 60.0 if max_age is None else max_age
        if self._setup_error:
            wait = min(wait, SETUP_RETRY)
        if self._setup is not None and self._setup.daemon is not self.fw.daemon:
            # It moved to the other daemon: what the old script said is over.
            self._setup, self._setup_at = None, float("-inf")
        if time.monotonic() - self._setup_at >= wait:
            try:
                self._setup, self._setup_error = self.fw.setup_status(), ""
            except FwError as exc:
                self._setup_error = str(exc)
            self._setup_at = time.monotonic()
        return self._setup, self._setup_error

    def snapshot(self) -> dict[str, Any]:
        """The current ``/status.json`` document (blocking: run it off the event loop)."""
        m = self.measure()
        return build(
            self.cfg,
            m.ntp,
            m.setup,
            ntp_error=m.ntp_error,
            setup_error=m.setup_error,
            newest_script=release.newest_script(self.cfg, daemon=self.fw.daemon),
            daemon=self.fw.daemon,
        )

    def measure(self, max_setup_age: float | None = None) -> Measured:
        """The current state (blocking). ``max_setup_age``: seconds an answer of the script's
        ``--status`` may be old, instead of ``SETUP_POLL_MINUTES``.

        A failure is shared for ``CACHE_TTL`` seconds, as good answers are by the status
        cache: with the Firewalla unreachable each call takes up to 30 s, and monitors that time
        out and ask again would otherwise queue up behind the lock without end."""
        with self._lock:
            if self._failed is not None and time.monotonic() - self._failed_at < CACHE_TTL:
                return self._failed
            self._failed = None
            ntp: NtpStatus | None = None
            ntp_error = ""
            try:
                ntp = self.fw.ntp_status()
            except FwError as exc:
                ntp_error = str(exc)
            setup, setup_error = self._setup_status(max_setup_age)
            measured = Measured(ntp, ntp_error, setup, setup_error)
            if ntp is None:
                self._failed, self._failed_at = measured, time.monotonic()
            return measured


def json_handler(
    service: StatusService,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """aiohttp handler for ``/status.json``. ``?strict=1`` answers 503 when unhealthy (for
    uptime monitors); otherwise always 200 (dashboard widgets read ``ok`` and ``state``)."""

    async def handle(request: web.Request) -> web.Response:
        doc = await asyncio.get_running_loop().run_in_executor(None, service.snapshot)
        strict = request.query.get("strict", "").lower() in {"1", "true", "yes"}
        code = 503 if strict and not doc["ok"] else 200
        return web.json_response(doc, status=code, headers={"Cache-Control": "no-store"})

    return handle
