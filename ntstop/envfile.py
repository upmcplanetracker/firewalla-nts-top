"""Line editor for the NTS script's env file (``ntpd-rs.env`` or ``statime.env``).

Both files have the same settings and layout; only the prefix of the variables differs.

The file is a bash fragment that the installer sources as root. It is edited as a list of lines
and written back byte for byte: lines this module does not touch are never reformatted. Only the
layouts the installer's own docs describe are edited:

* ``NAME=(`` / one ``"entry"`` per line / ``)``, also one-line ``NAME=("a" "b")`` and ``NAME=()``
* ``NAME="value"`` (or unquoted / single-quoted) for the scalar settings
* a disabled entry is a commented-out quoted line, ``# "host:ip"  # reason`` (the convention of
  ``--verify-sources --fix``)

Anything else that touches one of those variables (``+=``, a command substitution, an entry on
the same line as other code, two definitions, an indexed ``NAME[i]=``, ``readonly``/``local``/
``unset``, or any other line that names one) makes :attr:`EnvDoc.problems` non-empty and the
document read-only: the UI then tells the user to edit the file by hand instead of guessing. The
script's own ``--validate`` stays the authority; callers compare its parse with
:meth:`EnvDoc.enabled` before installing anything.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass

from ntstop.daemon import NTPD_RS, Daemon

# Names without the daemon's prefix
ARRAYS = ("NTS_SERVERS", "NTS_POOLS", "INTERCEPT_EXEMPT")
SCALARS = ("VERIFY_RESOLVER", "IPV6_ULA_PREFIX", "VERSION", "OBSERVATION_PATH")
READ_ONLY_SCALARS = ("DEB_URL", "DEB_SHA256")

# Text allowed inside the quotes of an entry: no shell syntax of any kind.
_SAFE = r"[^\"'\\$`\n\r]"
_ASSIGN = re.compile(r"^\s*(?:export\s+|declare\s+(?:-[a-zA-Z]+\s+)?)?([A-Z][A-Z0-9_]+)(\+?=)(.*)$")
_EMPTY_ARRAY = re.compile(r"^\(\s*\)\s*(#.*)?$")
_ONELINE_ARRAY = re.compile(rf'^\(((?:\s*"{_SAFE}*")+)\s*\)\s*(#.*)?$')
_OPEN_ARRAY = re.compile(r"^\(\s*(#.*)?$")
_CLOSE = re.compile(r"^\s*\)\s*(#.*)?$")
_ITEM = re.compile(rf'^(?P<indent>\s*)"(?P<text>{_SAFE}*)"(?P<tail>\s*(?:#.*)?)$')
_DISABLED = re.compile(rf'^(?P<indent>\s*)#\s*"(?P<text>{_SAFE}*)"(?P<tail>\s*(?:#.*)?)$')
_QUOTED = re.compile(rf'"({_SAFE}*)"')
_SCALAR_VALUE = re.compile(
    rf"^(?:\"(?P<dq>{_SAFE}*)\"|'(?P<sq>[^'\\$`\n\r]*)'|(?P<bare>[A-Za-z0-9._:/-]*))"
    r"(?P<tail>\s*(?:#.*)?)$"
)
ENCODING, ERRORS = "utf-8", "surrogateescape"


class EnvEditError(ValueError):
    """The requested edit cannot be applied."""


def decode(raw: bytes) -> str:
    """The file's text; bytes that are not UTF-8 survive unchanged (see :func:`encode`)."""
    return raw.decode(ENCODING, ERRORS)


def encode(text: str) -> bytes:
    """Inverse of :func:`decode`."""
    return text.encode(ENCODING, ERRORS)


def sha256(text: str) -> str:
    """Hash of the file's exact bytes, comparable with the Firewalla's ``sha256sum``."""
    return hashlib.sha256(encode(text)).hexdigest()


@dataclass(frozen=True, slots=True)
class Item:
    """One array entry (enabled, or commented out)."""

    line: int
    text: str
    enabled: bool


@dataclass(slots=True)
class _Block:
    name: str
    start: int
    end: int  # line of the closing ")" (== start for one-line arrays)
    oneline: bool
    tail: str  # trailing comment of a one-line array
    items: list[Item]


@dataclass(slots=True)
class _Scalar:
    name: str
    line: int
    value: str
    tail: str


class EnvDoc:
    """A parsed env file. Edit methods change :attr:`text` and re-parse."""

    def __init__(self, text: str, daemon: Daemon = NTPD_RS) -> None:
        self.daemon = daemon
        self.arrays = tuple(daemon.prefix + n for n in ARRAYS)
        self.scalars = tuple(daemon.prefix + n for n in SCALARS)
        self._tracked = (
            *self.arrays,
            *self.scalars,
            *(daemon.prefix + n for n in READ_ONLY_SCALARS),
        )
        self._mention = re.compile(r"\b(" + "|".join(self._tracked) + r")\b")
        self.original = text
        self._set(text)

    # ------------------------------------------------------------------ parsing

    def _set(self, text: str) -> None:
        self.text = text
        self.lines = text.split("\n")
        self.problems: list[str] = []
        self._blocks: dict[str, _Block] = {}
        self._scalars: dict[str, _Scalar] = {}
        if "\r" in text:
            self.problems.append("the file has Windows (CRLF) line endings")
        if text.startswith("\ufeff"):
            self.problems.append("the file starts with a byte-order mark (bash reads it as text)")
        i = 0
        while i < len(self.lines):
            i = self._scan_line(i)

    def _scan_line(self, i: int) -> int:
        line = self.lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            return i + 1
        m = _ASSIGN.match(line)
        if m is None or m.group(1) not in self._tracked:
            # bash still sees `NAME[3]="x"`, `readonly NAME=...`, `unset NAME` and the like; an
            # editor that ignored them would save a file whose meaning it never showed.
            other = self._mention.search(line)
            if other is not None:
                self._problem(i, other.group(1), "a line this editor does not understand")
            return i + 1
        name, op, rest = m.group(1), m.group(2), m.group(3).strip()
        if name in self.arrays:
            return self._scan_array(i, name, op, rest)
        self._scan_scalar(i, name, op, rest)
        return i + 1

    def _problem(self, line: int, name: str, why: str) -> None:
        self.problems.append(f"line {line + 1}: {name}: {why}")

    def _scan_array(self, i: int, name: str, op: str, rest: str) -> int:
        if op != "=":
            self._problem(i, name, "'+=' is not supported")
            return i + 1
        if name in self._blocks:
            self._problem(i, name, "defined more than once")
            return i + 1
        if _EMPTY_ARRAY.match(rest):
            tail = rest[rest.index(")") + 1 :].strip()
            self._blocks[name] = _Block(name, i, i, True, tail, [])
            return i + 1
        one = _ONELINE_ARRAY.match(rest)
        if one:
            one_items = [Item(i, t, True) for t in _QUOTED.findall(one.group(1))]
            self._blocks[name] = _Block(name, i, i, True, (one.group(2) or ""), one_items)
            return i + 1
        if not _OPEN_ARRAY.match(rest):
            self._problem(i, name, "not a plain list of quoted entries")
            return i + 1
        items: list[Item] = []
        j = i + 1
        while j < len(self.lines):
            row = self.lines[j]
            if _CLOSE.match(row):
                self._blocks[name] = _Block(name, i, j, False, "", items)
                return j + 1
            item = _ITEM.match(row)
            off = _DISABLED.match(row)
            if item:
                items.append(Item(j, item.group("text"), True))
            elif off:
                items.append(Item(j, off.group("text"), False))
            elif row.strip() and not row.lstrip().startswith("#"):
                self._problem(j, name, "an entry that is not one quoted string per line")
                return j + 1
            j += 1
        self._problem(i, name, "the list is not closed with ')'")
        return len(self.lines)

    def _scan_scalar(self, i: int, name: str, op: str, rest: str) -> None:
        if op != "=":
            self._problem(i, name, "'+=' is not supported")
            return
        if name in self._scalars:
            self._problem(i, name, "defined more than once")
            return
        m = _SCALAR_VALUE.match(rest)
        if m is None:
            self._problem(i, name, "not a plain value")
            return
        value = next(
            (g for g in (m.group("dq"), m.group("sq"), m.group("bare")) if g is not None), ""
        )
        self._scalars[name] = _Scalar(name, i, value, m.group("tail"))

    # ------------------------------------------------------------------ reading

    @property
    def editable(self) -> bool:
        """True when every tracked variable has a layout this module can edit."""
        return not self.problems

    def items(self, name: str) -> list[Item]:
        """Every entry of an array, enabled or not, in file order."""
        block = self._blocks.get(name)
        return list(block.items) if block else []

    def enabled(self, name: str) -> list[str]:
        """The entries the installer will see, in order."""
        return [it.text for it in self.items(name) if it.enabled]

    def scalar(self, name: str) -> str | None:
        """The value of a scalar setting, or ``None`` when the file does not set it."""
        s = self._scalars.get(name)
        return s.value if s else None

    def diff(self) -> str:
        """Unified diff from the text as read to the current text."""
        return "".join(
            difflib.unified_diff(
                self.original.splitlines(keepends=True),
                self.text.splitlines(keepends=True),
                f"{self.daemon.env_name} (on the Firewalla)",
                f"{self.daemon.env_name} (edited)",
            )
        )

    @property
    def dirty(self) -> bool:
        """Whether the text differs from what was read."""
        return self.text != self.original

    def reset(self) -> None:
        """Discard every edit."""
        self._set(self.original)

    # ------------------------------------------------------------------ editing

    def _need_editable(self) -> None:
        if self.problems:
            raise EnvEditError("this file's layout cannot be edited safely: " + self.problems[0])

    def _commit(self, lines: list[str]) -> None:
        self._set("\n".join(lines))

    def _expand(self, name: str) -> None:
        """Rewrite a one-line array as a multi-line one (so single lines can change)."""
        block = self._blocks.get(name)
        if block is None or not block.oneline:
            return
        lines = list(self.lines)
        out = [f'  "{it.text}"' for it in block.items]
        head = f"{name}=("
        new = [head, *out, ")"]
        if block.tail:
            new.insert(0, block.tail)
        lines[block.start : block.start + 1] = new
        self._commit(lines)

    def _item(self, name: str, index: int) -> Item:
        items = self.items(name)
        if not 0 <= index < len(items):
            raise EnvEditError(f"{name}: no entry {index + 1}")
        return items[index]

    @staticmethod
    def _check_text(text: str) -> None:
        if not text or not re.fullmatch(_SAFE + "+", text):
            raise EnvEditError("the entry is empty or contains characters that are not allowed")

    def add(self, name: str, text: str) -> None:
        """Append an enabled entry to an array (creating the array if the file has none)."""
        self._need_editable()
        self._check_text(text)
        if name not in self.arrays:
            raise EnvEditError(f"unknown list: {name}")
        if name not in self._blocks:
            lines = list(self.lines)
            while lines and lines[-1] == "":
                lines.pop()
            lines += ["", f"{name}=(", f'  "{text}"', ")", ""]
            self._commit(lines)
            return
        self._expand(name)
        block = self._blocks[name]
        indent = "  "
        for it in block.items:
            m = re.match(r"\s*", self.lines[it.line])
            indent = m.group(0) if m else indent
            break
        lines = list(self.lines)
        lines.insert(block.end, f'{indent}"{text}"')
        self._commit(lines)

    def replace(self, name: str, index: int, text: str) -> None:
        """Change an entry's text, keeping its position, indentation and trailing comment."""
        self._need_editable()
        self._check_text(text)
        self._expand(name)
        item = self._item(name, index)
        row = self.lines[item.line]
        m = (_ITEM if item.enabled else _DISABLED).match(row)
        assert m is not None
        prefix = m.group("indent") + ("" if item.enabled else "# ")
        lines = list(self.lines)
        lines[item.line] = f'{prefix}"{text}"{m.group("tail")}'
        self._commit(lines)

    def delete(self, name: str, index: int) -> None:
        """Remove an entry's line."""
        self._need_editable()
        self._expand(name)
        item = self._item(name, index)
        lines = list(self.lines)
        del lines[item.line]
        self._commit(lines)

    def set_enabled(self, name: str, index: int, enabled: bool) -> None:
        """Comment an entry out or back in."""
        self._need_editable()
        self._expand(name)
        item = self._item(name, index)
        if item.enabled == enabled:
            return
        row = self.lines[item.line]
        lines = list(self.lines)
        if enabled:
            m = _DISABLED.match(row)
            assert m is not None
            lines[item.line] = f'{m.group("indent")}"{m.group("text")}"{m.group("tail")}'
        else:
            m = _ITEM.match(row)
            assert m is not None
            lines[item.line] = f'{m.group("indent")}# "{m.group("text")}"{m.group("tail")}'
        self._commit(lines)

    def move(self, name: str, index: int, step: int) -> int:
        """Swap an entry with its neighbour; returns the entry's new index."""
        self._need_editable()
        self._expand(name)
        items = self.items(name)
        other = index + step
        if not 0 <= other < len(items) or step not in {-1, 1}:
            return index
        a, b = items[index], items[other]
        lines = list(self.lines)
        lines[a.line], lines[b.line] = lines[b.line], lines[a.line]
        self._commit(lines)
        return other

    def set_scalar(self, name: str, value: str) -> None:
        """Set ``NAME="value"``, replacing the line or appending one."""
        self._need_editable()
        if name not in self.scalars:
            raise EnvEditError(f"{name} cannot be changed here")
        if not re.fullmatch(_SAFE + "*", value):
            raise EnvEditError("the value contains characters that are not allowed")
        lines = list(self.lines)
        s = self._scalars.get(name)
        if s is not None:
            lines[s.line] = f'{name}="{value}"{s.tail}'
        else:
            while lines and lines[-1] == "":
                lines.pop()
            lines += ["", f'{name}="{value}"', ""]
        self._commit(lines)
