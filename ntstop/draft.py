"""Unsaved env edits that outlive the page they were made in.

Edits live in the memory of one app process. A browser tab that is closed or suspended (a phone
that locks its screen) or a dropped terminal ends that process, and the edits with it. Every
change is therefore mirrored to a small file in ``run_dir``; the next page that opens the Config
view finds it and offers it back.

``draft-<id>.json`` holds the edits. ``draft-<id>.lock`` stays locked (``flock``) for as long as
the page that wrote them is alive, so another open page never picks up edits still being made.
``run_dir`` is a tmpfs in the container: drafts survive a page, not a container restart.
Everything here is best effort; a full or read-only ``run_dir`` never gets in the way of editing.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path

VERSION = 1
MAX_DRAFT = 4 * 1024 * 1024  # two env files of the largest allowed size, JSON-escaped


def _lock(path: Path) -> int | None:
    """An open, exclusively locked descriptor for ``path``; ``None`` if someone else has it."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


@dataclass(slots=True)
class Draft:
    """Edits left behind by a page that is gone. Locked until :meth:`discard` or process exit."""

    original: str  # the file the edits started from
    text: str
    mtime: float  # epoch of the last edit
    _path: Path
    _fd: int

    def discard(self) -> None:
        """Delete the draft."""
        _remove(self._path, self._fd)


def _remove(path: Path, fd: int) -> None:
    for p in (path, path.with_suffix(".lock")):
        with contextlib.suppress(OSError):
            p.unlink()
    with contextlib.suppress(OSError):
        os.close(fd)


class DraftStore:
    """This page's draft, and access to the ones other pages left behind."""

    def __init__(self, run_dir: Path) -> None:
        self._dir = run_dir
        self._path = run_dir / f"draft-{secrets.token_hex(8)}.json"
        self._fd: int | None = None
        self._saved: str | None = None

    def save(self, original: str, text: str) -> None:
        """Remember ``text`` as the edited version of ``original``."""
        if text == self._saved:
            return
        tmp = ""
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self._fd is None:  # before the draft exists, so no page can claim it
                self._fd = _lock(self._path.with_suffix(".lock"))
            if self._fd is None:
                return
            fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".draft.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="ascii") as f:
                json.dump({"v": VERSION, "original": original, "text": text}, f)
            os.replace(tmp, self._path)
        except OSError:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            return
        self._saved = text

    def clear(self) -> None:
        """Forget this page's draft (saved, discarded, or nothing left to save)."""
        if self._fd is not None:
            _remove(self._path, self._fd)
        self._fd = self._saved = None

    def claim(self) -> Draft | None:
        """The newest draft whose page is gone, if any."""
        found: list[tuple[float, Path]] = []
        with contextlib.suppress(OSError):
            for path in self._dir.glob("draft-*.json"):
                with contextlib.suppress(OSError):
                    found.append((path.stat().st_mtime, path))
        for mtime, path in sorted(found, reverse=True):
            fd = _lock(path.with_suffix(".lock"))
            if fd is None:
                continue
            try:
                doc = json.loads(path.read_text(encoding="ascii")[:MAX_DRAFT])
                if doc["v"] == VERSION:
                    return Draft(str(doc["original"]), str(doc["text"]), mtime, path, fd)
            except (OSError, ValueError, KeyError, TypeError):
                pass
            _remove(path, fd)
        return None
