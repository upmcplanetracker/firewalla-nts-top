"""The 24-hour graph: keeping points, spreading them over columns, drawing."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from textual.widgets import Static
from textual_serve.server import Server

from ntstop import cli, history
from ntstop.fw import FwError
from ntstop.history import SPAN, Column, History, Point, bars, columns, point_of, scale
from ntstop.ui.widgets import _clock, graph, too_little
from tests.conftest import FakeFw
from tests.test_ui import app_for, settle, text_of

UTC = ZoneInfo("UTC")
NOON = 1_767_268_800.0  # 2026-01-01 12:00 UTC


def test_points_are_kept_for_a_day(tmp_path: Path) -> None:
    h = History(tmp_path / "run")
    assert h.load() == []
    h.add(Point(NOON - SPAN - 60, 0.001))
    h.add(Point(NOON - 600, None, synced=False))
    h.add(Point(NOON, -0.000012345))
    assert h.load(NOON) == [
        Point(NOON - 600, None, synced=False),
        Point(NOON, -0.000012345),
    ]
    assert [p.name for p in (tmp_path / "run").iterdir()] == ["offsets.txt"]
    # The clock of this host was set back: what looks like the future is not shown.
    assert h.load(NOON - 300) == [Point(NOON - 600, None, synced=False)]


def test_a_damaged_file_does_not_matter(tmp_path: Path) -> None:
    (tmp_path / "offsets.txt").write_bytes(b"\xff\xfe\nabc\n1 2\n%d 0.5 1\n" % NOON)
    assert History(tmp_path).load(NOON) == [Point(NOON, 0.5)]


def test_point_is_the_median_of_the_sources(fake_fw: FakeFw) -> None:
    ntp = fake_fw.fw.ntp_status()
    sources = tuple(replace(ntp.sources[0], offset=x) for x in (0.001, 0.002, 5.0, None))
    assert point_of(replace(ntp, sources=sources), NOON) == Point(NOON, 0.002)
    assert point_of(None, NOON) == Point(NOON, None, synced=False)


def test_recorder_writes_answers_and_failures(fake_fw: FakeFw, monkeypatch) -> None:
    rec = history.Recorder(fake_fw.cfg, fake_fw.fw)
    assert rec.interval == 300
    rec.record()

    def down(**_: object) -> None:
        raise FwError("no answer")

    monkeypatch.setattr(fake_fw.fw, "ntp_status", down)
    rec.record()
    first, second = History(fake_fw.cfg.run_dir).load()
    assert first.offset is not None
    assert first.synced
    assert (second.offset, second.synced) == (None, False)


def test_columns() -> None:
    points = [
        Point(NOON - SPAN, 0.001),
        Point(NOON - SPAN / 2 + 1, 0.001),
        Point(NOON - SPAN / 2 + 2, -0.004, synced=False),
        Point(NOON, 0.002),
    ]
    assert columns(points, 4, NOON) == [
        Column(0.001, True),
        Column(),
        Column(-0.004, True, synced=False),
        Column(0.002, True),
    ]


@pytest.mark.parametrize(
    ("worst", "top"),
    [(0.0, 1e-6), (0.0019, 0.002), (-0.0021, 0.005), (0.3, 0.5), (12.0, 20.0)],
)
def test_scale_is_round_and_large_enough(worst: float, top: float) -> None:
    assert scale([Column(worst, True), Column()]) == pytest.approx(top)


def test_bars() -> None:
    cols = [
        Column(1.0, True),
        Column(0.25, True),
        Column(),
        Column(-0.5, True),
        Column(-1e-9, True),
    ]
    up, down = bars(cols, 2, 1.0)
    assert up == ["█    ", "█▄   "]
    # Below zero the characters are drawn in reverse: a blank is a full bar, a full block none.
    assert down == ["███ ▇", "█████"]


def test_graph_text() -> None:
    points = [
        Point(NOON - SPAN + 60, 0.0004),
        Point(NOON - 3600, None, synced=False),
        Point(NOON, -0.008),
    ]
    lines = graph(points, UTC, 5.0, 40, 2, NOON).plain.splitlines()
    assert lines[0].startswith("   +10 ms ")
    assert lines[2].startswith("        0 ─")
    assert "×" in lines[2]
    assert lines[5].split() == ["12:00", "18:00", "00:00", "06:00", "now"]
    assert {len(x) for x in lines[:5]} == {50}
    assert lines[7].startswith("Latest -8 ms at 12:00   largest -8 ms at 12:00")
    assert "3 measurements in 24 hours, 1 without a synchronized clock" in lines[8]


@pytest.mark.parametrize(
    ("answers", "failures", "minutes", "expected"),
    [
        (2, 0, 5, (2, 72)),
        (72, 0, 5, (72, 72)),
        (2, 200, 5, (2, 72)),  # no answer is no data, however long it lasts
        (0, 0, 60, (0, 6)),
        (0, 0, 7, (0, 52)),
    ],
)
def test_missing(answers: int, failures: int, minutes: int, expected: tuple[int, int]) -> None:
    points = [Point(NOON, 0.001)] * answers + [Point(NOON, None, synced=False)] * failures
    assert history.missing(points, minutes) == expected


def test_too_little_data_says_when_there_is_enough() -> None:
    points = [Point(NOON - 300 * i, 0.0004) for i in range(72)][::-1]
    assert too_little(points, UTC, 5, 120, NOON).plain == ""
    assert too_little(points[-2:], UTC, 5, 120, NOON).plain == (
        "Not enough data for a good graph yet   2 of 72 measurements   one every 5 min"
        "   ready about 17:50\n\n"
    )
    narrow = too_little(points[-2:], UTC, 5, 40, NOON).plain.splitlines()
    assert max(len(x) for x in narrow) <= 40


@pytest.mark.parametrize(
    ("zone", "hours", "expected"),
    [
        ("UTC", 11.9, "23:54"),
        ("UTC", 12, "00:00 tomorrow"),  # 2026-01-02
        ("UTC", -12.1, "23:54 yesterday"),  # and back over New Year
        ("America/New_York", 12, "19:00"),  # still today there
        ("Asia/Tokyo", 6, "03:00 tomorrow"),
        ("UTC", 48, "12:00 on 2026-01-03"),
    ],
)
def test_clock_names_another_day(zone: str, hours: float, expected: str) -> None:
    assert _clock(NOON + hours * 3600, NOON, ZoneInfo(zone)) == expected


def test_too_little_data_past_midnight() -> None:
    evening = NOON - 16 * 3600  # 2025-12-31 20:00
    text = too_little([Point(evening, 0.0004)], UTC, 5, 120, evening).plain
    assert "ready about 01:55 tomorrow" in text


def test_summary_says_since_when() -> None:
    def text(first: float) -> str:
        points = [Point(first, 0.0004), Point(NOON, 0.0004)]
        return graph(points, UTC, 5.0, 40, 2, NOON).plain

    assert "2 measurements since 05:00" in text(NOON - 7 * 3600)
    assert "2 measurements since 22:00 yesterday" in text(NOON - 14 * 3600)
    assert "2 measurements in 24 hours" in text(NOON - SPAN + 3600)


async def test_day_view(fake_fw: FakeFw) -> None:
    app = app_for(fake_fw)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, lambda: app.ntp is not None)
        await pilot.press("5")
        assert "No measurements yet" in text_of(app, "#day")
        History(fake_fw.cfg.run_dir).add(Point(time.time(), 0.0003))
        await pilot.press("r")
        await settle(
            pilot,
            lambda: "1 measurements" in str(app.screen_stack[0].query_one("#day", Static).render()),
        )
        await settle(pilot, lambda: len(app.screen_stack) == 1)
        assert "Not enough data for a good graph yet" in text_of(app, "#day")
        # Older than the point above, which then is from the future and dropped.
        for i in range(72):
            History(fake_fw.cfg.run_dir).add(Point(time.time() - 21600 + i * 300, 0.0003))
        await pilot.press("r")
        await settle(pilot, lambda: "72 measurements since" in text_of(app, "#day"))
        assert "Not enough data" not in text_of(app, "#day")
        await settle(pilot, lambda: len(app.screen_stack) == 1)
        await pilot.press("1")
        assert app.view == "status"
    object.__setattr__(fake_fw.cfg, "history_minutes", 0)
    async with app_for(fake_fw).run_test(size=(60, 20)) as pilot:
        await pilot.press("5")
        assert "HISTORY_MINUTES=0" in text_of(pilot.app, "#day")


@pytest.mark.parametrize(("minutes", "threads"), [("5", 1), ("0", 0)])
def test_the_web_server_starts_the_recorder(
    monkeypatch, tmp_path: Path, recorders: list[history.Recorder], minutes: str, threads: int
) -> None:
    for name in ("FW_SSH_KEY", "FW_KNOWN_HOSTS"):
        (tmp_path / name).write_text("x")
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("FW_HOST", "192.0.2.1")
    monkeypatch.setenv("WEB_ENABLED", "true")
    monkeypatch.setenv("WEB_BIND", "127.0.0.1:8084")
    monkeypatch.setenv("HISTORY_MINUTES", minutes)
    monkeypatch.setattr(Server, "serve", lambda self: None)
    assert cli.main(["web"]) == 0
    assert len(recorders) == threads
