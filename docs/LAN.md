# Other computers on the LAN (Hosts view)

View 4 lists the computers in `LAN_HOSTS`. Highlight one and press Enter (or `l`): nts-top opens
one ssh connection, asks for the time status there and shows the output in a box: `ntp-ctl status` on
a computer with ntpd-rs, `statime status` and `statime source list` on one with Statime. It is manual and
read-only: nothing polls these computers, nothing is edited, no `sudo`, no connection is kept
open afterwards. The "Last pull" column shows how the last pull in this session went.

## Setup

1. **Dedicated key, no passphrase** (nothing can type one into the container). Keep it out of
   `~/.ssh`; mount only these files, read-only:
   `ssh-keygen -t ed25519 -N "" -f ~/.config/firewalla-nts-top/lan_ssh_key`
2. **On each computer**, append the public key to the login user's `~/.ssh/authorized_keys`
   with a restriction, so a stolen key can only print the NTP status:
   `restrict,command="ntp-ctl status" ssh-ed25519 AAAA... nts-top`, or with Statime
   `restrict,command="statime status && statime source list" ssh-ed25519 AAAA... nts-top`.
   Change the line when that computer moves to Statime. The user must be allowed to read the status
   (usually membership of the group that owns the daemon's observation socket).
3. **Pin the host keys** and compare the fingerprints with each computer before you trust them:
   `ssh-keyscan -t ed25519 192.168.1.10 192.168.1.11 > ~/.config/firewalla-nts-top/lan_known_hosts`
4. **Configure and mount** (the Quadlet and compose file have the lines, commented out):
   `LAN_HOSTS=server=user@192.168.1.10,desktop=user@192.168.1.11`

Only the public key leaves the container's host; no private keys are copied between computers
and no passwords are used (`BatchMode`, key-only, strict host-key checking).

After a pull the row shows what the output says: synchronized or not, stratum, the source
furthest off, and the offset to the Firewalla when it is one of that computer's sources
("not a source" otherwise). Offsets above `OFFSET_WARN_MS` are yellow.

If a pull fails the box shows why (`auth`, `hostkey`, `network`, `timeout`) and the row turns red.
`ntp-ctl: command not found` means that there is no ntpd-rs (or Statime) on that computer, or that a
non-interactive ssh shell lacks its directory in `PATH`: then set `LAN_NTP_CTL=/usr/bin/ntp-ctl` or
`/usr/bin/statime` (the real path there; it applies to all of `LAN_HOSTS`).
