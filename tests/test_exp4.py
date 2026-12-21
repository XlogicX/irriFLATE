"""Experiment 4 (experiments/TRACKER.md): findings E4.n, one test or more each."""
import zlib

import pytest

from irriflate.project import build, parse

HEAD = "irriflate 3\ncontainer raw\n\nblock dynamic final\n"
# 4a's biggest empty block: every code length its own op, each op 7 bits,
# end-of-block a 15-bit code (litlen 0..14 take 1..15 bits, 256 the other 15)
CLC = "  clc 16:1 17:2 18:3 " + " ".join(f"{s}:7" for s in range(16)) + "\n"


def biggest(hlit: int = 286, hdist: int = 30) -> str:
    ops = (f"lens 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 0*241 15 0*{hlit - 257} "
           f"1 1 0*{hdist - 2}")
    return HEAD + f"  hlit {hlit}\n  hdist {hdist}\n  hclen 19\n" + CLC + f"  {ops}\n  end\n"


def inflate_raw(data: bytes) -> bytes:
    o = zlib.decompressobj(-15)
    out = o.decompress(data) + o.flush()
    assert o.eof
    return out


# ---- 4a's numbers, pinned ---------------------------------------------------------------

def test_the_biggest_empty_block_zlib_takes_is_2301_bits():
    b = build(parse(biggest()))
    assert b.readback.blocks[0].bit_end - b.readback.blocks[0].bit_start == 2301
    assert len(b.deflate) == 288 and not b.problems
    assert inflate_raw(b.deflate) == b""


def test_past_zlibs_counts_the_biggest_is_2329_bits():
    b = build(parse(biggest(288, 32)))
    assert b.readback.blocks[0].bit_end == 2329
    assert b.readback.ok and b.readback.output == b""
    with pytest.raises(zlib.error, match="too many length or distance symbols"):
        inflate_raw(b.deflate)


# ---- E4.1: HDIST 31 "is over the 30 the format allows" (RFC 1951: HDIST 1..32) -----------

def test_over_count_problems_name_their_field_and_whose_limit_it_is():
    b = build(parse(biggest(288, 32)))
    probs = {p.where: p for p in b.problems}
    assert set(probs) == {"b0.hlit", "b0.hdist"}        # was where "" for both
    assert probs["b0.hlit"].bit == 3 and probs["b0.hdist"].bit == 8   # was 13, HCLEN's
    assert all(p.severity == "error" for p in probs.values())
    # HLIT's 286 is the format's; HDIST's 30 is zlib's, the RFC allows 32
    assert "HLIT 288 is over the 286 the format allows" in probs["b0.hlit"].message
    assert "HDIST 32 is over zlib's 30 (the format allows 32)" in probs["b0.hdist"].message


def test_hdist_31_alone_is_one_problem_on_hdist():
    b = build(parse(biggest(286, 31)))
    assert [(p.where, p.bit) for p in b.problems] == [("b0.hdist", 8)]
    assert "the format allows 32" in b.problems[0].message


# ---- E4.2: `block fixed final` alone is 3 bits, and nothing said there's no end ---------

RAW = "irriflate 3\ncontainer raw\n\n"


def test_a_block_with_no_end_says_so():
    b = build(parse(RAW + "block fixed final\n"))
    notes = [p for p in b.problems if p.where == "b0"]
    assert [(p.severity, p.bit) for p in notes] == [("note", 3)]
    assert "b0 has no end-of-block" in notes[0].message
    assert "write `end`" in notes[0].message
    # hand-written literals get no end either (HUNT.md), and say so
    b = build(parse(RAW + 'block fixed\n  literal "ab"\nblock fixed final\n  end\n'))
    assert [p.where for p in b.problems if "no end-of-block" in p.message] == ["b0"]


def test_an_end_text_or_raw_bits_say_nothing():
    for body in ("  end\n", '  text "hi"\n', "  code 0b0000000\n", "  bits 0b0000000\n"):
        b = build(parse(RAW + "block fixed final\n" + body))
        assert not [p for p in b.problems if "no end-of-block" in p.message], body
    b = build(parse(RAW + "block stored final\n"))        # a stored block has no end code
    assert not b.problems


# ---- E4.3: `irriflate check big.irr | head` printed a BrokenPipeError traceback ----------

def test_a_reader_that_stops_reading_ends_it_quietly(tmp_path):
    import subprocess
    import sys
    p = tmp_path / "many.irr"
    p.write_text(RAW + "block fixed\n  end\n" * 3000 + 'block fixed final\n  text "h"\n')
    proc = subprocess.Popen([sys.executable, "-m", "irriflate", "check", str(p)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout.readline().startswith(str(p).encode())   # what head -1 reads
    proc.stdout.close()                                          # and head is gone
    err = proc.stderr.read()
    assert proc.wait(60) == 1
    assert b"Traceback" not in err and b"BrokenPipe" not in err


# ---- E4.4: one `set` of 16 lengths said "oversubscribed now" 14 times -------------------

def test_set_says_a_tables_fit_once_after_its_last_length():
    from irriflate.project.edit import apply
    text = RAW + "block dynamic final\n  end\n"
    sets = [f"b0.litlen[{s}]={s + 1}" for s in range(15)] + ["b0.litlen[256]=15"]
    new, changes = apply(text, "t.irr", "set", sets)
    assert not [c for c in changes if "now (" in c]             # complete at the end
    n, d = build(parse(new)).readback.blocks[0].litlen.kraft()
    assert n == d
    _, changes = apply(text, "t.irr", "set", sets[:2])
    said = [c for c in changes if "now (" in c]
    assert len(said) == 1 and "oversubscribed now (5/4" in said[0]   # the table it left


# ---- E4.5: `op b0 insert K` puts the op after op K; the CLI help didn't say so -----------

def test_op_help_says_insert_goes_after_op_k(capsys):
    from irriflate.cli import main
    with pytest.raises(SystemExit):
        main(["op", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "insert K OP (after op K; -1 before the first)" in out
    # spell was "the biggest header those lengths can have": 4a's biggest is 2,286
    # header bits where spell's is 459, for the same tables
    assert "biggest header those lengths" not in out
    assert "the same lengths, a longer header" in out


# ---- E4.6: f7's "insert after op" prompt took "0*29" over its "lens " and refused it -----

def test_an_op_given_as_bare_lengths_is_lens():
    from irriflate.project.edit import apply
    text = RAW + "block dynamic final\n  end\n"
    text, _ = apply(text, "t.irr", "op", ["b0", "spell"])
    new, _ = apply(text, "t.irr", "op", ["b0", "insert", "256", "0*29"])
    assert "lens 1 0*255 1 0*29 1 1" in new                  # after op 256, end-of-block's
    new, _ = apply(text, "t.irr", "op", ["b0", "set", "0", "2"])
    assert "lens 2 0*255 1*3" in new


@pytest.mark.asyncio
async def test_the_insert_prompt_keeps_its_lens_and_types_after_it():
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.modals import PromptModal
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(RAW + "block dynamic final\n  end\n", None))
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("f7")
        await pilot.pause()
        for key in ("tab", "tab", "tab", "s", "end", "up", "up", "i"):
            await pilot.press(key)
            await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        for key in ("0", "asterisk", "2", "9"):
            await pilot.press(key)
        assert app.screen.query_one(Input).value == "lens 0*29"   # was "0*29"
        await pilot.press("enter")
        await pilot.pause()
        assert "lens 1 0*255 1 0*29 1 1" in app.session.text


# ---- 4b: thousands of blocks in the TUI ------------------------------------------------

def letter(n: int) -> str:
    """4a-letter.irr's shape: n of the biggest empty blocks, then "h"."""
    body = biggest().split("block dynamic final\n", 1)[1]
    return ("irriflate 3\ncontainer gzip\n\n" + f"block dynamic\n{body}" * n
            + 'block fixed final\n  text "h"\n')


def _tree_nodes(node):
    for c in node.children:
        yield c
        yield from _tree_nodes(c)


@pytest.mark.asyncio
async def test_a_closed_blocks_rows_are_made_when_it_opens():
    """E4.7: 1,000 of the biggest blocks were 359,013 rows in the left pane,
    every one a tree node, made twice before the first screen (3 minutes).
    A closed block's rows are made when it's opened."""
    from textual.widgets import Tree
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.panes import StructurePane
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(letter(200), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        pane = app.query_one(StructurePane)
        tree = pane.query_one(Tree)
        assert len(list(_tree_nodes(tree.root))) < 1000      # was 71,000
        b0, b5 = pane._block_nodes[0], pane._block_nodes[5]
        assert len(b0.children) > 5                          # open: made at once
        assert not b5.children and b5.allow_expand           # closed: a ▶, no rows yet
        await pilot.press("ctrl+left")
        tree.move_cursor(b5)
        await pilot.press("right")                           # opens it
        await pilot.pause()
        labels = [str(n.label) for n in b5.children]
        assert b5.is_expanded and "hlit 286  set" in labels and \
            "tables: all complete" in labels, labels
        b7 = pane._block_nodes[7]
        b7.expand()                                          # enter / space / a click
        await pilot.pause()
        assert any(str(n.label) == "hdist 30  set" for n in b7.children)


@pytest.mark.asyncio
async def test_the_pane_is_built_once_and_not_again_for_the_same_state():
    """E4.7: the pane built itself on mount and again in the app's first
    refresh; closing f7 or ctrl+u with nothing changed built it again."""
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.panes import StructurePane
    from irriflate.tui.session import Session
    calls = []
    real = StructurePane._rebuild

    def counting(self, tree):
        calls.append(1)
        return real(self, tree)
    StructurePane._rebuild = counting
    try:
        app = IrriflateApp(Session(letter(3), None))
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            assert len(calls) == 1
            for key in ("ctrl+u", "f8"):                      # screens that refresh on close
                await pilot.press(key)
                await pilot.pause()
                assert type(app.screen).__name__ in ("StatsScreen", "WalkScreen")
                await pilot.press("escape")
                await pilot.pause()
                assert type(app.screen).__name__ == "Screen"
            assert len(calls) == 1                            # nothing changed
            await pilot.press("x")                            # an edit: a new state
            await pilot.pause()
            assert len(calls) == 2
    finally:
        StructurePane._rebuild = real


def test_row_and_block_indexes_agree_with_a_scan():
    """E4.7: explain_field, explain_block and block_cut scanned every row or
    item on each highlight (0.15 s a row at 1,000 blocks)."""
    from irriflate.tui.panes import block_bits, block_cut, row_at
    from irriflate.tui.session import Session
    s = Session(letter(3).replace("container gzip", "container gzip\nfile.truncate 400"), None)
    st, b = s.state, s.build
    for r in st.field_list[::37]:
        assert row_at(st, r["address"]) is next(x for x in st.field_list
                                                if x["address"] == r["address"])
    assert row_at(st, "b9.hlit") is None
    for bi in range(4):
        mine = [it for it in b.items if it.label.startswith(f"b{bi}.")]
        assert block_bits(b, bi) == (mine[0].start, mine[-1].end)
    # 400 bytes is inside b1 (each block 288 bytes after the 10 of gzip's header)
    assert [block_cut(b, bi) for bi in range(4)] == [None, "inside", "off", "off"]


def test_builds_run_without_the_cycle_collector_and_put_it_back():
    """E4.8: the cycle collector re-scanned every object alive each time it
    ran, and with earlier builds held that was half a big build's time."""
    import gc
    from irriflate.project.assemble import no_gc
    assert gc.isenabled()
    with no_gc():
        assert not gc.isenabled()
    assert gc.isenabled()
    gc.disable()
    try:
        build(parse(letter(1)))
        assert not gc.isenabled()                    # left as it was found
    finally:
        gc.enable()
    with pytest.raises(ZeroDivisionError):
        with no_gc():
            1 / 0
    assert gc.isenabled()


def test_the_build_cache_keeps_two_when_builds_are_big(monkeypatch):
    """E4.8: four builds of 1,000 of the biggest blocks held 2.2 GB."""
    from irriflate.project import edit
    monkeypatch.setattr(edit, "_BUILDS", type(edit._BUILDS)())
    small = [f'irriflate 3\ncontainer raw\n\nblock fixed final\n  text "{c}"\n' for c in "abcde"]
    for t in small:
        edit.remember_build(t, parse(t), build(parse(t)))
    assert len(edit._BUILDS) == 4
    monkeypatch.setattr(edit, "_BUILD_ITEMS", 2000)
    big = [letter(2) + f"# {k}\n" for k in range(3)]                 # 680 items each
    for t in big:
        edit.remember_build(t, parse(t), build(parse(t)))
    assert [k[0] for k in edit._BUILDS] == big[1:]


@pytest.mark.parametrize("command,args,out", [
    ("type", ["0", "0x78"], b"x"),
    ("bytes", ["0", "41"], b"A"),
    ("delete", ["0"], b""),
    ("token", ["0", 'literal "Z"', "overwrite"], b"Z"),
])
def test_an_edit_that_takes_a_blocks_last_text_keeps_its_end(command, args, out):
    """E4.9: `text` gets its end-of-block derived; a byte typed over a block's
    only `text` byte left `literal "x"` and no end, and decoders read the
    gzip trailer as more of the block (zlib: invalid distance too far back).
    4b's 1,000-block file typed over: its last block is `text "h"`."""
    import gzip
    from irriflate.project.edit import apply
    text = "irriflate 3\ncontainer gzip\n\nblock fixed final\n  text \"h\"\n"
    new, _ = apply(text, "", command, args)
    assert new.rstrip().endswith("  end"), new
    b = build(parse(new))
    assert b.readback.ok and b.readback.output == out
    assert gzip.decompress(b.data) == out


def test_a_written_end_or_a_literal_without_one_is_left_alone():
    from irriflate.project.edit import apply
    head = "irriflate 3\ncontainer raw\n\nblock fixed final\n"
    new, _ = apply(head + '  text "hi"\n', "", "type", ["1", "0x78"])
    assert new.endswith('  text "h"\n  literal "x"\n')         # text is left: it ends
    new, _ = apply(head + '  literal "h"\n', "", "type", ["0", "0x78"])
    assert new.endswith('  literal "x"\n')                     # never had an end (E4.2)
    new, _ = apply(head + '  text "h"\n  end\n', "", "type", ["0", "0x78"])
    assert new.endswith('  literal "x"\n  end\n')              # one end, not two


def test_a_run_of_empty_blocks_is_one_note_on_the_tape():
    """E4.10: the tape named every empty block on one line under the row:
    at 1,000 it showed b0 and b1, cut at the pane's edge, and nothing said
    there were 998 more."""
    from irriflate.tui.tape import _empty_notes
    assert _empty_notes([(0, "dynamic", True), (1, "dynamic", True)], {}) == [
        "b0: an empty dynamic block, at the start", "b1: an empty dynamic block, at the start"]
    run = [(k, "dynamic", True) for k in range(1000)]
    assert _empty_notes(run, {}) == ["b0..b999: 1,000 empty dynamic blocks, at the start"]
    mixed = [(2, "fixed", False), (3, "fixed", False), (4, "fixed", False),
             (5, "stored", False), (6, "fixed", False)]
    assert _empty_notes(mixed, {}) == ["b2..b4: 3 empty fixed blocks",
                                       "b5: an empty stored block", "b6: an empty fixed block"]
    # a member's first block starts a note of its own (T9.10: drawn above its m row)
    five = [(k, "fixed", False) for k in range(1, 6)]
    assert _empty_notes(five, {3: 2}) == ["b1: an empty fixed block", "b2: an empty fixed block",
                                          "m2 b3..b5: 3 empty fixed blocks"]
