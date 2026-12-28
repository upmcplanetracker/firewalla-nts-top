# Configuration

All settings are environment variables. Any of them can instead be `<NAME>_FILE=/path` (the file's
content is the value). Unknown or invalid values stop the start with the variable name, never
its value. `ntstop check-config` prints the effective settings.

| Variable | Default | Meaning |
| --- | --- | --- |
| `FW_HOST` | required | Firewalla address (IP or name) |
| `FW_PORT` | `22` | SSH port |
| `FW_USER` | `pi` | SSH user; needs passwordless `sudo` for the NTS script |
| `FW_NAME` | `Firewalla` | Label in the header |
| `FW_SSH_KEY` | `/run/secrets/fw_ssh_key` | Private key. Must be a non-empty, readable file, as must every key and known_hosts file here: a missing bind-mount source (Docker mounts a directory) stops the start |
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
| `LOCK_WAIT` | `60` | Seconds the NTS script may wait for another run of itself on a save, 0-900 (needs a script with `--lock-wait`; older ones wait their own 15 min) |
| `WEB_STATUS_JSON` | `on` | Serve `/status.json` next to the web UI (below) |
| `WEB_ENABLED` | `false` (`true` in the image) | Serve the UI over HTTP (`ntstop web`) |
| `WEB_BIND` | `localhost:8084` (`*:8084` in the image) | `host:port`; `*` = IPv4 and IPv6 |
| `WEB_PUBLIC_URL` | derived | Set when behind a proxy that changes the address |
| `WEB_ALLOWED_HOSTS` | empty | Other names the page may be opened by, comma separated: `nts.example.org`, `*.example.org`. Always allowed: IP addresses, names without a dot, private endings (`.lan`, `.local`, `.home.arpa`, `.internal`, `.home`, `.corp`, `.localdomain`, `.localhost`) and the name in `WEB_PUBLIC_URL`. `*` turns the check off |
| `TZ` | `UTC` | Display time zone |
| `LOG_LEVEL` | `INFO` | |

Only the page's own address may connect to the UI. If the page stays blank and the log says
`refused a connection from the page ...`, open it at the address the log names, or set
`WEB_PUBLIC_URL` to the one you use.

If the page says it was opened under a name it does not know, add that name to `WEB_ALLOWED_HOSTS`.
The check stops DNS rebinding: a website that points its own name at this computer, so that your
browser takes nts-top for a part of that site.

Variables that start like these settings (`FW_`, `CONFIG_`, `WEB_`, ...) but are not one of them
are listed as `WARNING` lines at startup and by `ntstop check-config`, so a typo such as
`CONFIG_EDITS=on` does not go unnoticed.

## Health and `/status.json`

- `ntstop healthcheck`: healthy when the Firewalla answers `ntp-ctl status` (the default
  `HealthCmd`). `ntstop healthcheck --strict` is also unhealthy when the Firewalla is not
  synchronized or fewer than 3 sources answer; use it as the `HealthCmd` if you want that.
- `GET /status.json` (same port and the same "no login" rule as the page): `ok`, `state`,
  `synchronized`, `stratum`, `sources`, `reachable`, `worst_offset_ms`, `skew_s`, `rtt_ms`,
  `clients_served`, Check counts and the WARN/FAIL rows. Always `200`; with `?strict=1` it
  answers `503` when `ok` is false (for uptime monitors). It uses the shared `ntp-ctl` answer
  and runs the script's `--status` at most every `SETUP_POLL_MINUTES`.

gethomepage `services.yaml` example:

```yaml
- NTS time:
    href: http://192.168.1.39:8084
    widget:
      type: customapi
      url: http://192.168.1.39:8084/status.json
      mappings:
        - field: state
          label: State
        - field: stratum
          label: Stratum
        - field: worst_offset_ms
          label: Worst offset
          suffix: ms
        - field: reachable
          label: Sources up
```
