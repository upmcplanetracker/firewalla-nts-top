# tasks.md: firewalla-nts-top

Current: plan.md. Never push to `main`; branch + PR.

## A. NTS script PR (ntpd-rs-nts-for-firewalla, branch `feat/machine-interface`)
- [x] `SCRIPT_API=1`, `json_escape`, candidate staging (regular file, no symlink, abs path, <= 256 KiB, root-owned temp)
- [x] `env_check` + `emit_env_json` (real `load_env` in a child shell, errors/warnings split)
- [x] `--validate --env FILE --json`
- [x] `--status --json` (package, daemon, env, applied marker, intercept counters, hosts block, competing services)
- [x] `applied-env.sha256` marker in `apply_and_enforce`; removed by `--rollback`
- [x] `--install-env FILE --expect-sha SHA [--apply]` (lock, CAS, backup, atomic replace, apply)
- [x] usage text, arg checks (`--env` only with `--validate`, `--json` required, `--expect-sha` format)
- [x] tests in `tests/run-tests.sh`, shellcheck
- [x] docs/CONFIGURATION.md section, README one-liner
- [x] PR -> `main`

## B. firewalla-nts-top
### B1 skeleton
- [x] pyproject, ruff/mypy/pytest config, hash-pinned requirements(-dev), .gitignore, .dockerignore
- [x] config.py + tests, cli.py (`tui`, `web`, `check-config`, `healthcheck`, `version`)
- [x] remote.py (ssh prefix, run_rc, stream) + fake-Firewalla harness
### B2 status
- [x] model.py, backends/base.py, backends/ntpdrs.py + fixtures (healthy, unsynced, NAK growth, pool, IPv6)
- [x] fw.py `ntp_status`, `setup_status`
- [x] polling lives in `ui/app.py` (60 s, pause, shared 15 s cache in `fw.py`); no ring buffer
- [x] ui: Status screen, header, sources table, server counters (no sparkline in v0.1; no deltas yet)
### B3 check
- [x] checks.py + tests
- [x] ui: Check screen, `v` verify-sources run screen and result table
### B4 config
- [x] fields.py, envfile.py (arrays, scalars, disabled entries, diff, unrecognised-layout guard) + round-trip tests
- [x] fw.py read/stage/validate/install, expected-vs-validated comparison
- [x] ui: Config tabs, dirty banner, diff, save+apply, save only, discard, backups/restore, run screen
- [x] gating: `CONFIG_EDIT`, `CONFIG_EDIT_WEB`; web surface set by the launcher (`ntstop ui-web`)
### B5 packaging
- [x] Dockerfile (python slim, openssh-client only), Quadlet, compose.yaml, .env.example
- [x] web launcher in `cli.py` (port 8084), healthcheck
- [x] CI (test on PR, image on `v*`), CodeQL weekly, Dependabot
- [x] README (short), docs/CONFIG.md, FIREWALLA.md, ARCHITECTURE.md, SECURITY.md, screenshot.svg
- [x] PR -> `main`

## C. Manual check on the Firewalla (by hand)
- [ ] Merge A, update the script on the Firewalla, `sudo <script> --status --json | jq .`
- [ ] Can pi run `ntp-ctl status` without sudo? (decides whether the `sudo -n` retry is ever used)
- [ ] Deploy firewalla-nts-top Quadlet on pihole1, read-only Status first
- [ ] One Config save with `CONFIG_EDIT=on`: add and remove a harmless server, restore from backup
- [ ] Tag `v0.1.0` only after the above

## D. Hosts view
- [x] config: `LAN_HOSTS`, `LAN_SSH_KEY`, `LAN_KNOWN_HOSTS`, `LAN_NTP_CTL` (+ tests)
- [x] remote: shared `_ssh_argv`, `lan_prefix` (no multiplexing); `lan.py` client
- [x] ui: view 4, Enter/`l` pull in a streaming dialog, last-pull column
- [x] docs: README line, CONFIG.md, LAN.md, .env.example, Quadlet, compose
- [ ] By hand: create the key, add the restricted `authorized_keys` line on each host, pin host keys

## E. Boundary hardening (plan.md section 15, branch `fix/boundary-hardening`)
- [x] fw: RemoteError -> FwError; detached install with stage hash check; reconcile data
- [x] fw: skew from remote midpoints; monotonic cache freshness; mkstemp; noise-tolerant parsing
- [x] remote: stream always kills/reaps; TimeoutExpired handled
- [x] envfile: unrecognised lines naming tracked variables -> read-only; BOM
- [x] ui: workers never crash the app; reconcile after install; snapshot check; confirms; backups best effort
- [x] cli: healthcheck deadline; APPLY_TIMEOUT default 1200 (only limits watching)
- [x] tests for each; docs
- [x] PR -> `main`

## F. Improvements (plan.md section 16, branch `feat/improvements`)
- [x] history ring + Trend sparkline; Received/NAK deltas
- [x] healthcheck --strict; /status.json (+ ?strict=1); summary module
- [x] Hosts view parsed summary
- [x] backup picker + diff + name-stamp sort
- [x] missing env file -> create on first save
- [x] unknown-variable warnings
- [x] script features: --lock-wait, legacy env + last install Check rows
- [x] tests, docs
- [ ] PR (base `fix/boundary-hardening`)
- [ ] NTS script PR #17 merged and deployed before relying on the extras (all are optional)

## G. Add per list (plan.md section 17)
- [x] `a` on a setting row: notice, no dialog
- [x] placeholder row keeps empty lists addable
- [x] tests

## H. Second boundary audit (plan.md section 18, branch `fix/boundary-hardening-2`)
- [x] ui: load generation; retry a failed load; run dialog buffers early lines; setup retry after 60 s
- [x] checks, summary: stale answers are FAIL rows; failed `/status.json` answers shared for 15 s
- [x] fw: backup pattern from `NTS_ENV_FILE`; checks: last save needs `installed`
- [x] CI on the Dockerfile's Python; `.env.example`
- [x] tests for each
- [x] PR -> `main`

## I. Third boundary audit (plan.md section 19, branch `fix/boundary-hardening-3`)
- [x] ui: run dialog locked until the env file is re-read
- [x] draft: unsaved edits survive the page; offer, version check, discard
- [x] config: key and known_hosts must be non-empty regular files
- [x] tests for each; end-to-end run through `ntstop web`
- [x] PR -> `main`

## J. Security review (plan.md section 20, branch `fix/websocket-origin`)
- [x] websocket origin check, reproduction, tests
- [x] actions pinned by commit
- [x] docs, CHANGELOG.md, version
- [x] PR -> `main`

## K. Zombie processes (plan.md section 21, branch `fix/zombie-processes`)
- [x] find out which kind, reproduction with a real sshd
- [x] `tini` as PID 1
- [x] regression test, control, image test in CI and before a release
- [x] docs, CHANGELOG.md, version
- [x] PR -> `main`

## L. DNS rebinding (plan.md section 22, PR #18)
- [x] host check, `WEB_ALLOWED_HOSTS`, tests, docs, version
- [x] PR -> `main`

## M. Alerts and a page limit (plan.md section 23, branch `feat/alerts-and-session-limit`)
- [x] measure memory per page
- [x] sessions: limit, self-refreshing notice
- [x] alerts: conditions, hold / cooldown / resolved, ntfy and webhook, `ntstop test-alert`
- [x] tests for each; run with a real web server and a local receiver
- [x] docs, CHANGELOG.md, version
- [x] PR -> `main`

## N. Offset history and script version (branch `feat/offset-history-and-script-version`)
- [x] record the median offset in the web server, one file for all pages
- [x] 5 Day: graph, times, summary
- [x] Check row: NTS script version against the newest release, asked once a day
- [x] tests, docs, CHANGELOG.md, version 1.3.0
- [x] PR -> `main`

## O. Too little data for the graph (plan.md section 25, branch `feat/day-graph-not-enough-data`)
- [x] notice above the graph, with the time when there is enough data
- [x] summary: since when, while the day is not complete
- [x] tests, docs, CHANGELOG.md, version 1.3.1
- [x] PR -> `main`

## P. Times on another day (plan.md section 26, branch `fix/day-graph-dates`)
- [x] "tomorrow" / "yesterday" in the notice and the summary
- [x] tests across midnight, New Year and time zones, CHANGELOG.md, version 1.3.2
- [x] PR -> `main`

## Q. README pictures (branch `docs/new-screenshots`)
- [x] new pictures from v1.3.2 with made-up data: Status, Day, Check, Config
- [x] docs compared with the code: settings, `/status.json` fields, views
- [x] PR -> `main` (docs only, no version)

## R. ntpd-rs or Statime (plan.md section 27, branch `feat/statime-support`)
- [x] look at the output of the real Statime beta: before, during and after the first sync
- [x] `ntstop/daemon.py`, detection in the status call, Statime parser
- [x] env file, fields, checks, alerts, `/status.json`, release check, Hosts view for both
- [x] open page follows a switch, also with unsaved changes
- [x] tests, and a run against the real script and the real daemon
- [x] docs, CHANGELOG.md, version 1.4.0
- [x] PR -> `main`
- [ ] on a Firewalla that has been switched over
