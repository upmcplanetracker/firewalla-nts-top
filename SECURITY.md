# Security

- The web page has **no login**. Publish it on loopback and put an authenticating proxy in front,
  or keep it on a trusted LAN. Browser editing is a separate switch (`CONFIG_EDIT_WEB`).
- The page's websocket is accepted only from the page itself (or `WEB_PUBLIC_URL`), and the page is
  served only under an IP address, a private name or a name in `WEB_ALLOWED_HOSTS`. Another
  website open in your browser cannot use it, also not by DNS rebinding.
- The SSH key can run the NTS script as root (sudo), which can change the Firewalla's firewall
  rules. Use a dedicated key, keep `fw_ssh_key`
  mode 600 and [limit where it works from](docs/FIREWALLA.md).
- SSH uses `BatchMode`, a pinned host key (`StrictHostKeyChecking yes`) and no agent forwarding.
- The container runs as 1000:1000 with a read-only root, no capabilities and no pip.
- Logs never contain the env file's contents, the path of `NOTIFY_URL` or its token.
- Alerts go only to `NOTIFY_URL`. They name the problem, which can include an SSH error with the
  Firewalla's address. Redirects are not followed, so the token stays with that server.
- Once a day nts-top asks GitHub for the newest release of the NTS script. Nothing about your setup is
  sent; `UPDATE_CHECK=off` turns it off.

Report problems through GitHub's private vulnerability reporting for this repository.
