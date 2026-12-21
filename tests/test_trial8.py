"""Trial 8 (bug hunt approach 3, trials/TRACKER.md): editing a real file.
Words changed in the middle in insert mode, backspace inside matches,
find-matches typing, undo and redo of all of it, f9. Finding ids are T8.n.

The trial used this machine's false(1) man page (trials/8-false.1.gz),
whose DESCRIPTION repeats its NAME text, so gzip wrote it as two long
matches. These tests make a stream like it with python zlib.
"""
import gzip
import random
import zlib

import pytest
from textual.widgets import Static, TextArea

from irriflate.disasm import disassemble
from irriflate.project.assemble import build, cover, length_code
from irriflate.project.edit import _expand_after, apply, token_from_text
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import SourceScreen
from irriflate.tui.session import Session
from irriflate.tui.tape import TapeView

SAID = (b"Returns false, an unsuccessful exit status.\n.PP\n"
        b"Immediately returns with the exit status 1. When invoked with one of the "
        b"recognized options it\nwill try to write the help or version text. Any IO error "
        b"during this operation is diagnosed, yet\nthe program will also return 1.\n")
TEXT = (b'.TH FALSE 1 "2026-09-03"\n.SH NAME\nfalse \\- ' + SAID +
        b".SH SYNOPSIS\n\\fBfalse\\fR [\\fB\\-\\-help\\fR] [\\fB\\-\\-version\\fR]\n"
        b".SH DESCRIPTION\n" + SAID +
        b".SH EXAMPLES\nReturn a non\\-zero exit code:\n.PP\n\\fBfalse\\fR\n.PP\n"
        b"Make a command always exit with 1:\n.PP\n\\fBcommand && false\\fR\n")


def _gzip(data: bytes = TEXT) -> bytes:
    c = zlib.compressobj(9, zlib.DEFLATED, 31)
    gz = c.compress(data) + c.flush()
    return gz[:4] + b"\0\0\0\0" + gz[8:]


GZ = _gzip()
DISASM = disassemble(GZ)
NAME_FALSE = TEXT.index(b"Returns false") + 8          # the 'f' in NAME's "Returns false"
DESC = TEXT.index(b"DESCRIPTION\n") + 12               # DESCRIPTION's copy of SAID


def run(text: str, command: str, *args: str) -> tuple[str, list[str]]:
    return apply(text, "t.irr", command, list(args))


def out(text: str) -> bytes:
    return build(parse(text)).intended


def check_clean(text: str) -> None:
    """Built as meant: a decoder reads what the tokens make, nothing wrong."""
    b = build(parse(text))
    assert b.readback.output == b.intended
    assert b.problems == [], [p.message for p in b.problems]


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


def test_the_stream_is_like_the_man_page():
    b = build(parse(DISASM))
    assert b.data == GZ and b.blocks[0].kind == "dynamic"
    t = next(t for t in parse(DISASM).blocks[0].tokens
             if t.kind == "match" and t.length > 100)    # DESCRIPTION copies NAME
    assert t.distance == DESC - (NAME_FALSE - 8)


# ---- T8.1: an edit keeps the rest of the output --------------------------------------

def test_t8_1_an_insert_keeps_the_rest_of_the_output():
    text, said = run(DISASM, "type", str(NAME_FALSE), str(ord("t")), "insert")
    assert out(text) == TEXT[:NAME_FALSE] + b"t" + TEXT[NAME_FALSE:]     # was garbage after it
    assert said[0] == f"inserted 't' at {NAME_FALSE}"
    assert said[1].startswith("kept the rest as it was: ") and "re-aimed" in said[1]
    check_clean(text)


def test_t8_1_an_overwrite_changes_only_that_byte():
    one = TEXT.index(b"status 1") + 7
    text, said = run(DISASM, "type", str(one), str(ord("0")))
    # DESCRIPTION copies it: it used to change there too, silently
    assert out(text) == TEXT[:one] + b"0" + TEXT[one + 1:]
    assert any(s.startswith("kept the rest as it was: ") and "split" in s for s in said)
    check_clean(text)


def test_t8_1_delete_and_a_token_keep_the_rest():
    text, said = run(DISASM, "delete", str(NAME_FALSE))
    assert out(text) == TEXT[:NAME_FALSE] + TEXT[NAME_FALSE + 1:]
    check_clean(text)
    at = TEXT.index(b"Any IO")
    # a match this file's own table can code (one of its own)
    m = next(t for t in parse(DISASM).blocks[0].tokens if t.kind == "match")
    tok = f"{m.length},{m.distance}"
    made = _expand_after(TEXT[:at], token_from_text(tok))[at:]
    text, said = run(DISASM, "token", str(at), tok)
    assert out(text) == TEXT[:at] + made + TEXT[at:]
    check_clean(text)


def test_t8_1_true_over_false_as_in_the_trial():
    text = DISASM
    for i, ch in enumerate("true"):
        text, _ = run(text, "type", str(NAME_FALSE + i), str(ord(ch)))
    text, _ = run(text, "delete", str(NAME_FALSE + 4))
    want = TEXT[:NAME_FALSE] + b"true" + TEXT[NAME_FALSE + 5:]
    assert out(text) == want and want.count(b"Returns false") == 1   # DESCRIPTION kept
    check_clean(text)
    # the file's own table stays: the same length ops, hand-set
    ops = lambda t: [ln for ln in t.splitlines() if ln.strip().startswith(("lens", "zeros",
                                                                          "repeat"))]
    assert ops(text) == ops(DISASM)


def _streams() -> dict[str, bytes]:
    c = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_FIXED)
    fixed = c.compress(b"hello hello hello world, hello world " * 5) + c.flush()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    sync = (c.compress(b"first write, first write. ") + c.flush(zlib.Z_SYNC_FLUSH) +
            c.compress(b"second write, first write? ") + c.flush(zlib.Z_SYNC_FLUSH) +
            c.compress(b"third.") + c.flush())
    runs = zlib.compress(b"aaaaaaaaaabababababab" * 20 + b"xyz" * 30 + b"-" * 300, 9)
    members = gzip.compress(b"the first member, the first " * 4, mtime=0) + \
        gzip.compress(b"second second second member" * 3, mtime=0)
    return {"man": GZ, "fixed": fixed, "sync": sync, "runs": runs, "members": members}


@pytest.mark.parametrize("name", ["man", "fixed", "sync", "runs", "members"])
def test_t8_1_any_byte_edit_keeps_the_rest(name):
    """Random edits of every kind on hand-written tokens: the output is the
    old output with just the edit, and a decoder reads back the same (unless
    a typed byte has no code in a hand-set table: that's said)."""
    data = _streams()[name]
    rng = random.Random(name)
    text = disassemble(data)
    for _ in range(10):
        b = build(parse(text))
        old = b.intended
        x = rng.randrange(len(old))
        kind = rng.choice(["type", "insert", "delete", "token"])
        ch = rng.choice(b"etaoin ")
        if kind == "type":
            text, _ = run(text, "type", str(x), str(ch))
            want = old[:x] + bytes([ch]) + old[x + 1:]
        elif kind == "insert":
            text, _ = run(text, "type", str(x), str(ch), "insert")
            want = old[:x] + bytes([ch]) + old[x:]
        elif kind == "delete":
            text, _ = run(text, "delete", str(x))
            want = old[:x] + old[x + 1:]
        else:
            starts = [o for _b, o in b.member_cuts] or [0]
            base = max(s for s in starts if s <= x)
            d = rng.randint(1, max(1, min(x - base, 200))) if x > base else 1
            tok = f"{rng.randint(3, 12)},{d}"
            made = _expand_after(old[:x], token_from_text(tok), base)[x:]
            text, _ = run(text, "token", str(x), tok)
            want = old[:x] + made + old[x:]
        nb = build(parse(text))
        assert nb.intended == want, (kind, x)
        if not any("has no code" in p.message for p in nb.problems):
            assert nb.readback.output == nb.intended, (kind, x)


# ---- T8.2: the rest of a match typed into -------------------------------------------

def test_t8_2_backspace_inside_a_long_match_doesnt_spell_it_out():
    at = DESC + 60                                     # inside DESCRIPTION's long copy
    text, said = run(DISASM, "delete", str(at))
    assert out(text) == TEXT[:at] + TEXT[at + 1:]
    check_clean(text)
    # the rest of the copy reaches one byte less far: it stays matches (in
    # lengths this file's table has: 3-9, 11-12, 17-18, 258), it didn't
    # become 190-odd literals (551 -> 666 bytes on the trial's file)
    d = DESC - (NAME_FALSE - 8)
    pos, copied = 0, []
    for t in parse(text).blocks[0].tokens:
        n = len(t.data) if t.kind == "literal" else t.length if t.kind == "match" else 0
        if DESC <= pos < DESC + len(SAID) - 1:
            copied.append(t)
        pos += n
    assert copied and all(t.kind == "match" and t.distance in (d, d - 1) for t in copied)
    assert len(build(parse(text)).data) < len(GZ) + 50


def test_t8_2_split_matches_use_lengths_the_files_table_codes():
    lengths = (3, 4, 5, 6, 35, 36, 50)              # codes 257..260, 273, 274
    pieces = cover(181, lengths)
    assert sum(p for p in pieces if p) == 181 and None not in pieces
    assert all(p in lengths for p in pieces)
    assert cover(2, lengths) == [None, None]
    assert cover(600, tuple(range(3, 259))) == [258, 258, 84]
    assert cover(259, tuple(range(3, 259))) == [256, 3]
    assert {length_code(p)[0] for p in cover(1000, lengths)} <= {257, 258, 259, 260, 273,
                                                                  274}


# ---- T8.3: find-matches typing in the middle ----------------------------------------

def test_t8_3_text_typed_into_a_literal_gets_matches():
    at = TEXT.index(b"Return a non")                   # literals in EXAMPLES
    word = b"exit status "
    text = DISASM
    for i, ch in enumerate(word):
        text, _ = run(text, "type", str(at + i), str(ch), "insert", "text")
    assert out(text) == TEXT[:at] + word + TEXT[at:]
    p = parse(text)
    assert [t.data for t in p.blocks[0].tokens if t.kind == "text"] == [word]   # one run
    b = build(p)
    made = [t for t in b.blocks[0].tokens if t.from_text]
    assert any(t.kind == "match" and t.length >= 10 for t in made)     # was 12 literals
    check_clean(text)


def _typed_text_at_end(word: bytes) -> str:
    text, end = DISASM, len(TEXT)
    for i, ch in enumerate(word):
        text, _ = run(text, "type", str(end + i), str(ch), "text")
    return text


def test_t8_3_derived_matches_keep_to_a_hand_set_table():
    """Text in a block whose length ops are the file's own: a match the
    table can't code is split into lengths it can, or left as literals,
    and a distance it can't code is passed over for a farther copy."""
    word = b"the program will also return 1.\n"      # 32: no code for that length
    b = build(parse(_typed_text_at_end(word)))
    assert b.intended == TEXT + word
    assert not any("has no code" in p.message for p in b.problems)
    made = [t for t in b.blocks[0].tokens if t.from_text and t.kind == "match"]
    assert made and sum(t.length for t in made) >= 30
    # "false\\fR\n" was just written, 9 back: this table has no code for
    # distances under 13, so the copy comes from EXAMPLES' line instead
    word = b"false\\fR\n"
    b = build(parse(_typed_text_at_end(word)))
    assert not any("has no code" in p.message for p in b.problems)
    made = [t for t in b.blocks[0].tokens if t.from_text and t.kind == "match"]
    assert [t.length for t in made] == [9] and made[0].distance >= 13


# ---- T8.4: check values a file has right are derived ---------------------------------

def test_t8_4_disassembly_derives_check_values_that_are_right():
    assert not [ln for ln in DISASM.splitlines() if ln.startswith("trailer.")]
    assert build(parse(DISASM)).data == GZ
    z = zlib.compress(TEXT, 9)
    assert "trailer.adler" not in disassemble(z)
    two = _streams()["members"]
    assert "trailer." not in disassemble(two)
    assert build(parse(disassemble(two))).data == two
    # a wrong CRC stays, hand-set: a lie worth keeping
    bad = bytearray(GZ)
    bad[-8] ^= 1
    lines = [ln for ln in disassemble(bytes(bad)).splitlines() if ln.startswith("trailer.")]
    assert lines == [f"trailer.crc 0x{zlib.crc32(TEXT) ^ 1:08x}"]


def test_t8_4_an_edit_keeps_the_crc_right():
    text, _ = run(DISASM, "type", str(NAME_FALSE), str(ord("t")))
    data = build(parse(text)).data
    assert gzip.decompress(data) == TEXT[:NAME_FALSE] + b"t" + TEXT[NAME_FALSE + 1:]


# ---- T8.5: no code: the way out is said ---------------------------------------------

def test_t8_5_a_byte_the_files_table_cant_code_says_how():
    z = next(c for c in b"ZQXJ" if c not in TEXT)
    text, _ = run(DISASM, "type", str(NAME_FALSE), str(z))
    msgs = [p.message for p in build(parse(text)).problems if "has no code" in p.message]
    assert msgs and "f3 b0.header" in msgs[0]
    text, said = run(text, "release", "b0.header")
    assert out(text) == TEXT[:NAME_FALSE] + bytes([z]) + TEXT[NAME_FALSE + 1:]
    check_clean(text)


# ---- T8.6 / T8.7 / ctrl+t: the session and the TUI ----------------------------------

def test_t8_6_undo_and_redo_say_what_and_where():
    s = Session(DISASM)
    s.edit("type", [str(NAME_FALSE), str(ord("t"))])
    s.edit("set", ["gzip.os=5"])
    assert s.undo()[1] is None                          # a field: no one place
    assert s.undo() == (f"typed 't' at {NAME_FALSE}", NAME_FALSE)
    assert s.undo() is None
    assert s.redo() == (f"typed 't' at {NAME_FALSE}", NAME_FALSE)


def test_ctrl_t_goes_through_apply_so_a_patch_follows():
    at = TEXT.index(b"Any IO")
    text, _ = run(DISASM, "bits", f"b0.tok@{at}", "overwrite", "0b1")
    s = Session(text)
    s.edit_returning("token", ["10", "3,4"])
    assert s.last_result == 3
    assert [p.address for p in s.project.patches] == [f"b0.tok@{at + 3}"]


@pytest.mark.asyncio
async def test_t8_6_ctrl_z_goes_to_the_edit_and_says_it(tmp_path):
    f = tmp_path / "false.1.gz"
    f.write_bytes(GZ)
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        tape.goto(NAME_FALSE)
        await _settle(pilot)
        await pilot.press("t")
        await _settle(pilot)
        tape.goto(0)
        await _settle(pilot)
        await pilot.press("ctrl+z")
        await _settle(pilot)
        assert tape.cursor == NAME_FALSE                # was: where the cursor was
        assert f"undone: typed 't' at {NAME_FALSE}" in str(app.query_one("#status").render())
        tape.goto(0)
        await _settle(pilot)
        await pilot.press("ctrl+r")
        await _settle(pilot)
        assert tape.cursor == NAME_FALSE
        assert "redone: typed 't'" in str(app.query_one("#status").render())


@pytest.mark.asyncio
async def test_t8_1_typing_says_it_kept_the_rest(tmp_path):
    f = tmp_path / "false.1.gz"
    f.write_bytes(GZ)
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        tape.goto(NAME_FALSE)
        await _settle(pilot)
        await pilot.press("ctrl+o", "t")                # insert mode
        await _settle(pilot)
        assert "kept the rest as it was" in str(app.query_one("#status").render())
        assert app.session.build.intended == TEXT[:NAME_FALSE] + b"t" + TEXT[NAME_FALSE:]


@pytest.mark.asyncio
async def test_t8_7_f9_opens_at_the_line_under_the_cursor(tmp_path):
    f = tmp_path / "false.1.gz"
    f.write_bytes(GZ)
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        at = TEXT.index(b"EXAMPLES")
        tape.goto(at)
        await _settle(pilot)
        line = app.session.line_at(at)
        assert line and line > 40
        await pilot.press("f9")
        await _settle(pilot)
        assert isinstance(app.screen, SourceScreen)
        ta = app.screen.query_one(TextArea)
        assert ta.cursor_location == (line - 1, 0)      # was line 1
        assert ta.scroll_offset.y > 0
        await pilot.press("escape")
        await _settle(pilot)
