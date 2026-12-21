"""Trial 6 (bug hunt approach 3, trials/TRACKER.md): multiple blocks. A first
block that says it's the last, stored blocks whose LEN lies, a real .gz cut
and merged back, empty blocks (a sync flush). Finding ids are T6.n.
"""
import shutil
import zlib

import pytest
from textual.widgets import Static, Tree

from irriflate import decoders
from irriflate.core.inflate import inflate
from irriflate.project.assemble import build
from irriflate.project.edit import EditError, apply, fields
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.panes import BlockRef, FieldRef, NoteRef, ProblemRef, StructurePane, _set_note
from irriflate.tui.session import Session
from irriflate.tui.tape import TapeView

# b0 says it's the last block: b1 is never read.
FINAL_FIRST = ('irriflate 3\ncontainer {c}\n\nblock fixed\n  bfinal 1\n'
               '  literal "The first block says it is the last. "\n  end\n'
               'block fixed final\n  literal "The second block is never read."\n  end\n')
# A stored block whose LEN lies, NLEN to match; final, so what LEN leaves out
# is never read.
STORED = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  literal "The first block. "\n'
          '  end\nblock stored final\n  {fields}\n  data "The second block is here."\n')
# trials/6-swallow.irr: b1's LEN covers b2 whole, so b2's header is data.
SWALLOW = ('irriflate 3\ncontainer gzip\n\nblock fixed\n'
           '  literal "The first block says it is the last. "\n  end\nblock stored\n'
           '  bfinal 1\n  len 36\n  nlen 65499\n  data "The second bl"\n'
           'block stored final\n  data "ock is never read."\n')
# Three writes and two sync flushes (python zlib), as trials/6-syncflush.gz:
# fixed, empty stored, fixed, empty stored, fixed.
SYNC = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  literal "Hello, h"\n  match 11 7\n'
        '  literal "! "\n  end\n\nblock stored\n\nblock fixed\n'
        '  literal "Sync flushed. "\n  end\n\nblock stored\n\nblock fixed final\n'
        '  literal "Hello again."\n  end\n')


def ed(text: str, command: str, *args: str) -> str:
    return apply(text, "t.irr", command, list(args))[0]


def changes(text: str, command: str, *args: str) -> list[str]:
    return apply(text, "t.irr", command, list(args))[1]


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


# ---- T6.2: what a decoder never reads is a problem --------------------------------

@pytest.mark.parametrize("container,tail", [
    ("raw", "32 bytes after it are left over"),
    ("gzip", "gzip reads its CRC and size from the 8 bytes after it"),
    ("zlib", "zlib reads its Adler-32 from the 4 bytes after it"),
])
def test_t6_2_a_block_after_a_final_one_is_never_read(container, tail):
    b = build(parse(FINAL_FIRST.format(c=container)))
    odd = [p for p in b.problems if "never read" in p.message]
    assert len(odd) == 1, [p.message for p in b.problems]
    p = odd[0]
    assert p.severity == "odd" and p.where == "b0.bfinal" and p.bit == 306
    # The gist first: the left pane shows a problem row's first 35 columns.
    assert p.message.startswith("b1 is never read: a decoder stops at bit 306, the end "
                                "of b0 (final)")
    assert tail in p.message
    assert b.unread == {1}


def test_t6_2_a_stored_len_that_stops_short_on_the_final_block():
    b = build(parse(STORED.format(fields="len 10\n  nlen 65525")))
    msgs = [p.message for p in b.problems]
    assert any(m.startswith("the rest of b1 is never read") for m in msgs), msgs
    assert any(m.startswith("LEN 10 is set, the data is 25 bytes: a decoder copies 10 and "
                            "stops (the block is final): the other 15 are never read")
               for m in msgs), msgs
    assert b.unread == set()                      # b1 itself is read, in part


def test_t6_2_nothing_unread_nothing_said():
    for text in (SWALLOW, SYNC, FINAL_FIRST.format(c="gzip").replace("  bfinal 1\n", "")):
        b = build(parse(text))
        assert not [p for p in b.problems if "never read" in p.message]
        assert b.unread == set()


def test_t6_2_per_gzip_member():
    text = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  literal "one"\n  end\n'
            'member\nblock fixed\n  bfinal 1\n  literal "two"\n  end\n'
            'block fixed final\n  literal "three"\n  end\n')
    b = build(parse(text))
    odd = [p.message for p in b.problems if "never read" in p.message]
    assert odd and odd[0].startswith("member 1: b2 is never read"), odd


# ---- T6.3: the matrix wraps only the bytes the stream used --------------------------

def test_t6_3_stream_end_and_the_as_gz_wrap():
    b = build(parse(FINAL_FIRST.format(c="raw")))
    end = decoders.stream_end(b.readback)
    assert end == (306 + 7) // 8 and end < len(b.deflate)
    assert decoders.stream_end(build(parse(STORED.format(fields="len 99"))).readback) is None


@pytest.mark.skipif(shutil.which("gzip") is None, reason="no gzip here")
def test_t6_3_gzip_takes_a_raw_stream_with_bytes_after_its_final_block():
    b = build(parse(FINAL_FIRST.format(c="raw")))
    rows = decoders.run("raw", b.data, b.zlib_input, b.readback.output, None,
                        deflate=b.deflate, stream_end=decoders.stream_end(b.readback))
    wrapped = [r for r in rows if "(as .gz)" in r.name]
    assert wrapped
    for r in wrapped:
        assert r.ok and r.same, (r.name, r.error)
        assert "32 bytes after the stream not wrapped" in r.note


# ---- T6.8: a hand-set LEN / NLEN / bfinal shows its derived value -------------------

def test_t6_8_stored_fields_and_bfinal_carry_their_derived_values():
    p = parse(STORED.format(fields="len 40\n  nlen 65495"))
    rows = {r["address"]: r for r in fields(p, build(p))}
    assert rows["b1.len"]["derived"] == 25 and rows["b1.len"]["value"] == 40
    assert rows["b1.nlen"]["derived"] == (~25 & 0xFFFF)
    p = parse(FINAL_FIRST.format(c="raw"))
    rows = {r["address"]: r for r in fields(p, build(p))}
    assert rows["b0.bfinal"]["derived"] == 0 and rows["b0.bfinal"]["value"] == 1


def test_t6_8_the_lie_in_words():
    assert "a decoder copies these 25 bytes and 15 more" in _set_note("b1.len", 40, 25)
    assert "reads the other 15 as the next block's header" in _set_note("b1.len", 10, 25)
    rows = [{"address": "b1.len", "value": 40}]
    assert "a decoder's check passes" in _set_note("b1.nlen", 65495, 65510, rows)
    assert "not the complement of LEN 40 (65495)" in _set_note("b1.nlen", 1, 65510, rows)
    assert "a decoder stops after this block" in _set_note("b0.bfinal", 1, 0)
    assert "reads on past this block" in _set_note("b1.bfinal", 0, 1)


def test_t6_8_nlen_error_says_what_the_complement_is():
    b = build(parse(STORED.format(fields="len 20")))
    assert any("NLEN 65510 is not the complement of LEN 20 (that's 65515)" in p.message
               for p in b.problems), [p.message for p in b.problems]


# ---- T6.9: a LEN past the end copies the bytes that are there -----------------------

def test_t6_9_a_stored_len_past_the_end_copies_what_is_there():
    raw = bytes([0x01, 40, 0, (~40) & 0xFF, 0xFF]) + b"x" * 31       # LEN 40, 31 there
    t = inflate(raw)
    assert t.status == "truncated"
    assert t.output == b"x" * 31                     # it copied none of them
    assert t.error == ("only 31 of the stored block's 40 bytes (LEN) are there: the stream "
                       "ends (zlib, gzip, busybox, 7-Zip, funzip copy what's there first; "
                       "libdeflate doesn't)")       # E6.7: who does, 6b
    # python zlib does the same: what's there comes out.
    d = zlib.decompressobj(-15)
    assert d.decompress(raw) == b"x" * 31


# ---- T6.10: bytes read as something else are "not what was built" -------------------

def test_t6_10_a_stored_header_read_as_data_is_not_what_was_built():
    s = Session(SWALLOW, None)
    syms = {sym.out_pos: sym for sym in s.build.readback.symbols}
    # out 50..54 are b2's header (01 12 00 ed ff), read as b1's data.
    assert s.build.readback.output[50:55] == bytes([0x01, 0x12, 0x00, 0xED, 0xFF])
    for pos in range(50, 55):
        assert s.field_of(syms[pos]) is None, pos   # was b2.bfinal / b2.len ...: set
    # b1's own data and b2's data (the same bits, the same bytes) are built.
    assert s.field_of(syms[40])[0] == "b1.data[3]"
    assert s.field_of(syms[55])[0] == "b2.data[0]"


# ---- T6.11 / T6.12 / T6.14 / T6.15: cut and merge -----------------------------------

def test_t6_11_a_merge_says_when_the_kept_tables_cant_code_the_tokens():
    # b0's header frozen (hand-set length ops, as disasm writes a real file's):
    # its table has codes for 'a' and end only.
    text = ed('irriflate 3\n\nblock dynamic\n  literal "aaaa"\n  end\n'
              'block dynamic final\n  literal "bcd"\n  end\n', "freeze", "b0.header")
    said = changes(text, "merge", "b0")
    assert said[0] == "merged b1 into b0"
    assert said[1] == ("b0's hand-set tables have no code for 3 tokens it has now: "
                       "release b0.header (f3) derives them")


def test_t6_12_cut_at_edges_makes_empty_blocks_of_the_blocks_kind():
    for pos, at in (("21", 2), ("0", 0), ("47", 5)):
        t = ed(SYNC, "cut", pos)
        b = build(parse(t))
        kinds = [blk.kind for blk in parse(t).blocks]
        assert len(kinds) == 6 and kinds[at] == "fixed"
        assert b.blocks[at].out_start == b.blocks[at].out_end == int(pos)
        assert b.readback.output == build(parse(SYNC)).readback.output
        assert zlib.decompress(b.data, 31) == b.readback.output
    said = changes(SYNC, "cut", "21")
    assert said == ["b2 is a new empty fixed block at output position 21 (just an "
                    "end-of-block code); in the left pane f6 changes its type"]
    # At the end, a hand-set final moves to the new last block.
    t = ed(SYNC, "cut", "47")
    assert [b.bfinal for b in build(parse(t)).readback.blocks][-2:] == [0, 1]


def test_t6_12_an_empty_block_of_another_kind_merges_away():
    said = changes(SYNC, "merge", "b0")             # fixed + empty stored
    assert said == ["merged the empty stored b1 away: b0 is the fixed block"]
    t = ed(SYNC, "merge", "b0")
    assert [b.kind for b in parse(t).blocks] == ["fixed", "fixed", "stored", "fixed"]
    t = ed(SYNC, "merge", "b1")                     # empty stored + fixed
    assert [b.kind for b in parse(t).blocks] == ["fixed", "fixed", "stored", "fixed"]
    assert build(parse(t)).readback.output == build(parse(SYNC)).readback.output
    # Both with output and of different kinds: still no, with the way round.
    t = ed(ed(SYNC, "kind", "b2", "stored"), "merge", "b0")    # fixed, stored "Sync ..."
    with pytest.raises(EditError, match=r"f6 changes a block's type"):
        ed(t, "merge", "b0")


def test_t6_12_a_sync_flush_merged_away_and_made_again_is_the_same_file():
    gone = ed(SYNC, "merge", "b0")
    again = ed(ed(gone, "cut", "21"), "kind", "b1", "stored")
    assert build(parse(again)).data == build(parse(SYNC)).data


def test_t6_14_a_cut_inside_a_match_says_so():
    said = changes(SYNC, "cut", "10")
    assert said == ["cut b0 at output position 10: b1 starts there (the match 11,7 at 8 "
                    "is split around it)"]


# ---- the screen: T6.1, T6.4, T6.5, T6.6, T6.7, T6.12 --------------------------------

@pytest.mark.asyncio
async def test_t6_1_each_block_starts_its_own_row_and_empty_ones_a_line():
    app = IrriflateApp(Session(SYNC, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        assert tape.starts[:3] == [0, 21, 35]          # one row per block with output
        lines = [tape.render_line(y).text for y in range(9)]
        assert lines[1].lstrip().startswith("0 Hello, hello, hello!")
        assert lines[0].rstrip().endswith("█")          # b0's end-of-block, after its bytes
        assert "╌╌ b1: an empty stored block ╌╌" in lines[2]
        assert lines[4].lstrip().startswith("b2 Sync flushed.")
        assert "╌╌ b3: an empty stored block ╌╌" in lines[5]
        assert lines[7].lstrip().startswith("b4 Hello again.")
        assert "b3" not in lines[8]                      # said once, above b4


@pytest.mark.asyncio
async def test_t6_1_in_a_png_scanlines_stay_whole_and_a_block_start_is_marked():
    s = Session.open("tests/golden/png/heart.png")
    s.edit("cut", ["120"])
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        assert 120 not in tape.starts                    # y2 is still one row
        row = tape.row_of(120)
        line = tape.render_line(row * 3 + 2).text
        assert line.index("▲b1") == 8 + 120 - tape.starts[row]


@pytest.mark.asyncio
async def test_t6_4_rows_that_arent_fields_explain_themselves():
    app = IrriflateApp(Session(FINAL_FIRST.format(c="gzip"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        tree.move_cursor_to_line(_line_of(tree, lambda n: isinstance(n.data, FieldRef)
                                          and n.data.address == "b0.bfinal"))
        await _settle(pilot)
        assert "Set, it lies: a decoder stops after this block" in _right(app)
        tree.move_cursor_to_line(_line_of(tree, lambda n: isinstance(n.data, NoteRef)
                                          and n.data.text.startswith("diverges")))
        await _settle(pilot)
        text = _right(app)
        assert "enter sets it" not in text                # was b0.bfinal's, left up
        assert "You built bfinal 1 (b1.bfinal, bit 306) here, and a decoder never reads it" \
            in " ".join(text.split())
        await pilot.press("enter")                        # goes there: the end, out 37
        await _settle(pilot)
        assert app.query_one(TapeView).cursor == 37
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree.move_cursor_to_line(_line_of(tree, lambda n: isinstance(n.data, BlockRef)
                                          and n.data.index == 1))
        await _settle(pilot)
        assert "never read: a block before it is final" in " ".join(_right(app).split())
        assert "never read" in str(tree.cursor_node.label)
        tree.move_cursor_to_line(_line_of(tree, lambda n: str(n.label).startswith("problems")))
        await _settle(pilot)
        assert _right(app).startswith("problems (1)")


@pytest.mark.asyncio
async def test_t6_5_typing_into_a_block_nobody_reads_says_so():
    app = IrriflateApp(Session(FINAL_FIRST.format(c="gzip"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        tape.goto(37)
        await _settle(pilot)
        assert "typing here appends to b1, which a decoder never reads" in \
            " ".join(_right(app).split())
        await pilot.press("X")
        await _settle(pilot)
        status = str(app.query_one("#status").render())
        assert "typed 'X' into b1, which a decoder never reads" in status
        assert len(app.session.build.readback.output) == 37


@pytest.mark.asyncio
async def test_t6_6_keys_in_the_left_pane_act_on_its_highlighted_row():
    app = IrriflateApp(Session(SYNC, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        tree.get_node_at_line(_line_of(tree, lambda n: isinstance(n.data, BlockRef)
                                       and n.data.index == 1)).expand()
        await _settle(pilot)
        tree.move_cursor_to_line(_line_of(tree, lambda n: isinstance(n.data, FieldRef)
                                          and n.data.address == "b1.len"))
        await _settle(pilot)
        await pilot.press("f3")
        await _settle(pilot)
        assert app.screen.query_one("Input").value == "b1.len"   # was b0.tokens
        await pilot.press("escape")
        await _settle(pilot)
        await pilot.press("f2")
        await _settle(pilot)
        assert app.screen.query_one("Input").value == "b1.len=0"
        await pilot.press("escape")
        await _settle(pilot)
        # f6 on an empty block's row: it changes that block (the tape can't
        # reach it: it has no output).
        tree.move_cursor_to_line(_line_of(tree, lambda n: isinstance(n.data, BlockRef)
                                          and n.data.index == 3))
        await _settle(pilot)
        assert "no output: an empty stored block" in " ".join(_right(app).split())
        await pilot.press("f6")
        await _settle(pilot)
        inp = app.screen.query_one("Input")
        inp.value = "fixed"
        await pilot.press("enter")
        await _settle(pilot)
        assert [b.kind for b in app.session.project.blocks] == \
            ["fixed", "stored", "fixed", "fixed", "fixed"]


@pytest.mark.asyncio
async def test_t6_7_tab_in_the_left_pane_goes_to_the_next_problem_row():
    app = IrriflateApp(Session(STORED.format(fields="len 10"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        tree.move_cursor_to_line(0)
        await pilot.press("tab")
        await _settle(pilot)
        assert tree.has_focus                            # it went to the tape
        first = tree.cursor_node
        assert isinstance(first.data, ProblemRef)
        await pilot.press("tab")
        await _settle(pilot)
        assert isinstance(tree.cursor_node.data, ProblemRef) and tree.cursor_node is not first


@pytest.mark.asyncio
async def test_t6_16_a_check_value_problem_row_names_its_field_first():
    # A merged real file: its hand-set trailer no longer matches. The row is
    # cut at 35 columns; "error: set to 0x33555f56, but the d" named nothing.
    text = ('irriflate 3\ncontainer gzip\ntrailer.crc 0x33555f56\n\nblock fixed final\n'
            '  literal "abc"\n  end\n')
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: isinstance(n.data, ProblemRef))
        assert str(tree.get_node_at_line(line).label).startswith(
            "error: trailer.crc set to 0x33555f56")
