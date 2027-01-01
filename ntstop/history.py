"""The Firewalla's clock offset over the last 24 hours.

``ntstop web`` measures every ``HISTORY_MINUTES``, also while no page is open, and keeps the points
in a small file in ``run_dir``, which every page and terminal in the container reads. ``run_dir`` is
a tmpfs: the graph starts over after a container restart.

One point is the median of the offsets of all sources. The daemon keeps the clock where its sources
agree, so the median says how far the clock is off; a single distant or wrong server does not show.

Times are this host's wall clock, as the graph's axis is. A point from the future (the host's clock
was set back) is dropped.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import statistics
import tempfile
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ntstop.config import Config
from ntstop.fw import Firewalla, FwError
from ntstop.model import NtpStatus

log = logging.getLogger(__name__)

SPAN = 86400.0  # seconds shown and kept
ENOUGH = 21600.0  # seconds of measurements (6 hours) from which on the graph says something
FIRST_POINT = 20.0  # seconds after the start
MAX_POINTS = 2000  # more than one a minute for a day; a longer file is not ours
FULL = "█"
LOWER = " ▁▂▃▄▅▆▇█"
STEPS = (1.0, 2.0, 5.0)


@dataclass(frozen=True, slots=True)
class Point:
    """One measurement."""

    at: float  # epoch
    offset: float | None  # seconds; None: no answer, or no source with an offset
    synced: bool = True


def point_of(ntp: NtpStatus | None, at: float) -> Point:
    """The point for a measurement (``None``: the Firewalla did not answer)."""
    if ntp is None:
        return Point(at, None, synced=False)
    offsets = [s.offset for s in ntp.sources if s.offset is not None]
    return Point(at, statistics.median(offsets) if offsets else None, ntp.sync.synced)


class History:
    """The file with the points: one writer (``ntstop web``), any number of readers."""

    def __init__(self, run_dir: Path) -> None:
        self._path = run_dir / "offsets.txt"

    def load(self, now: float | None = None) -> list[Point]:
        """The points of the last 24 hours, oldest first. Lines that make no sense are skipped."""
        now = time.time() if now is None else now
        points: list[Point] = []
        try:
            lines = self._path.read_text(encoding="ascii", errors="replace").splitlines()
        except OSError:
            return []
        for line in lines[-MAX_POINTS:]:
            try:
                at, offset, synced = line.split()
                p = Point(float(at), None if offset == "-" else float(offset), synced == "1")
            except ValueError:
                continue
            if now - SPAN <= p.at <= now + 1:
                points.append(p)
        return sorted(points, key=lambda p: p.at)

    def add(self, point: Point) -> None:
        """Keep a point, and drop the ones older than 24 hours. Raises ``OSError``."""
        lines = [
            f"{p.at:.0f} {'-' if p.offset is None else f'{p.offset:.9f}'} {int(p.synced)}\n"
            for p in (*self.load(point.at), point)
        ]
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".offsets.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.writelines(lines)
            os.replace(tmp, self._path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


class Recorder(threading.Thread):
    """Adds a point every ``HISTORY_MINUTES``."""

    def __init__(self, cfg: Config, fw: Firewalla, stop: threading.Event | None = None) -> None:
        super().__init__(name="history", daemon=True)
        self.interval = cfg.history_minutes * 60.0
        self._history = History(cfg.run_dir)
        self._fw = fw
        self._stop_event = stop or threading.Event()

    def record(self) -> None:
        """Measure once and keep the result."""
        ntp: NtpStatus | None = None
        try:
            ntp = self._fw.ntp_status()
        except FwError as exc:
            log.debug("history: no answer: %s", exc)
        try:
            self._history.add(point_of(ntp, time.time()))
        except OSError as exc:
            log.warning("history: could not write (%s)", exc.strerror)

    def run(self) -> None:
        """Until ``stop`` is set (the process normally just ends: a daemon thread)."""
        wait = FIRST_POINT
        while not self._stop_event.wait(wait):
            try:
                self.record()
            except Exception:  # a bug or odd data: must not end the thread
                log.exception("history: measurement failed")
            wait = self.interval


def missing(points: Iterable[Point], minutes: int) -> tuple[int, int]:
    """How many measurements with an offset there are, and how many a useful graph needs.

    Counted instead of taken from the age of the oldest point, so that hours without an answer do
    not pass for data. ``minutes`` is the time between two measurements.
    """
    return sum(p.offset is not None for p in points), math.ceil(ENOUGH / (minutes * 60))


# ------------------------------------------------------------------ drawing


@dataclass(frozen=True, slots=True)
class Column:
    """What one column of the graph stands for."""

    offset: float | None = None  # the largest of its points, with its sign
    seen: bool = False  # there was a measurement
    synced: bool = True  # all of them were synchronized


def columns(points: Iterable[Point], width: int, now: float) -> list[Column]:
    """Spread the points over ``width`` columns that end at ``now``."""
    cells: list[list[Point]] = [[] for _ in range(width)]
    for p in points:
        i = int((p.at - (now - SPAN)) / SPAN * width)
        if 0 <= i <= width:  # exactly now belongs to the last column
            cells[min(i, width - 1)].append(p)
    out: list[Column] = []
    for cell in cells:
        offsets = [p.offset for p in cell if p.offset is not None]
        out.append(
            Column(
                max(offsets, key=abs) if offsets else None,
                bool(cell),
                all(p.synced for p in cell),
            )
        )
    return out


def scale(cols: Iterable[Column]) -> float:
    """A round number of seconds (1, 2 or 5 times a power of ten) that every column fits in."""
    top = max((abs(c.offset) for c in cols if c.offset is not None), default=0.0)
    unit = 1e-6
    while True:
        for step in STEPS:
            if top <= step * unit:
                return step * unit
        unit *= 10


def bars(cols: list[Column], rows: int, top: float) -> tuple[list[str], list[str]]:
    """The graph above and below its zero line, ``rows`` lines each, top line first.

    Below the line the characters stand for the *empty* part of a cell: they are block characters
    that grow from the bottom, so that half has to be drawn in reverse video.
    """
    up = [[" "] * len(cols) for _ in range(rows)]
    down = [[FULL] * len(cols) for _ in range(rows)]
    for x, c in enumerate(cols):
        if c.offset is None:
            continue
        # At least one step: an offset of a few microseconds is a measurement, not a gap.
        level = max(1, round(min(abs(c.offset) / top, 1.0) * rows * 8))
        for y in range(rows):
            part = min(max(level - y * 8, 0), 8)
            if c.offset >= 0:
                up[rows - 1 - y][x] = LOWER[part]
            else:
                down[y][x] = LOWER[8 - part]
    return ["".join(r) for r in up], ["".join(r) for r in down]
