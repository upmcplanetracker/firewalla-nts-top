"""Read-only ``ntp-ctl status`` pulls from other computers on the LAN.

One-off and manual: nothing polls these hosts. Each pull is a single ssh call with the
dedicated LAN key, a pinned ``known_hosts`` and no connection reuse. The only remote command is
``<LAN_NTP_CTL> status``; nts-top never edits anything on these hosts. On the target, an
``authorized_keys`` line starting ``restrict,command="ntp-ctl status"`` limits the key to this.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass

from ntstop.backends.base import ParseError
from ntstop.backends.ntpdrs import NtpdRs
from ntstop.config import Config, LanHost
from ntstop.remote import Remote, lan_prefix

Emit = Callable[[str, bool], None]


class LanClient:
    """Pulls ``ntp-ctl status`` from the configured LAN hosts."""

    def __init__(
        self, cfg: Config, prefix_for: Callable[[LanHost], list[str]] | None = None
    ) -> None:
        self.cfg = cfg
        self._prefix_for = prefix_for or (lambda h: lan_prefix(cfg, h))

    def pull(self, host: LanHost, emit: Emit) -> int:
        """Run ``ntp-ctl status`` on ``host``; stream lines to ``emit``; return the exit code.

        Raises :class:`ntstop.remote.RemoteError` when the host cannot be reached or authenticated.
        """
        remote = Remote(self.cfg, self._prefix_for(host))
        cmd = f"{shlex.quote(self.cfg.lan_ntp_ctl)} status"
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
    """Parse a pull's ``ntp-ctl status`` output; ``None`` when it is not that output."""
    try:
        sync, sources, _servers = NtpdRs().parse_status(text)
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
