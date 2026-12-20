"""What a time-daemon backend provides.

v1 has one implementation, :mod:`ntstop.backends.ntpdrs`. A Statime 2.0 backend would add a class
here that reports ``live_reload=True`` and its own status command and parser; the rest of the
program only talks to this interface.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ntstop.model import ServerStats, Source, SyncStatus


class ParseError(ValueError):
    """The daemon's status output was not in the expected shape."""


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What applying a configuration does for this daemon."""

    live_reload: bool  # a change applies without restarting the daemon
    config_format: str


class Backend(Protocol):
    """A time daemon the Firewalla runs."""

    kind: str
    capabilities: Capabilities

    def status_args(self) -> list[str]:
        """Arguments after the daemon's control binary for the status call."""
        ...

    def parse_status(
        self, text: str
    ) -> tuple[SyncStatus, tuple[Source, ...], tuple[ServerStats, ...]]:
        """Parse the status output; raise :class:`ParseError` if it is not recognisable."""
        ...
