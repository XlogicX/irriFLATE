"""gzip files with several members: building, reading back, disassembling, editing."""
import gzip
import io
import json
import random
import zlib
from contextlib import redirect_stdout

import pytest

from irriflate.cli import main
from irriflate.disasm import disassemble
from irriflate.fileformat import FormatError
from irriflate.project import ParseError, build, parse
from irriflate.project.constraints import fields_in_file_byte
from irriflate.project.edit import EditError, apply
from irriflate.verdict import zlib_verdict

TWO = """irriflate 3
container gzip
gzip.name "first.txt"

block dynamic final
  text "hello hello hello\\n"

member
gzip[1].name "second.txt"
gzip[1].mtime 12345

block fixed
  text "world world "
block stored final
  text "and hello\\n"
"""


def ed(text, *args):
    return apply(text, "t.irr", args[0], list(args[1:]))[0]


def test_two_members_decode_as_gzip_does():
    b = build(parse(TWO))
    assert gzip.decompress(b.data) == b"hello hello hello\nworld world and hello\n"
    assert b.readback.output == b"hello hello hello\nworld world and hello\n"
    assert b.problems == []
    # Each member is a complete gzip file of its own.
    members = []
    rest = b.data
    while rest:
        d = zlib.decompressobj(31)
        members.append(d.decompress(rest))
        rest = d.unused_data
    assert members == [b"hello hello hello\n", b"world world and hello\n"]


def test_member_headers_and_trailers_are_their_own():
    b = build(parse(TWO))
    second = b.data[b.data.index(b"\x1f\x8b", 2):]
    assert second[3] & 0x08 and second[10:21] == b"second.txt\x00"
    assert int.from_bytes(second[4:8], "little") == 12345
    assert b.data[-8:] == (zlib.crc32(b"world world and hello\n").to_bytes(4, "little")
                           + (22).to_bytes(4, "little"))


def test_lz77_doesnt_reach_into_the_member_before():
    t = 'irriflate 3\ncontainer gzip\nblock fixed final\n  text "abcdefgh"\nmember\n' \
        'block fixed final\n  text "abcdefgh"\n'
    b = build(parse(t))
    assert [x.kind for x in b.blocks[1].tokens if x.kind != "end"] == ["literal"]
    assert gzip.decompress(b.data) == b"abcdefgh" * 2


def test_a_hand_written_match_across_members_reads_zeros():
    t = 'irriflate 3\ncontainer gzip\nblock fixed final\n  literal "abc"\nmember\n' \
        'block fixed final\n  match 3 3\n  end\n'
    b = build(parse(t))
    assert b.readback.output == b"abc\x00\x00\x00" == b.intended
    assert any("too far" in p.message or "before the start" in p.message for p in b.problems)


def test_every_member_stream_ends_on_a_byte():
    b = build(parse(TWO))
    a, o = b.member_cuts[1]
    assert a % 8 == 0 and o == 18


@pytest.mark.parametrize("text, why", [
    ("irriflate 3\nmember\nblock fixed final\n  end\n", "gzip's"),
    ("irriflate 3\ncontainer gzip\nblock fixed final\n  end\nmember\n", "block of its own"),
    ("irriflate 3\ncontainer gzip\ngzip[1].os 3\nblock fixed final\n  end\n", "only 1"),
])
def test_parse_refusals(text, why):
    with pytest.raises(ParseError, match=why):
        parse(text)


# ---- verdict ----------------------------------------------------------------------

def test_zlib_verdict_follows_members():
    a, b = gzip.compress(b"one"), gzip.compress(b"two")
    c = bytearray(gzip.compress(b"three"))
    c[-8] ^= 1
    r = zlib_verdict(31, a + b)
    assert r["ok"] and r["output"] == b"onetwo" and r["members"] == 2
    r = zlib_verdict(31, a + b + bytes(c))
    assert not r["ok"] and r["error"] == "member 2: incorrect data check"
    assert r["output"] == b"onetwothree"


def test_check_a_project_and_a_file(tmp_path):
    p = tmp_path / "t.irr"
    p.write_text(TWO)
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["check", str(p), "--json"])
    r = json.loads(buf.getvalue())
    assert r["zlib"]["ok"] and r["zlib"]["agrees"] and r["problems"] == []
    f = tmp_path / "t.gz"
    f.write_bytes(build(parse(TWO)).data)
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["check", str(f)])
    out = buf.getvalue()
    assert "40 bytes out from 2 gzip members" in out and "disagree" not in out
    # a lie in member 1's trailer is predicted, and real zlib agrees
    p.write_text(TWO.replace('gzip[1].mtime 12345', 'gzip[1].mtime 12345\ntrailer[1].crc 5'))
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["check", str(p), "--json"])
    r = json.loads(buf.getvalue())
    assert not r["zlib"]["ok"] and r["zlib"]["agrees"]


# ---- disassembling ----------------------------------------------------------------

def _members(*parts, tail=b""):
    return b"".join(parts) + tail


@pytest.mark.parametrize("data", [
    _members(gzip.compress(b"one two one two", mtime=1), gzip.compress(b"second " * 40, mtime=2)),
    _members(gzip.compress(b"a"), gzip.compress(b""), gzip.compress(b"c" * 300), tail=b"junk"),
    _members(gzip.compress(b"x" * 100), tail=b"\x1f\x8bnot a member"),
])
def test_disasm_reads_every_member(data):
    text = disassemble(data)                  # raises unless it rebuilds exactly
    b = build(parse(text))
    assert b.data == data
    n = text.count("\nmember")
    d, count, rest = None, 0, data
    while rest[:2] == b"\x1f\x8b":
        try:
            d = zlib.decompressobj(31)
            d.decompress(rest)
        except zlib.error:
            break
        if not d.eof:
            break
        count += 1
        rest = d.unused_data
    assert n == count - 1


def test_disasm_of_damaged_members_never_crashes():
    rng = random.Random(5)
    data = _members(gzip.compress(b"first member " * 5), gzip.compress(b"second " * 9))
    for _ in range(150):
        d = bytearray(data)
        if rng.random() < 0.6:
            for _ in range(rng.randint(1, 3)):
                d[rng.randrange(len(d))] ^= 1 << rng.randrange(8)
        else:
            d = d[:rng.randrange(10, len(d))]
        try:
            text = disassemble(bytes(d))
        except FormatError:
            continue
        assert build(parse(text)).data == bytes(d)


def test_every_bit_of_every_member_has_its_field():
    b = build(parse(TWO))
    for k in range(len(b.deflate)):
        assert fields_in_file_byte(b, b.file_offset(k))
    for off in range(len(b.data)):
        assert fields_in_file_byte(b, off), off


# ---- editing ----------------------------------------------------------------------

ONE = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "abcabcabc"\n'
       '  match 9 9\n  text " and more text and more"\n')


def test_member_add_keeps_the_output_and_remove_undoes_it():
    out = build(parse(ONE)).readback.output
    t = ed(ONE, "member", "add", "12")
    b = build(parse(t))
    assert b.readback.output == out and gzip.decompress(b.data) == out
    assert len(parse(t).members) == 1
    assert '  literal "abcabc"' in t            # the match that reached back is literals now
    t2 = ed(t, "member", "remove", "1")
    assert build(parse(t2)).readback.output == out and not parse(t2).members


def test_member_fields_go_under_their_member_and_renumber():
    t = ed(ONE, "member", "add", "12")
    t = ed(t, "set", "gzip[1].os=3")
    lines = t.splitlines()
    assert lines[lines.index("member") + 1] == "gzip[1].os 3"
    t = ed(t, "member", "add", "5")                       # a new member 1 before it
    assert "gzip[2].os 3" in t and "gzip[1].os" not in t
    assert build(parse(t)).data.count(b"\x1f\x8b\x08") == 3
    with pytest.raises(EditError, match="no member 7"):
        apply(t, "", "set", ["gzip[7].os=1"])
    t = ed(t, "member", "remove", "1")
    assert "gzip[1].os 3" in t


def test_member_command_refusals():
    with pytest.raises(EditError, match="gzip's"):
        apply("irriflate 3\nblock fixed final\n  end\n", "", "member", ["add", "1"])
    # E2.1: 0 (and the end) make an empty member now; past the end refuses.
    with pytest.raises(EditError, match="outside the output"):
        apply(ONE, "", "member", ["add", "-1"])
    assert "member 0 is new and empty" in apply(ONE, "", "member", ["add", "0"])[1][0]
    with pytest.raises(EditError, match="only one member"):
        apply(ONE, "", "member", ["remove", "1"])


# ---- TUI ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tui_member_rows_and_status():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session

    s = Session(ONE)
    app = IrriflateApp(s)
    async with app.run_test(size=(130, 30)) as pilot:
        app.tape.goto(20)
        await pilot.pause()
        app.action_member_add()
        await pilot.pause()
        assert len(s.project.members) == 1
        assert 20 in app.tape.starts                          # the member starts a row
        app.tape.goto(25)
        await pilot.pause()
        assert "member 1" in str(app.query_one("#status").render())
        app.action_member_remove()
        await pilot.pause()
        assert not s.project.members
