"""Alert conditions, the hold / cooldown / resolve lifecycle, and real HTTP delivery."""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import ClassVar

import pytest

from ntstop import alerts, cli, startup
from ntstop.alerts import Alert, Findings, Tracker, evaluate
from ntstop.config import Config, ConfigError
from ntstop.model import Chain, EnvConfig, SetupStatus
from ntstop.summary import Measured, StatusService
from tests.conftest import FakeFw
from tests.test_improvements import setup_doc

MIN = 60.0
H = 3600.0


def _working(fake_fw: FakeFw) -> None:
    """The fixture is a box where the daemon is down; make it a good one."""
    up = {"chain": True, "jump": True, "rules": 1, "packets": 9}
    doc = setup_doc(intercept={"v4": up, "v6": up})
    doc["daemon"].update(active=True, enabled=True)  # type: ignore[attr-defined]
    fake_fw.set_status(doc)


def _good(fake_fw: FakeFw) -> Measured:
    _working(fake_fw)
    m = StatusService(fake_fw.cfg, fake_fw.fw).measure()
    assert m.ntp is not None
    assert m.setup is not None
    return m


def _setup(m: Measured) -> SetupStatus:
    assert m.setup is not None
    return m.setup


# ---------------------------------------------------------------- conditions


def test_healthy_has_nothing_to_say(fake_fw: FakeFw) -> None:
    f = evaluate(_good(fake_fw))
    assert f.active == {}
    assert f.judged == set(alerts.TITLES)


def test_daemon_down_is_one_alert(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "ntp-fail").touch()
    f = evaluate(StatusService(fake_fw.cfg, fake_fw.fw).measure())
    assert set(f.active) == {"daemon"}  # not also "status" and "intercept"
    assert not {"status", "intercept", "sync", "sources"} & f.judged


def test_time_conditions(fake_fw: FakeFw) -> None:
    good = _good(fake_fw)
    fake_fw.set_ntp("ntp-ctl-unsynced.txt")
    unsynced = StatusService(fake_fw.cfg, fake_fw.fw)
    unsynced.fw.ntp_status(force=True)
    f = evaluate(unsynced.measure())
    assert "sync" in f.active
    assert "sources" not in f.judged  # not called "resolved" because the clock got worse

    assert good.ntp is not None
    two = replace(good, ntp=replace(good.ntp, sources=good.ntp.sources[:2]))
    assert "Only 2 of" in evaluate(two).active["sources"]


@pytest.mark.parametrize(
    ("config", "want"),
    [
        (EnvConfig(servers=("a:1.2.3.4", "b")), 2),
        (EnvConfig(servers=("a",), pools=("p.example.:2", "q", "r:3:nosrv")), 10),
        (EnvConfig(), 0),
        (None, None),
    ],
)
def test_configured_sources(config: EnvConfig | None, want: int | None) -> None:
    assert alerts.configured_sources(SetupStatus(config=config)) == want


def test_two_configured_sources_are_not_too_few(fake_fw: FakeFw) -> None:
    good = _good(fake_fw)
    assert good.ntp is not None
    m = replace(
        good,
        ntp=replace(good.ntp, sources=good.ntp.sources[:2]),
        setup=replace(_setup(good), config=EnvConfig(servers=("a", "b"))),
    )
    assert "sources" in evaluate(m).judged
    assert evaluate(m).active == {}


def test_setup_conditions(fake_fw: FakeFw) -> None:
    good = _good(fake_fw)
    setup = _setup(good)
    m = replace(good, setup=replace(setup, v4=Chain(chain=True, jump=True, rules=0)))
    assert set(evaluate(m).active) == {"intercept"}
    m = replace(good, setup=replace(setup, env_valid=False, env_errors=("Malformed entry",)))
    assert evaluate(m).active["env"].startswith("Malformed entry")
    # The script stopped answering: its old answer is not taken for news.
    m = replace(good, setup=replace(setup, daemon_active=False), setup_error="sudo -n failed")
    f = evaluate(m)
    assert set(f.active) == {"script"}
    assert "daemon" not in f.judged


def test_firewalla_unreachable_is_one_alert() -> None:
    f = evaluate(Measured(ntp_error="SSH failed (timeout)", setup_error="SSH failed (timeout)"))
    assert f.active == {"status": "SSH failed (timeout)"}
    assert f.judged == {"status"}


# ---------------------------------------------------------------- lifecycle


def _found(*keys: str, judged: tuple[str, ...] = tuple(alerts.TITLES)) -> Findings:
    return Findings({k: "why" for k in keys}, set(judged) | set(keys))


def test_hold_cooldown_resolve() -> None:
    log: list[tuple[str, bool]] = []
    t = Tracker("Firewalla", 15 * MIN, 6 * H)

    def step(found: Findings, now: float) -> None:
        assert t.step(found, lambda a, resolved: log.append((a.key, resolved)), now)

    step(_found("sync"), 0)
    step(_found("sync"), 14 * MIN)
    assert log == []  # a restart is over by now
    step(_found(), 15 * MIN)
    step(_found("sync"), 20 * MIN)
    step(_found("sync"), 34 * MIN)
    assert log == []  # the gap started the hold time again
    step(_found("sync"), 35 * MIN)
    assert log == [("sync", False)]
    step(_found("sync"), 5 * H)
    assert len(log) == 1
    step(_found("sync"), 6 * H + 35 * MIN)
    assert log[1:] == [("sync", False)]
    step(_found("status", judged=("status",)), 7 * H)
    assert len(log) == 2  # no answer: "sync" is unknown, not resolved
    step(_found(), 8 * H)
    assert log[2:] == [("sync", True)]
    step(_found(), 9 * H)
    assert len(log) == 3


def test_failed_send_stays_due() -> None:
    calls: list[str] = []

    def flaky(alert: Alert, resolved: bool) -> None:
        calls.append(f"{alert.key} {resolved}")
        if len(calls) in {1, 3}:
            raise OSError("connection refused")

    t = Tracker("Firewalla", 0, 6 * H)
    assert not t.step(_found("sync"), flaky, 0)
    assert t.step(_found("sync"), flaky, 60)
    assert not t.step(_found(), flaky, 120)
    assert t.step(_found(), flaky, 180)
    assert calls == ["sync False", "sync False", "sync True", "sync True"]


def test_watcher_round(fake_fw: FakeFw) -> None:
    cfg = replace(fake_fw.cfg, notify_url="http://x/t", notify_after_minutes=0)
    sent: list[str] = []
    _working(fake_fw)
    service = StatusService(cfg, fake_fw.fw)
    watcher = alerts.Watcher(cfg, service, lambda a, _r: sent.append(a.title))
    assert watcher.check() == cfg.setup_poll_minutes * 60
    assert sent == []
    (fake_fw.dir / "ntp-fail").touch()
    fake_fw.fw.cfg.run_dir.joinpath("ntp-status.json").unlink()
    watcher.check()
    assert sent == ["Firewalla: time status can't be read"]

    def broken(**_kw: object) -> Measured:
        raise ValueError

    service.measure = broken  # type: ignore[assignment]
    assert watcher.check() == watcher.interval  # logged; the thread goes on


def test_watcher_thread_ends(fake_fw: FakeFw) -> None:
    cfg = replace(fake_fw.cfg, notify_url="http://x/t")
    stop = threading.Event()
    watcher = alerts.Watcher(cfg, StatusService(cfg, fake_fw.fw), lambda _a, _r: None, stop)
    assert watcher.daemon
    watcher.start()
    stop.set()
    watcher.join(5)
    assert not watcher.is_alive()


# ---------------------------------------------------------------- delivery


class _Capture(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, dict[str, str], bytes]]] = []
    status: ClassVar[int] = 200

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.seen.append((self.path, dict(self.headers), body))
        self.send_response(self.status)
        if self.status in {301, 302}:
            self.send_header("Location", "https://other.example/secret-topic")
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def ntfy() -> Iterator[str]:
    _Capture.seen.clear()
    _Capture.status = 200
    server = http.server.HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/my-topic"
    server.shutdown()
    server.server_close()


def test_ntfy_and_webhook(make_cfg: Callable[..., Config], ntfy: str) -> None:
    alert = Alert("sync", "Firewalla: clock not synchronized", "Stratum 16 ±")
    alerts.http_sender(make_cfg(NOTIFY_URL=ntfy, NOTIFY_TOKEN="tk_1"))(alert, False)  # noqa: S106
    path, headers, body = _Capture.seen[-1]
    assert path == "/my-topic"
    assert headers["Title"] == alert.title
    assert headers["Priority"] == "high"
    assert headers["Authorization"] == "Bearer tk_1"
    assert body.decode() == "Stratum 16 ±"
    alerts.http_sender(make_cfg(NOTIFY_URL=ntfy, NOTIFY_KIND="webhook"))(alert, True)
    _path, headers, body = _Capture.seen[-1]
    assert "Authorization" not in headers
    doc = json.loads(body)
    assert (doc["key"], doc["state"], doc["source"]) == ("sync", "resolved", "nts-top")


def test_redirect_is_an_error_without_the_path(
    make_cfg: Callable[..., Config], ntfy: str, caplog: pytest.LogCaptureFixture
) -> None:
    _Capture.status = 302
    assert not alerts.send_test(make_cfg(NOTIFY_URL=ntfy, NOTIFY_TOKEN="tk_1"))  # noqa: S106
    assert len(_Capture.seen) == 1
    assert "redirected to https://other.example" in caplog.text
    assert "topic" not in caplog.text


def test_test_alert_command(
    monkeypatch: pytest.MonkeyPatch, ntfy: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NOTIFY_URL", raising=False)
    assert cli.main(["test-alert"]) == 2
    monkeypatch.setenv("NOTIFY_URL", ntfy)
    assert cli.main(["test-alert"]) == 0
    assert "topic" not in capsys.readouterr().out
    _Capture.status = 500
    assert cli.main(["test-alert"]) == 1


def test_settings(make_cfg: Callable[..., Config]) -> None:
    assert "alerts: off (NOTIFY_URL)" in startup.summary_lines(make_cfg())
    cfg = make_cfg(NOTIFY_URL="https://ntfy.sh/secret-topic", NOTIFY_TOKEN="tk_secret")  # noqa: S106
    text = "\n".join(startup.summary_lines(cfg))
    assert "alerts: ntfy to https://ntfy.sh, after 15 min, again every 6 h" in text
    assert "secret-topic" not in text
    assert "tk_" not in text
    assert "secret-topic" not in repr(cfg.settings)
    assert "tk_" not in repr(cfg)
    assert "secret-topic" not in repr(cfg)
    for bad in ({"NOTIFY_URL": "ftp://x"}, {"NOTIFY_KIND": "mail"}, {"NOTIFY_TOKEN": "a b"}):
        with pytest.raises(ConfigError, match=next(iter(bad))):
            make_cfg(**bad)
