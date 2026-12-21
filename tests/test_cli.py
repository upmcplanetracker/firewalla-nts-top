from __future__ import annotations

from pathlib import Path

import pytest

from ntstop import __version__, cli, startup


def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **extra: str) -> None:
    key, known = tmp_path / "k", tmp_path / "h"
    key.write_text("k")
    known.write_text("h")
    for name in ("FW_HOST", "WEB_ENABLED", "CONFIG_EDIT"):
        monkeypatch.delenv(name, raising=False)
    base = {"FW_HOST": "192.0.2.1", "FW_SSH_KEY": str(key), "FW_KNOWN_HOSTS": str(known), **extra}
    for k, v in base.items():
        monkeypatch.setenv(k, v)


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["version"]) == 0
    assert __version__ in capsys.readouterr().out


def test_unknown_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nope"]) == 2
    assert "ntstop" in capsys.readouterr().err


def test_check_config_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    env(monkeypatch, tmp_path)
    assert cli.main(["check-config"]) == 0
    out = capsys.readouterr().out
    assert "configuration OK" in out
    assert "FW_HOST=192.0.2.1" in out
    assert "config editing in the terminal: off" in out


def test_check_config_fails_without_leaking_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    env(monkeypatch, tmp_path, POLL_SECONDS="1")
    with pytest.raises(SystemExit) as exc:
        cli.main(["check-config"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "POLL_SECONDS" in err


def test_missing_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env(monkeypatch, tmp_path)
    monkeypatch.delenv("FW_HOST")
    with pytest.raises(SystemExit) as exc:
        cli.main(["check-config"])
    assert exc.value.code == 2


def test_web_refuses_when_disabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env(monkeypatch, tmp_path, WEB_ENABLED="false")
    assert cli.main(["web"]) == 2


def test_summary_mentions_web_and_edit(make_cfg) -> None:
    cfg = make_cfg(
        WEB_ENABLED="true", CONFIG_EDIT="on", CONFIG_EDIT_WEB="on", WEB_BIND="127.0.0.1:8084"
    )
    text = "\n".join(startup.summary_lines(cfg))
    assert "config editing in the browser: ON" in text
    assert "no built-in login" in text
    off = "\n".join(startup.summary_lines(make_cfg(WEB_ENABLED="true", CONFIG_EDIT="on")))
    assert "config editing in the browser: off" in off


def test_focus_script_injected() -> None:
    html = cli._with_focus_script("<html><body>x</body></html>")
    assert "xterm-helper-textarea" in html
    assert "100dvh" in html
    assert html.endswith("</body></html>")


def test_healthcheck_deadline_is_below_the_container_timeout() -> None:
    assert cli.HEALTH_DEADLINE < 30
