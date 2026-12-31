# Firewalla setup

1. **NTS script.** Install v2.1.0 or newer of
   [install_and_enforce_ntpd-rs.sh](https://github.com/upmcplanetracker/ntpd-rs-nts-for-firewalla),
   which has `--status --json`, `--validate`, `--install-env` (the machine interface, API 1).
   nts-top shows "script too old" on the Check view until then. From v2.3.4 the script also reports
   its version, and **2 Check** warns when there is a newer one.
2. **SSH key.** Create a dedicated key, add its public half to the Firewalla user's
   `authorized_keys`, and save the host key: `ssh-keyscan -t ed25519 <firewalla-ip>`
   (compare the fingerprint with the Firewalla before you trust it). Limit the key to this
   computer and to running commands, so a stolen copy is of no use elsewhere:
   `from="<this computer's IP>",restrict ssh-ed25519 AAAA... nts-top`
3. **sudo.** The user needs passwordless sudo for the script (`pi` has it by default). If
   `ntp-ctl status` needs root on your box, nts-top falls back to `sudo -n` by itself.
4. **Check.** `ssh pi@<fw> sudo /home/pi/.firewalla/config/post_main.d/install_and_enforce_ntpd-rs.sh --status --json | jq .`
   should print a JSON document with `"api": 1`.

nts-top installs nothing on the Firewalla. It never uses apt or dpkg there. It relies on the
stock `bash`, `setsid`, `tail`, `sed` and `sha256sum` that Firewalla's Ubuntu already has.
