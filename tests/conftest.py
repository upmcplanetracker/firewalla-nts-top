"""Shared fixtures: a fake Firewalla made of local stubs (ntp-ctl or statime, sudo, the NTS script)."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from ntstop import config, history
from ntstop.config import Config
from ntstop.daemon import NTPD_RS, STATIME, Daemon
from ntstop.fw import Firewalla
from ntstop.remote import Remote

FIXTURES = Path(__file__).parent / "fixtures"

NTS_STUB = r"""#!/bin/bash
# Stand-in for install_and_enforce_ntpd-rs.sh and install_and_enforce_statime.sh: same flags, canned answers, real compare-and-swap.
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
        p=NTPD_RS_; case "$2" in *statime*) p=STATIME_ ;; esac
        declare -n a="${p}NTS_SERVERS" b="${p}NTS_POOLS" c="${p}INTERCEPT_EXEMPT"
        printf "{\"servers\":%s,\"pools\":%s,\"exempt\":%s}" "$(j "${a[@]}")" \
          "$(j "${b[@]}")" "$(j "${c[@]}")"' _ "$env" "$0")"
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


# Statime has one command for each part of the status; the fixture holds all three.
STATIME_STUB = r"""#!/bin/sh
[ -f "$FAKE_DIR/ntp-fail" ] && { echo "Could not open observe socket at /run/statime/observe"; exit 1; }
part() { sed -n "/^##$1/,/^##/{/^##/!p}" "$FAKE_DIR/statime.txt"; }
case "$*" in
  "status --json --config /etc/statime/statime.toml") part STATUS ;;
  "source list --json --config /etc/statime/statime.toml") part SOURCES ;;
  "server list --config /etc/statime/statime.toml") part SERVERS ;;
  status) sed -n "1,/^NTP Stratum/p" "$FAKE_DIR/statime-plain.txt" ;;
  "source list") sed -n "/^Sources/,\$p" "$FAKE_DIR/statime-plain.txt" ;;
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
"""

# Runs a command as sshd would, with /home/pi moved into the test's directory.
SHELL_STUB = r"""#!/bin/bash
exec bash -c "${1//\/home\/pi/$FAKE_DIR/pi}"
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
        self.env_path = Path(cfg.nts_env_file)  # empty for DropIn, which sets it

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


class DropIn(FakeFw):
    """A Firewalla with the standard paths, which nts-top is given no setting for."""

    def __init__(self, tmp: Path, cfg: Config, fw: Firewalla) -> None:
        super().__init__(tmp, cfg, fw)
        self.home = self.dir / "pi/.firewalla/config"
        self.bin = tmp / "bin"

    def run(self, daemon: Daemon) -> None:
        """Make ``daemon`` the one that runs, as its installer script leaves the box."""
        statime = daemon is STATIME
        hook, old = self.home / "post_main.d", NTPD_RS if statime else STATIME
        hook.mkdir(parents=True, exist_ok=True)
        if (hook / old.script_name).exists():
            (hook / old.script_name).rename(hook / f"{old.script_name}.disabled")
        for name in ("ntp-ctl", "statime"):
            (self.bin / name).unlink(missing_ok=True)
        _exe(hook / daemon.script_name, NTS_STUB)
        _exe(
            self.bin / ("statime" if statime else "ntp-ctl"),
            STATIME_STUB if statime else NTPCTL_STUB,
        )
        self.env_path = self.home / daemon.env_name
        if not self.env_path.exists():
            self.env_path.write_text((FIXTURES / daemon.env_name).read_text())
        os.environ["FAKE_ENV"] = str(self.env_path)  # restored by monkeypatch, which set it first
        name = "setup-status-statime.json" if statime else "setup-status.json"
        self.set_status(json.loads((FIXTURES / name).read_text()))


@pytest.fixture
def drop_in(
    fake_fw: FakeFw,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_cfg: Callable[..., Config],
) -> DropIn:
    """ntpd-rs runs; :meth:`DropIn.run` switches over."""
    _exe(tmp_path / "shell", SHELL_STUB)
    for name in ("statime-healthy.txt", "statime-plain.txt"):
        target = "statime.txt" if "healthy" in name else name
        (fake_fw.dir / target).write_text((FIXTURES / name).read_text())
    monkeypatch.setenv("FAKE_ENV", "")
    cfg = make_cfg(CONFIG_EDIT="on", UPDATE_CHECK="off")
    object.__setattr__(cfg, "run_dir", tmp_path / "run")
    fw = Firewalla(cfg, Remote(cfg, prefix=[str(tmp_path / "shell")]))
    box = DropIn(tmp_path, cfg, fw)
    box.run(NTPD_RS)
    return box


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
