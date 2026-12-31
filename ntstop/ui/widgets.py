"""Key bar, the 24-hour graph, and text flow helpers that wrap at natural boundaries."""

from __future__ import annotations

import statistics
import time
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from rich.cells import cell_len
from rich.text import Text
from textual.timer import Timer
from textual.widgets import Static

from ntstop import history

SEP = "   "
FLASH_SECONDS = 0.35


def flow(segments: list[Text], width: int, sep: str = SEP) -> Text:
    """Join ``segments`` with ``sep``, starting a new line before a segment that would overflow.

    A segment is never split, so a wrapped bar breaks between items (``polled 12:00:01`` stays
    whole). A segment wider than ``width`` gets a line of its own and is left to the widget.
    """
    width = max(width, 10)
    out = Text()
    used = 0
    for seg in segments:
        w = cell_len(seg.plain)
        if used and used + len(sep) + w > width:
            out.append("\n")
            used = 0
        elif used:
            out.append(sep)
            used += len(sep)
        out.append_text(seg)
        used += w
    return out


class KeyBar(Static):
    """Bottom bar listing the active key bindings, wrapped at binding boundaries.

    ``flash()`` lights the bar briefly (an action just ran); ``set_lit(True)`` keeps it lit
    (used while polling is paused).
    """

    DEFAULT_CSS = """
    KeyBar { height: auto; min-height: 1; padding: 0 1; dock: bottom;
             background: $panel; color: $text; }
    KeyBar.flash { background: $accent; color: $text; text-style: bold; }
    KeyBar.lit { background: $warning; color: black; text-style: bold; }
    """

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._timer: Timer | None = None

    def on_mount(self) -> None:
        self.screen.bindings_updated_signal.subscribe(self, lambda _s: self.redraw())
        self.redraw()

    def on_resize(self) -> None:
        self.redraw()

    def redraw(self) -> None:
        """Rebuild the key list from the screen's active bindings."""
        if not self.is_attached:
            return
        segments: list[Text] = []
        seen: set[tuple[str, str]] = set()
        for _node, binding, enabled, _tip in self.screen.active_bindings.values():
            if not binding.show or not binding.description:
                continue
            ident = (binding.action, binding.description)
            if ident in seen:  # "e,enter" is one entry, not two
                continue
            seen.add(ident)
            seg = Text()
            seg.append(f" {self.app.get_key_display(binding)} ", style="reverse bold")
            seg.append(f" {binding.description}")
            if not enabled:
                seg.stylize("dim")
            segments.append(seg)
        self.update(flow(segments, self.size.width, "  "))

    def flash(self) -> None:
        """Light the bar for a moment to acknowledge a key press."""
        self.add_class("flash")
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_timer(FLASH_SECONDS, lambda: self.remove_class("flash"))

    def set_lit(self, lit: bool) -> None:
        """Keep the bar lit (or not) until told otherwise."""
        self.set_class(lit, "lit")


GRAPH_LABEL = 9  # columns left of the graph
GRAPH_ROWS = 8  # most lines on each side of the zero line
HOURS_SHOWN = 6  # between two times under the graph
PARTIAL = 7200.0  # seconds without a point at the start of the day that are worth mentioning


def _ms(seconds: float) -> str:
    """Seconds as milliseconds with as many digits as they need (``+0.02``, ``-12``)."""
    return f"{seconds * 1000:+.3g} ms"


def _clock(at: float, now: float, tz: ZoneInfo) -> str:
    """The time of day in ``tz``, with its day unless that is today (``02:02 tomorrow``)."""
    then = datetime.fromtimestamp(at, tz)
    days = (then.date() - datetime.fromtimestamp(now, tz).date()).days
    day = {-1: " yesterday", 0: "", 1: " tomorrow"}.get(days, f" on {then:%Y-%m-%d}")
    return f"{then:%H:%M}{day}"


class DayGraph(Static, can_focus=True):
    """The clock's offset over 24 hours: bars up or down from a zero line."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._args: tuple[Sequence[history.Point], ZoneInfo, float, int] | None = None

    def show(
        self, points: Sequence[history.Point], tz: ZoneInfo, warn_ms: float, minutes: int
    ) -> None:
        """Draw these points. ``minutes`` is the time between two of them (0: switched off)."""
        self._args = (points, tz, warn_ms, minutes)
        self.redraw()

    def on_resize(self) -> None:
        self.redraw()

    def redraw(self) -> None:
        """Draw again, for the current size."""
        if self._args is None:
            return
        points, tz, warn_ms, minutes = self._args
        if not minutes:
            self.update("The graph is off (HISTORY_MINUTES=0).")
            return
        if not points:
            self.update(
                f"No measurements yet. nts-top takes one every {minutes} minutes and starts over "
                "when the container restarts."
            )
            return
        width = max(self.size.width - GRAPH_LABEL - 1, 24)
        now = time.time()
        out = too_little(points, tz, minutes, self.size.width, now)
        used = 7 + out.plain.count("\n")
        rows = min(max((self.size.height - used) // 2, 2), GRAPH_ROWS)
        out.append_text(graph(points, tz, warn_ms, width, rows, now))
        self.update(out)


def too_little(
    points: Sequence[history.Point], tz: ZoneInfo, minutes: int, width: int, now: float
) -> Text:
    """The lines above a graph that has too few measurements to say much; empty if it has enough."""
    have, need = history.missing(points, minutes)
    if have >= need:
        return Text()
    ready = now + (need - have) * minutes * 60
    out = flow(
        [
            Text("Not enough data for a good graph yet", style="bold yellow"),
            Text(f"{have} of {need} measurements", style="yellow"),
            Text(f"one every {minutes} min", style="yellow"),
            Text(f"ready about {_clock(ready, now, tz)}", style="yellow"),
        ],
        width,
    )
    out.append("\n\n")
    return out


def graph(  # noqa: PLR0917 - what to draw, and how large
    points: Sequence[history.Point],
    tz: ZoneInfo,
    warn_ms: float,
    width: int,
    rows: int,
    now: float,
) -> Text:
    """The graph with its scale, times and a summary."""
    cols = history.columns(points, width, now)
    top = history.scale(cols)
    up, down = history.bars(cols, rows, top)
    styles = [
        "yellow" if c.offset is not None and abs(c.offset) * 1000 > warn_ms else "cyan"
        for c in cols
    ]
    out = Text()
    for y, line in enumerate(up):
        out.append(f"{_ms(top) if y == 0 else '':>{GRAPH_LABEL}} ", style="dim")
        for char, style in zip(line, styles, strict=True):
            out.append(char, style=style)
        out.append("\n")
    out.append(f"{'0':>{GRAPH_LABEL}} ", style="dim")
    for c in cols:
        if not c.seen:
            out.append(" ")
        elif not c.synced:
            out.append("\u00d7", style="bold red")
        else:
            out.append("─", style="dim")
    out.append("\n")
    for y, line in enumerate(down):
        out.append(f"{_ms(-top) if y == rows - 1 else '':>{GRAPH_LABEL}} ", style="dim")
        for char, style in zip(line, styles, strict=True):
            if char == history.FULL:
                out.append(" ")
            else:
                out.append(char, style=f"{style} reverse")
        out.append("\n")
    out.append(" " * (GRAPH_LABEL + 1) + _times(width, tz, now), style="dim")
    out.append("\n\n")
    out.append_text(_summary(points, tz, warn_ms, now))
    return out


def _times(width: int, tz: ZoneInfo, now: float) -> str:
    """The time of day every few hours, each starting at its column."""
    line = [" "] * width
    for back in range(24, 0, -HOURS_SHOWN):
        x = int((24 - back) / 24 * width)
        text = f"{datetime.fromtimestamp(now - back * 3600, tz):%H:%M}"
        line[x : x + len(text)] = text
    line[-3:] = "now"
    return "".join(line[:width])


def _summary(points: Sequence[history.Point], tz: ZoneInfo, warn_ms: float, now: float) -> Text:
    """Numbers under the graph."""
    known = [p for p in points if p.offset is not None]
    out = Text()
    if known:
        last = known[-1]
        worst = max(known, key=lambda p: abs(p.offset or 0.0))
        middle = statistics.median(abs(p.offset or 0.0) for p in known)
        out.append(
            f"Latest {_ms(last.offset or 0.0)} at {_clock(last.at, now, tz)}"
            f"   largest {_ms(worst.offset or 0.0)} at "
            f"{_clock(worst.at, now, tz)}   half the time within "
            f"{middle * 1000:.3g} ms\n"
        )
    unsynced = sum(not p.synced for p in points)
    out.append(f"{len(points)} measurements ")
    if now - points[0].at < history.SPAN - PARTIAL:
        out.append(f"since {_clock(points[0].at, now, tz)}")
    else:
        out.append("in 24 hours")
    if unsynced:
        out.append(f", {unsynced} without a synchronized clock (\u00d7)", style="bold red")
    if any(abs(p.offset or 0.0) * 1000 > warn_ms for p in known):
        out.append(f", yellow = more than {warn_ms:g} ms (OFFSET_WARN_MS)", style="yellow")
    out.append(
        "\nEach is the median of all sources' offsets: how far the Firewalla's clock is off.",
        style="dim",
    )
    return out
