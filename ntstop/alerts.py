"""Alerts to ntfy or a generic webhook when the Firewalla's time setup needs a look.

Off until ``NOTIFY_URL`` is set. Runs as a thread of ``ntstop web`` (nts-top has no daemon) and
asks the same :class:`~ntstop.summary.StatusService` as ``/status.json``. A condition must hold for
``NOTIFY_AFTER_MINUTES`` before it is sent: after a restart the daemon is unsynchronized for some
minutes. It is repeated every ``NOTIFY_COOLDOWN_HOURS`` while it lasts, and followed by one
"resolved" message. What has been sent is kept in memory only, so a container restart starts over:
a condition that is still there is sent again.

All times are monotonic: a tool that watches clocks must not rely on one.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from typing import IO
from urllib.parse import urlsplit

from ntstop import checks
from ntstop.config import Config
from ntstop.daemon import NTPD_RS, Daemon
from ntstop.model import SetupStatus
from ntstop.summary import Measured, StatusService

log = logging.getLogger(__name__)

SEND_TIMEOUT = 10.0
FIRST_CHECK = 30.0  # seconds after the start
RETRY = 60.0  # seconds until a message that could not be sent is tried again
POOL_COUNT = 4  # servers per pool when the entry gives no count (the NTS script's default)

# {label} and {env} depend on the daemon that runs
TITLES = {
    "status": "time status can't be read",
    "script": "NTS script does not answer",
    "daemon": "{label} is not running",
    "env": "{env} is not valid",
    "intercept": "NTP intercept is off",
    "sync": "clock not synchronized",
    "sources": "too few time sources",
}


@dataclass(frozen=True, slots=True)
class Alert:
    """One condition (``key`` is stable; ``message`` may change)."""

    key: str
    title: str
    message: str


Sender = Callable[[Alert, bool], None]  # (alert, resolved)


@dataclass(slots=True)
class Findings:
    """What one measurement says. A key that is not in ``judged`` could not be looked at (no
    answer), which is neither a problem nor its end."""

    active: dict[str, str] = field(default_factory=dict)  # key -> message
    judged: set[str] = field(default_factory=set)
    daemon: Daemon = NTPD_RS  # the one the titles name

    def judge(self, key: str, problem: str = "") -> None:
        """Record that ``key`` was looked at, and the ``problem`` if there is one."""
        self.judged.add(key)
        if problem:
            self.active[key] = problem


def title(key: str, daemon: Daemon) -> str:
    """The title of a condition."""
    return TITLES[key].format(label=daemon.label, env=daemon.env_name)


def configured_sources(setup: SetupStatus | None) -> int | None:
    """Time sources the env file asks for (a pool counts as its count); ``None`` if unknown."""
    if setup is None or setup.config is None:
        return None
    total = len(setup.config.servers)
    for pool in setup.config.pools:
        count = pool.split(":")[1:2]
        total += int(count[0]) if count and count[0].isdigit() else POOL_COUNT
    return total


def evaluate(m: Measured) -> Findings:
    """The conditions in one measurement."""
    f = Findings()
    setup = m.setup if not m.setup_error else None  # an old answer says nothing about now
    down = False
    if setup is not None:
        f.daemon = setup.daemon
    elif m.ntp is not None:
        f.daemon = m.ntp.daemon
    label = f.daemon.label
    if setup is not None:
        f.judge("script")
        down = not setup.daemon_active
        f.judge(
            "daemon",
            f"{setup.daemon_unit or label} is not active. The NTP intercept is off while it is "
            "down, so LAN clients use their own time servers."
            if down
            else "",
        )
        f.judge(
            "env",
            ""
            if setup.env_valid
            else f"{setup.env_errors[0] if setup.env_errors else 'It does not load.'} "
            "The NTS script stops on this, also after the next reboot.",
        )
        if not down:  # while it is down the intercept is off on purpose
            v4 = setup.v4
            f.judge(
                "intercept",
                ""
                if v4.chain and v4.jump and v4.rules > 0
                else f"{label} runs, but the IPv4 redirect rules are missing: LAN clients use "
                "their own time servers. Run the NTS script with --update-config.",
            )
    elif m.ntp is not None and not m.ntp_error:
        f.judge("script", f"--status failed: {m.setup_error or 'no answer'}")

    if m.ntp is None or m.ntp_error:
        if not down:  # then this is only a consequence
            f.judge("status", m.ntp_error or "no answer")
        return f
    f.judge("status")
    if not m.ntp.sync.synced:
        f.judge("sync", f"Stratum 16; {len(checks.reachable(m.ntp))} source(s) answer.")
        return f
    f.judge("sync")
    answering = len(checks.reachable(m.ntp))
    configured = configured_sources(setup)
    wanted = checks.MIN_SOURCES if configured is None else min(checks.MIN_SOURCES, configured)
    of = f" of {configured}" if configured is not None else ""
    f.judge(
        "sources",
        ""
        if answering >= wanted
        else f"Only {answering}{of} time sources answer. Run 'Test NTS servers' (v on the Check "
        "view) to find the dead ones.",
    )
    return f


class Tracker:
    """Decides what to send: hold time, cooldown, resolved."""

    def __init__(self, name: str, hold: float, cooldown: float) -> None:
        self.name = name
        self.hold = hold
        self.cooldown = cooldown
        self._since: dict[str, float] = {}
        self._sent: dict[str, float] = {}

    def step(self, found: Findings, send: Sender, now: float) -> bool:
        """Send what is due. False if a message could not be sent (it stays due)."""
        ok = True
        for key in found.judged - found.active.keys():
            self._since.pop(key, None)
            if key in self._sent:
                what = title(key, found.daemon)
                done = Alert(key, f"{self.name}: resolved: {what}", "This has cleared.")
                if _deliver(send, done, resolved=True):
                    del self._sent[key]
                else:
                    ok = False
        for key, message in found.active.items():
            if now - self._since.setdefault(key, now) < self.hold:
                continue
            last = self._sent.get(key)
            if last is not None and now - last < self.cooldown:
                continue
            alert = Alert(key, f"{self.name}: {title(key, found.daemon)}", message)
            if _deliver(send, alert, resolved=False):
                self._sent[key] = now
            else:
                ok = False
        return ok


def _deliver(send: Sender, alert: Alert, *, resolved: bool) -> bool:
    try:
        send(alert, resolved)
    # urllib errors are OSError subclasses; a garbled reply raises http.client.HTTPException.
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log.warning("alert %s not sent (will retry): %s", alert.key, exc)
        return False
    log.info("alert %s %s", alert.key, "resolved" if resolved else "sent")
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Fails on a redirect: urllib follows it without the message, and with the token."""

    def redirect_request(  # noqa: PLR0917 - urllib's signature
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        """Raise ``HTTPError`` naming the new server (not the path: it may hold the topic)."""
        to = urlsplit(newurl)
        why = f"redirected to {to.scheme}://{to.netloc}: put the final address in NOTIFY_URL"
        raise urllib.error.HTTPError(req.full_url, code, why, headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_sender(cfg: Config) -> Sender:
    """Sender for ``NOTIFY_KIND`` (``ntfy`` text POST or ``webhook`` JSON POST)."""

    def send(alert: Alert, resolved: bool) -> None:
        headers = {"User-Agent": "nts-top"}
        if cfg.notify_token:
            headers["Authorization"] = f"Bearer {cfg.notify_token}"
        if cfg.notify_kind == "ntfy":
            body = alert.message.encode("utf-8", "replace")
            headers |= {
                "Title": alert.title,
                "Priority": "default" if resolved else "high",
                "Tags": "white_check_mark" if resolved else "warning",
                "Content-Type": "text/plain; charset=utf-8",
            }
        else:
            body = json.dumps(
                {
                    "key": alert.key,
                    "title": alert.title,
                    "message": alert.message,
                    "state": "resolved" if resolved else "firing",
                    "source": "nts-top",
                }
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(cfg.notify_url, data=body, headers=headers, method="POST")  # noqa: S310 - http(s) only, validated by config
        with _OPENER.open(req, timeout=SEND_TIMEOUT) as resp:
            if resp.status >= 300:
                raise urllib.error.URLError(f"HTTP {resp.status}")

    return send


def send_test(cfg: Config, send: Sender | None = None) -> bool:
    """``ntstop test-alert``: one message with the configured settings."""
    alert = Alert("test", f"{cfg.fw_name}: test from nts-top", "Alerts from nts-top work.")
    return _deliver(send or http_sender(cfg), alert, resolved=True)


class Watcher(threading.Thread):
    """Measures every ``SETUP_POLL_MINUTES`` and sends what is due."""

    def __init__(
        self,
        cfg: Config,
        service: StatusService,
        send: Sender | None = None,
        stop: threading.Event | None = None,
    ) -> None:
        super().__init__(name="alerts", daemon=True)
        self.interval = cfg.setup_poll_minutes * 60.0
        self.tracker = Tracker(
            cfg.fw_name, cfg.notify_after_minutes * 60.0, cfg.notify_cooldown_hours * 3600.0
        )
        self._service = service
        self._send = send or http_sender(cfg)
        self._stop_event = stop or threading.Event()

    def check(self) -> float:
        """One round; returns the seconds to wait for the next."""
        try:
            found = evaluate(self._service.measure(max_setup_age=self.interval / 2))
            sent = self.tracker.step(found, self._send, time.monotonic())
        except Exception:  # a bug or odd data: must not end the thread
            log.exception("alerts: check failed")
            return self.interval
        return self.interval if sent else min(RETRY, self.interval)

    def run(self) -> None:
        """Until ``stop`` is set (the process normally just ends: a daemon thread)."""
        wait = FIRST_CHECK
        while not self._stop_event.wait(wait):
            wait = self.check()
