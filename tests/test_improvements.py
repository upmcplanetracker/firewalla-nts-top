"""History, deltas, status JSON, strict health, Hosts summary, backups, missing env file,
unknown variables and the optional NTS script extras."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from textual.widgets import DataTable

from ntstop import checks, cli, config, startup, summary
from ntstop.lan import summarize
from ntstop.model import Backup, LastInstall, ServerStats, SetupStatus
from ntstop.ui.app import NtsTopApp, sparkline, with_delta
from ntstop.ui.modals import ConfirmModal, InputModal, PickModal, RunModal
from tests.conftest import FIXTURES, FakeFw
from tests.test_checks import ntp
from tests.test_ui import app_for, settle, text_of

HEALTHY = (FIXTURES / "ntp-ctl-healthy.txt").read_text()


def setup_doc(**extra: object) -> dict[str, object]:
    doc: dict[str, object] = json.loads((FIXTURES / "setup-status.json").read_text())
    doc.update(extra)
    return doc


# ---------------------------------------------------------------- history and deltas


def test_sparkline() -> None:
    assert sparkline([]) == ""
    assert sparkline([0.001, 0.001]) == "▅▅"
    assert sparkline([0.0, 0.5, 1.0]) == "▁▅█"
    assert len(sparkline(range(100))) == 12


def test_with_delta() -> None:
    assert str(with_delta(10, None)) == "10"
    assert str(with_delta(10, 0)) == "10"
    assert str(with_delta(10, 3)) == "10 (+3)"
    assert str(with_delta(2, -5)) == "2 (-5)"  # counters reset by a restart


async def test_history_adds_points_only_for_new_measurements(fake_fw: FakeFw) -> None:
    app = NtsTopApp(fake_fw.cfg, "tui", fake_fw.fw)
    async with app.run_test(size=(160, 45)) as pilot:
        await settle(pilot, lambda: app.ntp is not None)
        n = app.ntp
        assert n is not None
        key = n.sources[0].key
        assert len(app.history[key]) == 1
        app._record(n)  # same measurement again (a shared-cache hit)
        assert len(app.history[key]) == 1
        bumped = replace(
            n,
            fw_time=(n.fw_time or 0) + 60,
            servers=tuple(
                ServerStats(v.address, {k: x + 7 for k, x in v.counters.items()}) for v in n.servers
            ),
        )
        app._ntp_done(bumped, "")
        assert len(app.history[key]) == 2
        addr = n.servers[0].address
        assert app.deltas[addr]["Received"] == 7
        srv = app.query_one("#servers", DataTable)
        assert "(+7)" in str(srv.get_cell_at((0, 1)))
        assert str(app.query_one("#sources", DataTable).get_cell_at((0, 4)))  # trend drawn


# ---------------------------------------------------------------- strict health and JSON


def test_health() -> None:
    assert summary.health(ntp()) == (True, "synchronized")
    ok, state = summary.health(ntp("ntp-ctl-unsynced.txt"))
    assert not ok
    assert state == "not synchronized"


def test_summary_document(make_cfg) -> None:
    cfg = make_cfg(FW_NAME="Gold Plus")
    st = SetupStatus.from_json(setup_doc())
    doc = summary.build(cfg, ntp(), st, now=0)
    assert doc["ok"] is True
    assert doc["name"] == "Gold Plus"
    assert doc["stratum"] == 2
    assert doc["synchronized"] is True
    assert doc["sources"] == 3
    assert doc["checks"]["fail"] >= 1  # the fixture's daemon is not active
    assert any(p["key"] == "daemon" for p in doc["problems"])
    assert doc["time"] == "1970-01-01T00:00:00+00:00"
    json.dumps(doc)  # serializable
    down = summary.build(cfg, None, None, ntp_error="SSH failed", now=0)
    assert down["ok"] is False
    assert down["state"] == "SSH failed"


def test_status_service_polls_the_script_at_most_every_setup_interval(fake_fw: FakeFw) -> None:
    svc = summary.StatusService(fake_fw.cfg, fake_fw.fw)
    svc.snapshot()
    svc.snapshot()
    assert sum(c.startswith("status") for c in fake_fw.calls()) == 1


async def test_status_json_endpoint(fake_fw: FakeFw) -> None:
    app = web.Application()
    app.router.add_get(
        "/status.json", summary.json_handler(summary.StatusService(fake_fw.cfg, fake_fw.fw))
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/status.json")
        assert resp.status == 200
        doc = await resp.json()
        assert doc["ok"] is True
        assert resp.headers["Cache-Control"] == "no-store"
        assert (await client.get("/status.json?strict=1")).status == 200
        fake_fw.set_ntp("ntp-ctl-unsynced.txt")
        (fake_fw.cfg.run_dir / "ntp-status.json").unlink()
        strict = await client.get("/status.json?strict=1")
        assert strict.status == 503
        assert (await strict.json())["state"] == "not synchronized"
        assert (await client.get("/status.json")).status == 200


def test_healthcheck_usage() -> None:
    assert cli.main(["healthcheck", "--bogus"]) == 2


# ---------------------------------------------------------------- Hosts view


def test_lan_summary_finds_the_firewalla_among_the_sources() -> None:
    s = summarize(HEALTHY, "162.159.200.1")
    assert s is not None
    assert s.synced
    assert s.stratum == 2
    assert s.sources == 3
    assert s.fw_offset == pytest.approx(0.001761)
    assert s.worst_offset == pytest.approx(0.001761)
    other = summarize(HEALTHY, "192.168.1.1")
    assert other is not None
    assert other.fw_offset is None
    assert summarize("Permission denied", "x") is None


# ---------------------------------------------------------------- backups and missing env


def test_backups_sort_by_creation_stamp_not_content_age(fake_fw: FakeFw) -> None:
    d = fake_fw.env_path.parent
    for name, mtime in (
        ("ntpd-rs.env.bak-20261201-010101", 3_000_000_000),  # old backup, recent content
        ("ntpd-rs.env.bak-20261210-010101", 1),
        ("ntpd-rs.env.bak-20261210-010101-99", 1),
    ):
        (d / name).write_text(name)
        os.utime(d / name, (mtime, mtime))
    found = fake_fw.fw.backups()
    assert [b.name for b in found] == [
        "ntpd-rs.env.bak-20261210-010101-99",
        "ntpd-rs.env.bak-20261210-010101",
        "ntpd-rs.env.bak-20261201-010101",
    ]
    assert found[0].stamp == "2026-12-10 01:01:01"
    assert fake_fw.fw.read_backup(found[2]) == "ntpd-rs.env.bak-20261201-010101"


def test_read_backup_refuses_other_names(fake_fw: FakeFw) -> None:
    with pytest.raises(Exception, match="not a backup"):
        fake_fw.fw.read_backup(Backup("ntpd-rs.env", str(fake_fw.env_path), 0, 0))


async def test_restore_picks_from_a_list_and_shows_the_diff(fake_fw: FakeFw) -> None:
    old = fake_fw.env_path.read_text()
    backup = fake_fw.env_path.parent / "ntpd-rs.env.bak-20261201-010101"
    backup.write_text(old + "# from the backup\n")
    app = NtsTopApp(fake_fw.cfg, "tui", fake_fw.fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None and bool(app.backups))
        await pilot.press("b")
        assert isinstance(app.screen, PickModal)
        await pilot.press("enter")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        body = "".join(str(s.render()) for s in app.screen.query(".body Static"))
        assert "+# from the backup" in body
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        assert fake_fw.env_path.read_text() == old + "# from the backup\n"


def test_missing_env_reads_empty_with_hash_none(fake_fw: FakeFw) -> None:
    fake_fw.env_path.unlink()
    env = fake_fw.fw.read_env()
    assert not env.exists
    assert env.sha256 == "none"
    assert env.text == ""


async def test_first_save_creates_a_missing_env_file(fake_fw: FakeFw) -> None:
    fake_fw.env_path.unlink()
    app = NtsTopApp(fake_fw.cfg, "tui", fake_fw.fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        assert "no env file" in text_of(app, "#cfgnote")
        await pilot.press("a")
        await pilot.press(*"time.cloudflare.com:162.159.200.1", "enter")
        await pilot.press("W")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        assert '"time.cloudflare.com:162.159.200.1"' in fake_fw.env_path.read_text()
        assert any("--expect-sha none" in c for c in fake_fw.calls())


# ---------------------------------------------------------------- unknown variables


def test_unknown_variables_are_listed(tmp_path: Path) -> None:
    key = tmp_path / "k"
    key.write_text("k")
    env = {
        "FW_HOST": "192.0.2.1",
        "FW_SSH_KEY_FILE": str(key),
        "FW_KNOWN_HOSTS": str(key),
        "CONFIG_EDITS": "on",
        "WEB_ENABLE": "true",
        "NTSTOP_BUILD_REF": "v1",
        "HOME": "/tmp",
    }
    (tmp_path / "keypath").write_text(str(key))
    env["FW_SSH_KEY_FILE"] = str(tmp_path / "keypath")
    cfg = config.load(env)
    assert cfg.unknown_vars == ("CONFIG_EDITS", "WEB_ENABLE")


def test_unknown_variables_warn_in_the_summary(make_cfg) -> None:
    cfg = replace(make_cfg(), unknown_vars=("CONFIG_EDITS",))
    assert any(
        "CONFIG_EDITS" in ln and ln.startswith("WARNING") for ln in startup.summary_lines(cfg)
    )


# ---------------------------------------------------------------- NTS script extras


def test_lock_wait_only_when_the_script_offers_it(fake_fw: FakeFw) -> None:
    old = fake_fw.fw.read_env()
    fake_fw.fw.setup_status()  # no "features": an older script
    fake_fw.fw.install(old.text + "#1\n", old.sha256, apply=False, emit=lambda *_: None)
    assert "--lock-wait" not in fake_fw.calls()[-1]
    fake_fw.set_status(setup_doc(features=["lock-wait", "last-install"]))
    fake_fw.fw.setup_status()
    now = fake_fw.fw.read_env()
    fake_fw.fw.install(now.text + "#2\n", now.sha256, apply=False, emit=lambda *_: None)
    assert "--lock-wait 60" in fake_fw.calls()[-1]


def test_legacy_env_and_last_install_rows() -> None:
    env = setup_doc()["env"]
    assert isinstance(env, dict)
    st = SetupStatus.from_json(
        setup_doc(
            env={**env, "legacy": True},
            last_install={"installed": True, "apply": True, "rc": 1, "started": 1},
        )
    )
    rows = {r.key: r for r in checks.build(None, st)}
    assert rows["legacy"].level == "fail"
    assert rows["last-save"].level == "warn"
    assert "apply failed" in rows["last-save"].detail
    ok = SetupStatus.from_json(setup_doc(last_install={"installed": True, "rc": 0}))
    assert {r.key: r for r in checks.build(None, ok)}["last-save"].level == "pass"
    plain = {r.key for r in checks.build(None, SetupStatus.from_json(setup_doc()))}
    assert "legacy" not in plain
    assert "last-save" not in plain
    assert LastInstall.from_json("x") is None


def test_status_parse_of_old_scripts_has_no_extras() -> None:
    st = SetupStatus.from_json(setup_doc())
    assert st.features == ()
    assert not st.env_legacy
    assert st.last_install is None


async def test_add_is_refused_on_a_setting_row(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        table = app.query_one("#cfg")
        table.move_cursor(row=table.row_count - 1)  # a setting, e.g. observation_path
        await pilot.press("a")
        assert not isinstance(app.screen, InputModal)
        assert app.doc is not None
        assert not app.doc.dirty


async def test_add_goes_to_the_highlighted_list_and_empty_lists_stay_addable(
    fake_fw: FakeFw,
) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        table = app.query_one("#cfg")
        keys = [k.value for k in table.rows]
        assert app.doc is not None
        assert not app.doc.items("NTPD_RS_INTERCEPT_EXEMPT")
        table.move_cursor(row=keys.index("new:NTPD_RS_INTERCEPT_EXEMPT"))
        await pilot.press("a")
        assert isinstance(app.screen, InputModal)
        await pilot.press(*"11:22:33:44:55:66", "enter")
        assert [i.text for i in app.doc.items("NTPD_RS_INTERCEPT_EXEMPT")] == ["11:22:33:44:55:66"]


async def test_answers_that_arrive_while_closing(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await settle(pilot, lambda: app.setup is not None)
    app._setup_done(None, "late")  # used to raise NoMatches on the way out
    app._ntp_done(None, "late")
    app._lan_done("x", "late")
    app._env_loaded(None, [], "late")
    assert app.setup_error != "late"
    app._running = True  # still "running" while the screens are already gone
    app._setup_done(None, "late")
    app._ntp_done(None, "late")
