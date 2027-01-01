"""Strict validation of every value nts-top writes into the env file.

The env file is sourced by a root script, so a value must never carry shell syntax. Each function
returns the normalised text to write or raises :class:`FieldError` with a message for the user.
The patterns mirror the installer's own parsers (``parse_server_entry``, ``parse_pool_entry``,
``parse_exempt_entry`` and the checks in ``load_env``); the script re-validates everything on the
Firewalla, so a difference here can only make nts-top stricter or show the script's message.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable

from ntstop.daemon import STATIME, setting_of

HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$"
)
ULA_PREFIX_RE = re.compile(r"^fd[0-9a-f]{2}(:[0-9a-f]{1,4}){2}$")
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
# "2.0.0", and pre-releases such as "2.0.0-beta.20261224"
STATIME_VERSION_RE = re.compile(r"^2\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
MAX_POOL_COUNT = 16
DEFAULT_POOL_COUNT = 4
MAX_HOST_LEN = 253


class FieldError(ValueError):
    """A value is not acceptable; the message says why."""


def _ip(value: str) -> str:
    if "%" in value or not re.fullmatch(r"[0-9A-Fa-f.:]+", value):
        raise FieldError("not an IPv4 or IPv6 address")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError as exc:
        raise FieldError("not an IPv4 or IPv6 address") from exc


def hostname(value: str) -> str:
    """A DNS name as accepted in the server list."""
    v = value.strip()
    if not v or len(v) > MAX_HOST_LEN or not HOSTNAME_RE.fullmatch(v):
        raise FieldError(
            "host name: letters, digits, '-' and '.', starting and ending with a letter or digit"
        )
    return v


def server(host: str, ip: str = "") -> str:
    """``host`` or ``host:ip`` (a pinned address)."""
    h = hostname(host)
    pin = ip.strip()
    if not pin:
        return h
    return f"{h}:{_ip(pin)}"


def split_server(entry: str) -> tuple[str, str]:
    """``(host, ip)`` of a server entry (``ip`` empty when not pinned)."""
    host, _, ip = entry.partition(":")
    return host, ip


def pool(address: str, count: str | int = DEFAULT_POOL_COUNT, mode: str = "srv") -> str:
    """``address[:count[:srv|nosrv]]``; the shortest form that means the same."""
    a = address.strip()
    if not a or not HOSTNAME_RE.fullmatch(a.rstrip(".")) or len(a) > MAX_HOST_LEN:
        raise FieldError("pool address: a DNS name, optionally ending in '.'")
    try:
        n = int(str(count).strip())
    except ValueError as exc:
        raise FieldError(f"count: a whole number from 1 to {MAX_POOL_COUNT}") from exc
    if not 1 <= n <= MAX_POOL_COUNT:
        raise FieldError(f"count: a whole number from 1 to {MAX_POOL_COUNT}")
    if mode not in {"srv", "nosrv"}:
        raise FieldError("mode: srv or nosrv")
    if mode == "srv":
        return f"{a}:{n}" if n != DEFAULT_POOL_COUNT else a
    return f"{a}:{n}:nosrv"


def split_pool(entry: str) -> tuple[str, int, str]:
    """``(address, count, mode)`` of a pool entry."""
    parts = entry.split(":")
    address = parts[0]
    count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else DEFAULT_POOL_COUNT
    mode = parts[2] if len(parts) > 2 else "srv"
    return address, count, mode


def exempt(value: str) -> str:
    """A MAC address, an IPv4/IPv6 address or an address with ``/prefix``."""
    v = value.strip().lower()
    if MAC_RE.fullmatch(v):
        return v
    addr, slash, length = v.partition("/")
    ip = _ip(addr)
    if slash:
        top = 32 if ":" not in ip else 128
        if not length.isdigit() or int(length) > top:
            raise FieldError(f"prefix length: 0 to {top}")
        return f"{ip}/{int(length)}"
    return ip


def resolver(value: str) -> str:
    """VERIFY_RESOLVER: an IP address."""
    return _ip(value.strip())


def ipv6_prefix(value: str) -> str:
    """IPV6_ULA_PREFIX: ``auto``, ``off`` or a ULA /48 as three groups."""
    v = value.strip().lower()
    if v in {"auto", "off"} or ULA_PREFIX_RE.fullmatch(v):
        return v
    raise FieldError("auto, off, or a ULA /48 written as three groups, e.g. fd12:3456:789a")


def version(value: str) -> str:
    """NTPD_RS_VERSION: ``1.x.y`` (2.x is Statime)."""
    v = value.strip()
    if not VERSION_RE.fullmatch(v):
        raise FieldError("a version like 1.9.0")
    if not v.startswith("1."):
        raise FieldError("only ntpd-rs 1.x is supported (2.x is Statime, with its own script)")
    return v


def statime_version(value: str) -> str:
    """STATIME_VERSION: a 2.x release, or empty for the one the script was tested with."""
    v = value.strip()
    if v and not STATIME_VERSION_RE.fullmatch(v):
        raise FieldError("a version like 2.0.0 or 2.0.0-beta.20261224, or empty")
    return v


def observation_path(value: str) -> str:
    """OBSERVATION_PATH: an absolute path."""
    v = value.strip()
    if not PATH_RE.fullmatch(v):
        raise FieldError("an absolute path (letters, digits and . _ / -)")
    return v


_SCALAR_VALIDATORS = {
    "VERIFY_RESOLVER": resolver,
    "IPV6_ULA_PREFIX": ipv6_prefix,
    "VERSION": version,
    "OBSERVATION_PATH": observation_path,
}


def scalar_validator(name: str) -> Callable[[str], str] | None:
    """The check for a single setting (full variable name); ``None`` if it can't be edited."""
    if name == f"{STATIME.prefix}VERSION":
        return statime_version
    return _SCALAR_VALIDATORS.get(setting_of(name))


def normalize_entry(array: str, text: str) -> str:
    """Validate and canonicalize one array entry typed by the user."""
    t = text.strip()
    setting = setting_of(array)
    if setting == "NTS_SERVERS":
        host, _, ip = t.partition(":")
        return server(host, ip)
    if setting == "NTS_POOLS":
        parts = t.split(":")
        if len(parts) > 3:
            raise FieldError("pool: address[:count[:srv|nosrv]]")
        count = parts[1] if len(parts) > 1 else DEFAULT_POOL_COUNT
        return pool(parts[0], count, parts[2] if len(parts) > 2 else "srv")
    if setting == "INTERCEPT_EXEMPT":
        return exempt(t)
    raise FieldError("unknown list")
