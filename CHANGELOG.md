# Changelog

Breaking changes and security fixes, newest first. For everything else, see the
[releases](https://github.com/upmcplanetracker/firewalla-nts-top/releases).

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
