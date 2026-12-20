from __future__ import annotations

import pytest

from ntstop import fields
from ntstop.fields import FieldError


def test_server() -> None:
    assert (
        fields.server("time.cloudflare.com", "162.159.200.1") == "time.cloudflare.com:162.159.200.1"
    )
    assert fields.server("geo.example.org") == "geo.example.org"
    assert fields.server("a.example.org", "2001:db8::1") == "a.example.org:2001:db8::1"
    assert fields.split_server("a.example.org:2001:db8::1") == ("a.example.org", "2001:db8::1")


@pytest.mark.parametrize(
    "host",
    [
        "",
        "bad host",
        "-x.org",
        "x-.org",
        'a"b',
        "a;b",
        "a$b",
        "a`b",
        "a\nb",
        "a'b",
        "a\\b",
        "é.org",
        "a" * 300,
    ],
)
def test_bad_host(host: str) -> None:
    with pytest.raises(FieldError):
        fields.server(host)


@pytest.mark.parametrize(
    "ip", ["999.1.1.1", "1.2.3", "01.2.3.4", "fe80::1%eth0", "abc", "1.2.3.4;ls", "::g"]
)
def test_bad_ip(ip: str) -> None:
    with pytest.raises(FieldError):
        fields.server("a.example.org", ip)


def test_pool() -> None:
    assert fields.pool("srv.sectime.org.") == "srv.sectime.org."
    assert fields.pool("srv.sectime.org.", 4, "srv") == "srv.sectime.org."
    assert fields.pool("srv.sectime.org.", 6) == "srv.sectime.org.:6"
    assert fields.pool("pool.example.org", 4, "nosrv") == "pool.example.org:4:nosrv"
    assert fields.split_pool("srv.sectime.org.") == ("srv.sectime.org.", 4, "srv")
    assert fields.split_pool("p.example.org:8:nosrv") == ("p.example.org", 8, "nosrv")


@pytest.mark.parametrize(
    ("addr", "count", "mode"),
    [
        ("", 4, "srv"),
        ("a b", 4, "srv"),
        ("a.org", 0, "srv"),
        ("a.org", 17, "srv"),
        ("a.org", "x", "srv"),
        ("a.org", 4, "weird"),
    ],
)
def test_bad_pool(addr: str, count: object, mode: str) -> None:
    with pytest.raises(FieldError):
        fields.pool(addr, count, mode)  # type: ignore[arg-type]


def test_exempt() -> None:
    assert fields.exempt("AA:BB:CC:DD:EE:FF") == "aa:bb:cc:dd:ee:ff"
    assert fields.exempt("192.168.1.50") == "192.168.1.50"
    assert fields.exempt("192.168.1.48/28") == "192.168.1.48/28"
    assert fields.exempt("FD12:3456:789A::5") == "fd12:3456:789a::5"
    assert fields.exempt("fd12:3456:789a::/64") == "fd12:3456:789a::/64"


@pytest.mark.parametrize(
    "v",
    [
        "",
        "aa:bb",
        "192.168.1.1/33",
        "fd00::/129",
        "1.2.3.4/",
        "1.2.3.4/x",
        "host.org",
        "1.2.3.4 ",
        ";x",
    ],
)
def test_bad_exempt(v: str) -> None:
    if v == "1.2.3.4 ":
        assert fields.exempt(v) == "1.2.3.4"  # surrounding blanks are trimmed
        return
    with pytest.raises(FieldError):
        fields.exempt(v)


def test_scalars() -> None:
    assert fields.ipv6_prefix("AUTO") == "auto"
    assert fields.ipv6_prefix("off") == "off"
    assert fields.ipv6_prefix("fd12:3456:789a") == "fd12:3456:789a"
    with pytest.raises(FieldError):
        fields.ipv6_prefix("2001:db8:1")
    assert fields.version("1.9.0") == "1.9.0"
    for bad in ("2.0.0", "1.9", "latest", "1.9.0;x"):
        with pytest.raises(FieldError):
            fields.version(bad)
    assert fields.resolver("9.9.9.9") == "9.9.9.9"
    with pytest.raises(FieldError):
        fields.resolver("dns.google")
    assert fields.observation_path("/run/ntpd-rs/observe") == "/run/ntpd-rs/observe"
    with pytest.raises(FieldError):
        fields.observation_path("run/x")


def test_normalize_entry() -> None:
    n = fields.normalize_entry
    assert n("NTPD_RS_NTS_SERVERS", " a.example.org:192.0.2.1 ") == "a.example.org:192.0.2.1"
    assert n("NTPD_RS_NTS_SERVERS", "a.example.org") == "a.example.org"
    assert n("NTPD_RS_NTS_POOLS", "p.example.org") == "p.example.org"
    assert n("NTPD_RS_NTS_POOLS", "p.example.org:6") == "p.example.org:6"
    assert n("NTPD_RS_NTS_POOLS", "p.example.org:4:nosrv") == "p.example.org:4:nosrv"
    assert n("NTPD_RS_INTERCEPT_EXEMPT", "AA:BB:CC:DD:EE:FF") == "aa:bb:cc:dd:ee:ff"
    for array, bad in (
        ("NTPD_RS_NTS_SERVERS", "a b"),
        ("NTPD_RS_NTS_POOLS", "p.example.org:1:srv:x"),
        ("NTPD_RS_INTERCEPT_EXEMPT", "nope"),
        ("OTHER", "x"),
    ):
        with pytest.raises(FieldError):
            n(array, bad)
