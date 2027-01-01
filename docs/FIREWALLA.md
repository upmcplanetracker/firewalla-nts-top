# Firewalla setup

1. **NTS script.** Install one of these:
   - [install_and_enforce_ntpd-rs.sh](https://github.com/upmcplanetracker/ntpd-rs-nts-for-firewalla)
     v2.1.0 or newer (ntpd-rs 1.x)
   - [install_and_enforce_statime.sh](https://github.com/upmcplanetracker/statime-for-firewalla)
     (Statime 2.x; still a beta)

   Both have `--status --json`, `--validate`, `--install-env` (the machine interface, API 1).
   nts-top shows "script too old" on the Check view until then. The Statime script, and the ntpd-rs one from
   v2.3.4, also report their version, and **2 Check** warns when there is a newer one.
2. **SSH key.** Create a dedicated key, add its public half to the Firewalla user's
   `authorized_keys`, and save the host key: `ssh-keyscan -t ed25519 <firewalla-ip>`
   (compare the fingerprint with the Firewalla before you trust it). Limit the key to this
   computer and to running commands, so a stolen copy is of no use elsewhere:
   `from="<this computer's IP>",restrict ssh-ed25519 AAAA... nts-top`
3. **sudo.** The user needs passwordless sudo for the script (`pi` has it by default). If
   the status call needs root on your box, nts-top falls back to `sudo -n` by itself.
4. **Check.** `ssh pi@<fw> sudo /home/pi/.firewalla/config/post_main.d/install_and_enforce_ntpd-rs.sh --status --json | jq .`
   should print a JSON document with `"api": 1` (`install_and_enforce_statime.sh` for Statime).

## Switching from ntpd-rs to Statime

Run the Statime script on the Firewalla as its README says. In nts-top there is nothing to do: with
every poll it looks which of the two is installed, and uses that one's script, env file
(`statime.env`) and status command. An open page follows by itself. Going back works the same way.

- Save or discard unsaved changes first. They belong to `ntpd-rs.env`, which Statime does not read;
  nts-top shows them once more, but can't carry them over.
- Backups of `ntpd-rs.env` are not offered for `statime.env`.
- If you set `NTS_SCRIPT`, `NTS_ENV_FILE` or `NTP_CTL_CONFIG` to a path of your own, adjust or remove
  it. The standard ntpd-rs paths may stay: they count as not set.

What looks different with Statime:

- **Status** has a *Used* column (Statime steers by this source right now) instead of *±* and
  *Cookies*, which Statime does not report. *Miss* is estimated from the age of the last answer.
- A server Statime has no address for is listed as `none yet`: its name does not resolve, or the NTS
  key exchange has not succeeded.
- After a start the first sync takes 3 to 4 minutes, and until then no source has an offset.

nts-top installs nothing on the Firewalla. It never uses apt or dpkg there. It relies on the
stock `bash`, `setsid`, `tail`, `sed` and `sha256sum` that Firewalla's Ubuntu already has.
