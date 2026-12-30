"""Is the NTS script on the Firewalla the newest one?"""

from __future__ import annotations

import io
import json
import urllib.error
from dataclasses import replace

import pytest

from ntstop import checks, release
from ntstop.release import newest_script, version_key
from tests.conftest import FakeFw


def row(fake: FakeFw, version: str, newest: str, *features: str):
    setup = replace(fake.fw.setup_status(), script_version=version, features=features)
    rows = checks.build(None, setup, newest_script=newest)
    return next(r for r in rows if r.key == "script-version")


def test_version_key() -> None:
    assert version_key("v2.10.0") > version_key("2.9.9")
    assert version_key("2.4") is None
    assert version_key("2.4.0-rc1") is None


@pytest.mark.parametrize(
    ("version", "newest", "level", "detail"),
    [
        ("2.4.0", "2.4.0", "pass", "2.4.0, the newest"),
        ("2.5.0", "2.4.0", "pass", "2.5.0, the newest"),
        ("2.4.0", "2.10.0", "warn", "2.4.0; 2.10.0 is out"),
        ("", "2.4.0", "warn", "older than 2.3.4; 2.4.0 is out"),
        ("2.4.0", "", "info", "2.4.0"),
        ("", "", "info", "older than 2.3.4"),
    ],
)
def test_check_row(fake_fw: FakeFw, version: str, newest: str, level: str, detail: str) -> None:
    r = row(fake_fw, version, newest)
    assert (r.level, r.detail) == (level, detail)


def test_the_hint_fits_what_the_script_can_do(fake_fw: FakeFw) -> None:
    assert "--self-update" in row(fake_fw, "2.4.0", "2.5.0", "self-update").hint
    assert "Quick start" in row(fake_fw, "2.3.4", "2.5.0").hint


def test_asked_once_a_day_and_shared(fake_fw: FakeFw, monkeypatch) -> None:
    asked: list[str] = []

    def ask() -> str:
        asked.append("x")
        return "2.4.0"

    now = [1000.0]
    monkeypatch.setattr(release.time, "time", lambda: now[0])
    assert newest_script(fake_fw.cfg, ask) == "2.4.0"
    now[0] += 86000
    assert newest_script(fake_fw.cfg, ask) == "2.4.0"
    assert len(asked) == 1
    now[0] += 1000
    assert newest_script(fake_fw.cfg, ask) == "2.4.0"
    assert len(asked) == 2
    now[0] -= 90000  # the clock was set back: asked again, not trusted for another day
    newest_script(fake_fw.cfg, ask)
    assert len(asked) == 3


def test_no_answer_is_not_asked_every_time(fake_fw: FakeFw, monkeypatch) -> None:
    asked: list[str] = []

    def fails() -> str:
        asked.append("x")
        raise urllib.error.URLError("no network")

    now = [1000.0]
    monkeypatch.setattr(release.time, "time", lambda: now[0])
    assert newest_script(fake_fw.cfg, fails) == ""
    assert newest_script(fake_fw.cfg, fails) == ""
    assert len(asked) == 1
    now[0] += 4000
    assert newest_script(fake_fw.cfg, lambda: "2.4.0") == "2.4.0"
    now[0] += 90000
    assert newest_script(fake_fw.cfg, fails) == "2.4.0"  # the last answer is still worth showing


def test_switched_off(fake_fw: FakeFw) -> None:
    object.__setattr__(fake_fw.cfg, "update_check", False)
    assert newest_script(fake_fw.cfg, lambda: "2.4.0") == ""


@pytest.mark.parametrize(
    "body", [b"[]", b"{}", b'{"tag_name": 3}', b'{"tag_name": "nightly"}', b"<html>"]
)
def test_odd_answers(monkeypatch, body: bytes) -> None:
    monkeypatch.setattr(release.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    with pytest.raises((ValueError, KeyError, TypeError)):
        release.fetch()


def test_a_good_answer(monkeypatch) -> None:
    body = json.dumps({"tag_name": "v2.4.0"}).encode()
    monkeypatch.setattr(release.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    assert release.fetch() == "2.4.0"
