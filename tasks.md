# tasks.md: firewalla-nts-top

Current: plan.md. Never push to `main`; branch + PR.

## A. NTS script PR (ntpd-rs-nts-for-firewalla, branch `feat/machine-interface`)
- [ ] `SCRIPT_API=1`, `json_escape`, candidate staging (regular file, no symlink, abs path, <= 256 KiB, root-owned temp)
- [ ] `env_check` + `emit_env_json` (real `load_env` in a child shell, errors/warnings split)
- [ ] `--validate --env FILE --json`
- [ ] `--status --json` (package, daemon, env, applied marker, intercept counters, hosts block, competing services)
- [ ] `applied-env.sha256` marker in `apply_and_enforce`; removed by `--rollback`
- [ ] `--install-env FILE --expect-sha SHA [--apply]` (lock, CAS, backup, atomic replace, apply)
- [ ] usage text, arg checks (`--env` only with `--validate`, `--json` required, `--expect-sha` format)
- [ ] tests in `tests/run-tests.sh`, shellcheck
- [ ] docs/CONFIGURATION.md section, README one-liner
- [ ] PR -> `main`

## B. firewalla-nts-top
### B1 skeleton
- [ ] pyproject, ruff/mypy/pytest config, hash-pinned requirements(-dev), .gitignore, .dockerignore
- [ ] config.py + tests, cli.py (`tui`, `web`, `check-config`, `healthcheck`, `version`)
- [ ] remote.py (ssh prefix, run_rc, stream) + fake-Firewalla harness
### B2 status
- [ ] model.py, backends/base.py, backends/ntpdrs.py + fixtures (healthy, unsynced, NAK growth, pool, IPv6)
- [ ] fw.py `ntp_status`, `setup_status`
- [ ] poller.py (60 s, pause, ring buffer, shared cache)
- [ ] ui: Status screen, header, sources table, sparkline, server block with deltas
### B3 check
- [ ] checks.py + tests
- [ ] ui: Check screen, `v` verify-sources run screen and result table
### B4 config
- [ ] fields.py, envfile.py (arrays, scalars, disabled entries, diff, unrecognised-layout guard) + round-trip tests
- [ ] fw.py read/stage/validate/install, expected-vs-validated comparison
- [ ] ui: Config tabs, dirty banner, diff, save+apply, save only, discard, backups/restore, run screen
- [ ] gating: `CONFIG_EDIT`, `CONFIG_EDIT_WEB`, `NTSTOP_WEB`
### B5 packaging
- [ ] Dockerfile (python slim, openssh-client only), Quadlet, compose.yaml, .env.example
- [ ] web.py launcher (port 8084), healthcheck
- [ ] CI (test on PR, image on `v*`), CodeQL weekly, Dependabot
- [ ] README (short), docs/CONFIG.md, FIREWALLA.md, ARCHITECTURE.md, SECURITY.md, screenshot.svg
- [ ] PR -> `main`

## C. Manual check on the Firewalla (Eric)
- [ ] Merge A, update the script on the Firewalla, `sudo <script> --status --json | jq .`
- [ ] Can pi run `ntp-ctl status` without sudo? (decides whether the `sudo -n` retry is ever used)
- [ ] Deploy firewalla-nts-top Quadlet on pihole1, read-only Status first
- [ ] One Config save with `CONFIG_EDIT=on`: add and remove a harmless server, restore from backup
- [ ] Tag `v0.1.0` only after the above
