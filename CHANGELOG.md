# Changelog

Breaking changes and security fixes, newest first. For everything else, see the
[releases](https://github.com/upmcplanetracker/firewalla-nts-top/releases).

## v1.4.0

No breaking changes, and nothing to change in your Quadlet, compose or env file.

**New**

- **Works with Statime 2.x as well as ntpd-rs 1.x.** nts-top looks with every poll which of the two
  the Firewalla runs, and uses the script, env file and status command of that one. After you switch
  with [statime-for-firewalla](https://github.com/upmcplanetracker/statime-for-firewalla), nts-top
  carries on by itself; see [Switching](docs/FIREWALLA.md#switching-from-ntpd-rs-to-statime).
  Statime 2.0 is still a beta.
- **4 Hosts** also reads computers that run Statime. With a `command="ntp-ctl status"` in
  `authorized_keys`, change that line when the computer moves ([docs/LAN.md](docs/LAN.md)).
- `NTS_DAEMON` fixes the daemon, if you don't want it looked up.
- `/status.json` has `daemon` and `daemon_version`. `ntpd_rs_version` stays, but only with ntpd-rs.

**Fixed**

- Closing a page at the wrong moment could end it with an error instead of quietly.

## v1.3.3

No breaking changes, and the app works as before.

- The tests use made-up names and addresses.

## v1.3.2

No breaking changes, and nothing to change in your Quadlet or compose file.

- **5 Day names the day of a time that is not today**: "ready about 02:02 tomorrow", "since 22:10
  yesterday".

## v1.3.1

No breaking changes, and nothing to change in your Quadlet or compose file.

- **5 Day says when there is not enough data for a good graph**, and about when there will be: it needs
  6 hours of measurements, and starts over when the container restarts.

## v1.3.0

No breaking changes, and nothing to change in your Quadlet or compose file. Two things now happen
without an open page; both can be turned off.

**New**

- **5 Day: the clock's offset over the last 24 hours** as a graph. nts-top now runs `ntp-ctl status`
  every 5 minutes for it, also while no page is open. `HISTORY_MINUTES=0` turns it off.
- **2 Check warns when the NTS script on the Firewalla is outdated.** For that, nts-top asks GitHub
  once a day which release is the newest. `UPDATE_CHECK=off` turns it off. The script reports its
  version since 2.3.4; an older one shows as "older than 2.3.4".
- `/status.json` has `script_version`.

## v1.2.2

No breaking changes, and the app works as before.

- The docs give the allowed range of every number, and the examples use neutral names and addresses.

## v1.2.1

No breaking changes, and the app works as before.

- A weekly Trivy scan of the dependencies and the image now runs on GitHub, so new vulnerabilities are
  noticed between releases.

## v1.2.0

No breaking changes, and nothing to change in your Quadlet or compose file.

**New**

- **Alerts** through ntfy or a webhook, for example when the clock loses sync, too few sources answer
  or the NTP intercept is off. Set `NOTIFY_URL` to turn them on; see
  [Alerts](docs/CONFIG.md#alerts).
- **At most 5 browser pages at once** (`WEB_MAX_SESSIONS`). Each page is a process of its own, and
  too many of them ran the container out of memory. If you use more than five, raise the setting and
  the container's memory limit.

**Fixed**

- An answer from the Firewalla that arrived just as a page was closing ended that page with an error
  instead of quietly.

## v1.1.0

**Breaking** (web page only)

- **The web page opens only under names it knows:** an IP address, a name without a dot, or a
  private name such as `nas.lan`. If you open it at a public DNS name (say `nts.example.org`
  through a reverse proxy), set `WEB_ALLOWED_HOSTS=nts.example.org` or `WEB_PUBLIC_URL` **before**
  you update. Otherwise the page and `/status.json` answer 403, and the page says what to set.

**Security**

- The check from v1.0.5 could be bypassed with DNS rebinding: a website that points its own name
  at the LAN address of nts-top counted as nts-top's own page. It could then read the page and,
  with `CONFIG_EDIT_WEB=on`, change the NTS setup.

## v1.0.6

No breaking changes, and nothing to change in your Quadlet or compose file.

**Fixed**

- **Zombie processes could pile up.** ssh leaves a process behind for reusing its connection. When
  that ended, nts-top inherited it as the container's first process and never cleaned it up. Zombies
  count towards the container's process limit (256 in the example files), and at the limit ssh can't
  be started any more. `tini` is now the first process and cleans them up. Restarting the container
  clears the ones you have.

## v1.0.5

**Breaking** (web page only)

- **The web page only accepts connections from its own address.** With `WEB_PUBLIC_URL` set, open
  it at that address; at another name that reaches the same port, the page may stay blank and the
  log names the address to use. A proxy that changes the `Host` header needs `WEB_PUBLIC_URL`, as
  before.

**Security**

- Any website open in a browser on your LAN could connect to the page, read it and, with
  `CONFIG_EDIT_WEB=on`, change the NTS setup. Browsers do not stop this for websockets, so nts-top
  now checks where the page came from.
- The GitHub Actions that build the image are pinned by commit.
