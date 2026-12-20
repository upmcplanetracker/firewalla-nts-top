from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from ntstop import envfile
from ntstop.fw import FwError, ScriptTooOld
from ntstop.remote import RemoteError
from tests.conftest import FakeFw


def test_ntp_status(fake_fw: FakeFw) -> None:
    st = fake_fw.fw.ntp_status(force=True)
    assert st.sync.stratum == 2
    assert len(st.sources) == 3
    assert st.fw_time is not None
    assert abs(st.fw_time - time.time()) < 5
    assert st.skew is not None
    assert abs(st.skew) < 5
    assert not st.used_sudo


def test_ntp_status_is_cached_between_pages(fake_fw: FakeFw) -> None:
    fake_fw.fw.ntp_status(force=True)
    fake_fw.set_ntp("ntp-ctl-unsynced.txt")
    assert fake_fw.fw.ntp_status().sync.stratum == 2  # served from the shared cache
    assert fake_fw.fw.ntp_status(force=True).sync.stratum == 16


def test_ntp_status_falls_back_to_sudo(fake_fw: FakeFw, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NTP_NEEDS_SUDO", "1")
    st = fake_fw.fw.ntp_status(force=True)
    assert st.used_sudo
    assert st.sync.stratum == 2


def test_ntp_status_errors(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "ntp-fail").write_text("")
    with pytest.raises(FwError) as exc:
        fake_fw.fw.ntp_status(force=True)
    assert exc.value.kind == "parse"


def test_setup_status(fake_fw: FakeFw) -> None:
    st = fake_fw.fw.setup_status()
    assert st.api == 1
    assert st.env_valid
    assert st.config is not None
    assert st.config.servers[0] == "time.cloudflare.com:162.159.200.1"
    assert st.config.ipv6_prefix == "auto"
    assert st.pending is None
    assert fake_fw.calls()[-1] == "status --status --json"


def test_setup_status_too_old(fake_fw: FakeFw) -> None:
    script = Path(fake_fw.cfg.nts_script)
    script.write_text('#!/bin/bash\necho "ERROR: Unknown option: $1" >&2\nexit 1\n')
    with pytest.raises(ScriptTooOld):
        fake_fw.fw.setup_status()


def test_setup_status_newer_api(fake_fw: FakeFw) -> None:
    doc = json.loads((fake_fw.dir / "status.json").read_text())
    doc["api"] = 9
    fake_fw.set_status(doc)
    with pytest.raises(ScriptTooOld) as exc:
        fake_fw.fw.setup_status()
    assert exc.value.kind == "too_new"


def test_setup_status_unknown_daemon(fake_fw: FakeFw) -> None:
    doc = json.loads((fake_fw.dir / "status.json").read_text())
    doc["daemon"]["kind"] = "statime"
    fake_fw.set_status(doc)
    with pytest.raises(FwError) as exc:
        fake_fw.fw.setup_status()
    assert exc.value.kind == "backend"


def test_setup_status_garbage(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "status.json").write_text("not json")
    with pytest.raises(FwError):
        fake_fw.fw.setup_status()


def test_read_env_and_hash(fake_fw: FakeFw) -> None:
    env = fake_fw.fw.read_env()
    assert env.sha256 == envfile.sha256(env.text)
    assert env.text == fake_fw.env_path.read_text()


def test_read_env_non_utf8_hash_matches(fake_fw: FakeFw) -> None:
    fake_fw.env_path.write_bytes(b'NTPD_RS_VERSION="1.9.0" # caf\xe9\n')
    env = fake_fw.fw.read_env()
    assert env.sha256 == hashlib.sha256(fake_fw.env_path.read_bytes()).hexdigest()


def test_validate(fake_fw: FakeFw) -> None:
    ok = fake_fw.fw.validate('NTPD_RS_NTS_SERVERS=(\n  "a.example.org"\n)\n')
    assert ok.ok
    assert ok.config is not None
    bad = fake_fw.fw.validate("BADVALUE\n")
    assert not bad.ok
    assert bad.errors == ("Malformed entry",)
    assert bad.warnings == ("w1",)
    left = [p for p in fake_fw.env_path.parent.iterdir() if ".ntstop-stage" in p.name]
    assert left == []  # the stage file is always removed


def test_validate_removes_stage_even_on_failure(fake_fw: FakeFw) -> None:
    Path(fake_fw.cfg.nts_script).write_text("#!/bin/bash\nexit 1\n")
    with pytest.raises(FwError):
        fake_fw.fw.validate("x\n")
    assert [p for p in fake_fw.env_path.parent.iterdir() if ".ntstop-stage" in p.name] == []


def test_install(fake_fw: FakeFw) -> None:
    old = fake_fw.fw.read_env()
    new_text = old.text + "# edited\n"
    lines: list[tuple[str, bool]] = []
    res = fake_fw.fw.install(
        new_text, old.sha256, apply=True, emit=lambda ln, err: lines.append((ln, err))
    )
    assert res.installed
    assert res.changed
    assert res.apply_ok
    assert res.rc == 0
    assert res.backup is not None
    assert Path(res.backup).read_text() == old.text
    assert fake_fw.env_path.read_text() == new_text
    assert any("Configuration applied" in ln for ln, _ in lines)
    assert any(ln.startswith("{") and not err for ln, err in lines)
    assert [p for p in fake_fw.env_path.parent.iterdir() if ".ntstop-stage" in p.name] == []
    assert "--apply" in fake_fw.calls()[-1]


def test_install_stale_sha_changes_nothing(fake_fw: FakeFw) -> None:
    before = fake_fw.env_path.read_text()
    res = fake_fw.fw.install("new\n", "0" * 64, apply=False, emit=lambda *_: None)
    assert not res.installed
    assert res.rc != 0
    assert fake_fw.env_path.read_text() == before


def test_install_apply_failure_is_reported(fake_fw: FakeFw) -> None:
    (fake_fw.dir / "apply-fails").write_text("")
    old = fake_fw.fw.read_env()
    res = fake_fw.fw.install(old.text + "#x\n", old.sha256, apply=True, emit=lambda *_: None)
    assert res.installed
    assert not res.apply_ok
    assert res.rc == 1


def test_install_without_apply(fake_fw: FakeFw) -> None:
    old = fake_fw.fw.read_env()
    res = fake_fw.fw.install(old.text + "#y\n", old.sha256, apply=False, emit=lambda *_: None)
    assert res.installed
    assert res.apply_ok
    assert "--apply" not in fake_fw.calls()[-1]


def test_restore_from_backup_path(fake_fw: FakeFw) -> None:
    old = fake_fw.fw.read_env()
    res = fake_fw.fw.install(old.text + "#z\n", old.sha256, apply=False, emit=lambda *_: None)
    assert res.backup is not None
    now = fake_fw.fw.read_env()
    back = fake_fw.fw.install(
        "", now.sha256, apply=False, emit=lambda *_: None, install_path=res.backup
    )
    assert back.installed
    assert fake_fw.env_path.read_text() == old.text


def test_backups_listing(fake_fw: FakeFw) -> None:
    d = fake_fw.env_path.parent
    for name in ("ntpd-rs.env.bak-20261201-010101", "ntpd-rs.env.bak-20261202-020202-77"):
        (d / name).write_text("x")
    (d / "ntpd-rs.env.bak-evil;rm").write_text("x")
    os.utime(d / "ntpd-rs.env.bak-20261201-010101", (1, 1))
    names = [b.name for b in fake_fw.fw.backups()]
    assert names == ["ntpd-rs.env.bak-20261202-020202-77", "ntpd-rs.env.bak-20261201-010101"]


def test_verify_sources_streams_and_returns_code(fake_fw: FakeFw) -> None:
    out: list[str] = []
    rc = fake_fw.fw.verify_sources(lambda ln, err: out.append(ln))
    assert rc == 3
    assert any("time.cloudflare.com" in ln for ln in out)


def test_unreachable_host_raises_remote_error(fake_fw: FakeFw) -> None:
    fake_fw.fw.remote.prefix = ["bash", "-c", "exit 255 #"]
    # a plain (non-ssh) prefix never maps 255 to a connection error
    with pytest.raises((FwError, RemoteError)):
        fake_fw.fw.setup_status()
