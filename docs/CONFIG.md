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
| `SSH_CONNECT_TIMEOUT` | `10` | Seconds, 1-120 |
| `NTS_DAEMON` | `auto` | Time daemon on the Firewalla: `auto` looks with every poll, `ntpd-rs` or `statime` fixes it. See [Switching](FIREWALLA.md#switching-from-ntpd-rs-to-statime) |
| `NTS_SCRIPT` | `auto` | Script path on the Firewalla, if not [the standard one](#standard-paths) |
| `NTS_ENV_FILE` | `auto` | Env file the script reads, if not the standard one |
| `NTP_CTL_CONFIG` | `auto` | Passed to `ntp-ctl` or `statime` as `--config`, if not the standard one |
| `POLL_SECONDS` | `60` | Time status interval, 10-3600 (only while a page is open) |
| `SETUP_POLL_MINUTES` | `5` | `--status --json` interval, 1-60; also how often [alerts](#alerts) are checked |
| `OFFSET_WARN_MS` | `5` | Source offset above this is a WARN, 0.1-1000 |
| `HISTORY_MINUTES` | `5` | Minutes between two points of the [24-hour graph](#24-hour-graph), 0-60. `0` turns it off |
| `UPDATE_CHECK` | `on` | Ask GitHub once a day for the newest release of the NTS script; **2 Check** then warns if yours is older. Nothing about your setup is sent |
| `LAN_HOSTS` | empty | Computers for the Hosts view: `label=user@host[:port]`, comma separated; IPv6 as `[addr]`. See [LAN.md](LAN.md) |
| `LAN_SSH_KEY` | `/run/secrets/lan_ssh_key` | Dedicated private key for those computers (required when `LAN_HOSTS` is set) |
| `LAN_KNOWN_HOSTS` | `/run/secrets/lan_known_hosts` | Pinned host keys for them (checked strictly; required when `LAN_HOSTS` is set) |
| `LAN_NTP_CTL` | `auto` | Command that asks for the status there: `auto` uses `statime` or `ntp-ctl`, whichever is there; or the path of one of them |
| `CONFIG_EDIT` | `off` | Allow editing in the terminal UI |
| `CONFIG_EDIT_WEB` | `off` | Also allow editing in the browser (needs `CONFIG_EDIT=on`) |
| `APPLY_TIMEOUT` | `1200` | Seconds nts-top watches a save/apply/verify run, 30-1800. A save keeps running on the Firewalla after that (or after the page closes); the script itself may wait up to 15 min for its lock |
| `ENV_BACKUPS_SHOWN` | `10` | Backups listed for restore, 1-50 |
| `LOCK_WAIT` | `60` | Seconds the NTS script may wait for another run of itself on a save, 0-900 (needs a script with `--lock-wait`; older ones wait their own 15 min) |
| `WEB_STATUS_JSON` | `on` | Serve `/status.json` next to the web UI (below) |
| `WEB_ENABLED` | `false` (`true` in the image) | Serve the UI over HTTP (`ntstop web`) |
| `WEB_BIND` | `localhost:8084` (`*:8084` in the image) | `host:port`; `*` = IPv4 and IPv6 |
| `WEB_PUBLIC_URL` | derived | Set when behind a proxy that changes the address |
| `WEB_ALLOWED_HOSTS` | empty | Other names the page may be opened by, comma separated: `nts.example.org`, `*.example.org`. Always allowed: IP addresses, names without a dot, private endings (`.lan`, `.local`, `.home.arpa`, `.internal`, `.home`, `.corp`, `.localdomain`, `.localhost`) and the name in `WEB_PUBLIC_URL`. `*` turns the check off |
| `WEB_MAX_SESSIONS` | `5` | Browser pages that may be open at once, 1-50. Each is a process of about 31 MB, so five fit in the 256 MB of the example files; raise both together. One page more shows a notice that tries again every 5 seconds |
| `NOTIFY_URL` | empty | Where [alerts](#alerts) go, for example `https://ntfy.sh/your-topic`. Empty = off |
| `NOTIFY_KIND` | `ntfy` | `ntfy`, or `webhook` for a JSON POST |
| `NOTIFY_TOKEN` | empty | Sent as `Authorization: Bearer ...`, if your server needs one |
| `NOTIFY_AFTER_MINUTES` | `15` | How long a problem must last before it is sent, 0-1440 |
| `NOTIFY_COOLDOWN_HOURS` | `6` | A problem that lasts is sent again after this time, 1-168 |
| `TZ` | `UTC` | Display time zone |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

### Standard paths

| | ntpd-rs | Statime |
| --- | --- | --- |
| `NTS_SCRIPT` | `/home/pi/.firewalla/config/post_main.d/install_and_enforce_ntpd-rs.sh` | `/home/pi/.firewalla/config/post_main.d/install_and_enforce_statime.sh` |
| `NTS_ENV_FILE` | `/home/pi/.firewalla/config/ntpd-rs.env` | `/home/pi/.firewalla/config/statime.env` |
| `NTP_CTL_CONFIG` | `/etc/ntpd-rs/ntp.toml` | `/etc/statime/statime.toml` |

With `auto`, or one of these paths, nts-top uses the path of the daemon it finds. Any other path is
used with either daemon, so change it when you switch.

Only the page's own address may connect to the UI. If the page stays blank and the log says
`refused a connection from the page ...`, open it at the address the log names, or set
`WEB_PUBLIC_URL` to the one you use.

If the page says it was opened under a name it does not know, add that name to `WEB_ALLOWED_HOSTS`.
The check stops DNS rebinding: a website that points its own name at this computer, so that your
browser takes nts-top for a part of that site.

Variables that start like these settings (`FW_`, `CONFIG_`, `WEB_`, ...) but are not one of them
are listed as `WARNING` lines at startup and by `ntstop check-config`, so a typo such as
`CONFIG_EDITS=on` does not go unnoticed.

## 24-hour graph

**5 Day** shows how far the Firewalla's clock was off over the last 24 hours: the median of its
sources' offsets, up or down from a zero line. Yellow is more than `OFFSET_WARN_MS`, and a red `×`
means the clock was not synchronized or the Firewalla did not answer.

`ntstop web` measures every `HISTORY_MINUTES`, also while no page is open (one status call over
SSH). The points are kept in the container's `/tmp`, so the graph starts over when the container
restarts. Until there are 6 hours of measurements, a line above the graph says that there is not
enough data yet and about when there will be. Measurements without an answer do not count.

## Alerts

Set `NOTIFY_URL` and nts-top tells you about these problems. It needs the web UI
(`WEB_ENABLED=true`), but no page has to be open.

| Alert | Sent when |
| --- | --- |
| time status can't be read | The Firewalla does not answer over SSH, or the time daemon does not |
| NTS script does not answer | The time status works, but the script's `--status` does not |
| ntpd-rs (or Statime) is not running | The time daemon is not active |
| ntpd-rs.env (or statime.env) is not valid | The script would refuse the file, also at the next reboot |
| NTP intercept is off | The daemon runs, but the IPv4 redirect rules are missing |
| clock not synchronized | The status says stratum 16 |
| too few time sources | Fewer than 3 sources answer, or fewer than you configured if that is less |

- nts-top looks every `SETUP_POLL_MINUTES`. A problem is sent once it has lasted
  `NOTIFY_AFTER_MINUTES`, so a reboot or an update stays quiet. When it is over you get one
  "resolved" message.
- One cause gives one alert: while the daemon is down you are not also told that the intercept is off.
- What was sent is kept in memory. After a container restart, a problem that is still there is
  sent again.
- `podman exec firewalla-nts-top ntstop test-alert` sends a test message.
- The topic in `NOTIFY_URL` works like a password. nts-top logs only the server name. To keep it out
  of the env file, use `NOTIFY_URL_FILE` and `NOTIFY_TOKEN_FILE`.
- Redirects are not followed; put the final address in `NOTIFY_URL`.
- If the Firewalla has no internet, a message to a public server can't leave either. It is tried
  again every minute until it goes out or the problem is over.

The webhook body is `{"key", "title", "message", "state": "firing" or "resolved", "source": "nts-top"}`.

## Health and `/status.json`

- `ntstop healthcheck`: healthy when the Firewalla's time daemon answers (the default
  `HealthCmd`). `ntstop healthcheck --strict` is also unhealthy when the Firewalla is not
  synchronized or fewer than 3 sources answer; use it as the `HealthCmd` if you want that.
- `GET /status.json` (same port and the same "no login" rule as the page): `ok`, `state`,
  `synchronized`, `stratum`, `sources`, `reachable`, `nts_sources`, `worst_offset_ms`, `skew_s`,
  `rtt_ms`, `clients_served`, `script_version`, `daemon` (`ntpd-rs` or `statime`), `daemon_version`,
  `ntpd_rs_version` (the same, only with ntpd-rs), `daemon_active`, `env_valid`, `pending_apply`,
  `checks` (counts) and `problems` (the WARN/FAIL rows), plus `name`,
  `host`, `time` and `version`. What could not be measured is missing. Always `200`; with `?strict=1` it
  answers `503` when `ok` is false (for uptime monitors). It uses the shared status answer
  and runs the script's `--status` at most every `SETUP_POLL_MINUTES`.

gethomepage `services.yaml` example:

```yaml
- NTS time:
    href: http://192.168.1.10:8084
    widget:
      type: customapi
      url: http://192.168.1.10:8084/status.json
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
