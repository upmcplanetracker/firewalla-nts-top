"""Command-line entry points.

``ntstop``              TUI (default; ``podman exec -it firewalla-nts-top ntstop``)
``ntstop web``          serve the TUI over HTTP via textual-serve (container default)
``ntstop check-config`` validate the environment and exit
``ntstop healthcheck``  exit 0 if the Firewalla answers ``ntp-ctl status``
``ntstop healthcheck --strict``  ... and it is synchronized with at least 3 sources answering
``ntstop test-alert``   send a test message to ``NOTIFY_URL``
``ntstop version``      print the version
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from ntstop import __version__, config, origin, sessions, startup

if TYPE_CHECKING:
    from aiohttp import web
    from aiohttp.typedefs import Handler, Middleware

_MAX_LOGGED_HOSTS = 50  # refused names logged, once each
HEALTH_DEADLINE = 25.0  # seconds; the image's HEALTHCHECK timeout is 30

# textual-serve's page leaves the keyboard unfocused until the terminal is clicked. Focus
# xterm's input once the app has drawn (``-first-byte`` is set by textual.js).
_FOCUS_SCRIPT = """<script>
new MutationObserver((_, observer) => {
  const input = document.querySelector("#terminal .xterm-helper-textarea");
  if (input && document.body.classList.contains("-first-byte")) {
    input.focus();
    observer.disconnect();
  }
}).observe(document.body, { subtree: true, childList: true, attributes: true });
</script>
"""

# textual-serve sizes the terminal to ``100vh``, which on a phone includes the hidden address
# bar, so the footer lands off screen. ``dvh`` is the visible height.
_VIEWPORT_STYLE = """<style>
html, body { height: 100%; overflow: hidden; }
.textual-terminal { height: 100vh !important; height: 100dvh !important; }
</style>
"""


def _with_focus_script(html: str) -> str:
    """Add the autofocus script and the mobile-height fix to the web UI's index page."""
    return html.replace("</body>", f"{_VIEWPORT_STYLE}{_FOCUS_SCRIPT}</body>", 1)


class _ZoneFormatter(logging.Formatter):
    """Log timestamps in ``TZ``, ISO 8601 with the UTC offset."""

    def __init__(self, fmt: str, tz: ZoneInfo) -> None:
        super().__init__(fmt)
        self.tz = tz

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        """``2026-12-20T05:15:01-05:00``."""
        return datetime.fromtimestamp(record.created, self.tz).isoformat(timespec="seconds")


def _logging(level: str, tz: ZoneInfo) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_ZoneFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", tz))
    logging.basicConfig(level=level, handlers=[handler])


def _load(*, require_ssh: bool) -> config.Config:
    try:
        return config.load(require_ssh=require_ssh)
    except config.ConfigError as exc:
        print(f"ntstop: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _ui(_args: list[str]) -> int:
    cfg = _load(require_ssh=True)
    from ntstop.ui.app import run  # noqa: PLC0415 - keep textual out of the other commands

    run(cfg)
    return 0


def _ui_web(_args: list[str]) -> int:
    """The TUI as served by ``ntstop web``: same app, flagged as the web surface."""
    cfg = _load(require_ssh=True)
    from ntstop.ui.app import run  # noqa: PLC0415

    run(cfg, surface="web")
    return 0


def _host_guard(cfg: config.Config, log: logging.Logger) -> Middleware:
    """Refuse every request made under a name that is not this UI's (see :mod:`ntstop.origin`)."""
    from aiohttp import web  # noqa: PLC0415

    logged: set[str] = set()

    @web.middleware
    async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
        if origin.host_allowed(request.host, cfg.web_public_url, cfg.web_allowed_hosts):
            return await handler(request)
        if request.host not in logged and len(logged) < _MAX_LOGGED_HOSTS:
            logged.add(request.host)
            log.warning(
                "refused a request for the name %.200r. If that is this UI's address, add the "
                "name to WEB_ALLOWED_HOSTS",
                request.host,
            )
        raise web.HTTPForbidden(
            text="This page was opened under a name it does not know, so it was refused "
            "(protection against DNS rebinding).\n\nIf the name in your address bar is yours, "
            "add it to WEB_ALLOWED_HOSTS and restart, or open the page by IP address.\n"
        )

    return guard


def _web(_args: list[str]) -> int:
    cfg = _load(require_ssh=True)
    _logging(cfg.log_level, cfg.tz)
    log = logging.getLogger("ntstop.web")
    from aiohttp import web  # noqa: PLC0415
    from textual_serve.server import Server  # noqa: PLC0415

    if not cfg.web_enabled:
        log.error("WEB_ENABLED is off; set WEB_ENABLED=true to serve the web UI")
        return 2
    code = startup.report(cfg, log)
    if code is not None:
        return code
    hosts, skipped = startup.usable_hosts(cfg)
    for b in skipped:
        log.warning("%s %s not available (%s); skipped", b.family, b.host, b.reason)
    if not hosts:
        log.error("no usable WEB_BIND address")
        return 2

    from ntstop import alerts, history  # noqa: PLC0415
    from ntstop.summary import StatusService, json_handler  # noqa: PLC0415

    service = StatusService(cfg)
    status = json_handler(service) if cfg.web_status_json else None
    if cfg.notify_url:
        alerts.Watcher(cfg, service).start()
    if cfg.history_minutes:
        history.Recorder(cfg, service.fw).start()

    limit = sessions.SessionLimit(cfg.web_max_sessions)

    class _Serve(Server):
        """Build the browser's websocket URL from the request, not the bind address."""

        async def _make_app(self) -> web.Application:
            app = await super()._make_app()
            app.middlewares.append(_host_guard(cfg, log))
            if status is not None:
                app.router.add_get("/status.json", status)
            return app

        async def handle_index(self, request):  # type: ignore[no-untyped-def]
            if not await limit.free():
                return web.Response(
                    text=limit.busy_page("nts-top"), content_type="text/html", status=503
                )
            if not cfg.web_public_url:
                proto = request.headers.get("X-Forwarded-Proto", request.scheme)
                self.public_url = f"{'https' if proto == 'https' else 'http'}://{request.host}"
            response = await super().handle_index(request)
            if isinstance(response, web.Response) and response.text:
                response.text = _with_focus_script(response.text)
            return response

        async def handle_websocket(self, request: web.Request) -> web.WebSocketResponse:
            page = request.headers.get("Origin")
            if not origin.allowed(page, request.host, cfg.web_public_url):
                log.warning(
                    "refused a connection from the page %.200r: this UI is %.200r. Open it at "
                    "that address, or set WEB_PUBLIC_URL to the one you use",
                    page,
                    cfg.web_public_url or request.host,
                )
                raise web.HTTPForbidden(text="cross-origin websocket refused")
            try:
                async with limit.hold():
                    return await super().handle_websocket(request)
            except sessions.NoFreeSession:
                log.warning("refused a page: %d are open (WEB_MAX_SESSIONS)", limit.active)
                raise web.HTTPServiceUnavailable(text="too many open pages") from None

    server = _Serve(
        f"{sys.executable} -m ntstop ui-web",
        host=hosts[0],
        port=cfg.web_port,
        title="nts-top",
        public_url=cfg.web_public_url or None,
    )
    # textual-serve hands ``host`` to aiohttp, which accepts a list (one socket per address).
    server.host = hosts  # type: ignore[assignment]
    if not cfg.web_public_url:
        server.public_url = " and ".join(
            f"http://[{h}]:{cfg.web_port}" if ":" in h else f"http://{h}:{cfg.web_port}"
            for h in hosts
        )
    server.serve()
    return 0


def _check_config(_args: list[str]) -> int:
    cfg = _load(require_ssh=True)
    for line in startup.summary_lines(cfg):
        print(line)
    print("configuration OK" + (" (with warnings)" if cfg.unknown_vars else ""))
    return 0


def _healthcheck(args: list[str]) -> int:
    """Healthy when the Firewalla answers ``ntp-ctl status`` (reuses the shared 15 s cache).

    ``--strict``: also synchronized, with at least 3 sources answering."""
    if args not in ([], ["--strict"]):
        print("usage: ntstop healthcheck [--strict]", file=sys.stderr)
        return 2
    cfg = _load(require_ssh=True)
    from ntstop import summary  # noqa: PLC0415
    from ntstop.fw import Firewalla, FwError  # noqa: PLC0415

    try:
        # Below the 30 s health timeout of compose/Quadlet, so a slow answer is "unhealthy",
        # not a killed check.
        ntp = Firewalla(cfg).ntp_status(timeout=HEALTH_DEADLINE)
    except FwError as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1
    if args:
        ok, state = summary.health(ntp)
        if not ok:
            print(f"unhealthy: {state}", file=sys.stderr)
            return 1
    return 0


def _test_alert(_args: list[str]) -> int:
    cfg = _load(require_ssh=False)
    from ntstop import alerts  # noqa: PLC0415

    if not cfg.notify_url:
        print("NOTIFY_URL is not set: alerts are off", file=sys.stderr)
        return 2
    _logging("WARNING", cfg.tz)  # says why, if it fails
    if not alerts.send_test(cfg):
        return 1
    print(f"test message sent to {config.server_of(cfg.notify_url)} ({cfg.notify_kind})")
    return 0


def _version(_args: list[str]) -> int:
    print(f"nts-top {__version__}")
    return 0


_COMMANDS = {
    "ui": _ui,
    "tui": _ui,
    "ui-web": _ui_web,
    "web": _web,
    "healthcheck": _healthcheck,
    "check-config": _check_config,
    "test-alert": _test_alert,
    "version": _version,
}


def main(argv: list[str] | None = None) -> int:
    """Dispatch a subcommand (default: ``ui``)."""
    args = sys.argv[1:] if argv is None else argv
    handler = _COMMANDS.get(args[0] if args else "ui")
    if handler is None:
        print(__doc__, file=sys.stderr)
        return 2
    return handler(args[1:])
