"""Parser for ``ntp-ctl status`` (ntpd-rs 1.x).

The text looks like this (abridged)::

    Synchronization status:
            Dispersion:     0.000137s
            Delay:          0.024822s
            Stratum:        2

    Sources:

    time.cloudflare.com:4460 162.159.200.1:123 [NTS] (1)
            Offset:                 +0.001761
            Uncertainty:            ±0.000346
            ...
            NTS cookies:            8/8 available

    Servers:

    192.168.1.1:123
            Ignored                 0
            ...

The parser is tolerant: a value it cannot read becomes ``None``; only text with none of the three
section headers is refused.
"""

from __future__ import annotations

import re

from ntstop.backends.base import Capabilities, ParseError
from ntstop.model import ServerStats, Source, SyncStatus

_HEADER = re.compile(r"^(Synchronization status|Sources|Servers):\s*$")
_SOURCE = re.compile(
    r"^(?P<name>\S+)\s+(?P<addr>\S+)(?P<tags>(?:\s+\[[^\]]+\])*)(?:\s+\((?P<idx>\d+)\))?\s*$"
)
_TAG = re.compile(r"\[([^\]]+)\]")
_KV = re.compile(r"^\s+(?P<key>[A-Za-z][A-Za-z .-]*?):\s*(?P<val>.*?)\s*$")
_COUNTER = re.compile(r"^\s+(?P<key>[A-Za-z][A-Za-z .-]*?)\s{2,}(?P<val>\d+)\s*$")
_COOKIES = re.compile(r"^(\d+)\s*/\s*(\d+)")
_MAX_LINES = 5000


def _seconds(value: str) -> float | None:
    """``+0.001761``, ``±0.000346``, ``0.000137s`` -> seconds."""
    m = re.search(r"[-+±]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", value)
    if m is None:
        return None
    try:
        return float(m.group(0).lstrip("±"))
    except ValueError:
        return None


def _int(value: str) -> int | None:
    m = re.match(r"\s*(\d+)", value)
    return int(m.group(1)) if m else None


def _source_from(header: re.Match[str], fields: dict[str, str]) -> Source:
    tags = _TAG.findall(header.group("tags") or "")
    cookies = _COOKIES.match(fields.get("NTS cookies", ""))
    return Source(
        name=header.group("name"),
        address=header.group("addr"),
        nts=any(t.upper().startswith("NTS") for t in tags),
        kind=" ".join(tags),
        index=int(header.group("idx")) if header.group("idx") else None,
        offset=_seconds(fields["Offset"]) if "Offset" in fields else None,
        uncertainty=_seconds(fields["Uncertainty"]) if "Uncertainty" in fields else None,
        delay=_seconds(fields["Delay"]) if "Delay" in fields else None,
        poll_s=_int(fields["Poll interval"]) if "Poll interval" in fields else None,
        missing_polls=_int(fields["Missing polls"]) if "Missing polls" in fields else None,
        root_dispersion=_seconds(fields["Root dispersion"])
        if "Root dispersion" in fields
        else None,
        root_delay=_seconds(fields["Root delay"]) if "Root delay" in fields else None,
        cookies=(int(cookies.group(1)), int(cookies.group(2))) if cookies else None,
    )


class NtpdRs:
    """ntpd-rs 1.x: restart on apply, TOML config."""

    kind = "ntpd-rs"
    capabilities = Capabilities(live_reload=False, config_format="toml")

    def status_args(self) -> list[str]:
        """``ntp-ctl status``."""
        return ["status"]

    def parse_status(
        self, text: str
    ) -> tuple[SyncStatus, tuple[Source, ...], tuple[ServerStats, ...]]:
        """Parse ``ntp-ctl status`` output."""
        lines = text.splitlines()[:_MAX_LINES]
        section = ""
        saw_header = False
        sync: dict[str, str] = {}
        sources: list[Source] = []
        servers: list[ServerStats] = []
        cur_header: re.Match[str] | None = None
        cur_fields: dict[str, str] = {}
        cur_server: ServerStats | None = None

        def flush() -> None:
            nonlocal cur_header, cur_fields, cur_server
            if cur_header is not None:
                sources.append(_source_from(cur_header, cur_fields))
            if cur_server is not None:
                servers.append(cur_server)
            cur_header, cur_fields, cur_server = None, {}, None

        for line in lines:
            h = _HEADER.match(line.strip()) if not line.startswith((" ", "\t")) else None
            if h:
                flush()
                section = h.group(1)
                saw_header = True
                continue
            if not line.strip():
                continue
            indented = line.startswith((" ", "\t"))
            if section == "Synchronization status" and indented:
                kv = _KV.match(line)
                if kv:
                    sync[kv.group("key")] = kv.group("val")
            elif section == "Sources":
                if not indented:
                    flush()
                    cur_header = _SOURCE.match(line.strip())
                    cur_fields = {}
                elif cur_header is not None:
                    kv = _KV.match(line)
                    if kv:
                        cur_fields[kv.group("key")] = kv.group("val")
            elif section == "Servers":
                if not indented:
                    flush()
                    cur_server = ServerStats(address=line.strip())
                elif cur_server is not None:
                    c = _COUNTER.match(line)
                    if c:
                        cur_server.counters[c.group("key").strip()] = int(c.group("val"))
        flush()
        if not saw_header:
            first = next((ln.strip() for ln in lines if ln.strip()), "empty output")
            raise ParseError(f"not ntp-ctl status output: {first[:120]}")
        stratum = _int(sync["Stratum"]) if "Stratum" in sync else None
        return (
            SyncStatus(
                dispersion=_seconds(sync["Dispersion"]) if "Dispersion" in sync else None,
                delay=_seconds(sync["Delay"]) if "Delay" in sync else None,
                stratum=stratum,
            ),
            tuple(sources),
            tuple(servers),
        )
