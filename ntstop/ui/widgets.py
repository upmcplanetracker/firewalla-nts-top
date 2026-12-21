"""Key bar and text flow helpers that wrap at natural boundaries instead of mid-word."""

from __future__ import annotations

from rich.cells import cell_len
from rich.text import Text
from textual.timer import Timer
from textual.widgets import Static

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
