"""Statime: its parsers, and nts-top carrying on when a box moves over from ntpd-rs."""

from __future__ import annotations

import io
import json

import pytest
from textual.widgets import DataTable

from ntstop import alerts, checks, release
from ntstop.backends.base import ParseError
from ntstop.backends.statime import Statime, parse_plain
from ntstop.daemon import NTPD_RS, STATIME
from ntstop.envfile import EnvDoc
from ntstop.fields import FieldError, scalar_validator
from ntstop.fw import FwError, validation_mismatch
from ntstop.lan import LanClient, pull_command, summarize
from ntstop.summary import StatusService
from ntstop.ui.app import NtsTopApp
from ntstop.ui.modals import ReviewModal, RunModal, TextModal
from tests.conftest import FIXTURES, DropIn
from tests.test_lan import HOST
from tests.test_ui import settle, text_of

HEALTHY = (FIXTURES / "statime-healthy.txt").read_text()


# ---------------------------------------------------------------- parsers


def test_healthy_status() -> None:
    sync, sources, servers = Statime().parse_status(HEALTHY)
    assert sync.synced
    assert (sync.stratum, sync.offset) == (2, pytest.approx(-0.000185, abs=1e-6))
    assert sync.dispersion == pytest.approx(0.000185, abs=1e-6)
    # in the order of the ids, whatever order Statime gives them in
    assert [s.address for s in sources] == [
        "162.159.200.1:123",
        "94.198.159.15:123",
        "3.134.129.152:123",
        "",
        "192.0.2.4:123",
        "[2001:db8::12]:123",
        "",
    ]
    assert all(s.nts and s.cookies is None for s in sources)
    first, late, pending = sources[0], sources[2], sources[4]
    assert (first.offset, first.poll_s, first.missing_polls, first.used) == (0.001761, 65, 0, True)
    assert late.missing_polls == 4
    assert pending.offset is None  # it answered, but there is no measurement yet: not "+0.00 ms"
    assert [v.address for v in servers] == ["192.168.1.1:123", "[fd12:3456:789a::1]:123"]
    assert servers[0].counters["Received"] == 311
    assert servers[1].counters["NTS NAK"] == 4
    assert servers[1].counters["Response send errors"] == 0


def test_before_the_first_sync_there_is_no_estimate() -> None:
    sync, sources, _ = Statime().parse_status((FIXTURES / "statime-unsynced.txt").read_text())
    assert not sync.synced
    assert (sync.offset, sync.dispersion) == (None, None)  # Statime says 0 and 1e9 seconds
    assert all(s.offset is None for s in sources)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "##STATUS\nCould not open observe socket at /run/statime/observe: No such file\n",
        "##STATUS\n[]\n",
        '##STATUS\n{"stratum": "x"}\n##SOURCES\n[]\n',
        '##STATUS\n{"stratum": 2}\n##SOURCES\ntimed out\n',
        "sudo: a password is required\n",
    ],
)
def test_other_output_is_refused(text: str) -> None:
    with pytest.raises(ParseError):
        Statime().parse_status(text)


def test_odd_values_do_not_break_it() -> None:
    links = [3, {"id": None, "offset_s": "x", "delay_s": None, "request_interval_s": 0}]
    items = [7, {}, {"name": "a", "kind": None, "desired_count": 10**9, "links": links}]
    text = (
        'Warning: Unable to load configuration file: x\n##STATUS\nWarning: y\n{"stratum": 2, '
        f'"offset_s": NaN}}\n##SOURCES\n{json.dumps(items)}\n##SERVERS\nNTS-KE: 1.2.3.4:4460\n\tErrors\t\t3\n'
    )
    sync, sources, servers = Statime().parse_status(text)
    assert sync.synced
    assert sync.offset is None
    assert len(sources) < 100
    assert servers == ()


def test_plain_output() -> None:
    sync, sources, _ = parse_plain((FIXTURES / "statime-plain.txt").read_text())
    assert sync.stratum == 2
    assert [(s.name, s.address, s.nts, s.used) for s in sources] == [
        ("192.168.1.1:123", "192.168.1.1:123", False, True),
        ("time.cloudflare.com:4460", "162.159.200.1:123", True, False),
        ("gone.example.org:4460", "", True, False),
        ("srv.example.org.:4460", "192.0.2.4:123", True, False),
        ("srv.example.org.:4460", "", True, False),
    ]
    assert sources[0].offset == pytest.approx(-71.612e-6)
    assert sources[1].offset == pytest.approx(1.761e-3)
    assert sources[3].offset is None


# ---------------------------------------------------------------- env file, release


def test_env_file_of_the_statime_script_is_editable() -> None:
    doc = EnvDoc((FIXTURES / "statime.env").read_text(), STATIME)
    assert doc.editable
    assert doc.enabled("STATIME_NTS_SERVERS")[0] == "time.cloudflare.com:162.159.200.1"
    doc.add("STATIME_NTS_POOLS", "srv.example.org.")
    doc.set_scalar("STATIME_VERSION", "2.0.0")
    assert 'STATIME_NTS_POOLS=(\n  "srv.example.org."\n)' in doc.text
    assert "statime.env (edited)" in doc.diff()


def test_versions() -> None:
    new, old = scalar_validator("STATIME_VERSION"), scalar_validator("NTPD_RS_VERSION")
    assert new is not None
    assert old is not None
    for good in ("", "2.0.0", "2.0.0-beta.20261224"):
        assert new(good) == good
    for bad in ("1.9.0", "2.0", "2.0.0-", "2.0.0;x"):
        with pytest.raises(FieldError):
            new(bad)
    with pytest.raises(FieldError):
        old("2.0.0")
    assert scalar_validator("STATIME_DEB_URL") is None


def test_newest_release_counts_prereleases(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    body = json.dumps([{"tag_name": t} for t in ("v0.2.0", "nightly", "v0.10.0", "v0.9.1")])

    def urlopen(req: release.urllib.request.Request, **_: object) -> io.BytesIO:
        asked.append(req.full_url)
        return io.BytesIO(body.encode())

    monkeypatch.setattr(release.urllib.request, "urlopen", urlopen)
    assert release.fetch(STATIME) == "0.10.0"
    assert asked[0].endswith("/statime-for-firewalla/releases?per_page=50")


# ---------------------------------------------------------------- the switch


def test_every_call_follows_the_switch(drop_in: DropIn) -> None:
    fw = drop_in.fw
    assert fw.ntp_status(force=True).daemon is NTPD_RS
    assert fw.setup_status().daemon is NTPD_RS
    drop_in.run(STATIME)
    n = fw.ntp_status(force=True)
    assert n.daemon is STATIME
    assert not n.used_sudo
    s = fw.setup_status()
    assert s.daemon is STATIME
    rows = {r.key: r for r in checks.build(n, s)}
    assert rows["daemon"].title == "Statime running"
    assert rows["version"].level == "pass"
    assert rows["sources"].detail == "3 of 7, 3 in use"
    assert rows["nts"].detail.startswith("not connected: gone.example.org")
    assert "STATIME_INTERCEPT_EXEMPT" in rows["nak"].hint
    assert not any("ntpd-rs" in f"{r.title}{r.detail}{r.hint}".lower() for r in rows.values())
    env = fw.read_env()
    assert env.path.endswith("/statime.env")
    text = env.text + "# edited\n"
    v = fw.validate(text, env.daemon)
    assert v.ok
    assert validation_mismatch(text, v, env.daemon) == []
    res = fw.install(text, env.sha256, apply=True, emit=lambda *_: None, daemon=env.daemon)
    assert res.apply_ok
    assert drop_in.env_path.read_text() == text
    assert [b.name.split(".bak-")[0] for b in fw.backups(env.daemon)] == ["statime.env"]
    drop_in.run(NTPD_RS)  # and back
    assert fw.read_env().daemon is NTPD_RS
    assert fw.setup_status().daemon is NTPD_RS


def test_an_old_file_is_never_sent_to_the_new_script(drop_in: DropIn) -> None:
    old = drop_in.fw.read_env()
    drop_in.run(STATIME)
    before = drop_in.env_path.read_text()
    assert drop_in.fw.ntp_status(force=True).daemon is STATIME
    res = drop_in.fw.install(
        old.text + "#x\n", old.sha256, apply=True, emit=lambda *_: None, daemon=old.daemon
    )
    assert not res.installed
    assert drop_in.env_path.read_text() == before


def test_nothing_installed_yet(drop_in: DropIn) -> None:
    """Between the two packages, or before the first install, the boot script decides."""
    drop_in.run(STATIME)
    (drop_in.bin / "statime").unlink()
    assert drop_in.fw.detect() is STATIME
    with pytest.raises(FwError, match="not understood"):
        drop_in.fw.ntp_status(force=True)


def test_a_shared_answer_keeps_its_daemon(drop_in: DropIn) -> None:
    drop_in.fw.ntp_status(force=True)
    drop_in.run(STATIME)
    drop_in.fw.detect()
    assert drop_in.fw.ntp_status().daemon is NTPD_RS  # parsed as what it is
    assert drop_in.fw.daemon is STATIME  # and no step back


def test_a_script_for_the_other_daemon_is_named(drop_in: DropIn) -> None:
    drop_in.run(STATIME)
    object.__setattr__(drop_in.cfg, "nts_daemon", "ntpd-rs")
    (drop_in.home / "post_main.d" / NTPD_RS.script_name).symlink_to(
        drop_in.home / "post_main.d" / STATIME.script_name
    )
    with pytest.raises(FwError, match="NTS_DAEMON"):
        drop_in.fw.setup_status()


def test_status_json_and_alerts(drop_in: DropIn) -> None:
    service = StatusService(drop_in.cfg, drop_in.fw)
    doc = service.snapshot()
    assert (doc["daemon"], doc["ntpd_rs_version"]) == ("ntpd-rs", "")
    drop_in.run(STATIME)
    (drop_in.cfg.run_dir / "ntp-status.json").unlink()  # the 15 s are over
    doc = service.snapshot()  # the script is asked again at once, not after SETUP_POLL_MINUTES
    assert (doc["daemon"], doc["daemon_version"]) == ("statime", "2.0.0~beta.20261224-1")
    assert "ntpd_rs_version" not in doc
    assert doc["ok"]
    f = alerts.evaluate(service.measure())
    assert f.active == {}
    assert alerts.title("env", f.daemon) == "statime.env is not valid"
    assert alerts.title("daemon", f.daemon) == "Statime is not running"


def test_daemon_down(drop_in: DropIn) -> None:
    drop_in.run(STATIME)
    (drop_in.dir / "ntp-fail").touch()
    with pytest.raises(FwError, match=r"statime status not understood .*observe socket"):
        drop_in.fw.ntp_status(force=True)


# ---------------------------------------------------------------- other computers


def test_pull_from_a_computer_with_statime(drop_in: DropIn) -> None:
    drop_in.run(STATIME)
    lines: list[str] = []
    client = LanClient(drop_in.cfg, lambda _h: ["bash", "-c"])
    assert client.pull(HOST, lambda ln, _e: lines.append(ln)) == 0
    found = summarize("\n".join(lines), "192.168.1.1")
    assert found is not None
    assert (found.synced, found.stratum, found.sources) == (True, 2, 5)
    assert found.worst_offset == pytest.approx(1.761e-3)
    assert found.fw_offset == pytest.approx(-71.612e-6)


def test_pull_command() -> None:
    assert pull_command("/opt/bin/ntp-ctl") == "/opt/bin/ntp-ctl status"
    assert "/opt/bin/statime source list" in pull_command("/opt/bin/statime")


# ---------------------------------------------------------------- UI


def columns(app: NtsTopApp) -> list[str]:
    return [str(c.label) for c in app.query_one("#sources", DataTable).columns.values()]


async def test_open_page_follows_the_switch(drop_in: DropIn) -> None:
    app = NtsTopApp(drop_in.cfg, "tui", drop_in.fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await settle(pilot, lambda: app.ntp is not None and app.setup is not None)
        assert "Cookies" in columns(app)
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")  # an unsaved change to ntpd-rs.env
        assert app.doc is not None
        assert app.doc.dirty
        drop_in.run(STATIME)
        await pilot.press("r")
        await settle(pilot, lambda: isinstance(app.screen, TextModal))
        assert "statime.env" in str(app.screen._body)  # type: ignore[attr-defined]
        await pilot.press("escape")
        await settle(pilot, lambda: app.doc is not None and app.doc.daemon is STATIME)
        assert not app.doc.dirty
        assert "Used" in columns(app)
        assert "Cookies" not in columns(app)
        assert "Statime" in text_of(app, "#sync")
        assert app.query_one("#sources", DataTable).row_count == 7
        assert app.setup is not None
        assert app.setup.daemon is STATIME

        await pilot.press("space")
        await pilot.press("s")
        await settle(pilot, lambda: isinstance(app.screen, ReviewModal))
        await pilot.press("a")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        assert '# "time.cloudflare.com' in drop_in.env_path.read_text()
        assert (drop_in.home / "ntpd-rs.env").read_text() == (FIXTURES / "ntpd-rs.env").read_text()
