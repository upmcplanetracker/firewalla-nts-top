from __future__ import annotations

from pathlib import Path

import pytest

from ntstop import config
from ntstop.daemon import NTPD_RS, STATIME


def test_defaults(make_cfg) -> None:
    cfg = make_cfg()
    assert cfg.poll_seconds == 60
    assert cfg.web_port == 8084
    assert cfg.web_hosts == ("127.0.0.1", "::1")
    assert not cfg.config_edit
    assert cfg.script_for(NTPD_RS).endswith("/post_main.d/install_and_enforce_ntpd-rs.sh")
    assert cfg.script_for(STATIME).endswith("/post_main.d/install_and_enforce_statime.sh")
    assert cfg.env_file_for(STATIME) == "/home/pi/.firewalla/config/statime.env"
    assert cfg.ctl_config_for(STATIME) == "/etc/statime/statime.toml"


def test_standard_paths_of_either_daemon_count_as_not_set(make_cfg) -> None:
    """Settings written for ntpd-rs must keep working when the box moves to Statime."""
    cfg = make_cfg(
        NTS_SCRIPT=NTPD_RS.script,
        NTS_ENV_FILE=NTPD_RS.env_file,
        NTP_CTL_CONFIG=NTPD_RS.ctl_config,
        LAN_NTP_CTL="ntp-ctl",
    )
    assert cfg.script_for(STATIME) == STATIME.script
    assert cfg.env_file_for(STATIME) == STATIME.env_file
    assert cfg.ctl_config_for(STATIME) == STATIME.ctl_config
    assert cfg.lan_ntp_ctl == ""
    own = make_cfg(NTS_SCRIPT="/opt/nts.sh", LAN_NTP_CTL="/opt/bin/statime")
    assert own.script_for(STATIME) == own.script_for(NTPD_RS) == "/opt/nts.sh"
    assert own.lan_ntp_ctl == "/opt/bin/statime"


def test_edit_gating(make_cfg) -> None:
    off = make_cfg()
    assert not off.edit_allowed("tui")
    assert not off.edit_allowed("web")
    tui_only = make_cfg(CONFIG_EDIT="on")
    assert tui_only.edit_allowed("tui")
    assert not tui_only.edit_allowed("web")
    both = make_cfg(CONFIG_EDIT="yes", CONFIG_EDIT_WEB="1")
    assert both.edit_allowed("web")
    assert not make_cfg(CONFIG_EDIT_WEB="on").edit_allowed("tui")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FW_HOST", "bad host"),
        ("FW_USER", "Root!"),
        ("POLL_SECONDS", "5"),
        ("POLL_SECONDS", "abc"),
        ("NTS_SCRIPT", "relative/path.sh"),
        ("NTS_DAEMON", "chrony"),
        ("NTS_ENV_FILE", "/tmp/x;rm"),
        ("CONFIG_EDIT", "maybe"),
        ("WEB_BIND", "nonsense"),
        ("WEB_BIND", "example.com:80"),
        ("TZ", "Not/AZone"),
        ("LOG_LEVEL", "LOUD"),
        ("WEB_PUBLIC_URL", "ftp://x"),
    ],
)
def test_rejects(make_cfg, name: str, value: str) -> None:
    with pytest.raises(config.ConfigError) as exc:
        make_cfg(**{name: value})
    assert name in str(exc.value)
    assert value not in str(exc.value)  # values are never echoed


def test_lists_every_problem(make_cfg) -> None:
    with pytest.raises(config.ConfigError) as exc:
        make_cfg(POLL_SECONDS="1", FW_PORT="0")
    assert "POLL_SECONDS" in str(exc.value)
    assert "FW_PORT" in str(exc.value)


def test_bind_forms(make_cfg) -> None:
    assert make_cfg(WEB_BIND="*:9000").web_hosts == ("0.0.0.0", "::")
    assert make_cfg(WEB_BIND="[::1]:9000").web_hosts == ("::1",)
    assert make_cfg(WEB_BIND="10.0.0.5:9000").web_port == 9000


def test_file_indirection(make_cfg, tmp_path: Path) -> None:
    f = tmp_path / "host"
    f.write_text("192.0.2.9\n")
    cfg = make_cfg(FW_HOST_FILE=str(f))
    assert cfg.fw_host == "192.0.2.9"
    assert ("FW_HOST", "(read from file)", "file") in cfg.settings


def test_missing_host_only_matters_for_ssh() -> None:
    with pytest.raises(config.ConfigError):
        config.load({})
    assert config.load({}, require_ssh=False).fw_host == ""


def test_lan_hosts_parse(make_cfg, tmp_path) -> None:
    key = tmp_path / "key"
    known = tmp_path / "known"
    cfg = make_cfg(
        LAN_HOSTS="server1=admin@192.0.2.10, v6=admin@[fd00::1]:2222",
        LAN_SSH_KEY=str(key),
        LAN_KNOWN_HOSTS=str(known),
    )
    assert [(h.label, h.user, h.host, h.port) for h in cfg.lan_hosts] == [
        ("server1", "admin", "192.0.2.10", 22),
        ("v6", "admin", "fd00::1", 2222),
    ]
    assert not make_cfg().lan_hosts


@pytest.mark.parametrize(
    "value", ["nolabel", "a=b", "a=admin@host;rm", "a=admin@h:99999", "a=admin@h,a=admin@h2"]
)
def test_lan_hosts_rejects_bad_entries(make_cfg, tmp_path, value) -> None:
    with pytest.raises(config.ConfigError, match="LAN_HOSTS"):
        make_cfg(
            LAN_HOSTS=value,
            LAN_SSH_KEY=str(tmp_path / "key"),
            LAN_KNOWN_HOSTS=str(tmp_path / "known"),
        )


def test_lan_hosts_need_readable_key_files(make_cfg, tmp_path) -> None:
    with pytest.raises(config.ConfigError, match="LAN_SSH_KEY"):
        make_cfg(LAN_HOSTS="a=admin@h", LAN_SSH_KEY=str(tmp_path / "missing"))


def test_web_allowed_hosts(make_cfg) -> None:
    cfg = make_cfg(WEB_ALLOWED_HOSTS="UI.example, *.p1.example,")
    assert cfg.web_allowed_hosts == ("ui.example", "*.p1.example")
    assert make_cfg(WEB_ALLOWED_HOSTS="").web_allowed_hosts == ()
    assert make_cfg(WEB_ALLOWED_HOSTS="*").web_allowed_hosts == ("*",)


@pytest.mark.parametrize(
    "value", ["http://ui.example", "ui.example:8084", "a b", "*.", "ui.example.", "a.*.b"]
)
def test_web_allowed_hosts_rejects(make_cfg, value: str) -> None:
    with pytest.raises(config.ConfigError, match="WEB_ALLOWED_HOSTS"):
        make_cfg(WEB_ALLOWED_HOSTS=value)
