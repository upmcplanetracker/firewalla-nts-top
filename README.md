# firewalla-nts-top

A small dashboard and editor for the NTS time setup from
[ntpd-rs-nts-for-firewalla](https://github.com/upmcplanetracker/ntpd-rs-nts-for-firewalla) or its
successor [statime-for-firewalla](https://github.com/upmcplanetracker/statime-for-firewalla). It finds
out which one runs, so you can switch from ntpd-rs to Statime without changing anything here.

It shows the time status live while a page is open and the clock's offset over the last 24 hours,
checks that the setup is healthy, and lets you edit the server list in a menu and apply it. It can
also send you an alert when the time setup breaks. Terminal or browser, same app as
[firewalla-unbound-blocktop](https://github.com/upmcplanetracker/firewalla-unbound-blocktop).

![Status view: each time source, and what the Firewalla serves](docs/screenshot.svg)

Thanks to the developers of [ntpd-rs](https://github.com/pendulum-project/ntpd-rs) and
[Statime](https://github.com/trifectatechfoundation/statime), whose time daemon does the real work.

> **AI warning:** I wrote this with Claude, heavily. It passes its tests, but it has not seen
> every Firewalla. Read the code before you give it SSH access to your firewall.

I do this as a hobby. It is not for sale, I will never make money from it, and you don't need to
thank me.

## Views

`1` Status · `2` Check · `3` Config · `4` Hosts · `5` Day · `?` Help

**`5` Day** shows how far the Firewalla's clock was off over the last 24 hours:

![Day view: the clock's offset over 24 hours](docs/screenshot-day.svg)

<details>
<summary>Check and Config</summary>

![Check view: PASS, WARN or FAIL for each part of the setup](docs/screenshot-check.svg)

![Config view: the entries of ntpd-rs.env](docs/screenshot-config.svg)

</details>

The pictures show made-up data.

## Quick start

```sh
mkdir -p ~/.config/firewalla-nts-top ~/.config/containers/systemd
cp firewalla-nts-top.container ~/.config/containers/systemd/
cp .env.example ~/.config/firewalla-nts-top/firewalla-nts-top.env   # set FW_HOST
# put an SSH key for the Firewalla user in fw_ssh_key (chmod 600) and its host key in known_hosts
systemctl --user daemon-reload && systemctl --user start firewalla-nts-top
podman exec -it firewalla-nts-top ntstop      # terminal UI; or open http://127.0.0.1:8084
```

Optional **4 Hosts** view: select another computer on your LAN and press Enter to see its
time status (read-only, one manual pull, its own restricted key): [docs/LAN.md](docs/LAN.md).

Needs the ntpd-rs script v2.1.0 or newer, or the Statime script, on the Firewalla (see
[docs/FIREWALLA.md](docs/FIREWALLA.md)). Statime 2.0 is still a beta. Editing is off until you set `CONFIG_EDIT=on`.

Everything else: [configuration](docs/CONFIG.md) · [Firewalla setup](docs/FIREWALLA.md) ·
[other LAN hosts](docs/LAN.md) · [how it works](docs/ARCHITECTURE.md) ·
[security](SECURITY.md) · [changelog](CHANGELOG.md)

MIT licensed.
