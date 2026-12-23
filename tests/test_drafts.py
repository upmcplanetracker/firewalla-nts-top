"""Third boundary audit (plan.md section 19): edits after a save, closed pages, bad mounts."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from ntstop.config import ConfigError
from ntstop.draft import DraftStore
from ntstop.model import EnvFile
from ntstop.ui.modals import ConfirmModal, RunModal, TextModal
from tests.conftest import FakeFw
from tests.test_ui import app_for, settle, text_of

LIST = "NTPD_RS_NTS_SERVERS"


def left_behind(run_dir: Path, original: str, text: str) -> None:
    """A draft written by a page (process) that is gone without cleaning up."""
    code = (
        "import sys, os; from pathlib import Path; from ntstop.draft import DraftStore;"
        "a = sys.stdin.read().split('\\0'); DraftStore(Path(sys.argv[1])).save(a[0], a[1]);"
        "os._exit(1)"
    )
    subprocess.run(
        [sys.executable, "-c", code, str(run_dir)],
        input=f"{original}\0{text}",
        text=True,
        check=False,
    )


async def test_an_edit_right_after_a_save_is_kept(
    fake_fw: FakeFw, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_for(fake_fw)
    real = fake_fw.fw.read_env

    def slow() -> EnvFile:
        time.sleep(0.8)  # a slow link
        return real()

    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        monkeypatch.setattr(fake_fw.fw, "read_env", slow)
        await pilot.press("space", "W")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await settle(pilot, lambda: isinstance(app.screen, RunModal) and app.screen.finished)
        await pilot.press("escape")
        assert app.doc is not None
        app.doc.add(LIST, "next.example.org")
        await pilot.pause(1.2)
        assert app.doc is not None
        assert "next.example.org" in app.doc.text


async def test_edits_of_a_closed_page_are_offered(fake_fw: FakeFw) -> None:
    live = fake_fw.env_path.read_text()
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.press("space")
        assert app.doc is not None
        edited = app.doc.text
        assert list(fake_fw.cfg.run_dir.glob("draft-*.json"))
        # Another open page leaves the edits of this one alone.
        assert DraftStore(fake_fw.cfg.run_dir).claim() is None
        app.exit()  # what a closed browser tab does
    app.drafts._fd = None if app.drafts._fd is None else _close(app.drafts._fd)

    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        assert app.doc is not None
        assert app.doc.text == edited
        assert app.doc.dirty
        assert app.env is not None
        assert "UNSAVED" in text_of(app, "#cfgnote")
        await pilot.press("u")
        await pilot.press("y")
        await settle(pilot, lambda: app.doc is not None and not app.doc.dirty)
        assert not list(fake_fw.cfg.run_dir.glob("draft-*"))
    assert fake_fw.env_path.read_text() == live


def _close(fd: int) -> None:
    import os  # noqa: PLC0415

    os.close(fd)


async def test_a_draft_of_another_version_of_the_file_is_only_shown(fake_fw: FakeFw) -> None:
    live = fake_fw.env_path.read_text()
    left_behind(fake_fw.cfg.run_dir, live, live + "# mine\n")
    fake_fw.env_path.write_text(live + "# someone else\n")
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: isinstance(app.screen, TextModal))
        await pilot.press("escape")
        assert app.doc is not None
        assert not app.doc.dirty
        assert not list(fake_fw.cfg.run_dir.glob("draft-*"))


async def test_a_draft_that_was_saved_after_all_is_dropped(fake_fw: FakeFw) -> None:
    live = fake_fw.env_path.read_text()
    left_behind(fake_fw.cfg.run_dir, live.replace("ntppool1", "old"), live)
    app = app_for(fake_fw)
    async with app.run_test(size=(140, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot, lambda: app.doc is not None)
        await pilot.pause(0.1)
        assert not isinstance(app.screen, (ConfirmModal, TextModal))
        assert not list(fake_fw.cfg.run_dir.glob("draft-*"))


def test_draft_store_survives_damage_and_odd_bytes(tmp_path: Path) -> None:
    (tmp_path / "draft-x.json").write_text('{"v": 1, "orig')
    assert DraftStore(tmp_path).claim() is None
    assert not list(tmp_path.glob("draft-*"))
    left_behind(tmp_path, "a", "b")
    draft = DraftStore(tmp_path).claim()
    assert draft is not None
    assert (draft.original, draft.text) == ("a", "b")
    draft.discard()
    store = DraftStore(tmp_path)
    store.save("a", "caf\udce9")  # a byte that is not UTF-8, as the env file is decoded
    assert "\\udce9" in next(tmp_path.glob("draft-*.json")).read_text()
    store.clear()
    DraftStore(tmp_path / "file" / "nowhere").save("a", "b")  # creates it
    (tmp_path / "plain").write_text("")
    DraftStore(tmp_path / "plain").save("a", "b")  # cannot: ignored


@pytest.mark.parametrize("name", ["FW_SSH_KEY", "FW_KNOWN_HOSTS"])
def test_missing_or_empty_mounts_are_named_at_startup(make_cfg, tmp_path: Path, name: str) -> None:
    (tmp_path / "dir").mkdir()  # what Docker mounts when the host file does not exist
    with pytest.raises(ConfigError, match=f"{name}: not a file"):
        make_cfg(**{name: str(tmp_path / "dir")})
    (tmp_path / "empty").write_text("")
    with pytest.raises(ConfigError, match=f"{name}: file is empty"):
        make_cfg(**{name: str(tmp_path / "empty")})
