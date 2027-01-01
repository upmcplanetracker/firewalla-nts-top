"""The time daemons the Firewalla may run, and what differs between them.

ntpd-rs 1.x was renamed Statime with its 2.x releases. Each has its own installer script, env file,
variable prefix and control program; everything else nts-top needs (the script's machine interface,
the layout of the env file) is the same. Which one runs is found out on the Firewalla with
:data:`DETECT`, so a box that moves from one to the other needs no change here.
"""

from __future__ import annotations

from dataclasses import dataclass

_HOME = "/home/pi/.firewalla/config"


@dataclass(frozen=True, slots=True)
class Daemon:
    """One time daemon and the NTS script that installs it."""

    kind: str  # "daemon.kind" in the script's --status --json
    label: str  # how people call it
    major: str  # the package versions its script installs start with this
    unit: str
    status_cmd: str  # for messages
    script: str
    env_file: str
    ctl_config: str
    prefix: str  # of the variables in the env file
    project: str  # the script's GitHub repository
    prereleases: bool  # its releases are pre-releases, which GitHub's "latest" leaves out
    cookies: bool  # its status lists the NTS cookies of each source

    @property
    def script_name(self) -> str:
        """File name of the installer script."""
        return self.script.rsplit("/", 1)[-1]

    @property
    def env_name(self) -> str:
        """File name of the env file."""
        return self.env_file.rsplit("/", 1)[-1]


NTPD_RS = Daemon(
    kind="ntpd-rs",
    label="ntpd-rs",
    major="1.",
    unit="ntpd-rs",
    status_cmd="ntp-ctl status",
    script=f"{_HOME}/post_main.d/install_and_enforce_ntpd-rs.sh",
    env_file=f"{_HOME}/ntpd-rs.env",
    ctl_config="/etc/ntpd-rs/ntp.toml",
    prefix="NTPD_RS_",
    project="ntpd-rs-nts-for-firewalla",
    prereleases=False,
    cookies=True,
)
STATIME = Daemon(
    kind="statime",
    label="Statime",
    major="2.",
    unit="statime",
    status_cmd="statime status",
    script=f"{_HOME}/post_main.d/install_and_enforce_statime.sh",
    env_file=f"{_HOME}/statime.env",
    ctl_config="/etc/statime/statime.toml",
    prefix="STATIME_",
    project="statime-for-firewalla",
    prereleases=True,
    cookies=False,
)
DAEMONS = {d.kind: d for d in (NTPD_RS, STATIME)}
AUTO = "auto"

# Shell: sets $k to the daemon's kind. $1 is NTS_DAEMON. The two packages conflict, so at most one
# control program is installed. With neither (before the first install, or in the middle of the
# switch) the script that Firewalla runs at boot decides; a retired one is renamed to *.disabled.
DETECT = (
    f'k=$1; if [ "$k" = {AUTO} ]; then '
    f"if command -v statime >/dev/null 2>&1; then k={STATIME.kind}; "
    f"elif command -v ntp-ctl >/dev/null 2>&1; then k={NTPD_RS.kind}; "
    f"elif [ -e {STATIME.script} ]; then k={STATIME.kind}; else k={NTPD_RS.kind}; fi; fi; "
    'echo "##DAEMON $k"; '
)


def setting_of(variable: str) -> str:
    """``NTS_SERVERS`` of ``NTPD_RS_NTS_SERVERS`` and of ``STATIME_NTS_SERVERS``."""
    for d in DAEMONS.values():
        if variable.startswith(d.prefix):
            return variable.removeprefix(d.prefix)
    return variable
