"""Shared fixtures: a fake Firewalla made of local stubs (ntp-ctl, sudo and the NTS script)."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from ntstop import config, history
from ntstop.config import Config
from ntstop.fw import Firewalla
from ntstop.remote import Remote

FIXTURES = Path(__file__).parent / "fixtures"

NTS_STUB = r"""#!/bin/bash
# Stand-in for install_and_enforce_ntpd-rs.sh: same flags, canned answers, real compare-and-swap.
set -u
ARGS="$*"
mode=""; env=""; src=""; sha=""; apply=0
while [ $# -gt 0 ]; do
  case "$1" in
    --status) mode=status ;;
    --validate) mode=validate ;;
    --install-env) mode=install; src="$2"; shift ;;
    --verify-sources) mode=verify ;;
    --env) env="$2"; shift ;;
    --expect-sha) sha="$2"; shift ;;
    --apply) apply=1 ;;
    --lock-wait) shift ;;
    --json) ;;
    *) echo "[x] ERROR: Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done
echo "$mode $ARGS" >> "$FAKE_DIR/calls"
case "$mode" in
  status) cat "$FAKE_DIR/status.json" ;;
  validate)
    if grep -q BADVALUE "$env"; then
      echo '{"api":1,"ok":false,"errors":["Malformed entry"],"warnings":["w1"],"config":null}'
    else
      cfg="$(bash -c 'source "$1" >/dev/null 2>&1
        j() { local s="" e; for e in "$@"; do s+="${s:+,}{\"entry\":\"$e\"}"; done; printf "[%s]" "$s"; }
        printf "{\"servers\":%s,\"pools\":%s,\"exempt\":%s}" "$(j "${NTPD_RS_NTS_SERVERS[@]}")" \
          "$(j "${NTPD_RS_NTS_POOLS[@]}")" "$(j "${NTPD_RS_INTERCEPT_EXEMPT[@]}")"' _ "$env")"
      echo "{\"api\":1,\"ok\":true,\"errors\":[],\"warnings\":[],\"config\":$cfg}"
    fi ;;
  install)
    [ -f "$FAKE_DIR/install-delay" ] && sleep "$(cat "$FAKE_DIR/install-delay")"
    live="$FAKE_ENV"; cur=none
    [ -f "$live" ] && cur="$(sha256sum < "$live" | cut -d' ' -f1)"
    if [ "$cur" != "$sha" ]; then echo "[x] ERROR: changed since it was read" >&2; exit 1; fi
    if grep -q BADVALUE "$src"; then echo "[x] ERROR: not valid" >&2; exit 1; fi
    backup=null
    if [ -f "$live" ]; then backup="$live.bak-20261220-120000-$(date +%s%N | tail -c 8)"; cp -p "$live" "$backup"; backup="\"$backup\""; fi
    cp "$src" "$live"
    echo "{\"api\":1,\"installed\":true,\"changed\":true,\"backup\":$backup}"
    if [ "$apply" -eq 1 ]; then
      echo "[x] Applying" >&2
      [ -f "$FAKE_DIR/apply-fails" ] && { echo "[x] ERROR: ntpd-rs failed to start" >&2; exit 1; }
      echo "[x] Configuration applied." >&2
    fi ;;
  verify) echo "  OK     time.cloudflare.com 162.159.200.1"; echo "1 of 1 sources need attention"; exit 3 ;;
  *) echo "no mode" >&2; exit 1 ;;
esac
"""

SUDO_STUB = """#!/bin/sh
[ "$1" = "-n" ] && shift
VIA_SUDO=1 exec "$@"
"""

NTPCTL_STUB = """#!/bin/sh
if [ -n "${NTP_NEEDS_SUDO:-}" ] && [ -z "${VIA_SUDO:-}" ]; then
  echo "Error: Permission denied (os error 13)"; exit 1
fi
[ -f "$FAKE_DIR/ntp-fail" ] && { echo "Error: daemon not running"; exit 1; }
cat "$FAKE_DIR/ntp.txt"
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture(autouse=True)
def recorders(monkeypatch: pytest.MonkeyPatch) -> list[history.Recorder]:
    """No recorder thread of ``ntstop web`` outlives its test; the ones it started are listed."""
    started: list[history.Recorder] = []

    def start(self: history.Recorder) -> None:
        started.append(self)

    monkeypatch.setattr(history.Recorder, "start", start)
    return started


class FakeFw:
    """The fake Firewalla's state directory plus a ready :class:`Firewalla` client."""

    def __init__(self, tmp: Path, cfg: Config, fw: Firewalla) -> None:
        self.dir = tmp / "fake"
        self.cfg = cfg
        self.fw = fw
        self.env_path = Path(cfg.nts_env_file)

    def set_ntp(self, name: str) -> None:
        (self.dir / "ntp.txt").write_text((FIXTURES / name).read_text())

    def set_status(self, doc: dict[str, object]) -> None:
        (self.dir / "status.json").write_text(json.dumps(doc))

    def calls(self) -> list[str]:
        p = self.dir / "calls"
        return p.read_text().splitlines() if p.exists() else []


@pytest.fixture
def fake_fw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeFw:
    fake = tmp_path / "fake"
    binp = tmp_path / "bin"
    cfgdir = tmp_path / "fwconfig"
    for d in (fake, binp, cfgdir):
        d.mkdir()
    _exe(binp / "sudo", SUDO_STUB)
    _exe(binp / "ntp-ctl", NTPCTL_STUB)
    script = tmp_path / "nts.sh"
    _exe(script, NTS_STUB)
    env_path = cfgdir / "ntpd-rs.env"
    env_path.write_text((FIXTURES / "ntpd-rs.env").read_text())
    (fake / "ntp.txt").write_text((FIXTURES / "ntp-ctl-healthy.txt").read_text())
    (fake / "status.json").write_text((FIXTURES / "setup-status.json").read_text())
    key = tmp_path / "key"
    known = tmp_path / "known"
    key.write_text("k")
    known.write_text("h")
    monkeypatch.setenv("PATH", f"{binp}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DIR", str(fake))
    monkeypatch.setenv("FAKE_ENV", str(env_path))
    env = {
        "FW_HOST": "192.0.2.1",
        "FW_SSH_KEY": str(key),
        "FW_KNOWN_HOSTS": str(known),
        "NTS_SCRIPT": str(script),
        "NTS_ENV_FILE": str(env_path),
        "NTP_CTL_CONFIG": str(tmp_path / "ntp.toml"),
        "TZ": "UTC",
        "CONFIG_EDIT": "on",
        "UPDATE_CHECK": "on",
    }
    cfg = config.load(env)
    object.__setattr__(cfg, "run_dir", tmp_path / "run")
    fw = Firewalla(cfg, Remote(cfg, prefix=["bash", "-c"]))
    return FakeFw(tmp_path, cfg, fw)


@pytest.fixture
def make_cfg(tmp_path: Path) -> Callable[..., Config]:
    key = tmp_path / "key"
    known = tmp_path / "known"
    key.write_text("k")
    known.write_text("h")

    def make(**extra: str) -> Config:
        env = {
            "FW_HOST": "192.0.2.1",
            "FW_SSH_KEY": str(key),
            "FW_KNOWN_HOSTS": str(known),
            **extra,
        }
        return config.load(env)

    return make
