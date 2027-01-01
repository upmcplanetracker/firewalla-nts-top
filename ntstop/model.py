"""Plain data shapes shared by the backends, the Firewalla client, the checks and the UI."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ntstop.daemon import DAEMONS, NTPD_RS, Daemon

SUPPORTED_API = 1  # the NTS script's `--status --json` "api" this version understands


@dataclass(frozen=True, slots=True)
class SyncStatus:
    """The "Synchronization status" block of the daemon's status."""

    dispersion: float | None = None  # Statime calls it the uncertainty of the offset
    delay: float | None = None
    stratum: int | None = None
    offset: float | None = None  # seconds, of the clock itself (Statime only)

    @property
    def synced(self) -> bool:
        """Stratum 16 (or unknown) means not synchronized."""
        return self.stratum is not None and self.stratum < 16


@dataclass(frozen=True, slots=True)
class Source:
    """One upstream time source."""

    name: str  # as the daemon prints it, e.g. "time.cloudflare.com:4460"
    address: str  # the IP:port it resolved to; empty while Statime has none
    nts: bool
    kind: str = ""  # extra bracket text such as "NTS" or "NTS pool"
    index: int | None = None
    offset: float | None = None  # seconds
    uncertainty: float | None = None
    delay: float | None = None
    poll_s: int | None = None
    missing_polls: int | None = None
    root_dispersion: float | None = None
    root_delay: float | None = None
    cookies: tuple[int, int] | None = None  # (available, total)
    used: bool | None = None  # the daemon steers by it (None: it does not say)

    @property
    def key(self) -> str:
        """Stable identity across polls."""
        return f"{self.name} {self.address}"


@dataclass(frozen=True, slots=True)
class ServerStats:
    """The counters the daemon keeps for one local listen address."""

    address: str
    counters: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NtpStatus:
    """One parsed status of the daemon plus what was measured around it."""

    sync: SyncStatus
    sources: tuple[Source, ...]
    servers: tuple[ServerStats, ...]
    fw_time: float | None = None  # Firewalla's clock (epoch) halfway through the remote command
    local_time: float = 0.0  # this host's clock halfway through the same SSH call
    rtt: float = 0.0  # seconds the whole SSH round trip took
    used_sudo: bool = False
    daemon: Daemon = NTPD_RS

    @property
    def skew(self) -> float | None:
        """Firewalla clock minus this host's clock, seconds.

        Both readings are midpoints of the same call (the remote one inside the local one), so a
        symmetric network cancels out, as in NTP itself. The error is at most half the round trip.
        """
        if self.fw_time is None:
            return None
        return self.fw_time - self.local_time


@dataclass(frozen=True, slots=True)
class EnvConfig:
    """The settings the script accepted from the env file (``config`` in its JSON)."""

    servers: tuple[str, ...] = ()
    pools: tuple[str, ...] = ()
    exempt: tuple[str, ...] = ()
    observation_path: str = ""
    version: str = ""
    deb_url: str = ""
    deb_sha256: str = ""
    verify_resolver: str = ""
    ipv6_prefix: str = ""

    @classmethod
    def from_json(cls, d: dict[str, Any] | None) -> EnvConfig | None:
        """Parse the script's ``config`` object (``None`` stays ``None``)."""
        if not isinstance(d, dict):
            return None

        def entries(key: str) -> tuple[str, ...]:
            raw = d.get(key)
            if not isinstance(raw, list):
                return ()
            return tuple(
                str(x.get("entry", "")) for x in raw if isinstance(x, dict) and x.get("entry")
            )

        def text(key: str) -> str:
            return str(d.get(key) or "")

        return cls(
            servers=entries("servers"),
            pools=entries("pools"),
            exempt=entries("exempt"),
            observation_path=text("observation_path"),
            version=text("version"),
            deb_url=text("deb_url"),
            deb_sha256=text("deb_sha256"),
            verify_resolver=text("verify_resolver"),
            ipv6_prefix=text("ipv6_prefix"),
        )


@dataclass(frozen=True, slots=True)
class Chain:
    """State of one intercept chain."""

    chain: bool = False
    jump: bool = False
    rules: int = 0
    packets: int = 0

    @classmethod
    def from_json(cls, d: Any) -> Chain:
        """Parse one of ``intercept.v4`` / ``intercept.v6``."""
        if not isinstance(d, dict):
            return cls()
        return cls(
            chain=bool(d.get("chain")),
            jump=bool(d.get("jump")),
            rules=_int(d.get("rules")),
            packets=_int(d.get("packets")),
        )


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _obj(v: Any) -> dict[str, Any]:
    """``v`` if it is a JSON object, else an empty dict."""
    return v if isinstance(v, dict) else {}


@dataclass(frozen=True, slots=True)
class LastInstall:
    """The script's record of its last ``--install-env`` (``last_install`` in ``--status``)."""

    started: int = 0
    finished: int = 0
    installed: bool = False
    changed: bool = False
    apply: bool = False
    rc: int = 0
    backup: str = ""

    @classmethod
    def from_json(cls, d: Any) -> LastInstall | None:
        """Parse the object; anything else is ``None``."""
        if not isinstance(d, dict):
            return None
        backup = d.get("backup")
        return cls(
            started=_int(d.get("started")),
            finished=_int(d.get("finished")),
            installed=bool(d.get("installed")),
            changed=bool(d.get("changed")),
            apply=bool(d.get("apply")),
            rc=_int(d.get("rc")),
            backup=backup if isinstance(backup, str) else "",
        )


@dataclass(frozen=True, slots=True)
class SetupStatus:
    """The script's ``--status --json``."""

    api: int = 0
    now: int = 0
    script: str = ""
    script_version: str = ""  # since 2.3.4 of the NTS script
    package_installed: bool = False
    package_version: str = ""
    daemon_kind: str = ""
    daemon_unit: str = ""
    daemon_active: bool = False
    daemon_enabled: bool = False
    daemon_age_s: int = 0
    env_path: str = ""
    env_exists: bool = False
    env_sha256: str | None = None
    env_mtime: int | None = None
    env_valid: bool = False
    env_errors: tuple[str, ...] = ()
    env_warnings: tuple[str, ...] = ()
    config: EnvConfig | None = None
    applied_sha256: str | None = None
    pending: bool | None = None
    v4: Chain = field(default_factory=Chain)
    v6: Chain = field(default_factory=Chain)
    hosts_block: bool = False
    competing_active: tuple[str, ...] = ()
    features: tuple[str, ...] = ()  # optional script extras, e.g. "lock-wait"
    env_legacy: bool = False  # the env file in use is the one Firewalla deletes at reboot
    last_install: LastInstall | None = None

    @property
    def daemon(self) -> Daemon:
        """The daemon the script manages."""
        return DAEMONS.get(self.daemon_kind, NTPD_RS)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> SetupStatus:
        """Parse the document; unknown or missing keys fall back to defaults."""
        pkg: dict[str, Any] = _obj(d.get("package"))
        dm: dict[str, Any] = _obj(d.get("daemon"))
        env: dict[str, Any] = _obj(d.get("env"))
        ap: dict[str, Any] = _obj(d.get("applied"))
        ic: dict[str, Any] = _obj(d.get("intercept"))

        def strs(v: Any) -> tuple[str, ...]:
            return tuple(str(x) for x in v) if isinstance(v, list) else ()

        pending = ap.get("pending")
        return cls(
            api=_int(d.get("api")),
            now=_int(d.get("now")),
            script=str(d.get("script") or ""),
            script_version=str(d.get("script_version") or ""),
            package_installed=bool(pkg.get("installed")),
            package_version=str(pkg.get("version") or ""),
            daemon_kind=str(dm.get("kind") or ""),
            daemon_unit=str(dm.get("unit") or ""),
            daemon_active=bool(dm.get("active")),
            daemon_enabled=bool(dm.get("enabled")),
            daemon_age_s=_int(dm.get("age_s")),
            env_path=str(env.get("path") or ""),
            env_exists=bool(env.get("exists")),
            env_sha256=env.get("sha256") if isinstance(env.get("sha256"), str) else None,
            env_mtime=_int(env["mtime"]) if env.get("mtime") is not None else None,
            env_valid=bool(env.get("valid")),
            env_errors=strs(env.get("errors")),
            env_warnings=strs(env.get("warnings")),
            config=EnvConfig.from_json(env.get("config")),
            applied_sha256=ap.get("env_sha256") if isinstance(ap.get("env_sha256"), str) else None,
            pending=pending if isinstance(pending, bool) else None,
            v4=Chain.from_json(ic.get("v4")),
            v6=Chain.from_json(ic.get("v6")),
            hosts_block=bool(d.get("hosts_block")),
            competing_active=strs(d.get("competing_active")),
            features=strs(d.get("features")),
            env_legacy=env.get("legacy") is True,
            last_install=LastInstall.from_json(d.get("last_install")),
        )


@dataclass(frozen=True, slots=True)
class Validation:
    """The script's ``--validate --json``."""

    ok: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    config: EnvConfig | None = None


@dataclass(frozen=True, slots=True)
class EnvFile:
    """The live env file as read from the Firewalla (``exists`` False: none yet, hash ``none``)."""

    text: str
    sha256: str
    path: str
    exists: bool = True
    daemon: Daemon = NTPD_RS  # whose file it is


@dataclass(frozen=True, slots=True)
class Backup:
    """A ``<env file>.bak-*`` file next to the env file."""

    name: str
    path: str
    mtime: int  # of the content: ``cp -p`` keeps the old file's time
    size: int

    @property
    def stamp(self) -> str:
        """When the backup was made, (name, Firewalla local time): ``YYYY-MM-DD HH:MM:SS``."""
        m = re.search(r"bak-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", self.name)
        return f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]}:{m[6]}" if m else ""

    @property
    def order(self) -> tuple[str, int]:
        """Sort key: creation stamp, then the ``-PID`` suffix of a same-second backup."""
        m = re.search(r"bak-(\d{8}-\d{6})(?:-(\d+))?$", self.name)
        return (m[1], int(m[2] or 0)) if m else ("", 0)


@dataclass(frozen=True, slots=True)
class CheckRow:
    """One line of the Check screen."""

    key: str
    title: str
    level: str  # pass | warn | fail | info
    detail: str = ""
    hint: str = ""
