"""Second boundary audit (plan.md section 18): slow, failed and stale answers."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from textual.widgets import RichLog

from ntstop import checks, summary
from ntstop.fw import Firewalla, FwError
from ntstop.model import EnvFile, LastInstall, SetupStatus
from ntstop.remote import Remote
from ntstop.ui.modals import RunModal
from tests.conftest import FIXTURES, FakeFw
from tests.test_checks import ntp
from tests.test_ui import app_for, settle, text_of


def setup_status() -> SetupStatus:
    return SetupStatus.from_json(json.loads((FIXTURES / "setup-status.json").read_text()))


async def test_a_late_second_load_never_replaces_edits(
    fake_fw: FakeFw, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_for(fake_fw)
    real = fake_fw.fw.read_env
    gates = [threading.Event(), threading.Event()]
    count = iter(range(100))

    def slow() -> EnvFile:
        n = next(count)
        if n < len(gates):
            gates[n].wait(10)
        return real()

    monkeypatch.setattr(fake_fw.fw, "read_env", slow)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("3")
        await pilot.press("1")
        await pilot.press("3")  # nothing loaded yet: a second read starts
        gates[0].set()
        await pilot.pause(0.5)
        if app.doc is None:  # the first answer was already outdated
            gates[1].set()
        await settle(pilot, lambda: app.doc is not None)
        assert app.doc is not None
        app.doc.add("NTPD_RS_NTS_SERVERS", "mine.example.org")
        gates[1].set()
        await pilot.pause(0.7)
        assert app.doc.dirty
        assert "mine.example.org" in app.doc.text


@pytest.mark.parametrize("keys", [["u"], ["1", "3"]])
async def test_a_failed_first_load_can_be_retried(
    fake_fw: FakeFw, monkeypatch: pytest.MonkeyPatch, keys: list[str]
) -> None:
    app = app_for(fake_fw)
    real = fake_fw.fw.read_env

    def broken() -> EnvFile:
        raise FwError("connection refused", "network")

    monkeypatch.setattr(fake_fw.fw, "read_env", broken)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: bool(app.env_error))
        assert "connection refused" in text_of(app, "#cfgnote")
        monkeypatch.setattr(fake_fw.fw, "read_env", real)
        await pilot.press(*keys)
        await settle(pilot, lambda: app.doc is not None)
        assert not app.env_error


def test_stale_answers_are_not_shown_as_current() -> None:
    rows = {r.key: r for r in checks.build(ntp(), setup_status())}
    assert rows["script"].level == "pass"
    assert "stale" not in rows

    rows = {
        r.key: r
        for r in checks.build(ntp(), setup_status(), ntp_error="no route", setup_error="timed out")
    }
    assert rows["script"].level == "fail"
    assert "timed out" in rows["script"].detail
    assert rows["stale"].level == "fail"
    assert "no route" in rows["stale"].detail


async def test_check_view_says_when_the_daemon_stopped_answering(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None and app.setup is not None)
        (fake_fw.dir / "ntp-fail").write_text("")
        app._next_ntp = 0.0
        app._tick(force=True)
        await settle(pilot, lambda: bool(app.ntp_error))
        assert any(r.key == "stale" and r.level == "fail" for r in app._check_rows)


def test_failed_status_json_answers_are_shared(fake_fw: FakeFw) -> None:
    class Down(Firewalla):
        calls = 0

        def ntp_status(self, **_: object):  # type: ignore[no-untyped-def,override]
            Down.calls += 1
            raise FwError("timed out", "timeout")

    svc = summary.StatusService(fake_fw.cfg, Down(fake_fw.cfg, fake_fw.fw.remote))
    docs = [svc.snapshot() for _ in range(5)]
    assert Down.calls == 1  # five waiting monitors, one 30 s call
    assert not any(d["ok"] for d in docs)
    svc._failed_at -= 60
    svc.snapshot()
    assert Down.calls == 2


def test_failed_setup_status_is_retried_soon(fake_fw: FakeFw) -> None:
    svc = summary.StatusService(fake_fw.cfg, fake_fw.fw)
    good = (fake_fw.dir / "status.json").read_text()
    (fake_fw.dir / "status.json").write_text("garbage")
    assert "problems" in svc.snapshot()
    (fake_fw.dir / "status.json").write_text(good)
    assert "daemon_active" not in svc.snapshot()  # not yet: one retry a minute
    svc._setup_at -= 61
    assert "daemon_active" in svc.snapshot()


async def test_run_dialog_accepts_lines_before_it_is_mounted(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 45)) as pilot:
        modal = RunModal("early")
        modal.write("first line")
        modal.done(True, "finished early")
        app.push_screen(modal)
        await settle(pilot, lambda: bool(modal.query("#log")) and modal.is_mounted)
        await pilot.pause(0.2)
        assert any("first line" in s.text for s in modal.query_one(RichLog).lines)
        assert "finished early" in str(modal.query_one("#run-state").render())  # type: ignore[attr-defined]
        await pilot.press("escape")
        assert app.screen is not modal


def test_backups_follow_the_configured_file_name(fake_fw: FakeFw, tmp_path: Path) -> None:
    env = tmp_path / "other.env"
    env.write_text("x")
    (tmp_path / "other.env.bak-20261201-010101").write_text("old")
    (tmp_path / "ntpd-rs.env.bak-20261201-010101").write_text("not ours")
    object.__setattr__(fake_fw.cfg, "nts_env_file", str(env))
    fw = Firewalla(fake_fw.cfg, Remote(fake_fw.cfg, prefix=["bash", "-c"]))
    found = fw.backups()
    assert [b.name for b in found] == ["other.env.bak-20261201-010101"]
    assert fw.read_backup(found[0]) == "old"


def test_exit_zero_without_an_install_is_not_a_success() -> None:
    st = setup_status()
    object.__setattr__(st, "last_install", LastInstall(rc=0, installed=False))
    assert {r.key: r for r in checks.build(None, st)}["last-save"].level == "info"
    object.__setattr__(st, "last_install", LastInstall(rc=0, installed=True))
    assert {r.key: r for r in checks.build(None, st)}["last-save"].level == "pass"
