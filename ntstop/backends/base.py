"""What a time-daemon backend provides: a parser for the daemon's status.

One module per daemon (:mod:`ntstop.backends.ntpdrs`, :mod:`ntstop.backends.statime`); the rest of
the program only talks to this interface. What else differs is in :mod:`ntstop.daemon`.
"""

from __future__ import annotations

from typing import Protocol

from ntstop.model import ServerStats, Source, SyncStatus

Parsed = tuple[SyncStatus, tuple[Source, ...], tuple[ServerStats, ...]]


class ParseError(ValueError):
    """The daemon's status output was not in the expected shape."""


class Backend(Protocol):
    """Reads the status of one time daemon."""

    def parse_status(self, text: str) -> Parsed:
        """Parse the status output; raise :class:`ParseError` if it is not recognisable."""
        ...
