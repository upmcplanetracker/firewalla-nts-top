"""Textual app: Status, Check and Config views over one Firewalla."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Iterable
from datetime import datetime
from typing import Any, ClassVar

from rich.style import Style
from rich.text import Text
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen, Screen
from textual.widgets import ContentSwitcher, DataTable, Static

from ntstop import __version__, checks, envfile, fields, history, release
from ntstop.config import Config
from ntstop.daemon import STATIME, Daemon, setting_of
from ntstop.draft import DraftStore
from ntstop.envfile import EnvDoc, EnvEditError
from ntstop.fw import Firewalla, FwError, InstallResult, validation_mismatch
from ntstop.lan import LanClient, LanSummary, summarize
from ntstop.model import Backup, CheckRow, EnvFile, NtpStatus, SetupStatus
from ntstop.remote import RemoteError
from ntstop.ui.modals import (
    ConfirmModal,
    InputModal,
    PickModal,
    ReviewModal,
    RunModal,
    TextModal,
)
from ntstop.ui.widgets import DayGraph, KeyBar, flow

log = logging.getLogger("ntstop.ui")

VIEWS = {
    "status": "1 Status",
    "check": "2 Check",
    "config": "3 Config",
    "lan": "4 Hosts",
    "day": "5 Day",
}
LEVEL_STYLE = {"pass": "bold green", "warn": "bold yellow", "fail": "bold red", "info": "dim"}
LEVEL_MARK = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "info": "info"}
ARRAY_TITLE = {
    "NTS_SERVERS": "server",
    "NTS_POOLS": "pool",
    "INTERCEPT_EXEMPT": "exempt",
}
EMPTY_LIST = "(none; press a to add)"
NO_VERSION = "(the one the script was tested with)"  # an empty STATIME_VERSION
ARRAY_HINT = {
    "NTS_SERVERS": "host[:pinned-ip]   e.g. time.cloudflare.com:162.159.200.1",
    "NTS_POOLS": "address[:count[:srv|nosrv]]   e.g. srv.sectime.org.",
    "INTERCEPT_EXEMPT": "MAC, IP or IP/prefix whose NTP is not redirected",
}
FOCUS_TABLE = {
    "status": "#sources",
    "check": "#checks",
    "config": "#cfg",
    "lan": "#lantable",
    "day": "#day",
}
LINKS = (
    ("GitHub", "https://github.com/upmcplanetracker/firewalla-nts-top"),
    ("Statime", "https://trifectatech.org/projects/statime/"),
)
SOURCE_COLUMNS = (
    "Source", "Address", "NTS", "Offset", "Trend", "±", "Delay", "Poll", "Miss", "Cookies",
)  # fmt: skip
# Statime lists neither an uncertainty nor cookies, but says which sources it uses.
STATIME_COLUMNS = (
    "Source", "Address", "NTS", "Offset", "Trend", "Delay", "Poll", "Miss", "Used",
)  # fmt: skip
HISTORY_POINTS = 60  # offsets kept per source (one per new measurement)
SPARK_WIDTH = 12
SETUP_RETRY = 60.0  # seconds until a failed --status is tried again
SPARK = "▁▂▃▄▅▆▇█"
LINKS_MIN_WIDTH = 70  # below this the links are hidden so they never squeeze the status line
HELP = """\
VIEWS            1 Status   2 Check   3 Config   4 Hosts   5 Day   ? this help   q quit
STATUS           Trend = the last offsets of each source; (+n) = growth since the last poll
DAY              The clock's offset over 24 hours, measured every HISTORY_MINUTES
ALL VIEWS        r refresh now (opens a log; keys are locked until it finishes)
                 p pause / resume polling (the bottom bar stays lit while paused)
                 v run --verify-sources on the Firewalla (read-only; shows dead servers)
CONFIG (editing must be switched on with CONFIG_EDIT[_WEB])
                 a add   e/Enter edit   x delete   Space enable/disable
                 [ or K move up   ] or J move down
                 Any change shows UNSAVED CHANGES in the top bar. Then:
                 s review and save (shows the diff, then a = apply, w = save only)
                 d show changes   u discard changes and re-read
                 b restore a backup (pick from a list; shows what it changes first)
                 W save only without review   S save and apply without review

HOSTS (read-only, only when LAN_HOSTS is set)
                 Enter / l  ssh to the highlighted computer, show its time status
                 One manual pull per key press; nothing polls these computers.

WHAT RUNS WHERE (all over SSH as the Firewalla user, nothing is installed there)
  every POLL_SECONDS     the time status          (read-only)
                         ntpd-rs: ntp-ctl status. Statime: statime status, source list and
                         server list. Which of the two runs is found out each time.
  every SETUP_POLL_MINUTES  the NTS script's --status --json (read-only, no lock)
  Hosts + Enter          the time status of that one computer (its own key, no sudo, no edits)
  Save                   the script's --install-env with the hash of the file you edited:
                         refused if the file changed meanwhile; a backup is kept first.

  every HISTORY_MINUTES  the time status for the Day view, also while no page is open
  once a day             asks GitHub (not the Firewalla) for the NTS script's newest version

Other polling happens only while this page is open. Several open pages share one answer for 15 s.
"""


def ago(seconds: float) -> str:
    """``12s`` / ``3m`` / ``2h`` / ``4d``."""
    s = int(max(seconds, 0))
    if s < 90:
        return f"{s}s"
    if s < 5400:
        return f"{round(s / 60)}m"
    if s < 172800:
        return f"{round(s / 3600)}h"
    return f"{round(s / 86400)}d"


def fmt_off(value: float | None) -> str:
    """Seconds as a signed millisecond string."""
    return "-" if value is None else f"{value * 1000:+.2f} ms"


def fmt_ms(value: float | None) -> str:
    """Seconds as milliseconds, no sign."""
    return "-" if value is None else f"{value * 1000:.2f} ms"


def sparkline(values: Iterable[float], width: int = SPARK_WIDTH) -> str:
    """The last ``width`` values as block characters, scaled between their min and max."""
    pts = list(values)[-width:]
    if not pts:
        return ""
    lo, hi = min(pts), max(pts)
    if hi - lo < 1e-9:
        return SPARK[len(SPARK) // 2] * len(pts)
    top = len(SPARK) - 1
    return "".join(SPARK[round((v - lo) / (hi - lo) * top)] for v in pts)


def with_delta(total: int, delta: int | None) -> Text:
    """``123 (+4)``; the delta is dim, and absent before a second measurement."""
    t = Text(str(total))
    if delta:
        t.append(f" (+{delta})" if delta > 0 else f" ({delta})", style="dim")
    return t


class NtsTopApp(App[None]):
    """The dashboard."""

    TITLE = "nts-top"
    CSS = """
    #top { height: auto; background: $boost; }
    #head { width: 1fr; height: auto; min-height: 1; padding: 0 1; }
    #links { width: auto; height: 1; padding: 0 1; }
    #views { height: 1; padding: 0 1; }
    ContentSwitcher { height: 1fr; }
    .pane { height: 1fr; }
    #sync { height: auto; padding: 0 1; }
    #sources { height: auto; max-height: 14; }
    #servers { height: auto; max-height: 8; }
    #checks { height: 1fr; }
    #hint { height: auto; min-height: 2; padding: 0 1; color: $text-muted; }
    #cfg { height: 1fr; }
    #day { height: 1fr; padding: 0 1; }
    #cfgnote { height: auto; min-height: 1; padding: 0 1; }
    .dialog { width: 80; max-width: 95%; height: auto; max-height: 90%; border: round $accent;
              background: $surface; padding: 1 2; }
    .dialog.wide { width: 110; height: 85%; }
    .body { height: 1fr; }
    #log { height: 1fr; }
    InputModal, ConfirmModal, TextModal, RunModal, PickModal { align: center middle; }
    #pick { height: auto; max-height: 20; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("1", "view('status')", "Status"),
        Binding("2", "view('check')", "Check"),
        Binding("3", "view('config')", "Config"),
        Binding("4", "view('lan')", "Hosts"),
        Binding("5", "view('day')", "Day"),
        Binding("l,enter", "lan_pull", "Pull", key_display="Enter"),
        Binding("r", "refresh", "Refresh"),
        Binding("p", "pause", "Pause"),
        Binding("v", "verify", "Verify servers"),
        Binding("a", "cfg_add", "Add"),
        Binding("e,enter", "cfg_edit", "Edit"),
        Binding("x", "cfg_delete", "Delete"),
        Binding("space", "cfg_toggle", "On/off"),
        Binding("left_square_bracket,K,shift+up", "cfg_move(-1)", "Up", key_display="["),
        Binding("right_square_bracket,J,shift+down", "cfg_move(1)", "Down", key_display="]"),
        Binding("s", "cfg_review", "Review+save"),
        Binding("d", "cfg_diff", "Changes"),
        Binding("u", "cfg_discard", "Discard"),
        Binding("b", "cfg_backups", "Backups"),
        Binding("W", "cfg_save(False)", "Save"),
        Binding("S", "cfg_save(True)", "Save+apply"),
        Binding("question_mark", "help", "Help"),
        Binding("f1", "keys", "Keys", key_display="F1"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        cfg: Config,
        surface: str = "tui",
        fw: Firewalla | None = None,
        lan: LanClient | None = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.lan = lan if lan is not None else LanClient(cfg)
        self.lan_last: dict[str, tuple[float, str]] = {}
        self.lan_summary: dict[str, LanSummary | None] = {}
        # Offset history per source and counter deltas per listener, from new measurements only.
        self.history: dict[str, deque[float]] = {}
        self.deltas: dict[str, dict[str, int]] = {}
        self._prev_counters: dict[str, dict[str, int]] = {}
        self._hist_fw: float | None = None
        self._busy_lan = False
        self.surface = surface
        self.fw = fw if fw is not None else Firewalla(cfg)
        self.view = "status"
        self.ntp: NtpStatus | None = None
        self.setup: SetupStatus | None = None
        self.ntp_error = ""
        self.setup_error = ""
        self.newest_script = ""  # the newest release of the NTS script, if known
        self.prev_nak: int | None = None
        self.paused = False
        self.last_poll = 0.0
        self._next_ntp = 0.0
        self._next_setup = 0.0
        self._busy_ntp = False
        self._busy_setup = False
        self._busy_save = False
        self._busy_refresh = False
        self.env: EnvFile | None = None
        self.doc: EnvDoc | None = None
        self.env_error = ""
        self._env_gen = 0  # number of the newest env file load; answers of older ones are ignored
        self._check_rows: list[CheckRow] = []
        self.backups: list[Backup] = []
        self.drafts = DraftStore(cfg.run_dir)
        self._draft_offered = False  # looked for edits left by an earlier page (once per page)

    # ------------------------------------------------------------------ layout

    @property
    def can_edit(self) -> bool:
        """Editing is switched on for this surface."""
        return self.cfg.edit_allowed(self.surface)

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(id="head")
            yield Static(self._links_text(), id="links")
        yield Static(id="views")
        with ContentSwitcher(initial="status"):
            with Vertical(id="status", classes="pane"):
                yield Static(id="sync")
                yield DataTable(id="sources", cursor_type="row", zebra_stripes=True)
                yield DataTable(id="servers", cursor_type="row", zebra_stripes=True)
            with Vertical(id="check", classes="pane"):
                yield DataTable(id="checks", cursor_type="row", zebra_stripes=True)
                yield Static(id="hint")
            with Vertical(id="config", classes="pane"):
                yield DataTable(id="cfg", cursor_type="row", zebra_stripes=True)
                yield Static(id="cfgnote")
            with Vertical(id="lan", classes="pane"):
                yield DataTable(id="lantable", cursor_type="row", zebra_stripes=True)
                yield Static(id="lannote")
            with Vertical(id="daypane", classes="pane"):
                yield DayGraph(id="day")
        yield KeyBar(id="keys")

    def on_mount(self) -> None:
        self.sub_title = self.cfg.fw_name
        src = self._q("#sources", DataTable)
        src.add_columns(*SOURCE_COLUMNS)
        srv = self._q("#servers", DataTable)
        srv.add_columns("Serving on", "Received", "Accepted", "Denied", "NTS NAK", "Other")
        self._q("#checks", DataTable).add_columns("", "Check", "Detail")
        self._q("#cfg", DataTable).add_columns("List", "Entry", "State")
        self._q("#lantable", DataTable).add_columns(
            "Name", "Address", "User", "Synced", "Stratum", "Worst offset", "To Firewalla",
            "Last pull",
        )  # fmt: skip
        self._draw_lan()
        self._draw_views()
        self.set_interval(1.0, self._tick)
        self._tick()

    def _q(self, selector: Any, expect: Any = None) -> Any:
        """Query the main screen even while a dialog is on top (workers redraw underneath it)."""
        stack = self.screen_stack
        if not stack:
            raise NoMatches(str(selector))
        return stack[0].query_one(selector, expect) if expect else stack[0].query_one(selector)

    def _can_draw(self) -> bool:
        """False once the app is closing: a worker's answer can arrive after the widgets went."""
        stack = self.screen_stack if self.is_running else []
        return bool(stack) and bool(stack[0].query("#hint"))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Lock the app keys while a dialog is open; show config keys only where they apply."""
        if isinstance(self.screen, ModalScreen):
            return False  # a running refresh/save/verify must not be re-triggered underneath
        if action == "lan_pull":
            return self.view == "lan" and bool(self.cfg.lan_hosts)
        if action == "cfg_review":
            return self.can_edit and self.doc is not None and self.doc.editable and self.doc.dirty
        if action.startswith("cfg_"):
            return self.view == "config" and self.can_edit
        return True

    async def run_action(self, action: Any, default_namespace: Any = None, *args: Any) -> bool:
        """Flash the bottom bar whenever one of the app's own keys fires."""
        if default_namespace is self and isinstance(action, str):
            self._q(KeyBar).flash()
        return await super().run_action(action, default_namespace, *args)

    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        """Command palette: drop Screenshot, Quit and Keys (Keys is on the bottom bar, F1)."""
        dropped = {"Screenshot", "Quit", "Keys"}
        for cmd in super().get_system_commands(screen):
            if cmd.title not in dropped:
                yield cmd

    def action_keys(self) -> None:
        """Show or hide Textual's key panel for the focused widget."""
        if self.screen.query("HelpPanel"):
            self.action_hide_help_panel()
        else:
            self.action_show_help_panel()

    @staticmethod
    def _links_text() -> Text:
        """Clickable links for the top right corner (OSC 8 in terminals, click in the browser)."""
        t = Text()
        for i, (label, url) in enumerate(LINKS):
            if i:
                t.append("  ")
            t.append(
                label,
                style=Style(
                    link=url,
                    underline=True,
                    color="cyan",
                    meta={"@click": f"app.open_url({url!r})"},
                ),
            )
        return t

    def on_resize(self) -> None:
        """Re-flow the top bar to the new width (the key bar does its own)."""
        try:
            self._q("#links", Static).display = self.size.width >= LINKS_MIN_WIDTH
        except NoMatches:
            return
        self._draw_head()

    async def action_quit(self) -> None:
        """Quit, asking first when there are unsaved config changes."""
        if self.doc is not None and self.doc.dirty:

            def done(yes: bool | None) -> None:
                if yes:
                    self.drafts.clear()
                    self.exit()

            self.push_screen(
                ConfirmModal(
                    "Unsaved changes",
                    self._diff_text(self.doc),
                    "Quit and lose these changes?",
                ),
                done,
            )
            return
        self.exit()

    # ------------------------------------------------------------------ views

    def _draw_views(self) -> None:
        t = Text()
        for key, label in VIEWS.items():
            t.append(f" {label} ", style="reverse bold" if key == self.view else "")
            t.append(" ")
        self._q("#views", Static).update(t)

    def action_view(self, view: str) -> None:
        """Switch the visible pane."""
        self.view = view
        self._q(ContentSwitcher).current = "daypane" if view == "day" else view
        self._draw_views()
        self.refresh_bindings()
        # focus the visible table: focus would otherwise stay on a hidden one and eat Enter
        self._q(FOCUS_TABLE[view]).focus()
        if view == "day":
            self._draw_day()
        if view == "config":
            if self.can_edit and self.doc is None:  # also after a failed load: try again
                self.env_error = ""
                self._load_env()
            self._draw_config()

    def action_help(self) -> None:
        """Show keys and what each remote call does."""
        self.push_screen(TextModal("nts-top help", Text(HELP)))

    def action_pause(self) -> None:
        """Pause or resume the automatic poll."""
        self.paused = not self.paused
        if not self.paused:
            self._next_ntp = 0.0
        self._q(KeyBar).set_lit(self.paused)
        self._draw_head()

    def action_refresh(self) -> None:
        """Poll now in a log window; every key is locked until it has finished."""
        if self._busy_refresh:
            return
        self._busy_refresh = True
        self._busy_ntp = self._busy_setup = True  # keep the timer from polling underneath
        modal = RunModal("Refresh", close_after=1.0)
        self.push_screen(modal)

        def say(line: str, err: bool = False) -> None:
            self.call_from_thread(modal.write, line, err=err)

        def work() -> None:
            ok = True
            say(f"time status of {self.cfg.fw_host} ...")
            try:
                ntp = self.fw.ntp_status(force=True)
                say(
                    f"  {ntp.daemon.label}: {len(ntp.sources)} sources, "
                    f"{len(ntp.servers)} listeners, "
                    f"{'synchronized' if ntp.sync.synced else 'NOT synchronized'}, "
                    f"ssh {ntp.rtt * 1000:.0f} ms"
                )
                self.call_from_thread(self._ntp_done, ntp, "")
            except Exception as exc:
                ok = False
                say(f"  failed: {_why(exc)}", True)
                self.call_from_thread(self._ntp_done, None, _why(exc))
            say("setup status (--status --json) ...")
            try:
                setup = self.fw.setup_status()
                say("  ok")
                self.call_from_thread(self._setup_done, setup, "")
            except Exception as exc:
                ok = False
                say(f"  failed: {_why(exc)}", True)
                self.call_from_thread(self._setup_done, None, _why(exc))
            self.call_from_thread(self._refresh_done, modal, ok)

        self.run_worker(work, thread=True, group="refresh")

    def _refresh_done(self, modal: RunModal, ok: bool) -> None:
        self._busy_refresh = False
        modal.done(ok, "refreshed" if ok else "refresh finished with errors")

    # ------------------------------------------------------------------ polling

    def _tick(self, *, force: bool = False) -> None:
        if not self.is_running or not self.screen_stack or not self.screen.query("#head"):
            return  # the timer can fire while the app is starting or shutting down
        self._follow_daemon()
        now = time.monotonic()
        if not self.paused or force:
            if now >= self._next_ntp and not self._busy_ntp:
                self._busy_ntp = True
                self.run_worker(lambda: self._poll_ntp(force), thread=True, group="ntp")
            if now >= self._next_setup and not self._busy_setup:
                self._busy_setup = True
                self.run_worker(self._poll_setup, thread=True, group="setup")
        self._draw_head()

    def _poll_ntp(self, force: bool) -> None:
        result: NtpStatus | None = None
        error = ""
        try:
            result = self.fw.ntp_status(force=force)
        except FwError as exc:
            error = str(exc)
        except Exception as exc:  # a poll must never kill the UI
            log.exception("poll failed")
            error = f"unexpected error: {exc}"
        self.call_from_thread(self._ntp_done, result, error)

    def _ntp_done(self, result: NtpStatus | None, error: str) -> None:
        self._busy_ntp = False
        if not self._can_draw():
            return
        self._next_ntp = time.monotonic() + self.cfg.poll_seconds
        self.last_poll = time.time()
        self.ntp_error = error
        if result is not None:
            if self.ntp is not None and self.ntp.daemon is not result.daemon:
                self._daemon_changed(result.daemon)
            self.ntp = result
            self._record(result)
        self._draw_status()
        self._draw_checks()
        self._draw_day()
        if result is not None:
            self.prev_nak = sum(s.counters.get("NTS NAK", 0) for s in result.servers)
        self._draw_head()

    def _daemon_changed(self, daemon: Daemon) -> None:
        """Forget what the old daemon and its script said, and ask the new one's script now."""
        self.history.clear()
        self.deltas.clear()
        self._prev_counters.clear()
        self.prev_nak = None
        if self.setup is not None and self.setup.daemon is not daemon:
            self.setup, self.newest_script = None, ""
            self._next_setup = 0.0
        self.notify(f"The Firewalla runs {daemon.label} now.")

    def _follow_daemon(self) -> None:
        """Replace the env file in the editor when the Firewalla has moved to the other daemon:
        the old file is not read by anything any more. (The timer does not run under a dialog.)"""
        if self.env is None or self.env.daemon is self.fw.daemon or self._busy_save:
            return
        doc, old = self.doc, self.env.daemon
        self._env_gen += 1  # an answer on its way is about the old file
        self.env = self.doc = None
        self.backups = []
        self.env_error = ""
        if self.view == "config" and self.can_edit:
            self._load_env()
        self._draw_config()
        self.refresh_bindings()
        if doc is not None and doc.dirty:
            body = Text(
                f"The Firewalla runs {self.fw.daemon.label} now and reads "
                f"{self.fw.daemon.env_name}. Your unsaved changes were to {old.env_name}; redo "
                "them in the new file:\n\n"
            )
            body.append_text(self._diff_text(doc))
            self.push_screen(TextModal("Changes not saved", body))

    def _record(self, n: NtpStatus) -> None:
        """Add a measurement to the history. Shared-cache answers repeat one measurement, so
        a point is added only when the Firewalla's timestamp changed."""
        if n.fw_time is not None and n.fw_time == self._hist_fw:
            return
        self._hist_fw = n.fw_time
        for s in n.sources:
            if s.offset is not None:
                self.history.setdefault(s.key, deque(maxlen=HISTORY_POINTS)).append(s.offset)
        for v in n.servers:
            prev = self._prev_counters.get(v.address)
            self.deltas[v.address] = (
                {k: x - prev[k] for k, x in v.counters.items() if k in prev} if prev else {}
            )
            self._prev_counters[v.address] = dict(v.counters)

    def _poll_setup(self) -> None:
        result: SetupStatus | None = None
        error = ""
        try:
            result = self.fw.setup_status()
        except FwError as exc:
            error = str(exc)
        except Exception as exc:
            log.exception("setup poll failed")
            error = f"unexpected error: {exc}"
        self.newest_script = release.newest_script(self.cfg, daemon=self.fw.daemon)
        self.call_from_thread(self._setup_done, result, error)

    def _setup_done(self, result: SetupStatus | None, error: str) -> None:
        self._busy_setup = False
        if not self._can_draw():
            return
        wait = self.cfg.setup_poll_minutes * 60.0
        self._next_setup = time.monotonic() + (min(wait, SETUP_RETRY) if error else wait)
        self.setup_error = error
        if result is not None:
            self.setup = result
        self._draw_checks()
        if self.view == "config":
            self._draw_config()

    # ------------------------------------------------------------------ drawing

    def _draw_head(self) -> None:
        try:
            head = self._q("#head", Static)
        except NoMatches:
            return  # starting up or shutting down
        width = head.size.width or 80
        segs = [
            Text(f"nts-top {__version__}", style="bold"),
            Text(f"{self.cfg.fw_name} ({self.cfg.fw_host})"),
        ]
        if self.paused:
            segs.append(Text("PAUSED", style="bold yellow"))
        elif self.last_poll:
            left = max(int(self._next_ntp - time.monotonic()), 0)
            at = datetime.fromtimestamp(self.last_poll, self.cfg.tz)
            segs.append(Text(f"polled {at:%H:%M:%S}"))
            segs.append(Text(f"next in {left}s", style="dim"))
        if self.ntp is not None and self.ntp.skew is not None:
            segs.append(Text(f"clock skew {self.ntp.skew:+.1f}s", style="dim"))
        t = flow(segs, width)
        if self.doc is not None and self.doc.dirty:
            hint = "s review and save   d changes   u discard"
            t.append("\n")
            t.append_text(
                flow(
                    [
                        Text(" UNSAVED CHANGES ", style="bold black on yellow"),
                        Text(hint, style="yellow"),
                    ],
                    width,
                )
            )
        if self.ntp_error:
            t.append(f"\n{self.ntp_error}", style="bold red")
        head.update(t)

    def _draw_status(self) -> None:
        n = self.ntp
        sync = self._q("#sync", Static)
        src = self._q("#sources", DataTable)
        srv = self._q("#servers", DataTable)
        # The columns follow the daemon, which may change while the page is open.
        src.clear(columns=True)
        src.add_columns(*(SOURCE_COLUMNS if n is None or n.daemon.cookies else STATIME_COLUMNS))
        srv.clear()
        if n is None:
            sync.update(Text("waiting for the first answer..."))
            return
        t = Text()
        if n.sync.synced:
            t.append("SYNCHRONIZED", style="bold green")
        else:
            t.append("NOT SYNCHRONIZED", style="bold red")
        if n.sync.offset is not None:
            t.append(f"   offset {fmt_off(n.sync.offset)}")
        t.append(
            f"   stratum {n.sync.stratum if n.sync.stratum is not None else '-'}"
            f"   delay {fmt_ms(n.sync.delay)}   dispersion {fmt_ms(n.sync.dispersion)}"
            f"   ssh {n.rtt * 1000:.0f} ms   {n.daemon.label}"
        )
        sync.update(t)
        for s in n.sources:
            cookies = f"{s.cookies[0]}/{s.cookies[1]}" if s.cookies else "-"
            missing = s.missing_polls or 0
            miss_bad = missing >= checks.MISSING_POLLS_BAD
            no_offset = s.offset is None
            # Cookies only matter for NTS sources; none left is as bad as a dead source.
            no_cookies = n.daemon.cookies and s.nts and (s.cookies is None or s.cookies[0] < 1)
            few_cookies = s.nts and s.cookies is not None and 1 <= s.cookies[0] < checks.LOW_COOKIES
            bad = miss_bad or no_offset or no_cookies
            left = (
                Text(s.name, style="red" if bad else ""),
                # plain Text: a str cell is parsed as markup, eating "[v6]:123"
                Text(s.address or "none yet"),
                Text("yes") if s.nts else Text("NO", style="yellow"),
                Text(fmt_off(s.offset), style="bold red" if no_offset else ""),
                Text(sparkline(self.history.get(s.key, ())), style="cyan"),
            )
            right = (
                Text(fmt_ms(s.delay)),
                Text(f"{s.poll_s}s" if s.poll_s is not None else "-"),
                Text(
                    str(s.missing_polls if s.missing_polls is not None else "-"),
                    style="bold red" if miss_bad else "yellow" if missing else "",
                ),
            )
            if n.daemon.cookies:
                style = "bold red" if no_cookies else "yellow" if few_cookies else ""
                src.add_row(*left, Text(fmt_ms(s.uncertainty)), *right, Text(cookies, style=style))
            else:
                src.add_row(*left, *right, Text("yes") if s.used else Text("no", style="dim"))
        for v in n.servers:
            c = v.counters
            nak = c.get("NTS NAK", 0)
            known = {"Received", "Accepted", "Denied", "NTS NAK"}
            other = sum(x for k, x in c.items() if k not in known)
            d = self.deltas.get(v.address, {})
            nak_cell = with_delta(nak, d.get("NTS NAK"))
            if d.get("NTS NAK", 0) > 0:
                nak_cell.stylize("bold yellow")
            elif nak:
                nak_cell.stylize("yellow")
            srv.add_row(
                Text(v.address),
                with_delta(c.get("Received", 0), d.get("Received")),
                str(c.get("Accepted", 0)),
                str(c.get("Denied", 0)),
                nak_cell,
                str(other),
            )

    def _draw_day(self) -> None:
        if self.view != "day":
            return
        points = history.History(self.cfg.run_dir).load()
        self._q(DayGraph).show(
            points, self.cfg.tz, self.cfg.offset_warn_ms, self.cfg.history_minutes
        )

    def _draw_checks(self) -> None:
        table = self._q("#checks", DataTable)
        keep = table.cursor_row
        rows = checks.build(
            self.ntp,
            self.setup,
            offset_warn_ms=self.cfg.offset_warn_ms,
            prev_nak=self.prev_nak,
            ntp_error=self.ntp_error,
            setup_error=self.setup_error,
            newest_script=self.newest_script,
            daemon=self.fw.daemon,
        )
        self._check_rows = rows
        table.clear()
        for r in rows:
            table.add_row(
                Text(LEVEL_MARK[r.level], style=LEVEL_STYLE[r.level]),
                Text(r.title),
                Text(r.detail),
                key=r.key,
            )
        if rows:
            table.move_cursor(row=min(keep, len(rows) - 1))
        self._draw_hint()

    def _draw_hint(self) -> None:
        rows = self._check_rows
        table = self._q("#checks", DataTable)
        idx = table.cursor_row
        hint = rows[idx].hint if 0 <= idx < len(rows) else ""
        self._q("#hint", Static).update(Text(hint))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Show the hint of the highlighted check."""
        if event.data_table.id == "checks" and self._can_draw():
            self._draw_hint()

    def _config_rows(self) -> list[tuple[str, str, str, str]]:
        """``(key, list, entry, state)`` rows for the Config table."""
        rows: list[tuple[str, str, str, str]] = []
        doc = self.doc
        if doc is not None:
            for name in doc.arrays:
                for i, item in enumerate(doc.items(name)):
                    state = "enabled" if item.enabled else "disabled"
                    rows.append((f"arr:{name}:{i}", _kind(name), item.text, state))
                if not doc.items(name):  # keeps an empty list addable: "a" needs a row of its list
                    rows.append((f"new:{name}", _kind(name), EMPTY_LIST, "empty"))
            for name in doc.scalars:
                setting = setting_of(name)
                value = doc.scalar(name) or _no_value(setting, doc.daemon)
                rows.append((f"sc:{name}", setting.lower(), value, "setting"))
            return rows
        cfg = self.setup.config if self.setup else None
        if self.setup is not None and cfg is not None:
            for name, entries in (
                ("server", cfg.servers),
                ("pool", cfg.pools),
                ("exempt", cfg.exempt),
            ):
                rows += [(f"ro:{name}:{i}", name, e, "enabled") for i, e in enumerate(entries)]
            for name, value in (
                ("version", cfg.version or _no_value("VERSION", self.setup.daemon)),
                ("verify_resolver", cfg.verify_resolver),
                ("ipv6_prefix", cfg.ipv6_prefix),
                ("observation_path", cfg.observation_path),
            ):
                rows.append((f"ro:{name}", name, value, "setting"))
        return rows

    def _draw_config(self) -> None:
        table = self._q("#cfg", DataTable)
        keep = table.cursor_row
        table.clear()
        for key, kind, entry, state in self._config_rows():
            style = (
                "dim strike" if state == "disabled" else "dim italic" if state == "empty" else ""
            )
            table.add_row(Text(kind), Text(entry, style=style), Text(state), key=key)
        if table.row_count:
            table.move_cursor(row=min(keep, table.row_count - 1))
        note = Text()
        if not self.can_edit:
            var = "CONFIG_EDIT" if self.surface == "tui" else "CONFIG_EDIT and CONFIG_EDIT_WEB"
            note.append(f"Read-only: set {var}=on to edit. Showing what the script accepted.")
        elif self.env_error:
            note.append(self.env_error, style="bold red")
            if self.doc is None:
                note.append("\nPress u to try again.")
        elif self.doc is None:
            note.append("loading the env file...")
        elif not self.doc.editable:
            note.append(
                "This file uses a layout nts-top will not edit (read-only):\n", style="bold"
            )
            note.append("\n".join(self.doc.problems[:6]), style="yellow")
        elif self.env is not None and not self.env.exists and not self.doc.dirty:
            note.append(
                "There is no env file on the Firewalla yet. Add servers (a), then save to "
                "create it.",
                style="yellow",
            )
        elif self.doc.dirty:
            note.append("UNSAVED CHANGES", style="bold yellow")
            note.append("  s review and save   d changes   u discard")
        else:
            note.append("no changes", style="dim")
        self._q("#cfgnote", Static).update(note)
        self._draw_head()
        self._mirror_draft()

    def _mirror_draft(self) -> None:
        """Keep the draft file equal to the unsaved edits (called after every change)."""
        if self.doc is not None and self.doc.dirty:
            self.drafts.save(self.doc.original, self.doc.text)
        else:
            self.drafts.clear()

    def _offer_draft(self) -> None:
        """Offer edits that a closed page left behind, if they still fit the live file."""
        if self._draft_offered or self.doc is None or not self.doc.editable or self.doc.dirty:
            return
        self._draft_offered = True
        draft = self.drafts.claim()
        if draft is None:
            return
        live = self.doc.original
        if live == draft.text:  # they were saved after all
            draft.discard()
            return
        edits = EnvDoc(draft.original, self.doc.daemon)
        edits._set(draft.text)
        at = datetime.fromtimestamp(draft.mtime, self.cfg.tz)
        body = Text(f"A page that was closed at about {at:%Y-%m-%d %H:%M} had unsaved changes:\n\n")
        body.append_text(self._diff_text(edits))
        if live != draft.original:
            body.append(
                "\nThe env file has changed since, so they can't be put back. Redo them by hand.",
                style="bold yellow",
            )
            self.push_screen(TextModal("Unsaved changes found", body), lambda _: draft.discard())
            return

        def done(yes: bool | None) -> None:
            if yes and self.doc is not None:
                self.doc._set(draft.text)
                self._draw_config()  # saves them as this page's own draft
                self.refresh_bindings()
            draft.discard()

        self.push_screen(
            ConfirmModal("Unsaved changes found", body, "Restore them? No deletes them."), done
        )

    # ------------------------------------------------------------------ other hosts

    def _draw_lan(self) -> None:
        table = self._q("#lantable", DataTable)
        keep = table.cursor_row
        table.clear()
        for h in self.cfg.lan_hosts:
            when, result = self.lan_last.get(h.label, (0.0, ""))
            if result:
                at = datetime.fromtimestamp(when, self.cfg.tz)
                bad = result != "ok"
                last = Text(f"{result}  {at:%H:%M:%S}", style="bold red" if bad else "green")
            else:
                last = Text("-", style="dim")
            addr = h.host if h.port == 22 else f"{h.host}:{h.port}"
            table.add_row(
                Text(h.label), Text(addr), Text(h.user), *self._lan_cells(h.label), last,
                key=h.label,
            )  # fmt: skip
        if table.row_count:
            table.move_cursor(row=min(keep, table.row_count - 1))
        note = Text()
        if not self.cfg.lan_hosts:
            note.append(
                "No computers configured. Set LAN_HOSTS=name=user@host,... (docs/CONFIG.md)"
            )
        else:
            note.append("Enter: pull the time status from the highlighted computer (read-only)")
        self._q("#lannote", Static).update(note)

    def _lan_cells(self, label: str) -> list[Text]:
        """Synced, stratum, worst offset and offset to the Firewalla from the last pull."""
        if label not in self.lan_summary:
            return [Text("-", style="dim")] * 4
        s = self.lan_summary[label]
        if s is None:
            return [Text("?", style="yellow"), Text(""), Text("not a time status"), Text("")]
        warn = self.cfg.offset_warn_ms / 1000

        def off(v: float | None) -> Text:
            return Text(fmt_off(v), style="yellow" if v is not None and abs(v) > warn else "")

        return [
            Text("yes", style="green") if s.synced else Text("NO", style="bold red"),
            Text(str(s.stratum) if s.stratum is not None else "-"),
            off(s.worst_offset),
            off(s.fw_offset) if s.fw_offset is not None else Text("not a source", style="dim"),
        ]

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Enter on a row of the Hosts table pulls that computer."""
        if event.data_table.id == "lantable":
            self.action_lan_pull()
        elif event.data_table.id == "cfg" and self.can_edit:
            self.action_cfg_edit()

    def action_lan_pull(self) -> None:
        """ssh to the highlighted computer and show its time status."""
        table = self._q("#lantable", DataTable)
        if self._busy_lan or not self.cfg.lan_hosts or table.row_count == 0:
            return
        host = self.cfg.lan_hosts[table.cursor_row]
        self._busy_lan = True
        modal = RunModal(f"Time status of {host.label} ({host.user}@{host.host})")
        self.push_screen(modal)

        out: list[str] = []

        def emit(line: str, err: bool) -> None:
            if not err:
                out.append(line)
            self.call_from_thread(modal.write, line, err=err)

        def work() -> None:
            result = "ok"
            try:
                rc = self.lan.pull(host, emit)
                if rc != 0:
                    result = f"exit {rc}"
                self.call_from_thread(
                    modal.done, rc == 0, "done" if rc == 0 else f"the command exited with {rc}"
                )
            except RemoteError as exc:
                result = exc.kind
                self.call_from_thread(modal.done, False, str(exc))
            except Exception as exc:
                result = "error"
                self.call_from_thread(modal.done, False, _why(exc))
            finally:
                text = "\n".join(out)
                found = summarize(text, self.cfg.fw_host) if text.strip() else None
                self.call_from_thread(self._lan_done, host.label, result, found, bool(out))

        self.run_worker(work, thread=True, group="lan")

    def _lan_done(
        self, label: str, result: str, found: LanSummary | None = None, had_output: bool = False
    ) -> None:
        self._busy_lan = False
        self.lan_last[label] = (time.time(), result)
        if had_output:
            self.lan_summary[label] = found
        if self._can_draw():
            self._draw_lan()

    # ------------------------------------------------------------------ verify

    def action_verify(self) -> None:
        """Run the script's read-only --verify-sources and stream the output."""
        modal = RunModal("Test NTS servers (--verify-sources)")
        self.push_screen(modal)

        def work() -> None:
            try:
                rc = self.fw.verify_sources(
                    lambda ln, err: self.call_from_thread(modal.write, ln, err=err)
                )
            except Exception as exc:
                self.call_from_thread(modal.done, False, _why(exc))
                return
            msg = "all sources fine" if rc == 0 else f"finished with problems (exit {rc})"
            self.call_from_thread(modal.done, rc == 0, msg)

        self.run_worker(work, thread=True, group="verify")

    # ------------------------------------------------------------------ config editing

    def _fetch_env(self) -> tuple[EnvFile | None, list[Backup], str]:
        """Read the env file and its backups (worker thread). Backups are best effort."""
        try:
            env = self.fw.read_env()
        except Exception as exc:
            return None, [], _why(exc)
        try:
            backups = self.fw.backups(env.daemon)
        except Exception:
            log.warning("could not list env backups", exc_info=True)
            backups = []
        return env, backups, ""

    def _load_env(self) -> None:
        self._env_gen += 1
        gen = self._env_gen

        def work() -> None:
            self.call_from_thread(self._env_loaded, *self._fetch_env(), gen)

        self.run_worker(work, thread=True, group="env")

    def _env_loaded(
        self, env: EnvFile | None, backups: list[Backup], error: str, gen: int | None = None
    ) -> None:
        """Show a file that was read. ``gen`` is the load it belongs to: an answer that a newer
        load (or a save) has overtaken must not replace a document that may be edited by now."""
        if not self._can_draw():
            return
        if gen is None:
            self._env_gen += 1
        elif gen != self._env_gen:
            return
        self.env_error = error
        if env is not None:
            self.env = env
            self.doc = EnvDoc(env.text, env.daemon)
            self.backups = backups
        self._draw_config()
        self.refresh_bindings()
        self._offer_draft()

    def _selected(self) -> tuple[str, str, int | None] | None:
        """``(kind, name, index)`` of the cursor row: ``arr``/``sc`` plus the variable name."""
        table = self._q("#cfg", DataTable)
        if self.doc is None or not self.doc.editable or table.row_count == 0:
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value or ""
        parts = key.split(":")
        if parts[0] == "arr":
            return "arr", parts[1], int(parts[2])
        if parts[0] == "new":  # placeholder of an empty list: addable, nothing to edit
            return "arr", parts[1], None
        if parts[0] == "sc":
            return "sc", parts[1], None
        return None

    def _arr(self) -> tuple[str, int] | None:
        """``(variable, index)`` when the cursor is on a list entry."""
        sel = self._selected()
        if sel is None or sel[0] != "arr" or sel[2] is None:
            return None
        return sel[1], sel[2]

    def _need_doc(self) -> EnvDoc | None:
        if self.doc is None or not self.doc.editable:
            self.notify("The env file is not loaded or not editable.", severity="warning")
            return None
        return self.doc

    def _mutate(self, fn: Any) -> None:
        try:
            fn()
        except EnvEditError as exc:
            self.notify(str(exc), severity="error")
        self._draw_config()
        self.refresh_bindings()  # shows or hides "Review+save"

    def action_cfg_add(self) -> None:
        """Add an entry to the list of the highlighted row; settings rows have no list."""
        doc = self._need_doc()
        if doc is None:
            return
        sel = self._selected()
        if sel is None or sel[0] != "arr":
            self.notify(
                "Can't add here. Highlight a server, pool or exempt row to add to that list.",
                severity="warning",
                timeout=3,
            )
            return
        name = sel[1]

        def check(text: str) -> str:
            return fields.normalize_entry(name, text)

        def done(value: str | None) -> None:
            if value:
                self._mutate(lambda: doc.add(name, value))

        self.push_screen(
            InputModal(f"Add {_kind(name)}", ARRAY_HINT[setting_of(name)], "", check), done
        )

    def action_cfg_edit(self) -> None:
        """Edit the highlighted entry or setting."""
        if self.view != "config":
            return
        doc = self._need_doc()
        sel = self._selected()
        if doc is None or sel is None:
            return
        kind, name, index = sel
        if kind == "arr" and index is not None:
            current = doc.items(name)[index].text

            def check(text: str) -> str:
                return fields.normalize_entry(name, text)

            def done(value: str | None) -> None:
                if value is not None:
                    self._mutate(lambda: doc.replace(name, index, value))

            self.push_screen(
                InputModal(f"Edit {_kind(name)}", ARRAY_HINT[setting_of(name)], current, check),
                done,
            )
        else:
            validator = fields.scalar_validator(name)
            if validator is None:
                return

            def done_s(value: str | None) -> None:
                if value is not None:
                    self._mutate(lambda: doc.set_scalar(name, value))

            self.push_screen(
                InputModal(name, "new value", doc.scalar(name) or "", validator), done_s
            )

    def action_cfg_delete(self) -> None:
        """Delete the highlighted entry after confirmation."""
        doc = self._need_doc()
        arr = self._arr()
        if doc is None or arr is None:
            return
        name, index = arr
        text = doc.items(name)[index].text

        def done(yes: bool | None) -> None:
            if yes:
                self._mutate(lambda: doc.delete(name, index))

        self.push_screen(
            ConfirmModal(f"Delete {_kind(name)}", Text(text), "Delete this entry?"), done
        )

    def action_cfg_toggle(self) -> None:
        """Enable or disable (comment out) the highlighted entry."""
        doc = self._need_doc()
        arr = self._arr()
        if doc is None or arr is None:
            return
        name, index = arr
        item = doc.items(name)[index]
        self._mutate(lambda: doc.set_enabled(name, index, not item.enabled))

    def action_cfg_move(self, step: int) -> None:
        """Move the highlighted entry up (-1) or down (+1)."""
        doc = self._need_doc()
        arr = self._arr()
        if doc is None or arr is None:
            return
        name, index = arr
        table = self._q("#cfg", DataTable)
        new = doc.move(name, index, step)
        self._draw_config()
        if new != index:
            table.move_cursor(row=table.cursor_row + (new - index))

    def action_cfg_diff(self) -> None:
        """Show what Save would change."""
        doc = self._need_doc()
        if doc is None:
            return
        self.push_screen(TextModal("Unsaved changes", self._diff_text(doc)))

    @staticmethod
    def _diff_text(doc: EnvDoc) -> Text:
        t = Text()
        diff = doc.diff()
        if not diff:
            t.append("No changes.")
            return t
        for line in diff.splitlines():
            style = "green" if line.startswith("+") else "red" if line.startswith("-") else "dim"
            t.append(line + "\n", style=style)
        return t

    def action_cfg_discard(self) -> None:
        """Throw away unsaved edits and re-read the file from the Firewalla (asks when dirty)."""
        doc = self.doc
        if doc is not None and doc.dirty:

            def done(yes: bool | None) -> None:
                if yes:
                    self._discard()

            self.push_screen(
                ConfirmModal("Discard changes", self._diff_text(doc), "Discard these changes?"),
                done,
            )
            return
        self._discard()

    def _discard(self) -> None:
        self.doc = None
        self.env_error = ""
        self._draw_config()
        self._load_env()
        self.refresh_bindings()

    def action_cfg_backups(self) -> None:
        """Pick one of the backups the script keeps next to the env file, see what restoring it
        would change, then restore and apply it."""
        if self.env is None:
            return
        backups = list(self.backups)
        if not backups:
            self.notify("No backups next to the env file.")
            return
        lines = [
            f"{b.stamp or b.name}   {b.size:>6} B   content from "
            f"{datetime.fromtimestamp(b.mtime, self.cfg.tz):%Y-%m-%d %H:%M}"
            for b in backups
        ]

        def done(index: int | None) -> None:
            if index is not None:
                self._load_backup(backups[index])

        self.push_screen(
            PickModal(
                "Restore a backup",
                "Newest first. The time is when the backup was made (Firewalla clock).",
                lines,
            ),
            done,
        )

    def _load_backup(self, backup: Backup) -> None:
        def work() -> None:
            try:
                text = self.fw.read_backup(backup)
            except Exception as exc:
                self.call_from_thread(
                    self.push_screen, TextModal("Cannot read the backup", Text(_why(exc)))
                )
                return
            self.call_from_thread(self._confirm_restore, backup, text)

        self.run_worker(work, thread=True, group="backup")

    def _confirm_restore(self, backup: Backup, text: str | None = None) -> None:
        body = Text(
            f"Replace the live env file with {backup.name} and apply it.\n"
            "The current file is backed up first.\n\n"
        )
        if text is not None and self.env is not None:
            diff = EnvDoc(self.env.text, self.env.daemon)
            diff._set(text)
            if diff.dirty:
                body.append("What changes (live file -> backup):\n", style="bold")
                body.append_text(self._diff_text(diff))
            else:
                body.append("The backup is identical to the live file.\n", style="dim")
        if self.doc is not None and self.doc.dirty:
            body.append("\n\nYour unsaved changes below will be discarded:\n", style="bold yellow")
            body.append_text(self._diff_text(self.doc))

        def done(yes: bool | None) -> None:
            if yes:
                self._run_install("", apply=True, install_path=backup.path)

        self.push_screen(ConfirmModal("Restore backup", body, "Restore and apply?"), done)

    def action_cfg_review(self) -> None:
        """Validate, show the changes, then choose save+apply, save only or cancel."""
        self._start_validate("review")

    def action_cfg_save(self, apply: bool) -> None:
        """Validate with the script, show the changes and install (optionally apply)."""
        self._start_validate("apply" if apply else "save")

    def _start_validate(self, mode: str) -> None:
        doc = self._need_doc()
        if doc is None or self._busy_save:
            return
        if not doc.dirty:
            self.notify("No changes to save.")
            return
        text = doc.text
        self._busy_save = True

        def work() -> None:
            try:
                result = self.fw.validate(text, doc.daemon)
            except Exception as exc:
                self.call_from_thread(self._validated, text, None, _why(exc), mode)
                return
            self.call_from_thread(self._validated, text, result, "", mode)

        self.notify("Validating on the Firewalla...")
        self.run_worker(work, thread=True, group="validate")

    def _validated(self, text: str, result: Any, error: str, mode: str) -> None:
        self._busy_save = False
        doc = self.doc
        if doc is None:
            return
        if result is None:
            self.push_screen(TextModal("Validation failed", Text(error, style="red")))
            return
        if doc.text != text:
            # Edited while the script was validating: what was checked is not what is on screen.
            self.notify("The file was edited during validation; save again.", severity="warning")
            return
        if not result.ok:
            body = Text("The Firewalla's script rejected this file:\n\n", style="bold red")
            body.append("\n".join(f"- {e}" for e in result.errors))
            self.push_screen(TextModal("Not saved", body))
            return
        mismatch = validation_mismatch(text, result, doc.daemon)
        if mismatch:
            body = Text(
                "The script reads this file differently from the editor, so saving could change "
                "entries you cannot see here. Edit it by hand.\n\n",
                style="bold red",
            )
            body.append("\n".join(f"- {m}" for m in mismatch))
            self.push_screen(TextModal("Not saved", body))
            return
        body = self._diff_text(doc)
        if result.warnings:
            body.append("\nWarnings from the script:\n", style="bold yellow")
            body.append("\n".join(f"- {w}" for w in result.warnings))
        if mode == "review":

            def chosen(choice: str | None) -> None:
                if choice:
                    self._run_install(text, apply=choice == "apply")

            self.push_screen(ReviewModal("Review and save", body, doc.daemon.label), chosen)
            return
        apply = mode == "apply"
        question = (
            f"Save and apply? (restarts {doc.daemon.label}, rewrites the firewall rules)"
            if apply
            else "Save the file without applying?"
        )

        def done(yes: bool | None) -> None:
            if yes:
                self._run_install(text, apply=apply)

        self.push_screen(ConfirmModal("Review and confirm", body, question), done)

    def _run_install(self, text: str, *, apply: bool, install_path: str | None = None) -> None:
        env = self.env
        if env is None:
            return
        base = env.sha256
        modal = RunModal("Apply" if apply else "Save")
        self.push_screen(modal)

        def work() -> None:
            res: InstallResult | None = None
            try:
                res = self.fw.install(
                    text,
                    base,
                    apply=apply,
                    emit=lambda ln, err: self.call_from_thread(modal.write, ln, err=err),
                    install_path=install_path,
                    daemon=env.daemon,
                )
                ok, msg = _install_message(res, apply)
            except Exception as exc:
                ok, msg = False, _why(exc)
            # Whatever happened (even a lost connection), re-read the file to learn the truth.
            # The dialog keeps the keys locked until then: _reconcile replaces the document, and
            # with it any edit made while the answer was on its way.
            try:
                self.call_from_thread(modal.write, "re-reading the env file ...")
                fetched = self._fetch_env()
                lost = res is None or res.lost
                self.call_from_thread(
                    self._reconcile, fetched, text, base, install_path is not None, lost
                )
            finally:
                self.call_from_thread(modal.done, ok, msg)

        self.run_worker(work, thread=True, group="install")

    def _reconcile(
        self,
        fetched: tuple[EnvFile | None, list[Backup], str],
        text: str,
        base: str,
        restore: bool,
        lost: bool = False,
    ) -> None:
        """Decide what the editor shows after an install attempt, from the live file.

        live == edited text: saved, start fresh. live == the file the edits began from: not
        saved, edits kept. Anything else: someone else changed it; edits kept for reference,
        saving stays refused (the old hash no longer matches) until ``u`` reloads.
        """
        env, backups, error = fetched
        self._next_ntp = self._next_setup = 0.0
        self._tick(force=True)
        if env is None:
            self.env_error = f"could not re-read the env file: {error}"
            self._draw_config()
            self.refresh_bindings()
            return
        self.env_error = ""
        doc = self.doc
        keep = not restore and doc is not None and doc.dirty
        saved = not restore and env.sha256 == envfile.sha256(text)
        if saved or not keep or doc is None:
            self._env_loaded(env, backups, "")
            return
        self.backups = backups
        if env.sha256 == base and lost:
            self.env_error = (
                "Lost contact during the save; it may still finish on the Firewalla. Your edits "
                "are kept. Press u in a minute to reload."
            )
        elif env.sha256 == base:
            self.notify("Not saved; your changes are kept.", severity="warning")
        else:
            self.env_error = (
                "The env file changed on the Firewalla; nothing was overwritten. Your edits are "
                "kept (d shows them). Press u to reload, then redo them."
            )
        self._draw_config()
        self.refresh_bindings()


def _kind(variable: str) -> str:
    """``server``, ``pool`` or ``exempt`` for the variable of a list."""
    return ARRAY_TITLE[setting_of(variable)]


def _no_value(setting: str, daemon: Daemon) -> str:
    """What to show for a setting that is empty."""
    return NO_VERSION if setting == "VERSION" and daemon is STATIME else ""


def _why(exc: BaseException) -> str:
    """A message for the UI; unexpected errors are logged with their traceback."""
    if isinstance(exc, FwError):
        return str(exc)
    log.error("unexpected error", exc_info=exc)
    return f"unexpected error: {exc}"


def _install_message(res: InstallResult, apply: bool) -> tuple[bool, str]:
    """``(ok, line)`` for the run window."""
    backup = f" (backup {res.backup.rsplit('/', 1)[-1]})" if res.backup else ""
    if res.lost:
        state = "the file was installed" if res.installed else "it may or may not have finished"
        return False, f"{res.error}; {state}. Status and Check show the result."
    if not res.installed:
        why = res.error or "the file changed on the Firewalla or failed"
        return False, f"NOT installed: {why}"
    if res.apply_ok:
        return True, f"{'applied' if apply else 'saved'}{backup}"
    return False, f"installed{backup}, but apply failed (exit {res.rc})"


def run(cfg: Config, surface: str = "tui") -> None:
    """Start the app on this terminal."""
    NtsTopApp(cfg, surface).run()
