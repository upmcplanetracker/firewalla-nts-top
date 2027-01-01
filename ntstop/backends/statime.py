"""Parsers for Statime (2.x, the successor of ntpd-rs 1.x).

Statime spreads over three commands what ``ntp-ctl status`` prints in one. :data:`STATUS_SCRIPT`
runs them, each below a marker line::

    ##STATUS    statime status --json
    ##SOURCES   statime source list --json
    ##SERVERS   statime server list         (has no --json)

:func:`parse_plain` reads the readable form of the first two, as the Hosts view shows it.

Statime says less about a source than ntpd-rs did: no uncertainty, no NTS cookies and no missed
polls (estimated here from the age of the last answer). In exchange it says which ones it uses.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from ntstop.backends.base import Parsed, ParseError
from ntstop.model import ServerStats, Source, SyncStatus

# Defines the shell function `statime_status CONFIG [sudo -n]`.
STATUS_SCRIPT = (
    "statime_status() { c=$1; shift; "
    'echo "##STATUS"; timeout 5 "$@" statime status --json --config "$c" 2>&1 || return; echo; '
    'echo "##SOURCES"; timeout 5 "$@" statime source list --json --config "$c" 2>&1 || return; '
    'echo; echo "##SERVERS"; timeout 5 "$@" statime server list --config "$c" 2>&1 || :; }; '
)

_MAX_LINES = 5000
_MAX_LINKS = 64  # per source; the script allows 16 servers in a pool
_NO_ESTIMATE = 1e6  # seconds; before the first sync Statime gives an uncertainty of 1e9
_LATE = 2.0  # seconds an answer may take before its poll counts as missed
_COUNTER = re.compile(r"^\s+(?P<key>[A-Za-z][A-Za-z -]*?)\s+(?P<val>\d+)\s*$")
_UNIT = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = re.compile(r"(?P<val>[-+]?\d+(?:\.\d+)?)(?P<unit>ns|us|ms|s|m|h)")
# " X   1/2   192.0.2.1:123    +2.096ms    5.327ms    40.3m     1.2h"
_ROW = re.compile(r"^\s*(?P<used>X)?\s+\d+/\d+\s+(?P<addr>\S+)(?P<rest>.*)$")
# "     5     srv.example.org:4460 (NTP pool (with NTS) 3/4)"
_HEAD = re.compile(r"^\s+\d+\s+(?P<name>\S+)\s+\((?P<kind>.*?)(?:\s+\d+/(?P<want>\d+))?\)\s*$")
_RULE = re.compile(r"^[-=]+$")


def _num(value: Any) -> float | None:
    """A finite number, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _first_line(text: str) -> str:
    lines = (ln.strip() for ln in text.splitlines())
    return next((ln for ln in lines if ln and not ln.startswith("##")), "empty output")[:120]


def _json(text: str, expect: type) -> Any:
    """The first JSON value of type ``expect`` that starts a line (a warning may come first)."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r"^[ \t]*[\[{]", text, re.MULTILINE):
        try:
            value, _end = decoder.raw_decode(text, m.end() - 1)
        except ValueError:
            continue
        if isinstance(value, expect):
            return value
    raise ParseError(f"not JSON: {_first_line(text)}")


def _sections(text: str) -> dict[str, str]:
    """The output below each marker line."""
    found: dict[str, list[str]] = {}
    current: list[str] = []
    for line in text.splitlines()[:_MAX_LINES]:
        if line.startswith("##"):
            current = found.setdefault(line[2:].strip(), [])
        else:
            current.append(line)
    return {name: "\n".join(lines) for name, lines in found.items()}


def _unconnected(name: str, kind: str, count: int) -> list[Source]:
    """Servers Statime has no address for yet: the name does not resolve, or for NTS the key
    exchange has not succeeded. Listed, or a dead server would just be missing."""
    return [
        Source(name=name, address="", nts="NTS" in kind, kind=kind, used=False)
        for _ in range(min(count, _MAX_LINKS))
    ]


def _link(name: str, kind: str, link: dict[str, Any]) -> Source:
    age, every = _num(link.get("age_last_measurement_s")), _num(link.get("request_interval_s"))
    delay = _num(link.get("delay_s"))
    # Until it has enough answers, Statime gives an offset of 0 and no delay.
    measured = delay is not None and age is not None
    missed = None
    if age is not None and every:
        missed = max(0, int((age - _LATE) / every))
    return Source(
        name=name,
        address=str(link.get("name") or ""),
        nts="NTS" in kind,
        kind=kind,
        offset=_num(link.get("offset_s")) if measured else None,
        delay=delay,
        poll_s=round(every) if every is not None else None,
        missing_polls=missed,
        used=bool(link.get("active")),
    )


def _by_id(items: Any) -> list[dict[str, Any]]:
    """The objects of a list in the order of their ids ("3", "3/12"): Statime gives them in a
    random one, and rows must not jump from poll to poll."""
    found = [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []
    return sorted(found, key=lambda x: [int(n) for n in re.findall(r"\d+", str(x.get("id")))])


def _sources(items: list[Any]) -> list[Source]:
    out: list[Source] = []
    for item in _by_id(items):
        name, kind = str(item.get("name") or "?"), str(item.get("kind") or "")
        links = _by_id(item.get("links"))
        out += [_link(name, kind, x) for x in links[:_MAX_LINKS]]
        want = int(_num(item.get("desired_count")) or 1)
        out += _unconnected(name, kind, want - len(links))
    return out


def _servers(text: str) -> list[ServerStats]:
    """The NTP listeners of ``statime server list`` (not its NTS-KE or CSPTP ones)."""
    out: list[ServerStats] = []
    current: ServerStats | None = None
    for line in text.splitlines():
        if line and not line[0].isspace():
            proto, _, address = line.partition(": ")
            current = ServerStats(address.strip()) if proto == "NTP" and address else None
            if current is not None:
                out.append(current)
        elif current is not None and (m := _COUNTER.match(line)):
            current.counters[m.group("key")] = int(m.group("val"))
    return out


class Statime:
    """Statime 2.x."""

    def parse_status(self, text: str) -> Parsed:
        """Parse the output of :data:`STATUS_SCRIPT`."""
        part = _sections(text)
        status = _json(part.get("STATUS", text), dict)
        stratum = _num(status.get("stratum"))
        if stratum is None:
            raise ParseError("no stratum in the output of statime status")
        sources = _sources(_json(part.get("SOURCES", ""), list))
        uncertainty = _num(status.get("offset_uncertainty_s"))
        known = uncertainty is not None and uncertainty < _NO_ESTIMATE
        return (
            SyncStatus(
                dispersion=uncertainty if known else None,
                delay=_num(status.get("delay_s")) if known else None,
                stratum=int(stratum),
                offset=_num(status.get("offset_s")) if known else None,
            ),
            tuple(sources),
            tuple(_servers(part.get("SERVERS", ""))),
        )


def _seconds(text: str) -> float | None:
    m = _DURATION.fullmatch(text)
    return float(m.group("val")) * _UNIT[m.group("unit")] if m else None


def parse_plain(text: str) -> Parsed:
    """Parse ``statime status`` followed by ``statime source list`` (both without ``--json``)."""
    m = re.search(r"^NTP Stratum:\s*(\d+)\s*$", text, re.MULTILINE)
    if m is None:
        raise ParseError(f"not statime status output: {_first_line(text)}")
    sources: list[Source] = []
    name = kind = ""
    missing = 0

    def flush() -> None:
        sources.extend(_unconnected(name, kind, missing))

    for line in text.splitlines()[:_MAX_LINES]:
        if _RULE.match(line.strip()):
            flush()
            missing = 0
        elif head := _HEAD.match(line):
            name, kind = head.group("name"), head.group("kind")
            missing = int(head.group("want") or 1)
        elif name and (row := _ROW.match(line)):
            missing -= 1
            # offset, delay, age, interval; before there is a measurement fewer are filled in
            cells = row.group("rest").split()
            full = len(cells) == 4
            sources.append(
                Source(
                    name=name,
                    address=row.group("addr"),
                    nts="NTS" in kind,
                    kind=kind,
                    offset=_seconds(cells[0]) if full else None,
                    delay=_seconds(cells[1]) if full else None,
                    used=row.group("used") is not None,
                )
            )
    return SyncStatus(stratum=int(m.group(1))), tuple(sources), ()
