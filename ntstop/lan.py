"""Read-only ``ntp-ctl status`` pulls from other computers on the LAN.

One-off and manual: nothing polls these hosts. Each pull is a single ssh call with the
dedicated LAN key, a pinned ``known_hosts`` and no connection reuse. The only remote command is
``<LAN_NTP_CTL> status``; nts-top never edits anything on these hosts. On the target, an
``authorized_keys`` line starting ``restrict,command="ntp-ctl status"`` limits the key to this.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable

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
