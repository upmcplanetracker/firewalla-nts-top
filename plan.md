# plan.md: firewalla-nts-top

Status: v0 plan. Branch `docs/plan`. Never push to `main`.

Template: [firewalla-unbound-blocktop](https://github.com/upmcplanetracker/firewalla-unbound-blocktop).
Target: [ntpd-rs-nts-for-firewalla](https://github.com/upmcplanetracker/ntpd-rs-nts-for-firewalla) (the "NTS script").

## 1. Goal

A hardened container on another Linux host (same pattern as blocktop) that gives a live view of the
Firewalla's NTS time sync, checks that the NTS setup is healthy, and edits `ntpd-rs.env` with forms
instead of by hand, then applies it. Stack: Python 3.13, Textual, textual-serve (TUI via
`podman exec` and in the browser). Same 1000:1000, read-only rootfs, no caps, GHCR-only release flow.

Non-goals (v1): history/database, alerts, Prometheus, multi-Firewalla, installing the script or
ntpd-rs, editing anything but `ntpd-rs.env`, user login (LAN/proxy only, like blocktop).

## 2. Decisions (user-confirmed Dec 20 2026)

| Topic | Decision |
|---|---|
| UI | Textual + textual-serve, identical stack to blocktop |
| Script contract | Read-only/validate/install flags added to the NTS script by PR; the script owns the env grammar and every root-side safety step, nts-top is a remote control |
| Scope | Plan, then build through PRs: NTS-script PR first, then this repo |
| Statime 2.0 | Backend seam now (section 8), ntpd-rs 1.x only in v1 |

## 3. Architecture

```
Firewalla (pi, LAN SSH)
  ntp-ctl status                      every 60 s while a session is open   (read-only)
  sudo script --status --json         every 5 min + Check screen + after apply
  sudo script --validate/--install-env/--update-config   only on Save
  sudo script --verify-sources        only when asked (NTS-KE probe of every entry)
        ^ ssh (BatchMode, pinned host key, ControlMaster)
nts-top process (one per TUI/browser session)
  poller ──> backend parser ──> Textual screens (Status | Check | Config | Help)
```

No daemon, no database, no disk state except the SSH control socket in `/tmp`. Every session is its
own process (textual-serve starts one per browser tab; `podman exec` starts one per terminal), so
**polling happens only while a page is open** and stops the moment it is closed. A small
in-memory ring (last 60 samples) feeds offset sparklines. A shared 15 s file cache in `/tmp`
keeps several open tabs from multiplying SSH calls.

Why no supervisor/daemon: blocktop needs one for hourly log ingest; nts-top has nothing to do
when nobody is looking. `CMD` is `web` (textual-serve) or `tui`.

## 4. Firewalla-side changes (PR to ntpd-rs-nts-for-firewalla)

All read-only except `--install-env`. Add `SCRIPT_API=1`. JSON on stdout, logs stay on stderr.

| Flag | Root | Does |
|---|---|---|
| `--status --json` | yes (iptables counters) | No lock, no changes. Reports: `api`, `now`, package (installed, version), daemon (`kind` ntpd-rs, unit, active, enabled, age_s), env (path, sha256, mtime, valid, errors, warnings, parsed config), applied (`env_sha256` from the new marker, `pending_apply`), intercept (v4/v6 chain present, rule count, packets), hosts block present, competing time services state, observation path |
| `--validate --env FILE --json` | yes | Copies FILE (regular, not a symlink, absolute path, <= 256 KiB) to a root-owned temp once, then runs the real `load_env` on that copy in a child shell. JSON: `ok`, `errors[]`, `warnings[]`, parsed config. Never touches the live env |
| `--install-env FILE --expect-sha SHA [--apply]` | yes | Under the script lock: stage + validate as above, compare-and-swap on the live file's sha256 (`none` if absent), backup `ntpd-rs.env.bak-YYYYMMDD-HHMMSS` (same naming as `--fix`), `mv -f` atomic replace (root, 644), then with `--apply` the `--update-config` path. Prints `{"installed":..,"changed":..,"backup":..}`. A failed apply keeps the new env, ntpd-rs stays on the previous `ntp.toml` (existing `restore_previous_config`), and `pending_apply` shows in status |
| marker | n/a | `apply_and_enforce` writes `${STATE_DIR}/applied-env.sha256` on success; `--rollback` removes it |

Restoring a backup is the same flow: `--install-env <backup path> --expect-sha <current> --apply`.

Env file safety (the file is sourced as root): nts-top generates only new array entries and
scalar values from strict field regexes (no quotes, `$`, backtick, `;`, spaces, newline), writes the
candidate to a pi-owned staging file, and the script re-validates a root-owned copy. nts-top also
checks the validated parse against what it intended to write (same idea as `--fix`'s
"must list exactly the expected servers") and refuses to install on a mismatch.

## 5. Remote commands (docs/FIREWALLA.md will list them)

Every command is built from validated config, `shlex.quote`d; user text goes to the Firewalla only
as file bytes on stdin.

| When | Command |
|---|---|
| Every 60 s | `date +%s; timeout 8 ntp-ctl --config /etc/ntpd-rs/ntp.toml status` (retried once with `sudo -n` if the socket refuses pi) |
| Every 5 min, Check, after apply | `sudo -n <SCRIPT> --status --json` |
| Check: "Test NTS servers" | `sudo -n <SCRIPT> --verify-sources` (streamed; exit 3 = needs attention, not an error) |
| Config open / before save | `cat -- <ENV>` (sha256 computed locally on the exact bytes) |
| Save | `cat > <ENV_DIR>/.ntstop-stage.<hex>` (stdin), `sudo -n <SCRIPT> --validate --env <stage> --json`, `sudo -n <SCRIPT> --install-env <stage> --expect-sha <sha> [--apply]`, `rm -f <stage>` always |

`SCRIPT` default `/home/pi/.firewalla/config/post_main.d/install_and_enforce_ntpd-rs.sh`,
`ENV` default `/home/pi/.firewalla/config/ntpd-rs.env`. Prerequisite: key-based SSH as `pi` and
passwordless sudo (Firewalla default). Never apt/dpkg on the Firewalla.

## 6. Screens

**1 Status** (default). Header: synced / not synced, stratum, dispersion, delay, Firewalla clock vs
this host's clock, last poll, countdown to next poll, pause (`p`). Sources table: name, address,
`[NTS]`, offset, uncertainty, delay, poll, missing polls, cookies (n/8), health colour (missing
polls > 0, cookies < 4, offset beyond 5 ms, never reached), offset sparkline. LAN server block:
Received/Accepted/NTS NAK with delta since the last poll; NTS NAK growing is flagged with a hint
pointing at `NTPD_RS_INTERCEPT_EXEMPT`. `r` refresh now.

**2 Check** (validate the setup). One list of PASS/WARN/FAIL rows from `--status --json` plus the
latest `ntp-ctl status`:
daemon active and enabled; synchronized; at least 3 sources reachable; every source NTS with cookies;
intercept chains present and packet counter moving (IPv4, IPv6); stock timesyncd/chrony not
running; env valid; config applied (`pending_apply` false); hosts pin block present; script API
supported; ntpd-rs version supported (1.x); clock skew Firewalla vs this host; SSH round trip.
`v` runs `--verify-sources` with streamed output and a per-server OK/STALE/DEAD/FAIL table.
Each FAIL row says what to do.

**3 Config** (edit). Only with `CONFIG_EDIT=on`. Tabs: Servers (host, pinned IP, enabled; add, edit,
enable/disable, delete, reorder), Pools (address, count 1-16, srv/nosrv), Intercept exempt (MAC,
IPv4, IPv6, ranges, with a "pick from clients seen in NTS NAK"-style hint only as docs), Settings
(`NTPD_RS_IPV6_ULA_PREFIX` auto/off/custom, `NTPD_RS_VERIFY_RESOLVER`, `NTPD_RS_VERSION`,
`NTPD_RS_OBSERVATION_PATH`; `DEB_URL`/`DEB_SHA256` shown read-only). Edits are staged in memory with a
dirty banner. `d` shows a unified diff of the env file. `S` saves and applies, `W` saves without
applying (shows `pending_apply`), `u` discards, `b` lists backups and restores one. Save opens a run
screen that streams validate, install and apply, then returns to Status and shows "waiting for
sync" until stratum < 16. Disabled servers use the `--fix` convention: `# "host:ip"  # reason`.
Layouts the line editor does not recognise (entries built from variables, odd one-liners) make
the screen read-only with a message, instead of guessing.

**4 Help.** Keys and what each remote call does.

Narrow terminals and the browser: same rules as blocktop (hide the bar and sparkline under 90
columns, wrap long names).

## 7. Config (all ENV, `<NAME>_FILE` supported; full table in docs/CONFIG.md)

`FW_HOST`, `FW_PORT`, `FW_USER`, `FW_NAME`, `FW_SSH_KEY`, `FW_KNOWN_HOSTS`, `TZ`,
`NTS_SCRIPT`, `NTS_ENV_FILE`, `NTP_CTL_CONFIG` (`/etc/ntpd-rs/ntp.toml`),
`POLL_SECONDS` (60, min 10), `SETUP_POLL_MINUTES` (5), `SSH_CONNECT_TIMEOUT`, `OFFSET_WARN_MS` (5),
`CONFIG_EDIT` (off), `CONFIG_EDIT_WEB` (off), `APPLY_TIMEOUT` (1200), `ENV_BACKUPS_SHOWN` (10),
`WEB_ENABLED`, `WEB_BIND` (default port 8084), `WEB_PUBLIC_URL`, `LOG_LEVEL`.

Web edits are a bigger deal than blocktop's: a page with no login that can rewrite the router's
time config and run root commands. So editing is off by default and, even with `CONFIG_EDIT=on`,
stays off in the browser unless `CONFIG_EDIT_WEB=on`. The web child process gets `NTSTOP_WEB=1`
from the launcher, never from the browser.

## 8. Backend seam (Statime 2.0)

`ntstop/backends/base.py`: `Backend` protocol with `status_command()`, `parse_status(text)`,
`capabilities` (`live_reload: bool`, `config_format`), and `apply_mode` (`restart` or `reload`).
`ntpdrs.py` is the only implementation in v1 (ntp-ctl text parser, tested on fixtures from
`ntp-ctl status` 1.9.0, including pools and the IPv6 server block). The backend is chosen from
`daemon.kind` in `--status --json`; an unknown kind makes Status read-only with a clear message.
When statime-for-firewalla grows the same flags, a `statime.py` backend plus
`live_reload=True` lets Save apply without a restart and the run screen say so. Nothing else changes.
Parsing text rather than JSON is deliberate: the NTS script's own health check parses the same
output, and a pi-readable observe socket is not guaranteed.

## 9. Modules

```
ntstop/
  cli.py           tui | web | check-config | healthcheck | version
  config.py        ENV -> frozen Config (copy of blocktop's style: strict, no value echo)
  remote.py        ssh_prefix, run_rc, stream (adapted from blocktop; typed commands below)
  fw.py            typed calls: ntp_status(), setup_status(), read_env(), stage/validate/install, verify_sources()
  backends/        base.py, ntpdrs.py
  model.py         dataclasses: SyncStatus, Source, ServerStats, SetupStatus, CheckRow
  checks.py        SetupStatus + SyncStatus -> CheckRow list (pure, unit-tested)
  envfile.py       line editor for ntpd-rs.env (arrays, scalars, disabled entries, diff)
  fields.py        strict field regexes and per-field validation (mirrors the script's parsers)
  poller.py        timers, shared cache, pause, ring buffer
  ui/app.py, ui/status.py, ui/check.py, ui/config.py, ui/run.py, ui/help.py
  web.py           textual-serve launcher (sets NTSTOP_WEB=1)
tests/             fixtures/ (real ntp-ctl output, script JSON), fake-Firewalla harness
docs/              CONFIG.md, FIREWALLA.md, ARCHITECTURE.md, screenshot.svg
```

Test harness: like blocktop, `prefix=["bash","-c"]` runs the exact command strings locally, with a
stub `ntp-ctl` and a stub script that serves fixture JSON and records its arguments. A second
layer tests the real script's new flags in the NTS repo (`tests/run-tests.sh`).

## 10. Security

- Same container hardening as blocktop: 1000:1000, read-only rootfs, tmpfs `/tmp`, `cap_drop ALL`,
  `no-new-privileges`, pids and memory limits, hash-pinned deps, no pip in the image.
- SSH: dedicated key, pinned host key, `BatchMode`, no agent/forwarding. The key is a `pi` key and
  `pi` has passwordless sudo, so anyone who can drive nts-top with editing on can change router time
  and firewall rules. State this at the top of SECURITY.md.
- No login on the web port: LAN or authenticating proxy only (blocktop's rule). Editing off by default
  and off in the browser by default (section 7). Optional basic-auth is not in v1.
- Every env value is regex-checked in Python and again by the script; the script re-validates a
  root-owned copy, so the staged file cannot change between check and install.
- Remote output is never interpolated into commands. Parsers are bounded (size caps, line caps).
- Logs never contain env contents or key paths beyond file names.

## 11. Release and repo hygiene

MIT, hobby-project note, "no thanks needed", AI warning, short README (title, summary, thanks to the
ntpd-rs developers, AI warning), details in docs. GHCR only, image on `v*` tags, `:latest` matches
the tag, amd64 only unless arm64 can be tested (note in docs). CodeQL weekly, no Trivy on every push,
Dependabot (pip, docker, actions). Immutable releases on. Quadlet `firewalla-nts-top.container` and
`compose.yaml`; deployment name `firewalla-nts-top`, own Podman network, port 8084, same layout as
his blocktop Quadlet.

## 12. Verification

- Unit tests (parsers, envfile edits round-trip byte for byte, checks, config, fields), UI tests with
  Textual's pilot, fake-Firewalla integration, ruff + mypy strict, pytest in CI.
- Script: bash tests for `--status --json`, `--validate`, `--install-env` (CAS conflict, bad input,
  symlink, oversize, backup written, atomic replace, `--apply` failure path), shellcheck.
- Manual on the real Firewalla (checklist in tasks.md): read-only Status first, then one Config save
  that adds and removes a harmless server, then restore from backup.

## 13. Open items and risks

- pi may not be able to read `/run/ntpd-rs/observe`; the `sudo -n` retry covers it, verify on the box.
- The `ntp-ctl status` text format is parsed; a ntpd-rs 1.x change could break it. Fixtures plus a
  Check row "status parse OK" make that visible instead of silent.
- Several open tabs poll independently; the 15 s shared cache bounds the load.
- Statime 2.0 config format and live-reload mechanism are unknown until it ships; section 8 is the
  only place that must change.
- Deferred: alerts (ntfy) on loss of sync, history database, Prometheus, basic-auth, multi-Firewalla.

## 14. Hosts view (read-only pulls from other LAN computers)

Decided Dec 20 2026: manual, one host at a time, no polling, no editing.
- `LAN_HOSTS=label=user@host[:port],...`; dedicated `LAN_SSH_KEY` + pinned `LAN_KNOWN_HOSTS`
  (only mounted when used; never `~/.ssh`).
- View 4: table of hosts; Enter/`l` runs `<LAN_NTP_CTL> status` over ssh in a streaming dialog.
  Own ssh argv (`lan_prefix`): key only, strict host key, no ControlMaster, no forwarding.
- Target side: `authorized_keys` line `restrict,command="ntp-ctl status" ...` (docs/LAN.md).

## 15. Boundary hardening (Dec 20 2026, branch `fix/boundary-hardening`)

Audit of every external boundary (SSH/remote output, env file I/O, cache file, timestamps,
environment, container restarts). Fixes, by failure class:

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | SSH errors | `RemoteError` is not an `FwError`; refresh, Config load, verify, validate and save workers catch only `FwError`, so a dropped SSH connection kills the app (Textual exits on a worker exception) and can leave `_busy_*` stuck | `Firewalla` converts `RemoteError` to `FwError(kind)`; every worker catches `Exception` and always clears its busy flag |
| 2 | Interrupted save | Closing the tab, a container restart/auto-update or `APPLY_TIMEOUT` kills ssh; the root script then dies on SIGPIPE at its next log line, possibly between install and apply | install runs detached on the Firewalla (`setsid`, output to a file, `tail --pid` streams it); losing the connection only stops the watching. Result reports `lost` instead of failure |
| 3 | Save outcome | After any failed or unknown install the UI drops the edited document (`_after_install` always sets `doc=None`): a CAS conflict or lost connection silently discards the user's edits | Reconcile after every install by re-reading the live file: live == edited text -> saved; live == base -> not saved, edits kept; else conflict, edits kept and shown |
| 4 | Edit during validate | Validation runs without a modal; edits made meanwhile are shown in the review diff but the older snapshot is installed, then the newer edits are dropped | Abort when the document changed during validation; the diff is built from the snapshot that will be installed |
| 5 | Stage transfer | The stage copy is never checked; plan section 4 promised a validated-parse comparison that the code does not do | Stage is written and its sha256 checked in the same remote call; install refuses a stage whose hash differs; validated arrays must equal the document's enabled entries |
| 6 | Env layouts | Indexed (`NAME[3]=`), `readonly`/`local`/`typeset`/`unset` lines and a UTF-8 BOM are invisible to the editor, so a save can drop entries bash sees | Any unrecognised non-comment line naming a tracked variable makes the document read-only |
| 7 | Clock skew | Skew = integer `date +%s` vs the time the answer *arrived*; a cached answer (healthcheck fills it every 60 s) is compared with a later local time, so skew is off by the cache age (false WARN) | Remote `date +%s.%N` before and after `ntp-ctl`; skew = remote midpoint - local midpoint; the cache stores the local timestamps |
| 8 | Cache freshness | Freshness uses wall-clock mtime: a host clock stepped back serves a stale answer until it catches up; tmp file name is per-process, so two threads can interleave writes | Freshness by `CLOCK_MONOTONIC` stored in the entry (shared by every process of one boot); `mkstemp` tmp files |
| 9 | Remote noise | A login script printing to stdout breaks `--status --json` parsing and the skew header | JSON: whole output, else the last line that parses as an object; header: the line right before `##NTP` |
| 10 | Stream edge cases | `proc.wait` timeout after both pipes close raises an uncaught `TimeoutExpired`; an exception in `on_line` leaves ssh running | `stream` kills and reaps the child on every exit path |
| 11 | Destructive keys | `u` discards edits with no prompt; restoring a backup silently drops unsaved edits | Confirm when dirty |
| 12 | Backup list | One failing `find` makes the whole Config tab fail to load | Backups are best effort |
| 13 | Healthcheck | `ntp-ctl status` may take ~30 s worst case, equal to the health timeout | Healthcheck uses a 25 s deadline |
| 14 | Leftovers | Interrupted runs leave stage files in the Firewalla's config dir and run logs in `/tmp` | Remove ours older than an hour/day on the next run; read the env file with a size cap (`head -c`) |

Out of scope here (NTS script repo): persist the last `--install-env` result for clients that
reconnect; a `--no-wait` lock option.

## 16. Improvements (Dec 20 2026, branch `feat/improvements`, stacked on section 15)

Statime backend excluded (later). Each item is optional for older NTS scripts: script extras are
used only when `--status` lists them in `features`.

| Item | Design |
|---|---|
| Offset history | In-memory ring (60 points) per source, appended only for a new measurement (Firewalla timestamp changed, so shared-cache hits don't repeat a point); `Trend` sparkline column |
| Counter deltas | Servers table shows `+n` since the previous measurement for Received and NTS NAK |
| `healthcheck --strict` | Also unhealthy when not synchronized or fewer than 3 sources answer; no sudo call |
| `/status.json` | Added to textual-serve's aiohttp app (`WEB_STATUS_JSON`, default on). ntp from the shared cache, `--status` at most every `SETUP_POLL_MINUTES`, both off the event loop. `?strict=1` answers 503 when unhealthy (uptime monitors); always 200 otherwise (dashboard widgets) |
| Hosts view | Pull output parsed with the ntpd-rs backend: synced, stratum, worst offset, offset to the Firewalla when it is one of the host's sources |
| Backups | Pick from a list; restore shows the diff live -> backup first; sorted by the stamp in the name (creation), mtime shown as "content from" |
| Missing env file | Read as empty with hash `none`; the first save creates it (`--expect-sha none`) |
| Unknown variables | Names with this program's prefixes that it does not read are listed as warnings (typos like `CONFIG_EDITS`) |
| Script extras | `--lock-wait LOCK_WAIT` on install (default 60); Check rows for `env.legacy` and `last_install` |

## 17. Add is bound to the highlighted list (branch `feat/improvements`)
`a` adds to the list of the highlighted row (server, pool, exempt). On a setting row it only
notifies and opens no dialog (it used to fall back to adding a server). An empty list shows a
placeholder row (`new:NAME`, "none; press a to add") so it stays addable; edit/delete/move/toggle
ignore it.

## 18. Second boundary audit (Dec 22 2026, branch `fix/boundary-hardening-2`)

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | Env file load over a slow link | Two loads can be in flight (leave and reopen Config while loading). The second answer replaces the document, and edits made after the first are gone without a word | Loads carry a generation; only the newest is accepted |
| 2 | Failed env file load | One SSH failure at the first load locks the Config tab until restart: reopening the tab skips loading while an error is set, and `u` does nothing without a document | Reopening the tab or `u` tries again |
| 3 | Failed polls | Check keeps the rows of the last good answer, so "Synchronized PASS" stays up while ntpd-rs is down or SSH fails; the error itself is not listed. Same for the script's `--status`, also in `/status.json` | A FAIL row says the data is old and why |
| 4 | `/status.json` with the Firewalla unreachable | Failures aren't cached and requests are serialized, so each monitor retry queues another call of up to 30 s and the backlog grows | A failed answer is shared for 15 s |
| 5 | Setup poll failure | One lost connection shows as a failure for `SETUP_POLL_MINUTES` | Retry after 60 s |
| 6 | Run dialog | A line that arrives before the dialog is mounted raises in the worker, which ends the app | Lines are kept until it is mounted |
| 7 | `NTS_ENV_FILE` with another name | Backups are matched against a fixed `ntpd-rs.env.bak-*`: none are ever listed | Pattern built from the configured name |
| 8 | `last_install` | `rc` 0 without `installed` (script disabled while it waited for the lock) reads as "succeeded" | Needs `installed` too |
| 9 | Shipped Python | The image runs Python 3.15, CI tests 3.13; a base image bump is first exercised by a release | CI takes the version from the Dockerfile |
| 10 | `.env.example` | `APPLY_TIMEOUT=300` contradicts the default (1200) and is shorter than the script's lock wait: watching stops early | Commented out, default shown |

## 19. Third boundary audit (Dec 23 2026, branch `fix/boundary-hardening-3`)

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | Re-read after a save over a slow link | The run dialog could be closed before the env file was read back; the answer then replaced the document, and edits made in between were gone without a word | The dialog stays locked until the file is read back and reconciled |
| 2 | Page closed with unsaved edits (tab closed or suspended, terminal dropped) | textual-serve ends the app process; the edits existed only there | `ntstop/draft.py`: every change is mirrored to `run_dir`; the next page offers it. `flock` tells a live page's draft from an abandoned one. Never applied over a file that changed since |
| 3 | Key / known_hosts mounts | A missing host file (Docker mounts an empty directory) or an empty one (`ssh-keyscan` while the box was down) passes `check-config`; every poll then fails with an ssh message that points elsewhere | Startup requires a non-empty regular file and names the variable |

Not done here: a cap on open pages. Each one is a process of about 30 MB (measured), so the 256 MB
limit of the Quadlet/compose file is reached at six or so. Added in section 23.

## 20. Security review (Dec 24 2026, branch `fix/websocket-origin`, v1.0.5)

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | Websocket of the web page | textual-serve accepts `/ws` from any page. Reproduced with `Origin: http://evil.example`: full screen received, input accepted | `ntstop/origin.py`: the page must be at the request's `Host` or `WEB_PUBLIC_URL`. No `Origin` (not a browser) is still accepted |
| 2 | Actions in the job that publishes the image | Pinned by tag, which can be moved | Pinned by commit |

Not covered here: DNS rebinding (the page then has the UI's own `Host`). Fixed in section 22.

## 21. Zombie processes (Dec 25 2026, branch `fix/zombie-processes`, v1.0.6)

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | The process ssh keeps for `ControlPersist` | PID 1 of the container inherits it. PID 1 was ntstop, which only waits for what it started, so each connection that ended left zombies (reproduced with a real sshd). blocktop had 1,173 | `tini` as PID 1, in the image, so no Quadlet has to change. No `SIGCHLD`/`waitpid(-1)` in Python: either can take the exit status `subprocess` is waiting for |

ntstop's own children are all waited for, also after a timeout, a kill or an exception.
`tests/zombie_cycles.py` checks both, under the image's init and in the finished image. Pull requests
now build the image to run it.

## 22. DNS rebinding (Dec 28 2026, PR #18, v1.1.0)

| # | Boundary | Failure today | Fix |
|---|---|---|---|
| 1 | `Host` header of the web page | A website that points its own name at the LAN address passes the origin check of section 20: page and `Host` agree. It could read the page and use the editor | Every request must use an IP address, a private name, or a name from `WEB_ALLOWED_HOSTS` / `WEB_PUBLIC_URL`; anything else gets 403 |

## 23. Alerts and a page limit (Dec 28 2026, branch `feat/alerts-and-session-limit`, v1.2.0)

**Alerts.** nts-top only told you something when you looked. The two failures that matter are quiet:
the clock drifts for days without sync, and with the intercept off LAN clients just use other
servers.

- A thread of `ntstop web`, not a daemon: one process fewer, and it shares the answers of
  `/status.json`. Nothing runs without `NOTIFY_URL`.
- Same settings, message format and rules as blocktop's alerts (cooldown, "resolved", no redirects).
- Hold time (`NOTIFY_AFTER_MINUTES`): ntpd-rs is unsynchronized for minutes after each restart.
- A condition that could not be measured is neither sent nor resolved. Otherwise a lost SSH
  connection would "resolve" a clock that is still wrong.
- One cause, one alert: a stopped daemon hides "status" and "intercept".
- State in memory: the root is read-only and there is no volume. Cost: one repeat after a restart.
- Monotonic time throughout, since a wrong clock is one of the things to report.
- Not done: missed-run alerts for nts-top itself. If it is down it can't tell; use `/status.json`
  with an uptime monitor for that.

**Page limit.** `WEB_MAX_SESSIONS` = 5. Measured: 36 MB for the server and 31 MB per page.

- textual-serve covers the screen with "Session ended" when the websocket closes, so a refusal sent
  there would not be seen. `/` therefore answers 503 with a page that reloads itself, and `/ws` is
  counted as the real limit.
- A reload takes the new page before the old process has ended, so both wait up to 3 s for a place.
- A page that vanished (sleeping phone) is dropped by textual-serve's heartbeat (15 s).

**Found by the tests on the way:** `_setup_done` checked only `is_running`, which is still true for a
moment after the screens are gone, so a late answer raised `NoMatches`. All worker answers now go
through `_can_draw`.

## 24. Offset history and script version (Dec 30 2026, branch `feat/offset-history-and-script-version`, v1.3.0)

**24-hour graph.** The Status view's Trend only knows what was measured while the page was open.

- Recorded by the web server, like the alerts, so it is there when a page opens. A page's own
  measurements are not added: one writer, no locking.
- The median of the sources' offsets: ntpd-rs steers by agreement, so one bad server is no error of
  the clock. The largest offset is already in Check and `/status.json`.
- In `/tmp` like the drafts: no volume to set up. Cost: it starts over after a restart.

**Script version.** The NTS script reports `script_version` since 2.3.4. Asking GitHub once a day keeps
the comparison right without a release of nts-top for every release of the script. A failed question
is asked again after an hour, and never delays or fails a page.

## 25. Too little data for the graph (Dec 31 2026, branch `feat/day-graph-not-enough-data`, v1.3.1)

After a restart the 24-hour graph is one bar at the right edge, which looks broken.

- A yellow line above the graph: not enough data, how many measurements of how many, and about when
  there are enough. The graph stays: what it shows is right, only little.
- Enough is 6 hours of measurements, a quarter of the width. Counted by measurements with an offset,
  not by the age of the first one: a Firewalla that did not answer for hours gave no data.
- Until 22 hours are covered, the summary says "since 06:33" instead of "in 24 hours".

## 26. Times on another day (Dec 31 2026, branch `fix/day-graph-dates`, v1.3.2)

"ready about 02:02" in the evening means tomorrow, but did not say so. The time was computed right.

- One helper for the notice and the summary: no day for today, else "tomorrow" or "yesterday". The
  day changes at midnight in `TZ`, like the times. A date would be longer and harder to read, and
  both are at most a day away.
- The times under the graph stay bare: they are always the last 24 hours, in order.

## 27. ntpd-rs or Statime (Jan 1 2027, branch `feat/statime-support`, v1.4.0)

Goal: a box that moves from ntpd-rs to Statime with statime-for-firewalla needs no change in nts-top.
Checked against Statime 2.0.0-beta.20261224 and version 0.2.0 of its script.

- **Found out, not configured.** Each status call looks for the control program first; no extra SSH
  call. The packages conflict, so one at most is installed. The script files only decide when there is
  neither: after a failed switch both scripts can be there. `NTS_DAEMON` overrides it.
- **The standard ntpd-rs paths count as not set**, or an env file that spells them out would break at
  the switch.
- **An env file belongs to a daemon.** The editor passes on which one it read the file for, so
  a switch between reading and saving can't send `ntpd-rs.env` to the Statime script. Unsaved changes
  are shown and dropped, not translated: the Statime script has migrated the file by then.
- **JSON where Statime has it** (`status`, `source list`), text for `server list`. The Hosts view
  shows its output to people, so it uses the readable form and parses that.
- **What Statime does not report** is left out (uncertainty and cookies per source) or estimated
  (missed polls: age of the last answer / poll interval). Two values it gives are not measurements: an
  offset of exactly 0 without a delay, and an uncertainty of 1e9 s before the first sync.
- A source without a connection is listed with no address: Statime names it, and it is the one to
  look at.
- Not done: changing sources at run time (`statime source add`). They would not be in the env file,
  and it needs Statime's control socket, which the script does not turn on.
