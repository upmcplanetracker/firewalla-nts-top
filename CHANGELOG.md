# Changelog

Breaking changes and security fixes, newest first. For everything else, see the
[releases](https://github.com/upmcplanetracker/firewalla-nts-top/releases).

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
