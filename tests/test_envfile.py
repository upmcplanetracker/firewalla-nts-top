from __future__ import annotations

import hashlib

import pytest

from ntstop import envfile
from ntstop.envfile import EnvDoc, EnvEditError
from tests.conftest import FIXTURES

REAL = (FIXTURES / "ntpd-rs.env").read_text()
SERVERS = "NTPD_RS_NTS_SERVERS"
POOLS = "NTPD_RS_NTS_POOLS"
EXEMPT = "NTPD_RS_INTERCEPT_EXEMPT"


def changed_lines(doc: EnvDoc) -> list[str]:
    return [
        line
        for line in doc.diff().splitlines()
        if line[:1] in "+-" and line[:3] not in {"+++", "---"}
    ]


def test_real_file_is_editable_and_round_trips() -> None:
    doc = EnvDoc(REAL)
    assert doc.editable, doc.problems
    assert doc.text == REAL
    assert not doc.dirty
    assert len(doc.items(SERVERS)) == 6
    assert doc.enabled(SERVERS)[0] == "time.cloudflare.com:162.159.200.1"
    assert doc.enabled(POOLS) == []
    assert doc.enabled(EXEMPT) == []
    assert doc.scalar("NTPD_RS_VERIFY_RESOLVER") == "1.1.1.1"
    assert doc.scalar("NTPD_RS_IPV6_ULA_PREFIX") == "auto"
    assert doc.scalar("NTPD_RS_VERSION") == "1.9.0"
    assert doc.scalar("NTPD_RS_DEB_URL") == ""
    assert doc.scalar("NOT_THERE") is None


def test_add_changes_exactly_one_line() -> None:
    doc = EnvDoc(REAL)
    doc.add(SERVERS, "new.example.org:192.0.2.5")
    assert changed_lines(doc) == ['+  "new.example.org:192.0.2.5"']
    assert doc.enabled(SERVERS)[-1] == "new.example.org:192.0.2.5"
    assert len(doc.items(SERVERS)) == 7


def test_add_to_empty_multiline_array() -> None:
    doc = EnvDoc(REAL)
    doc.add(POOLS, "srv.sectime.org.:4")
    assert changed_lines(doc) == ['+  "srv.sectime.org.:4"']
    assert doc.enabled(POOLS) == ["srv.sectime.org.:4"]
    doc.add(EXEMPT, "aa:bb:cc:dd:ee:ff")
    assert doc.enabled(EXEMPT) == ["aa:bb:cc:dd:ee:ff"]


def test_replace_keeps_position_and_comment() -> None:
    text = (
        'NTPD_RS_NTS_SERVERS=(\n  "a.example.org:192.0.2.1"  # my favourite\n  "b.example.org"\n)\n'
    )
    doc = EnvDoc(text)
    doc.replace(SERVERS, 0, "a.example.org:192.0.2.9")
    assert (
        doc.text
        == 'NTPD_RS_NTS_SERVERS=(\n  "a.example.org:192.0.2.9"  # my favourite\n  "b.example.org"\n)\n'
    )


def test_disable_enable_round_trip() -> None:
    doc = EnvDoc(REAL)
    doc.set_enabled(SERVERS, 1, False)
    assert changed_lines(doc) == [
        '-  "ntppool1.time.nl:94.198.159.15"',
        '+  # "ntppool1.time.nl:94.198.159.15"',
    ]
    assert "ntppool1.time.nl:94.198.159.15" not in doc.enabled(SERVERS)
    assert len(doc.items(SERVERS)) == 6
    assert not doc.items(SERVERS)[1].enabled
    doc.set_enabled(SERVERS, 1, True)
    assert doc.text == REAL
    assert not doc.dirty


def test_disabled_by_fix_convention_is_recognised() -> None:
    text = (
        'NTPD_RS_NTS_SERVERS=(\n  "a.example.org:192.0.2.1"\n'
        '  # "dead.example.org:192.0.2.2"  # disabled 2026-12-05 by --verify-sources: gone\n)\n'
    )
    doc = EnvDoc(text)
    assert doc.editable
    assert doc.enabled(SERVERS) == ["a.example.org:192.0.2.1"]
    assert [i.enabled for i in doc.items(SERVERS)] == [True, False]
    doc.set_enabled(SERVERS, 1, True)
    assert 'dead.example.org:192.0.2.2"  # disabled 2026-12-05' in doc.text
    assert doc.enabled(SERVERS)[-1] == "dead.example.org:192.0.2.2"


def test_delete_and_move() -> None:
    doc = EnvDoc(REAL)
    first = doc.enabled(SERVERS)[0]
    doc.delete(SERVERS, 0)
    assert first not in doc.enabled(SERVERS)
    assert len(changed_lines(doc)) == 1
    doc.reset()
    assert doc.move(SERVERS, 0, 1) == 1
    assert doc.enabled(SERVERS)[:2] == ["ntppool1.time.nl:94.198.159.15", first]
    assert doc.move(SERVERS, 1, -1) == 0
    assert doc.text == REAL
    assert doc.move(SERVERS, 0, -1) == 0  # at the top: no-op
    assert doc.move(SERVERS, 5, 1) == 5  # at the bottom: no-op


def test_oneline_array_is_expanded_on_edit() -> None:
    text = 'NTPD_RS_NTS_SERVERS=("a.example.org" "b.example.org:192.0.2.2")  # note\nX=1\n'
    doc = EnvDoc(text)
    assert doc.editable
    assert doc.enabled(SERVERS) == ["a.example.org", "b.example.org:192.0.2.2"]
    doc.add(SERVERS, "c.example.org")
    assert doc.text == (
        '# note\nNTPD_RS_NTS_SERVERS=(\n  "a.example.org"\n  "b.example.org:192.0.2.2"\n'
        '  "c.example.org"\n)\nX=1\n'
    )
    assert doc.enabled(SERVERS) == ["a.example.org", "b.example.org:192.0.2.2", "c.example.org"]


def test_empty_oneline_array() -> None:
    doc = EnvDoc("NTPD_RS_NTS_POOLS=()\n")
    assert doc.editable
    doc.add(POOLS, "srv.sectime.org.")
    assert doc.text == 'NTPD_RS_NTS_POOLS=(\n  "srv.sectime.org."\n)\n'


def test_missing_array_is_appended() -> None:
    doc = EnvDoc('NTPD_RS_NTS_SERVERS=(\n  "a.example.org"\n)\n')
    doc.add(EXEMPT, "aa:bb:cc:dd:ee:ff")
    assert doc.text.endswith('\nNTPD_RS_INTERCEPT_EXEMPT=(\n  "aa:bb:cc:dd:ee:ff"\n)\n')


def test_scalars() -> None:
    doc = EnvDoc(REAL)
    doc.set_scalar("NTPD_RS_VERIFY_RESOLVER", "9.9.9.9")
    assert changed_lines(doc) == [
        '-NTPD_RS_VERIFY_RESOLVER="1.1.1.1"',
        '+NTPD_RS_VERIFY_RESOLVER="9.9.9.9"',
    ]
    doc2 = EnvDoc('NTPD_RS_VERSION="1.9.0"  # pinned\n')
    doc2.set_scalar("NTPD_RS_VERSION", "1.8.0")
    assert doc2.text == 'NTPD_RS_VERSION="1.8.0"  # pinned\n'
    doc3 = EnvDoc("X=1\n")
    doc3.set_scalar("NTPD_RS_IPV6_ULA_PREFIX", "off")
    assert doc3.text == 'X=1\n\nNTPD_RS_IPV6_ULA_PREFIX="off"\n'
    with pytest.raises(EnvEditError):
        doc3.set_scalar("NTPD_RS_DEB_URL", "https://x")
    with pytest.raises(EnvEditError):
        doc3.set_scalar("NTPD_RS_VERSION", 'x"; rm -rf /; "')


@pytest.mark.parametrize(
    "text",
    [
        'NTPD_RS_NTS_SERVERS+=("a.example.org")\n',
        "NTPD_RS_NTS_SERVERS=$(cat /etc/passwd)\n",
        'NTPD_RS_NTS_SERVERS=( "a.example.org"\n)\n',
        'NTPD_RS_NTS_SERVERS=(\n  "a.example.org" "b.example.org"\n)\n',
        "NTPD_RS_NTS_SERVERS=(\n  $HOST\n)\n",
        'NTPD_RS_NTS_SERVERS=(\n  "a.example.org"\n',
        'NTPD_RS_NTS_SERVERS=(\n  "a.example.org"\n)\nNTPD_RS_NTS_SERVERS=(\n  "b"\n)\n',
        "NTPD_RS_VERSION=$(date)\n",
        'NTPD_RS_VERSION="1.9.0"\nNTPD_RS_VERSION="1.8.0"\n',
        'NTPD_RS_NTS_SERVERS=(\n  "a.${X}.org"\n)\n',
        'NTPD_RS_NTS_SERVERS=(\r\n  "a.example.org"\r\n)\r\n',
    ],
)
def test_unusual_layouts_are_read_only(text: str) -> None:
    doc = EnvDoc(text)
    assert not doc.editable
    assert doc.problems
    with pytest.raises(EnvEditError):
        doc.add(SERVERS, "x.example.org")
    with pytest.raises(EnvEditError):
        doc.set_scalar("NTPD_RS_VERSION", "1.9.0")
    assert doc.text == text


@pytest.mark.parametrize("bad", ["", 'a"b', "a$b", "a`b", "a\\b", "a'b", "a\nb", "a\rb"])
def test_entry_text_is_never_shell_syntax(bad: str) -> None:
    doc = EnvDoc(REAL)
    with pytest.raises(EnvEditError):
        doc.add(SERVERS, bad)
    with pytest.raises(EnvEditError):
        doc.replace(SERVERS, 0, bad)
    assert doc.text == REAL


def test_unknown_list_and_index() -> None:
    doc = EnvDoc(REAL)
    with pytest.raises(EnvEditError):
        doc.add("PATH", "x")
    with pytest.raises(EnvEditError):
        doc.delete(SERVERS, 99)


def test_other_code_is_left_alone() -> None:
    text = REAL + "\nif [ -f /x ]; then\n  echo hi\nfi\nexport OTHER=1\n"
    doc = EnvDoc(text)
    assert doc.editable
    doc.add(SERVERS, "z.example.org")
    assert doc.text.endswith("fi\nexport OTHER=1\n")


def test_bytes_round_trip_and_hash() -> None:
    raw = b'NTPD_RS_VERSION="1.9.0"  # caf\xe9\n'
    text = envfile.decode(raw)
    assert envfile.encode(text) == raw
    assert envfile.sha256(text) == hashlib.sha256(raw).hexdigest()
    doc = EnvDoc(text)
    assert doc.editable
    doc.set_scalar("NTPD_RS_VERSION", "1.8.0")
    assert envfile.encode(doc.text) == b'NTPD_RS_VERSION="1.8.0"  # caf\xe9\n'


def test_diff_and_reset() -> None:
    doc = EnvDoc(REAL)
    assert doc.diff() == ""
    doc.add(SERVERS, "z.example.org")
    assert doc.dirty
    assert '+  "z.example.org"' in doc.diff()
    doc.reset()
    assert not doc.dirty
    assert doc.text == REAL


@pytest.mark.parametrize(
    "line",
    [
        'NTPD_RS_NTS_SERVERS[6]="hidden.example.org"',
        'readonly NTPD_RS_NTS_SERVERS=("a.example.org")',
        "unset NTPD_RS_NTS_POOLS",
        'typeset NTPD_RS_VERSION="1.8.0"',
        'NTPD_RS_OTHER="$NTPD_RS_VERSION"',
    ],
)
def test_lines_bash_sees_but_the_editor_does_not_make_it_read_only(line: str) -> None:
    doc = EnvDoc(REAL + line + "\n")
    assert not doc.editable
    assert "does not understand" in doc.problems[0]
    with pytest.raises(EnvEditError):
        doc.add(SERVERS, "new.example.org")


def test_byte_order_mark_makes_it_read_only() -> None:
    assert not EnvDoc("\ufeff" + REAL).editable


def test_mentions_in_comments_and_untracked_names_are_fine() -> None:
    doc = EnvDoc(REAL + "# NTPD_RS_NTS_SERVERS is the list above\nNTPD_RS_FUTURE_KNOB=1\n")
    assert doc.editable, doc.problems
