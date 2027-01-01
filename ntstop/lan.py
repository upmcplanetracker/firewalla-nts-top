"""Read-only pulls of the time status from other computers on the LAN.

One-off and manual: nothing polls these hosts. Each pull is a single ssh call with the
dedicated LAN key, a pinned ``known_hosts`` and no connection reuse. The only remote commands are
``ntp-ctl status`` (ntpd-rs), or ``statime status`` and ``statime source list`` (Statime), whichever
is there; nts-top never edits anything on these hosts. On the target, an ``authorized_keys`` line
with ``restrict,command="..."`` limits the key to this (docs/LAN.md).
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass

from ntstop.backends.base import ParseError
from ntstop.backends.ntpdrs import NtpdRs
from ntstop.backends.statime import parse_plain
from ntstop.config import Config, LanHost
from ntstop.remote import Remote, lan_prefix

Emit = Callable[[str, bool], None]


def pull_command(ctl: str) -> str:
    """The remote command. ``ctl`` is the control program to use, or empty to look for one."""
    statime = "{0} status && echo && {0} source list"
    if not ctl:
        script = (
            f"if command -v statime >/dev/null 2>&1; then {statime.format('statime')}; "
            "else ntp-ctl status; fi"
        )
        return shlex.join(["sh", "-c", script])
    if ctl.rsplit("/", 1)[-1] == "statime":
        return shlex.join(["sh", "-c", statime.format(shlex.quote(ctl))])
    return f"{shlex.quote(ctl)} status"


class LanClient:
    """Pulls the time status from the configured LAN hosts."""

    def __init__(
        self, cfg: Config, prefix_for: Callable[[LanHost], list[str]] | None = None
    ) -> None:
        self.cfg = cfg
        self._prefix_for = prefix_for or (lambda h: lan_prefix(cfg, h))

    def pull(self, host: LanHost, emit: Emit) -> int:
        """Ask ``host`` for its time status; stream lines to ``emit``; return the exit code.

        Raises :class:`ntstop.remote.RemoteError` when the host cannot be reached or authenticated.
        """
        remote = Remote(self.cfg, self._prefix_for(host))
        cmd = pull_command(self.cfg.lan_ntp_ctl)
        rc, _tail = remote.stream(cmd, self.cfg.ssh_connect_timeout + 20.0, emit)
        return rc


@dataclass(frozen=True, slots=True)
class LanSummary:
    """What one pull says about a computer's time."""

    synced: bool
    stratum: int | None
    sources: int
    worst_offset: float | None  # seconds, the source furthest off
    fw_offset: float | None  # seconds, offset to the Firewalla when it is one of the sources


def _host_of(address: str) -> str:
    """``192.0.2.1:123`` / ``[fd00::1]:123`` / ``name:4460`` -> the host part."""
    host = address.rsplit(":", 1)[0] if address.count(":") == 1 or "]" in address else address
    return host.strip("[]").lower()


def summarize(text: str, fw_host: str) -> LanSummary | None:
    """Parse the output of a pull; ``None`` when neither daemon's status is in it."""
    try:
        parse = parse_plain if "NTP Stratum:" in text else NtpdRs().parse_status
        sync, sources, _servers = parse(text)
    except ParseError:
        return None
    offsets = [s.offset for s in sources if s.offset is not None]
    fw = fw_host.strip("[]").lower()
    via = [
        s.offset
        for s in sources
        if s.offset is not None and fw in {_host_of(s.address), _host_of(s.name)}
    ]
    return LanSummary(
        synced=sync.synced,
        stratum=sync.stratum,
        sources=len(sources),
        worst_offset=max(offsets, key=abs) if offsets else None,
        fw_offset=via[0] if via else None,
    )
