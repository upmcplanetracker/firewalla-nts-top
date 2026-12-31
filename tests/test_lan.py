"""Hosts view: read-only ntp-ctl status pulls from other LAN computers."""

from __future__ import annotations

from textual.widgets import DataTable

from ntstop.config import LanHost
from ntstop.lan import LanClient
from ntstop.remote import RemoteError, lan_prefix
from ntstop.ui.app import NtsTopApp
from ntstop.ui.modals import InputModal, RunModal
from tests.conftest import FakeFw
from tests.test_ui import settle, text_of

HOST = LanHost("server1", "admin", "192.0.2.10")


def lan_app(fake: FakeFw, prefix: list[str] | None = None) -> NtsTopApp:
    object.__setattr__(fake.cfg, "lan_hosts", (HOST, LanHost("v6", "admin", "fd00::1", 2222)))
    client = LanClient(fake.cfg, lambda _h: prefix or ["bash", "-c"])
    return NtsTopApp(fake.cfg, "tui", fake.fw, client)


def test_lan_prefix_is_key_only_pinned_and_unshared(fake_fw: FakeFw) -> None:
    argv = lan_prefix(fake_fw.cfg, LanHost("v6", "admin", "fd00::1", 2222))
    joined = " ".join(argv)
    assert argv[-2:] == ["admin@fd00::1", "--"]
    assert "-p 2222" in joined
    assert str(fake_fw.cfg.lan_ssh_key) in joined
    for opt in (
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ForwardAgent=no",
        "ControlMaster=no",
    ):
        assert opt in joined
    assert "ControlPersist" not in joined


def test_pull_streams_output(fake_fw: FakeFw) -> None:
    lines: list[str] = []
    rc = LanClient(fake_fw.cfg, lambda _h: ["bash", "-c"]).pull(
        HOST, lambda ln, _e: lines.append(ln)
    )
    assert rc == 0
    assert any(ln.startswith("Synchronization status") for ln in lines)


async def test_enter_pulls_highlighted_host(fake_fw: FakeFw) -> None:
    app = lan_app(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("4")
        assert app.view == "lan"
        assert app.query_one("#lantable", DataTable).row_count == 2
        await pilot.press("enter")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        await settle(pilot, lambda: "server1" in app.lan_last)
        assert app.lan_last["server1"][1] == "ok"
        table = app.query_one("#lantable", DataTable)
        assert "ok" in str(table.get_cell_at((0, 7)))
        assert str(table.get_cell_at((0, 3))) == "yes"  # parsed: synchronized
        assert str(table.get_cell_at((0, 4))) == "2"  # stratum


async def test_failed_pull_is_reported(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "ntp-fail").write_text("")  # stub prints an error and exits 1
    app = lan_app(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("4", "l")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        await settle(pilot, lambda: "server1" in app.lan_last)
        assert app.lan_last["server1"][1] == "exit 1"


async def test_unreachable_host_shows_reason(fake_fw: FakeFw) -> None:
    app = lan_app(fake_fw, ["bash", "-c", "echo 'Permission denied (publickey)' >&2; exit 255 #"])
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("4", "l")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        await settle(pilot, lambda: "server1" in app.lan_last)
        assert app.lan_last["server1"][1] in {"exit 255", "auth"}


async def test_no_hosts_configured_says_how(fake_fw: FakeFw) -> None:
    app = NtsTopApp(fake_fw.cfg, "tui", fake_fw.fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("4", "l")
        assert "LAN_HOSTS" in text_of(app, "#lannote")
        assert not isinstance(app.screen, RunModal)


def test_remote_error_kind_is_exposed() -> None:
    assert RemoteError("auth", "x").kind == "auth"


async def test_enter_still_edits_on_config_view(fake_fw: FakeFw) -> None:
    app = lan_app(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("enter")
        assert isinstance(app.screen, InputModal)
