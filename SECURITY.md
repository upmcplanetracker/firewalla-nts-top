# Security

- The web page has **no login**. Publish it on loopback and put an authenticating proxy in front,
  or keep it on a trusted LAN. Browser editing is a separate switch (`CONFIG_EDIT_WEB`).
- The page's websocket is accepted only from the page itself (or `WEB_PUBLIC_URL`), so another
  website open in your browser cannot use it.
- The SSH key can run the NTS script as root (sudo), which can change the Firewalla's firewall
  rules. Use a dedicated key and keep `fw_ssh_key` mode 600.
- SSH uses `BatchMode`, a pinned host key (`StrictHostKeyChecking yes`) and no agent forwarding.
- The container runs as 1000:1000 with a read-only root, no capabilities and no pip.
- Logs never contain the env file's contents.

Report problems through GitHub's private vulnerability reporting for this repository.
