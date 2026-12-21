"""Trial 9 (bug hunt approach 3, trials/TRACKER.md): truncation and members.
A cut-off download made whole, cuts in the header and the trailer, a
concatenated gzip (edit, join, split, cut inside member 1), a member split
at the cursor. Finding ids are T9.n.

The trial used Shelley's "Ozymandias" gzipped, cut where what decodes ends
"Nothing beside remains."; these tests gzip the poem with python zlib.
"""
import struct
import subprocess
import zlib

import pytest
from textual.widgets import Static, Tree

from irriflate import decoders
from irriflate.disasm import disassemble
from irriflate.project.assemble import build
from irriflate.project.edit import EditError, apply, fields
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import ChoiceModal, PromptModal
from irriflate.tui.panes import AddFieldRef, FieldRef, StructurePane, _field_label, block_cut
from irriflate.tui.session import Session
from irriflate.tui.tape import TapeView
from irriflate.verdict import zlib_verdict

POEM = (b"OZYMANDIAS\nPercy Bysshe Shelley, 1818\n\n"
        b"I met a traveller from an antique land\n"
        b"Who said: \"Two vast and trunkless legs of stone\n"
        b"Stand in the desert. Near them, on the sand,\n"
        b"Half sunk, a shattered visage lies, whose frown,\n"
        b"And wrinkled lip, and sneer of cold command,\n"
        b"Tell that its sculptor well those passions read\n"
        b"Which yet survive, stamped on these lifeless things,\n"
        b"The hand that mocked them, and the heart that fed:\n"
        b"And on the pedestal these words appear:\n"
        b"'My name is Ozymandias, king of kings:\n"
        b"Look on my works, ye Mighty, and despair!'\n"
        b"Nothing beside remains. Round the decay\n"
        b"Of that colossal wreck, boundless and bare\n"
        b"The lone and level sands stretch far away.\"\n")
OCTAVE, SESTET = POEM[:417], POEM[417:]


def _gz(data: bytes, name: bytes | None = b"ozymandias.txt") -> bytes:
    """A gzip member as gzip -9 writes one: a name, an mtime, OS 3."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = c.compress(data) + c.flush()
    head = b"\x1f\x8b\x08" + bytes([0x08 if name else 0]) + struct.pack("<I", 1796385600) \
        + b"\x02\x03" + (name + b"\0" if name else b"")
    return head + body + struct.pack("<II", zlib.crc32(data), len(data))


WHOLE = _gz(POEM)
CONCAT = _gz(OCTAVE, b"octave.txt") + _gz(SESTET, b"sestet.txt")


def _cut_inside(data: bytes) -> bytes:
    """The file cut 60 bytes before its end: inside the stream."""
    return data[:len(data) - 60]


def ed(text: str, command: str, *args: str) -> str:
    return apply(text, "t.irr", command, list(args))[0]


def said(text: str, command: str, *args: str) -> list[str]:
    return apply(text, "t.irr", command, list(args))[1]


def _b(text: str):
    return build(parse(text))


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


def _right(app) -> str:
    return str(app.query_one("#bits-body", Static).render())


def _line_of(tree: Tree, test) -> int:
    line = 0
    while (node := tree.get_node_at_line(line)) is not None:
        if test(node):
            return line
        line += 1
    raise AssertionError("no such row")


# ---- T9.1: a cut-off download made whole: `end` -----------------------------------------

def test_t9_1_end_makes_a_cut_off_download_whole():
    cut = _cut_inside(WHOLE)
    t = disassemble(cut)
    stop = len(_b(t).readback.output)
    assert "bits 0b" in t.splitlines()[-3]               # the code the cut ended
    new, words = apply(t, "t.irr", "end", [str(stop)])
    b = _b(new)
    assert zlib_verdict(31, b.data)["ok"] and b.readback.output == POEM[:stop]
    assert "file.truncate" not in new and "bits 0b" not in new
    assert words[0].startswith(f"ended the output at {stop}: b0 ends there and is the last")
    assert "a code the cut ended" in words[0] and "the file isn't cut now" in words[0]
    r = subprocess.run(["gzip", "-dc"], input=b.data, capture_output=True)
    assert r.returncode == 0 and r.stdout == POEM[:stop]


@pytest.mark.parametrize("data", [WHOLE, CONCAT], ids=["one member", "two members"])
def test_t9_1_end_anywhere_keeps_exactly_the_bytes_before(data):
    t = disassemble(data)
    for pos in (0, 1, 3, 200, 416, 417, 418, 600, len(POEM)):
        b = _b(ed(t, "end", str(pos)))
        assert zlib_verdict(31, b.data)["ok"], pos
        assert b.readback.output == POEM[:pos], pos


def test_t9_1_end_drops_later_blocks_and_members_and_says_so():
    t = disassemble(CONCAT)
    words = said(t, "end", "300")[0]
    assert "dropped 366 bytes after it, b1, member 1" in words
    new = ed(t, "end", "300")
    assert "gzip[1]" not in new and "member" not in new.splitlines()
    with pytest.raises(EditError, match="outside the output"):
        ed(t, "end", "9999")


def test_t9_1_end_on_the_command_line(tmp_path):
    from irriflate.cli import main
    p = tmp_path / "c.irr"
    p.write_text(disassemble(_cut_inside(WHOLE)))
    stop = len(_b(p.read_text()).readback.output)
    assert main(["end", str(p), str(stop)]) == 0
    assert zlib_verdict(31, _b(p.read_text()).data)["ok"]


@pytest.mark.asyncio
async def test_t9_1_ctrl_f_T_on_a_cut_stream_asks_and_ends_it_there():
    s = Session(disassemble(_cut_inside(WHOLE)), None)
    stop = len(s.build.readback.output)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+f")
        await _settle(pilot)
        await pilot.press("T")
        await _settle(pilot)
        assert isinstance(app.screen, ChoiceModal)
        assert f"a decoder stops at out {stop}" in app.screen.title_text
        assert [v for _l, v in app.screen.choices] == ["release", "end"]
        assert "the stream still never ends" in app.screen.choices[0][0]
        await pilot.press("down", "enter")
        await _settle(pilot)
        assert zlib_verdict(31, s.build.data)["ok"]
        assert s.build.readback.output == POEM[:stop]


@pytest.mark.asyncio
async def test_t9_1_T_on_a_trailer_cut_just_takes_the_cut_away():
    s = Session(disassemble(WHOLE[:-3]), None)          # the stream whole, the trailer cut
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+f")
        await _settle(pilot)
        await pilot.press("T")
        await _settle(pilot)
        assert not isinstance(app.screen, ChoiceModal)
        # (the size field had 1 of its 4 bytes: written as the file says them,
        # zeros past the cut, so it's the only byte that differs)
        assert "file.truncate" not in s.text and len(s.build.data) == len(WHOLE)


@pytest.mark.asyncio
async def test_t9_1_end_the_output_here_is_on_ctrl_k():
    s = Session(disassemble(WHOLE), None)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(539)
        await _settle(pilot)
        app.action_end_here()
        await _settle(pilot)
        assert s.build.readback.output == POEM[:539]
        assert "ended the output at 539" in str(app.query_one("#status").render())


# ---- T9.2 / T9.3: typing past the cut, and the cut's words ---------------------------------

@pytest.mark.asyncio
async def test_t9_2_typing_past_the_cut_says_the_file_wont_have_it():
    s = Session(disassemble(_cut_inside(WHOLE)), None)
    stop = len(s.build.readback.output)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(stop)
        await _settle(pilot)
        assert "Typed bytes go after the cut" in _right(app)
        await pilot.press("e")
        await _settle(pilot)
        status = str(app.query_one("#status").render())
        assert "typed 'e' after the cut" in status and "ctrl+f T" in status


def test_t9_3_taking_the_cut_away_says_what_came_back():
    t = ed(disassemble(WHOLE), "set", "file.truncate=100")
    assert said(t, "release", "file.truncate") == [
        f"the file isn't cut now (it was at 100 bytes): {len(WHOLE)} bytes, "
        f"{len(WHOLE) - 100} more bytes"]


@pytest.mark.asyncio
async def test_t9_3_the_cut_row_says_what_T_does():
    app = IrriflateApp(Session(disassemble(_cut_inside(WHOLE)), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: str(n.label).startswith("cut at "))
        assert "8 bytes left off; ^f T: no cut or end the stream there" in \
            str(tree.get_node_at_line(line).label)
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "or end the stream where it stops" in _right(app)


# ---- T9.4, T9.12: joining and splitting members keep the output -----------------------------

def test_t9_4_joining_members_releases_the_old_ends_final():
    t = disassemble(CONCAT)
    new, words = apply(t, "t.irr", "member", ["remove", "1"])
    b = _b(new)
    assert b.readback.output == POEM and zlib_verdict(31, b.data)["ok"]
    assert "b0 isn't the last block of a member now: its final is released" in words[0]


def test_t9_4_a_new_member_after_a_hand_set_bfinal_0_ends_its_member():
    t = ed(ed(disassemble(WHOLE), "cut", "300"), "set", "b0.bfinal=0")
    new, words = apply(t, "t.irr", "member", ["add", "300"])
    assert any("its hand-set bfinal 0 is released" in w for w in words)
    b = _b(new)
    assert b.readback.output == POEM and zlib_verdict(31, b.data)["ok"]


def test_t9_12_a_member_split_at_a_block_edge_keeps_the_output():
    """The block after the split had the file's own table, with no codes for
    bytes that matches into member 0 made: they became literals it couldn't
    write, and the output lost them."""
    digits = str(3 ** 6000).encode()[:3000]            # a block of its own: digits
    text = POEM + digits + POEM                          # and the poem again, as matches
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = c.compress(POEM) + c.flush(zlib.Z_SYNC_FLUSH) + c.compress(digits + POEM) \
        + c.flush()
    gz = b"\x1f\x8b\x08\0\0\0\0\0\x02\x03" + body + struct.pack("<II", zlib.crc32(text),
                                                                   len(text))
    t = disassemble(gz)
    b = _b(t)
    assert b.blocks[-1].kind == "dynamic"
    edge = b.blocks[-1].out_start
    assert edge == len(POEM)
    new, words = apply(t, "t.irr", "member", ["add", str(edge)])
    nb = _b(new)
    assert nb.readback.output == text and zlib_verdict(31, nb.data)["ok"], words


# ---- T9.5: the matrix --------------------------------------------------------------------

def test_t9_5_python_zlib_is_one_call_and_says_what_it_never_reads():
    r = decoders._zlib_one_call(CONCAT)
    assert r.ok and r.output == OCTAVE
    assert r.note.startswith("zlib reads one gzip member and stops: 1 more member, ")
    assert zlib.decompress(CONCAT, 31) == r.output      # what a program gets
    one = decoders._zlib_one_call(WHOLE)
    assert one.ok and one.output == POEM and not one.note


def test_t9_5_a_rejecting_decoders_output_is_compared():
    r = decoders.Result("7-Zip", "stream", False, POEM[:100] + b"a", error="cut")
    decoders._compare(r, POEM[:100])
    assert r.note == "1 byte more than the read-back: 'a'"
    r = decoders.Result("x", "stream", False, b"Ozzy", error="cut")
    decoders._compare(r, POEM[:100])
    assert r.note == "what it made differs from the read-back at byte 1"
    r = decoders.Result("y", "stream", False, POEM[:100], error="cut")
    decoders._compare(r, POEM[:100])
    assert r.same and not r.note


# ---- T9.6: a cut field's value is what's built, and says it's cut ---------------------------

def test_t9_6_fields_cut_by_the_file_keep_their_values():
    t = ed(disassemble(WHOLE), "set", f"file.truncate={len(WHOLE) - 6}")
    rows = {r["address"]: r for r in fields(parse(t), _b(t))}
    assert rows["trailer.crc"]["value"] == zlib.crc32(POEM)
    assert rows["trailer.crc"]["cut"] == [2, 4]
    assert rows["trailer.isize"]["value"] == len(POEM) and rows["trailer.isize"]["cut"] == [0, 4]
    t = ed(disassemble(WHOLE), "set", "file.truncate=16")
    rows = {r["address"]: r for r in fields(parse(t), _b(t))}
    assert bytes.fromhex(rows["gzip.name"]["value"]) == b"ozymandias.txt\0"
    assert rows["gzip.name"]["cut"] == [6, 15]


def test_t9_6_cut_rows_fit_the_pane():
    for r in ({"address": "trailer.crc", "value": 2835222279, "state": "derived",
               "bytes": [1, 5], "cut": [2, 4]},
              {"address": "trailer.isize", "value": 562, "state": "derived", "bytes": [1, 5],
               "cut": [0, 4]},
              {"address": "gzip[1].comment", "value": b"the sestet\0".hex(), "state": "set",
               "bytes": [1, 5], "cut": [0, 11]}):
        label = _field_label(r).plain
        assert len(label) <= 35 and ("cut 2/4 B" in label or "cut off" in label), label


# ---- T9.7: where the input ran out ----------------------------------------------------------

def test_t9_7_zlib_says_where_a_short_file_ends():
    assert zlib_verdict(31, WHOLE[:16])["error"] == "the file ends inside the gzip header"
    assert zlib_verdict(31, WHOLE[:-6])["error"] == (
        "the stream ends, then the file ends inside the gzip trailer (CRC-32, size): "
        "2 of its 8 bytes")
    assert zlib_verdict(31, _cut_inside(WHOLE))["error"] == \
        "stream ends before the last block does"
    z = zlib.compress(POEM)
    assert zlib_verdict(15, z[:1])["error"] == "the file ends inside the zlib header"
    assert "inside the Adler-32: 1 of its 4 bytes" in zlib_verdict(15, z[:-3])["error"]
    second = len(_gz(OCTAVE, b"octave.txt")) + 12
    assert zlib_verdict(31, CONCAT[:second])["error"] == \
        "member 1: the file ends inside the gzip header"


# ---- T9.8: blocks the cut took ---------------------------------------------------------------

def test_t9_8_blocks_say_where_the_cut_leaves_them():
    head = _b(ed(disassemble(WHOLE), "set", "file.truncate=16"))
    assert block_cut(head, 0) == "off" and not head.deflate
    inside = _b(ed(disassemble(WHOLE), "set", "file.truncate=200"))
    assert block_cut(inside, 0) == "inside"
    assert block_cut(_b(disassemble(WHOLE)), 0) is None
    two = _b(ed(disassemble(CONCAT), "set", f"file.truncate={len(_gz(OCTAVE, b'octave.txt'))}"))
    assert block_cut(two, 0) is None and block_cut(two, 1) == "off"


# ---- T9.9: merge across members ----------------------------------------------------------

def test_t9_9_merge_across_a_member_edge_says_join_them_first():
    with pytest.raises(EditError, match=r"b0 ends member 0 and b1 starts member 1: merge "
                                        r"joins blocks of one member\. Join the members first"):
        ed(disassemble(CONCAT), "merge", "b0")


# ---- T9.10: the tape at a member's start ---------------------------------------------------

@pytest.mark.asyncio
async def test_t9_10_member_edges_on_the_tape():
    t = disassemble(CONCAT)
    cut = ed(t, "set", f"file.truncate={len(_gz(OCTAVE, b'octave.txt'))}")
    app = IrriflateApp(Session(cut, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        last = tape.row_of(416)
        tokens = tape.render_line(last * 3).text
        assert tokens.rstrip().endswith("█")              # b0's end, after its bytes
        m1 = tape.row_of(417)
        assert "█" not in tape.render_line(m1 * 3).text   # not on the empty m1 row
    app = IrriflateApp(Session(ed(t, "cut", "417"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        lines = [tape.render_line(y).text for y in range(len(tape.starts) * 3)]
        assert any("╌╌ m1 b1: an empty dynamic block ╌╌" in line for line in lines)


# ---- T9.11: optional gzip header fields ------------------------------------------------------

def test_t9_11_adding_a_field_lets_a_disassembled_flg_follow():
    t = disassemble(CONCAT)
    assert "gzip[1].flg 0x08" in t
    new, words = apply(t, "t.irr", "set", ['gzip[1].comment="the sestet"'])
    assert "gzip[1].flg" not in new and any("gzip[1].flg follows the header" in w for w in words)
    b = _b(new)
    assert zlib_verdict(31, b.data)["ok"]
    assert b"sestet.txt\0the sestet\0" in b.data
    # A FLG that says something else is a choice: it stays.
    lie = ed(t, "set", "gzip[1].flg=0")
    assert "gzip[1].flg 0" in ed(lie, "set", 'gzip[1].comment="x"')


@pytest.mark.asyncio
async def test_t9_11_the_left_pane_offers_the_missing_fields():
    s = Session(disassemble(CONCAT), None)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: isinstance(n.data, AddFieldRef) and n.data.member == 1)
        assert str(tree.get_node_at_line(line).label) == \
            "+ add to member 1: comment, extra, before"
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "member 1 hasn't got" in _right(app)
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("enter")                          # comment
        await _settle(pilot)
        assert isinstance(app.screen, PromptModal)
        for ch in "the sestet":
            await pilot.press("space" if ch == " " else ch)
        await pilot.press("enter")
        await _settle(pilot)
        assert 'gzip[1].comment "the sestet"' in s.text
        assert zlib_verdict(31, s.build.data)["ok"]
