"""Environment-driven configuration.

Every setting comes from the environment. Any variable may instead be supplied as
``<NAME>_FILE`` pointing at a file whose (stripped) contents are the value. Validation is strict
and happens once at startup; failures raise :class:`ConfigError` listing every problem, and
values are never echoed.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ntstop.daemon import AUTO, DAEMONS, Daemon

DEFAULT_WEB_BIND = "localhost:8084"

_SAFE_REMOTE_PATH = re.compile(r"^(auto|/[A-Za-z0-9._/-]+)$")
_SAFE_HOST = re.compile(r"^[A-Za-z0-9.:-]+$")
_SAFE_USER = re.compile(r"^[a-z_][a-z0-9_-]*$")
_SAFE_LABEL = re.compile(r"^[A-Za-z0-9 ._'()-]{0,32}$")
_SECRET_NAME = re.compile(r"PASS|SECRET|TOKEN", re.IGNORECASE)
# URLs whose path is a credential (an ntfy topic, a webhook key): only the server is shown.
_SECRET_PATH = frozenset({"NOTIFY_URL"})
_SAFE_URL = re.compile(r"(https?://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~/-]*)?)?")
_SAFE_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{0,512}")
TRUE_WORDS = frozenset({"1", "true", "yes", "y", "on", "enable", "enabled"})
FALSE_WORDS = frozenset({"0", "false", "no", "n", "off", "disable", "disabled"})
_BOOL_HINT = "must be on or off (also true/false, yes/no, 1/0, enable/disable)"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# Variables with these prefixes are this program's; one it does not read is probably a typo.
OWN_PREFIXES = (
    "FW_", "NTS_", "NTP_", "POLL_", "SETUP_", "OFFSET_", "CONFIG_", "APPLY_", "ENV_",
    "WEB_", "LAN_", "SSH_", "LOCK_", "LOG_", "HEALTH_", "NOTIFY_", "HISTORY_", "UPDATE_",
)  # fmt: skip
# Set by the image or the launcher, not by the user.
INTERNAL_VARS = frozenset({"NTSTOP_BUILD_REF", "NTSTOP_BUILD_SHA", "NTSTOP_WEB"})


_LAN_ENTRY = re.compile(
    r"(?P<label>[A-Za-z0-9._-]{1,32})=(?P<user>[a-z_][a-z0-9_-]*)"
    r"@(?P<host>\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+)(?::(?P<port>\d{1,5}))?"
)
_SAFE_CMD = re.compile(r"[A-Za-z0-9._/-]+")
_WEB_NAME = re.compile(r"(\*\.)?[a-z0-9_-]+(\.[a-z0-9_-]+)*")


class ConfigError(Exception):
    """The environment does not describe a valid configuration."""


@dataclass(frozen=True)
class LanHost:
    """One other computer whose time status can be pulled (read-only)."""

    label: str
    user: str
    host: str
    port: int = 22


@dataclass(frozen=True)
class Config:
    """Validated, immutable runtime configuration."""

    tz: ZoneInfo
    tz_name: str
    # Firewalla / SSH
    fw_host: str
    fw_port: int
    fw_user: str
    fw_name: str
    fw_ssh_key: Path
    fw_known_hosts: Path
    ssh_connect_timeout: int
    # What runs on the Firewalla. An empty path: the one of the daemon found there
    nts_daemon: str  # "auto" or a kind of ntstop.daemon
    nts_script: str
    nts_env_file: str
    ntp_ctl_config: str
    # Polling
    poll_seconds: int
    setup_poll_minutes: int
    offset_warn_ms: float
    # Editing
    config_edit: bool
    config_edit_web: bool
    apply_timeout: int
    env_backups_shown: int
    # Web
    web_enabled: bool
    web_bind: str
    web_hosts: tuple[str, ...]
    web_port: int
    web_public_url: str
    web_allowed_hosts: tuple[str, ...]
    web_max_sessions: int
    # Alerts (off without a URL)
    notify_url: str = field(default="", repr=False)  # the path is the topic: a secret
    notify_kind: str = "ntfy"
    notify_token: str = field(default="", repr=False)
    notify_after_minutes: int = 15
    notify_cooldown_hours: int = 6
    # Other LAN computers (read-only status pulls, the Hosts view)
    lan_hosts: tuple[LanHost, ...] = ()
    lan_ssh_key: Path = Path("/run/secrets/lan_ssh_key")
    lan_known_hosts: Path = Path("/run/secrets/lan_known_hosts")
    lan_ntp_ctl: str = ""  # empty: whichever of ntp-ctl and statime is there
    # Misc
    history_minutes: int = 5  # between two points of the 24-hour graph; 0 = off
    update_check: bool = True  # ask GitHub for the newest release of the NTS script
    lock_wait: int = 60  # seconds the NTS script may wait for its lock on a save
    web_status_json: bool = True
    unknown_vars: tuple[str, ...] = ()  # names with our prefixes that nothing reads (typos)
    log_level: str = "INFO"
    run_dir: Path = field(default=Path("/tmp/ntstop"))  # noqa: S108 - tmpfs in container
    # (name, shown value, "set" | "default" | "file") per variable read; startup summary only
    settings: tuple[tuple[str, str, str], ...] = field(default=(), repr=False, compare=False)

    def edit_allowed(self, surface: str) -> bool:
        """Whether config editing is on for ``surface`` (``"tui"`` or ``"web"``)."""
        return self.config_edit and (surface != "web" or self.config_edit_web)

    def script_for(self, daemon: Daemon) -> str:
        """Path of the daemon's NTS script on the Firewalla."""
        return self.nts_script or daemon.script

    def env_file_for(self, daemon: Daemon) -> str:
        """Path of the env file the daemon's script reads."""
        return self.nts_env_file or daemon.env_file

    def ctl_config_for(self, daemon: Daemon) -> str:
        """Path of the configuration its control program is pointed at."""
        return self.ntp_ctl_config or daemon.ctl_config


def server_of(url: str) -> str:
    """``https://ntfy.sh`` of ``https://ntfy.sh/topic`` (``""`` when it is not a URL)."""
    m = re.match(r"https?://[^/]+", url)
    return m[0] if m else ""


class _Env:
    """Reads raw values, honouring ``*_FILE`` indirection, and collects errors."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = env
        self.errors: list[str] = []
        self.seen: dict[str, tuple[str, str]] = {}
        self._from_file: set[str] = set()

    @property
    def env(self) -> Mapping[str, str]:
        """The environment being read."""
        return self._env

    def note(self, name: str, value: object, was_set: bool) -> None:
        """Record the effective value of ``name`` for the startup summary (secrets masked)."""
        if name in self._from_file:
            self.seen[name] = ("(read from file)", "file")
        else:
            shown = "***" if _SECRET_NAME.search(name) and value else str(value)
            if name in _SECRET_PATH and shown:
                shown = f"{server_of(shown)}/***"
            self.seen[name] = (shown, "set" if was_set else "default")

    def raw(self, name: str) -> str | None:
        file_var = f"{name}_FILE"
        if self._env.get(file_var):
            self._from_file.add(name)
            try:
                return Path(self._env[file_var]).read_text(encoding="utf-8").strip()
            except OSError as exc:
                self.errors.append(f"{file_var}: cannot read file ({exc.strerror})")
                return None
            except UnicodeDecodeError:
                self.errors.append(f"{file_var}: file is not UTF-8 text")
                return None
        value = self._env.get(name)
        return value.strip() if value is not None else None

    def str_(
        self,
        name: str,
        default: str | None = None,
        pattern: re.Pattern[str] | None = None,
        choices: tuple[str, ...] | None = None,
    ) -> str:
        value = self.raw(name)
        if value is None or value == "":
            if default is None:
                self.errors.append(f"{name}: required")
                return ""
            value = default
            self.note(name, value, False)
        else:
            self.note(name, value, True)
        if pattern is not None and not pattern.fullmatch(value):
            self.errors.append(f"{name}: invalid format")
        if choices is not None and value not in choices:
            self.errors.append(f"{name}: must be one of {', '.join(choices)}")
        return value

    def int_(self, name: str, default: int, lo: int, hi: int) -> int:
        value = self.raw(name)
        if value is None or value == "":
            self.note(name, default, False)
            return default
        self.note(name, value, True)
        try:
            parsed = int(value)
        except ValueError:
            self.errors.append(f"{name}: must be an integer")
            return default
        if not lo <= parsed <= hi:
            self.errors.append(f"{name}: must be between {lo} and {hi}")
        return parsed

    def float_(self, name: str, default: float, lo: float, hi: float) -> float:
        value = self.raw(name)
        if value is None or value == "":
            self.note(name, default, False)
            return default
        self.note(name, value, True)
        try:
            parsed = float(value)
        except ValueError:
            self.errors.append(f"{name}: must be a number")
            return default
        if not lo <= parsed <= hi:
            self.errors.append(f"{name}: must be between {lo} and {hi}")
        return parsed

    def bool_(self, name: str, default: bool) -> bool:
        value = self.raw(name)
        if value is None or value == "":
            self.note(name, str(default).lower(), False)
            return default
        self.note(name, value, True)
        lowered = value.lower()
        if lowered in TRUE_WORDS:
            return True
        if lowered in FALSE_WORDS:
            return False
        self.errors.append(f"{name}: {_BOOL_HINT}")
        return default

    def readable_file(self, name: str, default: str) -> Path:
        value = self.str_(name, default)
        path = Path(value)
        if value and not os.access(path, os.R_OK):
            self.errors.append(f"{name}: file not readable")
        elif value and not path.is_file():
            # Docker creates a directory for a bind mount whose source does not exist.
            self.errors.append(f"{name}: not a file (does the mounted file exist on the host?)")
        elif value and path.stat().st_size == 0:
            self.errors.append(f"{name}: file is empty (did ssh-keyscan or the copy fail?)")
        return path


def unknown_vars(env: Mapping[str, str], read: set[str]) -> tuple[str, ...]:
    """Names that look like this program's settings but are not read (``CONFIG_EDITS=on``)."""
    known = read | {f"{n}_FILE" for n in read} | INTERNAL_VARS
    return tuple(sorted(n for n in env if n.startswith(OWN_PREFIXES) and n not in known))


def _parse_lan_hosts(env: _Env) -> tuple[LanHost, ...]:
    """Parse ``LAN_HOSTS``: ``label=user@host[:port]`` entries separated by commas."""
    raw = env.str_("LAN_HOSTS", "")
    hosts: list[LanHost] = []
    for item in (x.strip() for x in raw.split(",")):
        if not item:
            continue
        m = _LAN_ENTRY.fullmatch(item)
        port = int(m.group("port")) if m and m.group("port") else 22
        if m is None or not 1 <= port <= 65535:
            env.errors.append("LAN_HOSTS: each entry must be label=user@host[:port]")
            return ()
        hosts.append(LanHost(m.group("label"), m.group("user"), m.group("host").strip("[]"), port))
    labels = [h.label for h in hosts]
    if len(set(labels)) != len(labels):
        env.errors.append("LAN_HOSTS: labels must be unique")
    return tuple(hosts)


def _parse_bind(env: _Env) -> tuple[str, tuple[str, ...], int]:
    """Parse ``WEB_BIND`` (``host:port``) into ``(raw, hosts, port)``.

    ``*`` (or ``dual``) binds every interface on IPv4 and IPv6 (one socket per family);
    ``localhost`` binds both loopbacks; otherwise an IPv4/IPv6 literal.
    """
    bind = env.str_("WEB_BIND", DEFAULT_WEB_BIND)
    host, sep, port_s = bind.rpartition(":")
    host = host.strip("[]")
    if not sep or not host or not port_s.isdigit() or not 1 <= int(port_s) <= 65535:
        env.errors.append("WEB_BIND: must be host:port")
        return bind, ("127.0.0.1", "::1"), 8084
    if host in {"*", "dual"}:
        return bind, ("0.0.0.0", "::"), int(port_s)  # noqa: S104 - opt-in, documented
    if host == "localhost":
        return bind, ("127.0.0.1", "::1"), int(port_s)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        env.errors.append("WEB_BIND: host must be *, localhost or an IPv4/IPv6 address")
        return bind, ("127.0.0.1", "::1"), int(port_s)
    return bind, (host,), int(port_s)


def _allowed_hosts(env: _Env) -> tuple[str, ...]:
    """``WEB_ALLOWED_HOSTS``: extra names the web UI may be opened by, comma separated.

    A name, ``*.domain`` for everything below it, or ``*`` to turn the check off.
    """
    raw = env.str_("WEB_ALLOWED_HOSTS", "")
    names = tuple(n.strip().lower() for n in raw.split(",") if n.strip())
    if not all(n == "*" or _WEB_NAME.fullmatch(n) for n in names):
        env.errors.append(
            "WEB_ALLOWED_HOSTS: names separated by commas, without http:// or a port "
            "(nas.example.org, *.example.org)"
        )
    return names


def _remote_path(env: _Env, name: str, standard: Callable[[Daemon], str]) -> str:
    """A path on the Firewalla; ``""`` for the daemon's own.

    The standard path of either daemon counts as not set: settings that name ntpd-rs's (the old
    example file did) must not stop a box that moved to Statime from working.
    """
    value = env.str_(name, AUTO, _SAFE_REMOTE_PATH)
    return "" if value in {AUTO, *(standard(d) for d in DAEMONS.values())} else value


def load(env: Mapping[str, str] | None = None, *, require_ssh: bool = True) -> Config:
    """Build a :class:`Config` from ``env`` (default ``os.environ``); raise :class:`ConfigError`."""
    e = _Env(os.environ if env is None else env)
    tz_name = e.str_("TZ", "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        e.errors.append("TZ: unknown time zone")
        tz = ZoneInfo("UTC")

    if require_ssh:
        fw_host = e.str_("FW_HOST", None, _SAFE_HOST)
        key = e.readable_file("FW_SSH_KEY", "/run/secrets/fw_ssh_key")
        known = e.readable_file("FW_KNOWN_HOSTS", "/run/secrets/fw_known_hosts")
    else:
        fw_host = e.str_("FW_HOST", "", re.compile(r"[A-Za-z0-9.:-]*"))
        key = Path(e.str_("FW_SSH_KEY", "/run/secrets/fw_ssh_key"))
        known = Path(e.str_("FW_KNOWN_HOSTS", "/run/secrets/fw_known_hosts"))
    nts_daemon = e.str_("NTS_DAEMON", AUTO, choices=(AUTO, *DAEMONS))
    nts_script = _remote_path(e, "NTS_SCRIPT", lambda d: d.script)
    nts_env_file = _remote_path(e, "NTS_ENV_FILE", lambda d: d.env_file)
    ntp_ctl_config = _remote_path(e, "NTP_CTL_CONFIG", lambda d: d.ctl_config)
    lan_hosts = _parse_lan_hosts(e)
    if lan_hosts and require_ssh:
        lan_key = e.readable_file("LAN_SSH_KEY", "/run/secrets/lan_ssh_key")
        lan_known = e.readable_file("LAN_KNOWN_HOSTS", "/run/secrets/lan_known_hosts")
    else:
        lan_key = Path(e.str_("LAN_SSH_KEY", "/run/secrets/lan_ssh_key"))
        lan_known = Path(e.str_("LAN_KNOWN_HOSTS", "/run/secrets/lan_known_hosts"))
    lan_ntp_ctl = e.str_("LAN_NTP_CTL", AUTO, _SAFE_CMD)
    if lan_ntp_ctl in {AUTO, "ntp-ctl", "statime"}:  # ntp-ctl was the default before Statime
        lan_ntp_ctl = ""
    web_enabled = e.bool_("WEB_ENABLED", False)
    bind, hosts, port = _parse_bind(e)
    public = e.str_("WEB_PUBLIC_URL", "", re.compile(r"(https?://[A-Za-z0-9.\-\[\]:]+)?"))
    allowed_hosts = _allowed_hosts(e)
    level = e.str_("LOG_LEVEL", "INFO", choices=LOG_LEVELS)
    lock_wait = e.int_("LOCK_WAIT", 60, 0, 900)
    status_json = e.bool_("WEB_STATUS_JSON", True)
    cfg = Config(
        tz=tz,
        tz_name=tz_name,
        fw_host=fw_host,
        fw_port=e.int_("FW_PORT", 22, 1, 65535),
        fw_user=e.str_("FW_USER", "pi", _SAFE_USER),
        fw_name=e.str_("FW_NAME", "Firewalla", _SAFE_LABEL),
        fw_ssh_key=key,
        fw_known_hosts=known,
        ssh_connect_timeout=e.int_("SSH_CONNECT_TIMEOUT", 10, 1, 120),
        nts_daemon=nts_daemon,
        nts_script=nts_script,
        nts_env_file=nts_env_file,
        ntp_ctl_config=ntp_ctl_config,
        poll_seconds=e.int_("POLL_SECONDS", 60, 10, 3600),
        setup_poll_minutes=e.int_("SETUP_POLL_MINUTES", 5, 1, 60),
        offset_warn_ms=e.float_("OFFSET_WARN_MS", 5.0, 0.1, 1000.0),
        config_edit=e.bool_("CONFIG_EDIT", False),
        config_edit_web=e.bool_("CONFIG_EDIT_WEB", False),
        apply_timeout=e.int_("APPLY_TIMEOUT", 1200, 30, 1800),
        env_backups_shown=e.int_("ENV_BACKUPS_SHOWN", 10, 1, 50),
        web_enabled=web_enabled,
        web_bind=bind,
        web_hosts=hosts,
        web_port=port,
        web_public_url=public,
        web_allowed_hosts=allowed_hosts,
        web_max_sessions=e.int_("WEB_MAX_SESSIONS", 5, 1, 50),
        notify_url=e.str_("NOTIFY_URL", "", _SAFE_URL),
        notify_kind=e.str_("NOTIFY_KIND", "ntfy", choices=("ntfy", "webhook")),
        notify_token=e.str_("NOTIFY_TOKEN", "", _SAFE_TOKEN),
        notify_after_minutes=e.int_("NOTIFY_AFTER_MINUTES", 15, 0, 1440),
        notify_cooldown_hours=e.int_("NOTIFY_COOLDOWN_HOURS", 6, 1, 168),
        lan_hosts=lan_hosts,
        lan_ssh_key=lan_key,
        lan_known_hosts=lan_known,
        lan_ntp_ctl=lan_ntp_ctl,
        history_minutes=e.int_("HISTORY_MINUTES", 5, 0, 60),
        update_check=e.bool_("UPDATE_CHECK", True),
        log_level=level,
        lock_wait=lock_wait,
        web_status_json=status_json,
        settings=tuple((k, v[0], v[1]) for k, v in sorted(e.seen.items())),
    )
    cfg = replace(cfg, unknown_vars=unknown_vars(e.env, set(e.seen)))
    if e.errors:
        raise ConfigError("; ".join(e.errors))
    return cfg
