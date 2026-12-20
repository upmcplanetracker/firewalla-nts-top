from __future__ import annotations

import json
from dataclasses import replace

from ntstop import checks
from ntstop.backends.ntpdrs import NtpdRs
from ntstop.model import Chain, NtpStatus, SetupStatus
from tests.conftest import FIXTURES


def ntp(name: str = "ntp-ctl-healthy.txt", **kw: object) -> NtpStatus:
    sync, sources, servers = NtpdRs().parse_status((FIXTURES / name).read_text())
    base = NtpStatus(sync, sources, servers, fw_time=1000, local_time=1000.2, rtt=0.2)
    return replace(base, **kw) if kw else base


def healthy_setup() -> SetupStatus:
    doc = json.loads((FIXTURES / "setup-status.json").read_text())
    st = SetupStatus.from_json(doc)
    return replace(
        st,
        package_installed=True,
        package_version="1.9.0-1",
        daemon_active=True,
        daemon_enabled=True,
        daemon_age_s=7200,
        pending=False,
        hosts_block=True,
        v4=Chain(True, True, 2, 100),
        v6=Chain(True, True, 1, 5),
    )


def by_key(rows):
    return {r.key: r for r in rows}


def test_all_good() -> None:
    rows = by_key(checks.build(ntp(), healthy_setup(), prev_nak=4))
    assert {r.key: r.level for r in rows.values() if r.level in {"fail", "warn"}} == {}
    assert rows["sync"].level == "pass"
    assert rows["sources"].detail == "3 of 3"
    assert rows["daemon"].detail.startswith("ntpd-rs")


def test_unsynced_and_no_sources() -> None:
    rows = by_key(checks.build(ntp("ntp-ctl-unsynced.txt"), healthy_setup()))
    assert rows["sync"].level == "fail"
    assert rows["sources"].level == "fail"
    assert rows["nts"].level == "fail"
    assert rows["offset"].level == "warn"


def test_few_sources_warns() -> None:
    n = ntp()
    n = replace(n, sources=n.sources[:2])
    assert by_key(checks.build(n, None))["sources"].level == "warn"


def test_plain_and_cookieless_sources() -> None:
    n = ntp()
    plain = replace(n.sources[0], nts=False)
    nocookie = replace(n.sources[1], cookies=(0, 8))
    rows = by_key(checks.build(replace(n, sources=(plain, nocookie, n.sources[2])), None))
    assert rows["nts"].level == "warn"
    assert "time.cloudflare.com" in rows["nts"].detail
    rows = by_key(checks.build(replace(n, sources=(nocookie, n.sources[2])), None))
    assert "no cookies" in rows["nts"].detail


def test_offset_limit() -> None:
    n = ntp()
    big = replace(n.sources[0], offset=0.02)
    rows = by_key(checks.build(replace(n, sources=(big, *n.sources[1:])), None, offset_warn_ms=5))
    assert rows["offset"].level == "warn"
    rows = by_key(checks.build(replace(n, sources=(big, *n.sources[1:])), None, offset_warn_ms=50))
    assert rows["offset"].level == "pass"


def test_nak_growth() -> None:
    assert by_key(checks.build(ntp(), None, prev_nak=4))["nak"].level == "info"
    assert by_key(checks.build(ntp(), None, prev_nak=1))["nak"].level == "warn"
    assert by_key(checks.build(ntp(), None, prev_nak=None))["nak"].level == "info"


def test_skew() -> None:
    assert by_key(checks.build(ntp(), None))["skew"].level == "pass"
    far = ntp(fw_time=1000 + 30)
    assert by_key(checks.build(far, None))["skew"].level == "warn"
    way = ntp(fw_time=1000 + 3600)
    assert by_key(checks.build(way, None))["skew"].level == "fail"
    assert by_key(checks.build(ntp(fw_time=None), None))["skew"].level == "info"


def test_setup_problems() -> None:
    s = healthy_setup()
    rows = by_key(checks.build(None, replace(s, daemon_active=False)))
    assert rows["daemon"].level == "fail"
    assert rows["sync"].level == "fail"
    rows = by_key(checks.build(None, replace(s, package_installed=False)))
    assert rows["daemon"].detail == "package not installed"
    rows = by_key(checks.build(None, replace(s, v4=Chain())))
    assert rows["intercept-ipv4"].level == "fail"
    rows = by_key(checks.build(None, replace(s, v6=Chain())))
    assert rows["intercept-ipv6"].level == "info"
    rows = by_key(checks.build(None, replace(s, pending=True)))
    assert rows["applied"].level == "warn"
    rows = by_key(checks.build(None, replace(s, pending=None)))
    assert rows["applied"].level == "info"
    rows = by_key(checks.build(None, replace(s, competing_active=("chrony",))))
    assert rows["competing"].level == "warn"
    rows = by_key(checks.build(None, replace(s, hosts_block=False)))
    assert rows["hosts"].level == "warn"
    rows = by_key(checks.build(None, replace(s, env_valid=False, env_errors=("boom",))))
    assert rows["env"].detail == "boom"
    rows = by_key(checks.build(None, replace(s, package_version="2.0.0")))
    assert rows["version"].level == "warn"


def test_script_too_old() -> None:
    rows = by_key(checks.build(ntp(), None, setup_error="too old"))
    assert rows["script"].level == "fail"
    assert "too old" in rows["script"].detail
    assert "--status" in rows["script"].hint
    rows = by_key(checks.build(ntp(), replace(healthy_setup(), api=2)))
    assert rows["script"].level == "warn"
