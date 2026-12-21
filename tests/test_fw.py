from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from ntstop import envfile
from ntstop.fw import FwError, ScriptTooOld, _epoch, validation_mismatch
from ntstop.model import Validation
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


# ---------------------------------------------------------------- boundary hardening


def _sha_stub(fake_fw: FakeFw) -> None:
    """A sha256sum that lies while FAKE_DIR/bad-sha exists (a stage copy cut short)."""
    real = shutil.which("sha256sum")
    stub = fake_fw.dir.parent / "bin" / "sha256sum"
    stub.write_text(
        f'#!/bin/sh\n[ -f "$FAKE_DIR/bad-sha" ] && {{ echo "{"0" * 64}  -"; exit 0; }}\n'
        f'exec {real} "$@"\n'
    )
    stub.chmod(0o755)


def _stages(fake_fw: FakeFw) -> list[Path]:
    return [p for p in fake_fw.env_path.parent.iterdir() if ".ntstop-stage" in p.name]


def test_connection_failures_are_fw_errors(fake_fw: FakeFw) -> None:
    fake_fw.fw.remote.prefix = ["/nonexistent/ssh"]
    for call in (
        lambda: fake_fw.fw.ntp_status(force=True),
        fake_fw.fw.setup_status,
        fake_fw.fw.read_env,
        fake_fw.fw.backups,
        lambda: fake_fw.fw.validate("x\n"),
        lambda: fake_fw.fw.verify_sources(lambda *_: None),
    ):
        with pytest.raises(FwError) as info:
            call()
        assert info.value.kind == "exec"


def test_install_connection_failure_is_reported_not_raised(fake_fw: FakeFw) -> None:
    fake_fw.fw.remote.prefix = ["/nonexistent/ssh"]
    res = fake_fw.fw.install("x\n", "0" * 64, apply=False, emit=lambda *_: None)
    assert res.lost
    assert not res.installed


def test_interrupted_install_still_finishes_on_the_firewalla(fake_fw: FakeFw) -> None:
    """Stopping the watch (tab closed, container restart, timeout) must not kill the script."""
    (fake_fw.dir / "install-delay").write_text("2")
    object.__setattr__(fake_fw.cfg, "apply_timeout", 1)
    old = fake_fw.fw.read_env()
    new_text = old.text + "# finished without us\n"
    res = fake_fw.fw.install(new_text, old.sha256, apply=True, emit=lambda *_: None)
    assert res.lost
    assert "may still be running" in res.error
    for _ in range(80):
        if fake_fw.env_path.read_text() == new_text and not _stages(fake_fw):
            break
        time.sleep(0.1)
    assert fake_fw.env_path.read_text() == new_text
    assert _stages(fake_fw) == []  # the detached run cleaned up after itself


def test_install_refuses_a_stage_that_does_not_match(fake_fw: FakeFw) -> None:
    _sha_stub(fake_fw)
    (fake_fw.dir / "bad-sha").write_text("")
    old = fake_fw.fw.read_env()
    res = fake_fw.fw.install(old.text + "#x\n", old.sha256, apply=True, emit=lambda *_: None)
    assert not res.installed
    assert res.rc == 98
    assert "does not match" in res.error
    assert fake_fw.env_path.read_text() == old.text
    assert _stages(fake_fw) == []
    assert not any(c.startswith("install") for c in fake_fw.calls())  # script never ran
    with pytest.raises(FwError, match="does not match"):
        fake_fw.fw.validate(old.text)
    assert _stages(fake_fw) == []


def test_install_keeps_stdout_and_stderr_apart(fake_fw: FakeFw) -> None:
    old = fake_fw.fw.read_env()
    lines: list[tuple[str, bool]] = []
    fake_fw.fw.install(old.text + "#o\n", old.sha256, apply=True, emit=lambda *a: lines.append(a))
    assert ("[x] Configuration applied.", True) in lines
    assert any(ln.startswith('{"api":1,"installed":true') and not err for ln, err in lines)
    assert not any(ln.startswith("##E") for ln, _ in lines)


def test_stale_stage_files_are_swept(fake_fw: FakeFw) -> None:
    stale = fake_fw.env_path.parent / ".ntstop-stage.deadbeef0000"
    stale.write_text("old")
    os.utime(stale, (time.time() - 7200, time.time() - 7200))
    fake_fw.fw.validate(fake_fw.fw.read_env().text)
    assert not stale.exists()


def test_validation_mismatch_catches_what_the_editor_cannot_see(fake_fw: FakeFw) -> None:
    text = fake_fw.fw.read_env().text
    assert validation_mismatch(text, fake_fw.fw.validate(text)) == []
    sneaky = text + "eval 'NTPD_RS_NTS_'\"SERVERS=(evil.example.org)\"\n"
    problems = validation_mismatch(sneaky, fake_fw.fw.validate(sneaky))
    assert problems
    assert "evil.example.org" in problems[0]
    assert validation_mismatch(text, Validation(ok=True, config=None))


def test_skew_is_not_skewed_by_the_cache(fake_fw: FakeFw) -> None:
    first = fake_fw.fw.ntp_status()
    time.sleep(1.2)
    again = fake_fw.fw.ntp_status()  # served from the shared cache
    assert again.fw_time == first.fw_time
    assert first.skew is not None
    assert again.skew is not None
    assert abs(first.skew) < 0.5
    assert abs(again.skew - first.skew) < 0.01  # was off by the cache age before


def test_cache_freshness_ignores_wall_clock_and_bad_entries(fake_fw: FakeFw) -> None:
    fake_fw.fw.ntp_status()
    path = fake_fw.cfg.run_dir / "ntp-status.json"
    entry = json.loads(path.read_text())
    # A wall-clock step does not matter: mtime far in the future is still read by monotonic age.
    os.utime(path, (time.time() + 3600, time.time() + 3600))
    assert fake_fw.fw._read_cache() is not None
    for mono in (time.monotonic() + 60, time.monotonic() - 60):  # from the future / too old
        path.write_text(json.dumps({**entry, "mono": mono}))
        assert fake_fw.fw._read_cache() is None
    path.write_text(json.dumps({**entry, "v": 1}))
    assert fake_fw.fw._read_cache() is None
    path.write_text("{not json")
    assert fake_fw.fw._read_cache() is None


def test_output_noise_from_a_login_script_is_tolerated(fake_fw: FakeFw) -> None:
    fake_fw.fw.remote.prefix = ["bash", "-c", 'echo "Welcome to Firewalla"; eval "$1"', "_"]
    st = fake_fw.fw.ntp_status(force=True)
    assert st.fw_time is not None
    assert abs(st.fw_time - time.time()) < 5
    assert fake_fw.fw.setup_status().api == 1


def test_epoch_parsing() -> None:
    assert _epoch("1797794607.250000000") == pytest.approx(1797794607.25)
    assert _epoch("1797794607.N") == 1797794607  # date without %N support
    assert _epoch("banner") is None


def test_read_env_refuses_an_oversized_file(fake_fw: FakeFw) -> None:
    fake_fw.env_path.write_text("#" * (300 * 1024))
    with pytest.raises(FwError, match="unexpectedly large"):
        fake_fw.fw.read_env()
