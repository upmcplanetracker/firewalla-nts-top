"""The Check screen's rows: pure functions from what was measured to PASS/WARN/FAIL lines."""

from __future__ import annotations

from ntstop.daemon import NTPD_RS, Daemon
from ntstop.model import SUPPORTED_API, CheckRow, NtpStatus, SetupStatus
from ntstop.release import version_key

MIN_SOURCES = 3  # fewer reachable sources than this is a warning
LOW_COOKIES = 3
SKEW_WARN = 1.0  # seconds
SKEW_FAIL = 60.0
MISSING_POLLS_BAD = 3
SLOW_RTT = 2.0


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:+.2f} ms"


def reachable(ntp: NtpStatus) -> list[str]:
    """Names of sources that currently answer (an offset and few missed polls)."""
    return [
        s.name
        for s in ntp.sources
        if s.offset is not None and (s.missing_polls or 0) < MISSING_POLLS_BAD
    ]


def build(
    ntp: NtpStatus | None,
    setup: SetupStatus | None,
    *,
    offset_warn_ms: float = 5.0,
    prev_nak: int | None = None,
    ntp_error: str = "",
    setup_error: str = "",
    newest_script: str = "",
    daemon: Daemon | None = None,
) -> list[CheckRow]:
    """All Check rows for the latest measurements (either side may be missing).

    ``daemon`` is the one to name while the script has not answered.
    ``newest_script`` is the newest release of the NTS script, if that is known.
    ``ntp_error`` / ``setup_error`` say why the latest call failed. With an older answer still at
    hand its rows are shown, but a FAIL row says they are old."""
    rows: list[CheckRow] = []
    add = rows.append
    if setup is not None:
        daemon = setup.daemon
    elif daemon is None:
        daemon = ntp.daemon if ntp is not None else NTPD_RS

    # ---- script and daemon (needs --status --json)
    if setup is None:
        add(
            CheckRow(
                "script",
                "NTS script interface",
                "fail",
                setup_error or "no answer yet",
                f"Update {daemon.script_name} on the Firewalla to a version with "
                "--status --json, and check that SSH and passwordless sudo work.",
            )
        )
    else:
        if setup_error:
            add(
                CheckRow(
                    "script",
                    "NTS script interface",
                    "fail",
                    f"last call failed: {setup_error}",
                    "The setup rows below are from the last call that worked.",
                )
            )
        else:
            add(
                CheckRow(
                    "script",
                    "NTS script interface",
                    "pass" if setup.api == SUPPORTED_API else "warn",
                    f"API {setup.api}",
                    "" if setup.api == SUPPORTED_API else "Update nts-top or the script.",
                )
            )
        add(_script_version(setup, newest_script))
        add(_daemon(setup))
        add(_version(setup))
        add(_env(setup))
        add(_applied(setup))
        add(_competing(setup))
        add(_hosts(setup))
        rows.extend(_intercept(setup))
        if setup.env_legacy:
            add(
                CheckRow(
                    "legacy",
                    "Env file location",
                    "fail",
                    f"{setup.env_path} is the old location, deleted at every reboot",
                    f"Move it to {daemon.env_file}, then run --update-config.",
                )
            )
        if setup.last_install is not None:
            add(_last_install(setup))

    # ---- time (needs the daemon's status)
    if ntp is None:
        add(
            CheckRow(
                "sync", "Synchronized", "fail", ntp_error or f"no answer to {daemon.status_cmd}", ""
            )
        )
    else:
        if ntp_error:
            add(
                CheckRow(
                    "stale",
                    "Time status is current",
                    "fail",
                    f"last call failed: {ntp_error}",
                    "The time rows below are from the last call that worked. "
                    f"{daemon.label} may be down (see '{daemon.label} running') or the Firewalla "
                    "unreachable.",
                )
            )
        add(_synced(ntp))
        add(_sources(ntp))
        add(_nts(ntp))
        add(_offsets(ntp, offset_warn_ms))
        add(_nak(ntp, prev_nak))
        add(_skew(ntp))
        add(
            CheckRow(
                "rtt",
                "SSH round trip",
                "pass" if ntp.rtt < SLOW_RTT else "warn",
                f"{ntp.rtt * 1000:.0f} ms"
                + (" (used sudo for the status)" if ntp.used_sudo else ""),
            )
        )
    return rows


def _daemon(s: SetupStatus) -> CheckRow:
    title = f"{s.daemon.label} running"
    if not s.package_installed:
        return CheckRow("daemon", title, "fail", "package not installed", "Run the installer.")
    if not s.daemon_active:
        return CheckRow(
            "daemon",
            title,
            "fail",
            f"{s.daemon_unit} is not active",
            "LAN NTP is not intercepted while it is down. Run the installer or --update-config.",
        )
    if not s.daemon_enabled:
        return CheckRow(
            "daemon",
            title,
            "warn",
            "running but not enabled at boot",
            "Re-run the installer.",
        )
    return CheckRow("daemon", title, "pass", f"{s.daemon_unit}, up {_age(s.daemon_age_s)}")


def _script_version(s: SetupStatus, newest: str) -> CheckRow:
    title = "NTS script version"
    have, latest = version_key(s.script_version), version_key(newest)
    shown = s.script_version or "older than 2.3.4"
    if latest is None:
        return CheckRow("script-version", title, "info", shown)
    if have is not None and have >= latest:
        return CheckRow("script-version", title, "pass", f"{shown}, the newest")
    return CheckRow(
        "script-version",
        title,
        "warn",
        f"{shown}; {newest} is out",
        "On the Firewalla: run the script with --self-update, then without options."
        if "self-update" in s.features
        else f"Install it again as in the Quick start of {s.daemon.project}. "
        "Your server list is kept.",
    )


def _version(s: SetupStatus) -> CheckRow:
    v, d = s.package_version, s.daemon
    title = f"{d.label} version"
    if v.startswith(d.major):
        return CheckRow("version", title, "pass", v)
    return CheckRow(
        "version",
        title,
        "warn",
        v or "unknown",
        f"The installer supports {d.label} {d.major}x only.",
    )


def _env(s: SetupStatus) -> CheckRow:
    if s.env_valid:
        warn = f" ({len(s.env_warnings)} warning(s))" if s.env_warnings else ""
        return CheckRow("env", "Env file valid", "pass", f"{s.env_path}{warn}")
    first = s.env_errors[0] if s.env_errors else "does not load"
    return CheckRow("env", "Env file valid", "fail", first, "Fix it in the Config tab or by hand.")


def _applied(s: SetupStatus) -> CheckRow:
    if s.pending is False:
        return CheckRow("applied", "Env file applied", "pass", "the running config came from it")
    if s.pending:
        return CheckRow(
            "applied",
            "Env file applied",
            "warn",
            "saved but not applied yet",
            "Apply it from the Config tab (S) or run --update-config.",
        )
    return CheckRow(
        "applied",
        "Env file applied",
        "info",
        "unknown (no apply recorded yet)",
        "It is recorded after the next apply.",
    )


def _last_install(s: SetupStatus) -> CheckRow:
    li = s.last_install
    assert li is not None
    what = "save and apply" if li.apply else "save"
    if li.rc == 0 and li.installed:
        return CheckRow("last-save", "Last save", "pass", f"{what} succeeded")
    if li.installed:
        return CheckRow(
            "last-save",
            "Last save",
            "warn",
            f"{what}: file installed, apply failed (exit {li.rc})",
            f"{s.daemon.label} kept its previous config. Fix the file and apply again, or restore "
            "a backup.",
        )
    return CheckRow(
        "last-save",
        "Last save",
        "info",
        f"{what} refused (exit {li.rc}); nothing was changed",
    )


def _competing(s: SetupStatus) -> CheckRow:
    if not s.competing_active:
        return CheckRow("competing", "No other time service", "pass", "")
    return CheckRow(
        "competing",
        "No other time service",
        "warn",
        ", ".join(s.competing_active) + " running",
        "Two time services fight over port 123; re-run the installer.",
    )


def _hosts(s: SetupStatus) -> CheckRow:
    pinned = [x for x in (s.config.servers if s.config else ()) if ":" in x]
    if not pinned:
        return CheckRow("hosts", "Server IP pins", "info", "no pinned servers")
    if s.hosts_block:
        return CheckRow("hosts", "Server IP pins", "pass", f"{len(pinned)} pinned in /etc/hosts")
    return CheckRow(
        "hosts",
        "Server IP pins",
        "warn",
        "pins configured but the /etc/hosts block is missing",
        "Re-run the installer or --update-config.",
    )


def _intercept(s: SetupStatus) -> list[CheckRow]:
    out: list[CheckRow] = []
    for label, ch, required in (("IPv4", s.v4, True), ("IPv6", s.v6, False)):
        key = f"intercept-{label.lower()}"
        title = f"NTP intercept {label}"
        if ch.chain and ch.jump and ch.rules > 0:
            out.append(
                CheckRow(key, title, "pass", f"{ch.rules} rule(s), {ch.packets} packets redirected")
            )
        elif required:
            out.append(
                CheckRow(
                    key,
                    title,
                    "fail",
                    "chain or PREROUTING jump missing" if not ch.chain else "no rules",
                    "LAN clients use their own servers. The script turns the intercept off while "
                    f"{s.daemon.label} is down; re-run it once the daemon runs.",
                )
            )
        else:
            out.append(CheckRow(key, title, "info", "not configured (no IPv6 on the LAN?)"))
    return out


def _synced(n: NtpStatus) -> CheckRow:
    if n.sync.synced:
        d = (
            f", dispersion {n.sync.dispersion * 1000:.2f} ms"
            if n.sync.dispersion is not None
            else ""
        )
        return CheckRow("sync", "Synchronized", "pass", f"stratum {n.sync.stratum}{d}")
    return CheckRow(
        "sync",
        "Synchronized",
        "fail",
        "stratum 16 (not synchronized)",
        "Normal for the first minutes after a start; otherwise check the sources below.",
    )


def _sources(n: NtpStatus) -> CheckRow:
    ok = reachable(n)
    detail = f"{len(ok)} of {len(n.sources)}"
    if any(s.used is not None for s in n.sources):
        detail += f", {sum(bool(s.used) for s in n.sources)} in use"
    if len(ok) >= MIN_SOURCES:
        return CheckRow("sources", "Time sources reachable", "pass", detail)
    level = "warn" if ok else "fail"
    return CheckRow(
        "sources",
        "Time sources reachable",
        level,
        detail,
        f"At least {MIN_SOURCES} are recommended. Run 'Test NTS servers' (v) to find dead ones.",
    )


def _nts(n: NtpStatus) -> CheckRow:
    if not n.sources:
        return CheckRow("nts", "NTS on every source", "fail", "no sources")
    plain = [s.name for s in n.sources if not s.nts]
    if plain:
        return CheckRow("nts", "NTS on every source", "warn", "plain NTP: " + ", ".join(plain))
    journal = f"The key exchange may be failing; see journalctl -u {n.daemon.unit}."
    if not n.daemon.cookies:
        # Statime lists no cookies, but it has a server's address only after the key exchange.
        none = [s.name for s in n.sources if not s.address]
        return CheckRow(
            "nts",
            "NTS on every source",
            "warn" if none else "pass",
            "not connected: " + ", ".join(none)
            if none
            else f"{len(n.sources)} of {len(n.sources)} NTS",
            journal if none else "",
        )
    low = [s.name for s in n.sources if s.cookies is None or s.cookies[0] < 1]
    if low:
        return CheckRow(
            "nts",
            "NTS on every source",
            "warn",
            "no cookies yet: " + ", ".join(low),
            journal,
        )
    few = [s.name for s in n.sources if s.cookies and s.cookies[0] < LOW_COOKIES]
    detail = f"{len(n.sources)} of {len(n.sources)} NTS with cookies"
    return CheckRow(
        "nts",
        "NTS on every source",
        "pass" if not few else "warn",
        detail if not few else "low cookies: " + ", ".join(few),
    )


def _offsets(n: NtpStatus, warn_ms: float) -> CheckRow:
    offs = [(s.name, s.offset) for s in n.sources if s.offset is not None]
    if not offs:
        return CheckRow("offset", "Offsets", "warn", "no measurements yet")
    name, worst = max(offs, key=lambda x: abs(x[1] or 0.0))
    assert worst is not None
    if abs(worst) * 1000 <= warn_ms:
        return CheckRow("offset", "Offsets", "pass", f"largest {_ms(worst)} ({name})")
    return CheckRow(
        "offset",
        "Offsets",
        "warn",
        f"{name} is {_ms(worst)} off (limit {warn_ms:g} ms)",
        "One outlier is normal for a distant server; many at once is not.",
    )


def _nak(n: NtpStatus, prev: int | None) -> CheckRow:
    total = sum(s.counters.get("NTS NAK", 0) for s in n.servers)
    if total == 0:
        return CheckRow("nak", "No NTS NAKs to LAN clients", "pass", "")
    grew = prev is not None and total > prev
    return CheckRow(
        "nak",
        "No NTS NAKs to LAN clients",
        "warn" if grew else "info",
        f"{total} total" + (" and growing" if grew else ""),
        "A LAN device uses NTS and is being intercepted. List its MAC in "
        f"{n.daemon.prefix}INTERCEPT_EXEMPT.",
    )


def _skew(n: NtpStatus) -> CheckRow:
    skew = n.skew
    if skew is None:
        return CheckRow("skew", "Clock vs this host", "info", "unknown")
    a = abs(skew)
    level = "pass" if a <= SKEW_WARN else ("warn" if a <= SKEW_FAIL else "fail")
    return CheckRow(
        "skew",
        "Clock vs this host",
        level,
        f"{skew:+.1f} s",
        ""
        if level == "pass"
        else "Either clock is off; this host's NTP may be the one that is wrong.",
    )


def _age(seconds: int) -> str:
    if seconds >= 86400:
        return f"{seconds // 86400}d {seconds % 86400 // 3600}h"
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    return f"{seconds // 60}m"
