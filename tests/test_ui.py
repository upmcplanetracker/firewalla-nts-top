"""Drive the Textual app against the fake Firewalla with Textual's pilot."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from rich.text import Text
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from ntstop.ui.app import NtsTopApp
from ntstop.ui.modals import ConfirmModal, InputModal, ReviewModal, RunModal, TextModal
from ntstop.ui.widgets import KeyBar, flow
from tests.conftest import FakeFw


async def settle(pilot, cond: Callable[[], bool], tries: int = 100) -> None:
    for _ in range(tries):
        await pilot.pause(0.05)
        if cond():
            return
    raise AssertionError("condition not reached")


def text_of(app: NtsTopApp, selector: str) -> str:
    return str(app.query_one(selector, Static).render())


def app_for(fake: FakeFw, surface: str = "tui") -> NtsTopApp:
    return NtsTopApp(fake.cfg, surface, fake.fw)


async def test_status_and_check(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None and app.setup is not None)
        assert app.query_one("#sources", DataTable).row_count == 3
        assert app.query_one("#servers", DataTable).row_count == 2
        assert "SYNCHRONIZED" in text_of(app, "#sync")
        await pilot.press("2")
        assert app.view == "check"
        assert app.query_one("#checks", DataTable).row_count >= 10
        await pilot.press("p")
        assert app.paused
        assert "PAUSED" in text_of(app, "#head")


async def test_poll_error_is_shown_not_fatal(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "ntp-fail").write_text("")
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: bool(app.ntp_error))
        assert "ntp-ctl" in text_of(app, "#head") or "not understood" in text_of(app, "#head")
        (fake_fw.dir / "ntp-fail").unlink()
        await pilot.press("r")
        await settle(pilot, lambda: not app.ntp_error)
        assert app.ntp is not None


async def test_config_read_only_by_default(fake_fw: FakeFw, make_cfg) -> None:
    object.__setattr__(fake_fw.cfg, "config_edit", False)
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.setup is not None)
        await pilot.press("3")
        assert "Read-only" in text_of(app, "#cfgnote")
        await pilot.press("a")
        assert not isinstance(app.screen, InputModal)
        assert app.doc is None


async def test_web_surface_needs_its_own_switch(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw, "web")
    assert not app.can_edit
    assert app_for(fake_fw, "tui").can_edit


async def test_add_server_save_and_apply(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        before = fake_fw.env_path.read_text()
        await pilot.press("a")
        assert isinstance(app.screen, InputModal)
        await pilot.press(*"bad host", "enter")
        assert isinstance(app.screen, InputModal)  # rejected, still open
        for _ in range(8):
            await pilot.press("backspace")
        await pilot.press(*"new.example.org:192.0.2.77", "enter")
        assert app.doc is not None
        assert app.doc.dirty
        assert "UNSAVED" in text_of(app, "#cfgnote")
        await pilot.press("d")
        assert isinstance(app.screen, TextModal)
        await pilot.press("escape")
        await pilot.press("S")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        after = fake_fw.env_path.read_text()
        assert after != before
        assert '"new.example.org:192.0.2.77"' in after
        assert any("--apply" in c for c in fake_fw.calls())
        await settle(pilot, lambda: app.doc is not None and not app.doc.dirty)
        assert any(b.name.startswith("ntpd-rs.env.bak-") for b in app.backups)


async def test_refused_when_file_changed_underneath(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")  # disable the first entry
        assert app.doc is not None
        assert app.doc.dirty
        changed = fake_fw.env_path.read_text() + "# someone else edited this\n"
        fake_fw.env_path.write_text(changed)
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        assert fake_fw.env_path.read_text() == changed  # nothing was overwritten


async def test_invalid_file_is_rejected_before_install(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        assert app.doc is not None
        app.doc.set_scalar("NTPD_RS_VERSION", "1.8.0")
        app.doc.add("NTPD_RS_NTS_SERVERS", "BADVALUE")  # stub treats this as invalid
        before = fake_fw.env_path.read_text()
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, TextModal))
        assert fake_fw.env_path.read_text() == before


async def test_delete_move_toggle_discard(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        doc = app.doc
        assert doc is not None
        first = doc.enabled("NTPD_RS_NTS_SERVERS")[0]
        await pilot.press("right_square_bracket")
        assert doc.enabled("NTPD_RS_NTS_SERVERS")[1] == first
        await pilot.press("left_square_bracket")
        assert doc.enabled("NTPD_RS_NTS_SERVERS")[0] == first
        await pilot.press("x")
        assert isinstance(app.screen, ConfirmModal)
        await pilot.press("n")
        assert doc.enabled("NTPD_RS_NTS_SERVERS")[0] == first
        await pilot.press("x")
        await pilot.press("y")
        assert first not in doc.enabled("NTPD_RS_NTS_SERVERS")
        await pilot.press("u")
        assert isinstance(app.screen, ConfirmModal)  # dirty: asks first
        await pilot.press("n")
        assert app.doc is doc
        assert doc.dirty
        await pilot.press("u", "y")
        await settle(pilot, lambda: app.doc is not None and not app.doc.dirty)
        assert app.doc is not doc
        assert app.doc.enabled("NTPD_RS_NTS_SERVERS")[0] == first


async def test_verify_sources_streams(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("v")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        assert not isinstance(app.screen, RunModal)


@pytest.mark.parametrize("key", ["question_mark"])
async def test_help(fake_fw: FakeFw, key: str) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press(key)
        assert isinstance(app.screen, TextModal)
        await pilot.press("escape")
        await asyncio.sleep(0)


async def test_refresh_opens_log_and_locks_keys(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None and app.setup is not None)
        await pilot.press("r")
        assert isinstance(app.screen, RunModal)
        modal = app.screen
        await pilot.press("r", "p", "3", "v")  # all ignored while the dialog is open
        assert not app.paused
        assert app.view == "status"
        assert not app._busy_refresh or not modal.finished
        await settle(pilot, lambda: modal.finished)
        assert not app._busy_refresh
        await settle(pilot, lambda: not isinstance(app.screen, RunModal))  # auto-closes on success


async def test_pause_lights_the_bar_until_resumed(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        bar = app.query_one(KeyBar)
        assert not bar.has_class("lit")
        await pilot.press("p")
        assert bar.has_class("lit")
        await pilot.press("p")
        assert not bar.has_class("lit")


async def test_bar_flashes_on_a_key_then_clears(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        bar = app.query_one(KeyBar)
        assert not bar.has_class("flash")
        await pilot.press("2")
        assert bar.has_class("flash")
        await settle(pilot, lambda: not bar.has_class("flash"))


@pytest.mark.parametrize(("down", "up"), [("]", "["), ("J", "K"), ("shift+down", "shift+up")])
async def test_move_keys(fake_fw: FakeFw, down: str, up: str) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        doc = app.doc
        assert doc is not None
        first = doc.enabled("NTPD_RS_NTS_SERVERS")[0]
        await pilot.press(down)
        assert doc.enabled("NTPD_RS_NTS_SERVERS")[1] == first
        await pilot.press(up)
        assert doc.enabled("NTPD_RS_NTS_SERVERS")[0] == first


async def test_unsaved_banner_and_review_save(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        assert "UNSAVED" not in text_of(app, "#head")
        before = fake_fw.env_path.read_text()
        await pilot.press("space")
        assert "UNSAVED CHANGES" in text_of(app, "#head")
        await pilot.press("1")  # the warning and the key survive a view change
        assert "UNSAVED CHANGES" in text_of(app, "#head")
        await pilot.press("s")
        await settle(pilot, lambda: isinstance(app.screen, ReviewModal))
        await pilot.press("w")  # save only
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        assert fake_fw.env_path.read_text() != before
        assert not any("--apply" in c for c in fake_fw.calls())
        await settle(pilot, lambda: app.doc is not None and not app.doc.dirty)
        assert "UNSAVED" not in text_of(app, "#head")


async def test_review_can_be_cancelled(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        before = fake_fw.env_path.read_text()
        await pilot.press("space", "s")
        await settle(pilot, lambda: isinstance(app.screen, ReviewModal))
        await pilot.press("escape")
        assert not isinstance(app.screen, ReviewModal)
        assert fake_fw.env_path.read_text() == before
        assert app.doc is not None
        assert app.doc.dirty


async def test_quit_asks_when_dirty(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space", "q")
        assert isinstance(app.screen, ConfirmModal)
        await pilot.press("n")
        assert app.is_running


async def test_bars_wrap_between_items_when_narrow(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(50, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None)
        for sel in ("#head", "#keys"):
            lines = text_of(app, sel).splitlines()
            assert len(lines) > 1
            assert all(len(ln) <= 48 for ln in lines)
        keys = text_of(app, "#keys")
        assert "Refresh" in keys  # no item was cut in half


def test_flow_never_splits_a_segment() -> None:
    segs = [Text("alpha beta"), Text("gamma"), Text("delta epsilon")]
    out = flow(segs, 16, sep="  ").plain.splitlines()
    assert out == ["alpha beta", "gamma", "delta epsilon"]
    assert flow(segs, 40, sep="  ").plain == "alpha beta  gamma  delta epsilon"


async def test_ipv6_listener_and_source_addresses_are_shown(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None)
        srv = app.query_one("#servers", DataTable)
        cells = [str(srv.get_cell_at(Coordinate(r, 0))) for r in range(srv.row_count)]
        assert "192.168.1.1:123" in cells
        assert "[fd12:3456:789a::1]:123" in cells  # brackets must not be eaten as markup


async def test_bad_source_marks_the_cause_in_red(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None)
        assert app.ntp is not None
        src = app.ntp.sources[0]
        object.__setattr__(src, "missing_polls", 5)
        object.__setattr__(src, "cookies", (0, 8))
        app._draw_status()
        t = app.query_one("#sources", DataTable)
        miss, cookies = t.get_cell_at(Coordinate(0, 8)), t.get_cell_at(Coordinate(0, 9))
        assert "red" in str(miss.style)
        assert "red" in str(cookies.style)
        assert "red" in str(t.get_cell_at(Coordinate(0, 0)).style)


async def test_palette_has_no_screenshot_quit_or_keys(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        titles = {c.title for c in app.get_system_commands(app.screen)}
        assert titles.isdisjoint({"Screenshot", "Quit", "Keys"})
        assert "Theme" in titles
        assert "Keys" in text_of(app, "#keys")
        await pilot.press("f1")
        assert app.screen.query("HelpPanel")
        await pilot.press("f1")
        await pilot.pause()
        assert not app.screen.query("HelpPanel")


async def test_top_right_links(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()  # let the first layout finish before measuring it
        links = app.query_one("#links", Static)
        assert links.display
        plain = text_of(app, "#links")
        assert "GitHub" in plain
        assert "Statime" in plain
        urls = {sp.style.link for sp in links.render().spans if hasattr(sp.style, "link")}
        assert "https://trifectatech.org/projects/statime/" in urls
        assert "https://github.com/upmcplanetracker/firewalla-nts-top" in urls
        right = links.region.x + links.region.width
        assert right == app.size.width  # flush with the right edge
        assert not app.screen.show_vertical_scrollbar  # nothing overflows the screen
    app2 = app_for(fake_fw)
    async with app2.run_test(size=(50, 45)):
        assert not app2.query_one("#links", Static).display


# ---------------------------------------------------------------- boundary hardening


async def test_lost_connection_never_kills_the_app(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await settle(pilot, lambda: app.ntp is not None and app.setup is not None)
        fake_fw.fw.remote.prefix = ["/nonexistent/ssh"]
        await pilot.press("r")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        assert app.is_running
        assert "SSH" in app.ntp_error
        await pilot.press("escape")
        await pilot.press("v")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        await pilot.press("3")
        await settle(pilot, lambda: bool(app.env_error))
        assert app.is_running
        assert not app._busy_refresh


async def test_lost_connection_during_validate_keeps_edits(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")
        fake_fw.fw.remote.prefix = ["/nonexistent/ssh"]
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, TextModal))
        assert app.is_running
        assert app.doc is not None
        assert app.doc.dirty
        assert not app._busy_save


async def test_conflict_keeps_the_users_edits(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")
        edited = app.doc.text if app.doc else ""
        fake_fw.env_path.write_text(fake_fw.env_path.read_text() + "# someone else\n")
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        await settle(pilot, lambda: "changed on the Firewalla" in app.env_error)
        assert app.doc is not None
        assert app.doc.text == edited  # was silently thrown away before


async def test_save_lost_mid_apply_keeps_edits_and_says_so(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "install-delay").write_text("3")
    object.__setattr__(fake_fw.cfg, "apply_timeout", 1)
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")
        await pilot.press("S")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        state = str(app.screen.query_one("#run-state", Static).render())
        assert "may still be running" in state
        await pilot.press("escape")
        await settle(pilot, lambda: "Lost contact" in app.env_error)
        assert app.doc is not None
        assert app.doc.dirty


async def test_edit_during_validation_is_not_installed(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        doc = app.doc
        assert doc is not None
        doc.set_enabled("NTPD_RS_NTS_SERVERS", 0, False)
        checked = doc.text
        result = fake_fw.fw.validate(checked)
        doc.set_enabled("NTPD_RS_NTS_SERVERS", 1, False)  # edited while validating
        before = fake_fw.env_path.read_text()
        app._validated(checked, result, "", "apply")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, ConfirmModal)
        assert fake_fw.env_path.read_text() == before


async def test_a_layout_the_script_reads_differently_is_refused(fake_fw: FakeFw) -> None:
    sneaky = "eval 'NTPD_RS_NTS_'\"SERVERS=(evil.example.org)\"\n"
    fake_fw.env_path.write_text(fake_fw.env_path.read_text() + sneaky)
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        before = fake_fw.env_path.read_text()
        await pilot.press("space")
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, TextModal))
        assert "differently" in str(app.screen.query_one(".body Static", Static).render())
        assert fake_fw.env_path.read_text() == before


async def test_backup_listing_failure_does_not_block_editing(
    fake_fw: FakeFw, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> list[object]:
        raise RuntimeError("find exploded")

    monkeypatch.setattr(fake_fw.fw, "backups", boom)
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        assert app.backups == []
        assert not app.env_error
