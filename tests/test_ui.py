"""Drive the Textual app against the fake Firewalla with Textual's pilot."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from textual.widgets import DataTable, Static

from ntstop.ui.app import NtsTopApp
from ntstop.ui.modals import ConfirmModal, InputModal, RunModal, TextModal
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
