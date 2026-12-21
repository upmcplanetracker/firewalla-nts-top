# Configuration

All settings are environment variables. Any of them can instead be `<NAME>_FILE=/path` (the file's
first line is the value). Unknown or invalid values stop the start with the variable name, never
its value. `ntstop check-config` prints the effective settings.

| Variable | Default | Meaning |
| --- | --- | --- |
| `FW_HOST` | required | Firewalla address (IP or name) |
| `FW_PORT` | `22` | SSH port |
| `FW_USER` | `pi` | SSH user; needs passwordless `sudo` for the NTS script |
| `FW_NAME` | `Firewalla` | Label in the header |
| `FW_SSH_KEY` | `/run/secrets/fw_ssh_key` | Private key (readable file) |
| `FW_KNOWN_HOSTS` | `/run/secrets/fw_known_hosts` | Pinned host key file (checked strictly) |
| `SSH_CONNECT_TIMEOUT` | `10` | Seconds |
| `NTS_SCRIPT` | `/home/pi/.firewalla/config/post_main.d/install_and_enforce_ntpd-rs.sh` | Script path on the Firewalla |
| `NTS_ENV_FILE` | `/home/pi/.firewalla/config/ntpd-rs.env` | Env file the script reads |
| `NTP_CTL_CONFIG` | `/etc/ntpd-rs/ntp.toml` | Passed to `ntp-ctl --config` |
| `POLL_SECONDS` | `60` | `ntp-ctl status` interval, 10-3600 (only while a page is open) |
| `SETUP_POLL_MINUTES` | `5` | `--status --json` interval, 1-60 |
| `OFFSET_WARN_MS` | `5` | Source offset above this is a WARN |
| `LAN_HOSTS` | empty | Computers for the Hosts view: `label=user@host[:port]`, comma separated; IPv6 as `[addr]`. See [LAN.md](LAN.md) |
| `LAN_SSH_KEY` | `/run/secrets/lan_ssh_key` | Dedicated private key for those computers (required when `LAN_HOSTS` is set) |
| `LAN_KNOWN_HOSTS` | `/run/secrets/lan_known_hosts` | Pinned host keys for them (checked strictly; required when `LAN_HOSTS` is set) |
| `LAN_NTP_CTL` | `ntp-ctl` | Command run there as `<LAN_NTP_CTL> status` |
| `CONFIG_EDIT` | `off` | Allow editing in the terminal UI |
| `CONFIG_EDIT_WEB` | `off` | Also allow editing in the browser (needs `CONFIG_EDIT=on`) |
| `APPLY_TIMEOUT` | `1200` | Seconds nts-top watches a save/apply/verify run. A save keeps running on the Firewalla after that (or after the page closes); the script itself may wait up to 15 min for its lock |
| `ENV_BACKUPS_SHOWN` | `10` | Backups listed for restore |
| `WEB_ENABLED` | `false` (`true` in the image) | Serve the UI over HTTP (`ntstop web`) |
| `WEB_BIND` | `localhost:8084` (`*:8084` in the image) | `host:port`; `*` = IPv4 and IPv6 |
| `WEB_PUBLIC_URL` | derived | Set when behind a proxy that changes the address |
| `TZ` | `UTC` | Display time zone |
| `LOG_LEVEL` | `INFO` | |
