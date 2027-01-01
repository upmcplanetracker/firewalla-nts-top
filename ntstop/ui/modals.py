"""Small modal dialogs: text input, a pick list, confirmation, scrollable text and a run log."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ntstop.fields import FieldError


class InputModal(ModalScreen[str | None]):
    """Ask for one line of text; ``check`` returns the canonical value or raises ``FieldError``."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, hint: str, value: str, check: Callable[[str], str]) -> None:
        super().__init__()
        self._title, self._hint, self._value, self._check = title, hint, value, check

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(self._title, style="bold"))
            yield Static(Text(self._hint, style="dim"))
            yield Input(value=self._value, id="value")
            yield Static("", id="error")
            yield Static(Text("Enter: accept   Esc: cancel", style="dim"))

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        try:
            value = self._check(event.value)
        except FieldError as exc:
            self.query_one("#error", Static).update(Text(str(exc), style="bold red"))
            return
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmModal(ModalScreen[bool]):
    """Show a body and ask yes/no (``y``/``n``); the answer defaults to no."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "yes", "Yes"),
        Binding("n,escape", "no", "No"),
    ]

    def __init__(self, title: str, body: Text, question: str = "Proceed?") -> None:
        super().__init__()
        self._title, self._body, self._question = title, body, question

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog wide"):
            yield Static(Text(self._title, style="bold"))
            with VerticalScroll(classes="body"):
                yield Static(self._body)
            yield Static(Text(f"{self._question}  y = yes   n / Esc = no", style="bold"))

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class ReviewModal(ModalScreen[str | None]):
    """Show the pending changes and pick what to do: ``"apply"``, ``"save"`` or ``None``."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("a", "choose('apply')", "Save and apply"),
        Binding("w", "choose('save')", "Save only"),
        Binding("n,escape", "choose('')", "Cancel"),
    ]

    def __init__(self, title: str, body: Text, daemon: str) -> None:
        super().__init__()
        self._title, self._body, self._daemon = title, body, daemon

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog wide"):
            yield Static(Text(self._title, style="bold"))
            with VerticalScroll(classes="body"):
                yield Static(self._body)
            yield Static(
                Text(
                    f"a = save and apply (restarts {self._daemon}, rewrites firewall rules)\n"
                    "w = save only (install the file, do not apply)   n / Esc = cancel",
                    style="bold",
                )
            )

    def action_choose(self, choice: str) -> None:
        self.dismiss(choice or None)


class TextModal(ModalScreen[None]):
    """Scrollable read-only text (help, diff, errors)."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q,enter", "close", "Close")]

    def __init__(self, title: str, body: Text) -> None:
        super().__init__()
        self._title, self._body = title, body

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog wide"):
            yield Static(Text(self._title, style="bold"))
            with VerticalScroll(classes="body"):
                yield Static(self._body)
            yield Static(Text("Esc / q: close", style="dim"))

    def action_close(self) -> None:
        self.dismiss(None)


class RunModal(ModalScreen[None]):
    """Live output of a remote command. Blocks all keys until it has finished, then Esc/q closes.

    With ``close_after`` a successful run closes itself after that many seconds.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q", "close", "Close")]

    def __init__(self, title: str, close_after: float | None = None) -> None:
        super().__init__()
        self._title = title
        self._close_after = close_after
        self.finished = False
        # Output can arrive from the worker before the dialog's widgets exist.
        self._ready = False
        self._early: list[tuple[str, bool]] = []
        self._outcome: tuple[bool, str] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog wide"):
            yield Static(Text(self._title, style="bold"), id="run-title")
            yield RichLog(id="log", wrap=True, markup=False, highlight=False)
            yield Static(Text("running...", style="dim"), id="run-state")

    def on_mount(self) -> None:
        self._ready = True
        for line, err in self._early:
            self.write(line, err=err)
        self._early.clear()
        if self._outcome is not None:
            self.done(*self._outcome)

    def write(self, line: str, *, err: bool = False) -> None:
        """Append one output line."""
        if not self._ready:
            self._early.append((line, err))
            return
        self.query_one(RichLog).write(Text(line, style="yellow" if err else ""))

    def done(self, ok: bool, message: str) -> None:
        """Mark the run finished; the user may now close the window."""
        if not self._ready:
            self._outcome = (ok, message)
            return
        self.finished = True
        style = "bold green" if ok else "bold red"
        self.query_one("#run-state", Static).update(
            Text(f"{message}   (Esc to close)", style=style)
        )
        if ok and self._close_after is not None:
            self.set_timer(self._close_after, self.action_close)

    def action_close(self) -> None:
        if self.finished:
            self.dismiss(None)


class PickModal(ModalScreen[int | None]):
    """Pick one line from a list (arrow keys + Enter); returns its index, ``None`` on Esc."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, hint: str, options: list[str]) -> None:
        super().__init__()
        self._title, self._hint, self._options = title, hint, options

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(self._title, style="bold"))
            yield Static(Text(self._hint, style="dim"))
            yield OptionList(*(Option(Text(o)) for o in self._options), id="pick")
            yield Static(Text("Enter: choose   Esc: cancel", style="dim"))

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_index)

    def action_cancel(self) -> None:
        self.dismiss(None)
