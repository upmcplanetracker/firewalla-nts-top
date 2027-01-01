"""Is there a newer release of the NTS script than the one on the Firewalla?

Asks GitHub's public API at most once a day and shares the answer between all pages through a file
in ``run_dir``. Nothing about this installation is sent. ``UPDATE_CHECK=off`` turns it off.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import os
import re
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from ntstop.config import Config
from ntstop.daemon import NTPD_RS, Daemon

log = logging.getLogger(__name__)

URL = "https://api.github.com/repos/upmcplanetracker/{project}/releases"
FRESH = 86400.0  # seconds an answer is used
RETRY = 3600.0  # seconds until a failed question is asked again
TIMEOUT = 8.0
MAX_ANSWER = 2 * 1024 * 1024  # a list of 50 releases with their notes
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")


def version_key(version: str) -> tuple[int, ...] | None:
    """``(2, 4, 0)`` for ``2.4.0`` or ``v2.4.0``; ``None`` for anything else."""
    m = _VERSION.fullmatch(version)
    return tuple(int(x) for x in m.groups()) if m else None


def fetch(daemon: Daemon = NTPD_RS) -> str:
    """The newest release's version. Raises ``OSError``, ``ValueError`` or ``HTTPException``.

    While Statime is a beta, all releases of its script are pre-releases. GitHub's "latest" leaves
    those out, so the highest version in the list counts, as in the script's ``--self-update``.
    """
    url = URL.format(project=daemon.project)
    url += "?per_page=50" if daemon.prereleases else "/latest"
    req = urllib.request.Request(  # noqa: S310 - a fixed https address
        url, headers={"User-Agent": "nts-top", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
        answer = json.loads(resp.read(MAX_ANSWER))
    tags = [r["tag_name"] for r in (answer if isinstance(answer, list) else [answer])]
    known = {k: t for t in tags if isinstance(t, str) and (k := version_key(t)) is not None}
    if not known:
        raise ValueError("no version in the answer")
    return known[max(known)].removeprefix("v")


def newest_script(
    cfg: Config, ask: Callable[[], str] | None = None, *, daemon: Daemon = NTPD_RS
) -> str:
    """The newest release of the daemon's NTS script, or ``""`` if not known (blocking)."""
    if not cfg.update_check:
        return ""
    path = cfg.run_dir / f"nts-release-{daemon.kind}.json"
    now, version, age = time.time(), "", float("inf")
    try:
        saved = json.loads(path.read_text(encoding="utf-8")[:1000])
        version, age = str(saved["version"]), now - float(saved["asked"])
        limit = FRESH if saved["ok"] else RETRY
    except (OSError, ValueError, KeyError, TypeError):
        limit = 0.0
    if 0 <= age < limit:
        return version if version_key(version) else ""
    try:
        version, ok = (ask() if ask else fetch(daemon)), True
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        log.info("could not ask GitHub for the newest NTS script: %s", exc)
        ok = False
    _write(path, {"asked": now, "version": version, "ok": ok})
    return version if version_key(version) else ""


def _write(path: Path, doc: dict[str, object]) -> None:
    tmp = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nts-release.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
