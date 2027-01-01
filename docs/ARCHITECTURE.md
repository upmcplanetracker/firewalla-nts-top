# How it works

```
browser / terminal --> nts-top (one process per page) --SSH--> Firewalla
                                                               ntp-ctl status, or
                                                               statime status / source list / server list
                                                               NTS script --status/--validate/--install-env
```

- No daemon, no database. Each terminal or browser tab runs its own process, so its polling stops
  when the page closes. Open pages share one status answer for 15 s. At most
  `WEB_MAX_SESSIONS` browser pages run at once.
- **Alerts** (off by default): a thread of the web server measures every `SETUP_POLL_MINUTES`, also
  with no page open, and sends what has lasted `NOTIFY_AFTER_MINUTES`. Something that could not be
  measured counts neither as a problem nor as solved.
- **24-hour graph**: another thread of the web server measures every `HISTORY_MINUTES` and appends
  the median offset to `/tmp/ntstop/offsets.txt`, which every page reads. Older than a day is dropped.
- **Newest NTS script**: at most once a day, one page or `/status.json` asks GitHub's API for the
  latest release and leaves the answer in `/tmp/ntstop` for the others.
- **Which daemon**: every status call first looks whether `statime` or `ntp-ctl` is installed (the two
  packages conflict, so never both) and runs that one, in the same SSH call. With neither, the script
  in `post_main.d` decides. `ntstop/daemon.py` lists what differs: script, env file, variable prefix,
  paths. The scripts' machine interface is the same for both.
- **Status**: every `POLL_SECONDS`, parsed tolerantly (unknown lines are ignored).
- **Check**: PASS/WARN/FAIL rows built from the status and the script's `--status --json`
  (package, daemon, env file, applied or pending, intercept rules, competing time services).
- **Config**: edits a line-based copy of `ntpd-rs.env` or `statime.env`. Only the known lists and settings are
  edited; entries are checked against strict patterns so nothing shell-special can be written.
  Files with other layouts are shown read-only.
- **Save**: the edited text is copied to a temp file next to the env file, validated by the
  script itself (it sources the file as root, so nothing is trusted from this side), then
  installed with the SHA-256 of what you edited. The script refuses if the file changed
  meanwhile and keeps a timestamped backup. **Save + apply** then runs the script's normal apply.
  Before installing, nts-top checks that the script parsed the same entries the editor shows.
- **Interruptions**: the copy sent to the Firewalla is hash-checked before use, and the install
  runs detached there (`setsid`, output to a file in `/tmp`). Closing the page, a container
  restart or `APPLY_TIMEOUT` only stops the watching; the script finishes. Afterwards nts-top
  re-reads the file: saved, not saved (edits kept), or changed by someone else (edits kept).
- **Closed pages**: unsaved edits are mirrored to `/tmp/ntstop/draft-*` in the container. When the
  page that made them is gone (closed tab, suspended phone, dropped terminal), the next one that
  opens the Config view offers them back, unless the env file has changed since. `/tmp` is a
  tmpfs, so a container restart or auto-update still loses them.
- **Trend**: the Status view keeps the last 60 offsets per source in memory (a Trend column)
  and shows how much each listener counter grew since the previous measurement.
- **`/status.json`** and `healthcheck --strict`: one summary of the same measurements for
  dashboards and monitors (docs/CONFIG.md).
- **Backends**: `ntstop/backends/` holds one status parser per daemon, ntpd-rs 1.x and Statime 2.x.
  Changing Statime's sources while it runs is not used: the env file stays the only place they are
  kept, and the script applies it with a restart.
