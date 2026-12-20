from __future__ import annotations

import pytest

from ntstop.backends.base import ParseError
from ntstop.backends.ntpdrs import NtpdRs
from tests.conftest import FIXTURES


def parse(name: str):
    return NtpdRs().parse_status((FIXTURES / name).read_text())


def test_healthy() -> None:
    sync, sources, _servers = parse("ntp-ctl-healthy.txt")
    assert sync.stratum == 2
    assert sync.synced
    assert sync.dispersion == pytest.approx(0.000137)
    assert sync.delay == pytest.approx(0.024822)
    assert [s.name for s in sources] == [
        "time.cloudflare.com:4460",
        "ntppool1.time.nl:4460",
        "ohio.time.system76.com:4460",
    ]
    first = sources[0]
    assert first.address == "162.159.200.1:123"
    assert first.nts
    assert first.index == 1
    assert first.offset == pytest.approx(0.001761)
    assert first.uncertainty == pytest.approx(0.000346)
    assert first.delay == pytest.approx(0.011394)
    assert first.poll_s == 64
    assert first.missing_polls == 0
    assert first.cookies == (8, 8)
    assert sources[1].offset == pytest.approx(-0.000165)
    assert sources[2].missing_polls == 1
    assert sources[2].cookies == (7, 8)


def test_servers() -> None:
    _, _, servers = parse("ntp-ctl-healthy.txt")
    assert [s.address for s in servers] == ["192.168.1.1:123", "[fd12:3456:789a::1]:123"]
    assert servers[0].counters["Received"] == 311
    assert servers[0].counters["NTS NAK"] == 0
    assert servers[1].counters["NTS NAK"] == 4
    assert servers[1].counters["NTS Rate limited"] == 0


def test_unsynced() -> None:
    sync, sources, servers = parse("ntp-ctl-unsynced.txt")
    assert sync.stratum == 16
    assert not sync.synced
    assert sources == ()
    assert len(servers) == 1


def test_plain_source_and_pool_tag() -> None:
    text = """Synchronization status:
        Dispersion:     0.001s
        Delay:          0.010s
        Stratum:        3

Sources:

ntp.example.org:123 192.0.2.7:123 (3)
        Offset:                 +0.000100
        Poll interval:          32s
        Missing polls:          0

srv.sectime.org:4460 192.0.2.8:123 [NTS pool] (4)
        Offset:                 +0.000200
        NTS cookies:            0/8 available
"""
    _, sources, _ = NtpdRs().parse_status(text)
    assert not sources[0].nts
    assert sources[0].cookies is None
    assert sources[1].nts
    assert sources[1].kind == "NTS pool"
    assert sources[1].cookies == (0, 8)


def test_garbage_values_become_none() -> None:
    text = (
        "Sources:\n\nx:1 1.2.3.4:123 [NTS]\n        Offset:   n/a\n        Missing polls:   many\n"
    )
    _, sources, _ = NtpdRs().parse_status(text)
    assert sources[0].offset is None
    assert sources[0].missing_polls is None


@pytest.mark.parametrize("text", ["", "Error: Permission denied (os error 13)\n", "\n\n"])
def test_not_status_output(text: str) -> None:
    with pytest.raises(ParseError):
        NtpdRs().parse_status(text)


def test_huge_input_is_bounded() -> None:
    text = "Sources:\n\n" + ("x:1 1.2.3.4:123 [NTS]\n        Offset: 1\n" * 10000)
    _, sources, _ = NtpdRs().parse_status(text)
    assert len(sources) <= 2600
