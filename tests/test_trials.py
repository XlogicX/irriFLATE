"""What the TUI trials found (trials/TRACKER.md), one test or more per finding.

The trials re-make the user's old hand-crafted streams in the TUI, as a user
would; each finding has an id like T1.8 (trial 1, finding 8).
"""
import re
import time
import zlib

import pytest
from rich.console import Console
from textual.widgets import DataTable, Input, Tree

from irriflate.derive.fill import fill_lengths
from irriflate.project import build, parse
from irriflate.project.edit import apply, fields
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import HELP_TEXT, ConfirmScreen, PromptModal, help_renderable
from irriflate.tui.panes import BitsPane, FieldRef
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor
from irriflate.tui.tape import TapeView

EMPTY = "irriflate 3\nblock dynamic final\n  end\n"
# Long Nothing's table: every symbol present, end-of-block 15 bits.
LONG = ("irriflate 3\nblock dynamic final\n  litlen 0..255 ?\n  litlen 256 15\n"
        "  litlen 257..285 ?\n  dist 0..29 ?\n  end\n")
BLOAT_CLC = ["b0.clc[16]=1", "b0.clc[17]=2", "b0.clc[18]=3", "b0.clc[0..15]=7"]


def odd(text: str) -> list[str]:
    return [p.message for p in build(parse(text)).problems if p.severity == "odd"]


def screen_text(app) -> str:
    return str(app.query_one("#bits-body").render())


# ---- the project and its edits ---------------------------------------------------------

def test_t1_9_code_length_symbols_take_a_range():
    t, _ = apply(LONG, "", "set", BLOAT_CLC)
    assert "clc 16:1 17:2 18:3 0:7 8:7 7:7 9:7 6:7 10:7 5:7 11:7 4:7 12:7 3:7 13:7 2:7 " \
           "14:7 1:7 15:7" in t
    with pytest.raises(Exception, match="one symbol"):
        apply(LONG, "", "set", ["b0.clc[0..3]=0b101"])


def test_t1_8_op_spell_makes_the_biggest_header_and_keeps_the_lengths():
    t, _ = apply(LONG, "", "set", BLOAT_CLC)
    before = build(parse(t)).blocks[0]
    t2, changes = apply(t, "", "op", ["b0", "spell"])
    b = build(parse(t2))
    bb = b.blocks[0]
    assert all(o.kind == "lens" for o in bb.ops) and len(bb.ops) == 316
    assert (bb.litlen, bb.dist) == (before.litlen, before.dist)
    assert len(b.data) == 288                     # the most a valid one can be
    assert zlib.decompress(b.data, -15) == b""
    assert "316 ops" in changes[-1]
    with pytest.raises(Exception, match="already its own op"):
        apply(t2, "", "op", ["b0", "spell"])
    with pytest.raises(Exception, match="dynamic"):
        apply('irriflate 3\nblock fixed final\n  end\n', "", "op", ["b0", "spell"])


def test_t1_8_op_spell_keeps_what_a_decoder_reads():
    text = 'irriflate 3\nblock dynamic final\n  text "hello hello hello, world of dragons"\n'
    t2, _ = apply(text, "", "op", ["b0", "spell"])
    b = build(parse(t2))
    assert zlib.decompress(b.data, -15) == b"hello hello hello, world of dragons"
    assert len(b.data) > len(build(parse(text)).data)


def test_t1_12_anchored_lens_ops_share_a_line_and_read_back_the_same():
    t, _ = apply(LONG, "", "op", ["b0", "set", "0", "lens", "8*232", "9*24", "15", "9*23",
                                  "10", "11", "12", "13", "14", "15", "4", "4", "5*28"])
    anchors = [l for l in t.splitlines() if l.strip().startswith("@")]
    assert anchors == ["  @0 lens 8*232 9*24 15 9*23 10 11 12 13 14 15 4 4 5*28"]
    b = build(parse(t))
    assert b.problems == [] and len(b.blocks[0].ops) == 316
    assert [o.at for o in b.blocks[0].ops] == list(range(316))
    # Long runs of different values wrap, each line anchored where it starts.
    t2, _ = apply(LONG, "", "op", ["b0", "set", "0", "lens"] +
                  [str(v) for v in ([8, 9] * 40)])
    lines = [l for l in t2.splitlines() if l.strip().startswith("@")]
    assert len(lines) > 1 and all(len(l) < 80 for l in lines)
    assert [o.at for o in parse(t2).blocks[0].ops][:80] == list(range(80))


def test_t1_7_a_count_lie_says_what_a_decoder_does():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286", "b0.hdist=30", "b0.hclen=19"])
    msgs = odd(t)
    assert any("the header says 286 + 30 = 316 code lengths, the length ops send 257 + 2 = "
               "259: a decoder reads 57 more" in m and "give litlen 285 a length" in m
               for m in msgs), msgs
    t, _ = apply(EMPTY, "", "set", ["b0.hdist=1"])
    assert any("stops after 258" in m for m in odd(t))
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=258", "b0.hdist=1"])
    assert any("the first distance length as a literal/length length" in m for m in odd(t))
    assert odd(EMPTY) == [] and odd(LONG) == []      # no lie, nothing said
    # Set to what it would be anyway: no lie either.
    t, _ = apply(LONG, "", "set", ["b0.hlit=286"])
    assert not any("the header says" in m for m in odd(t))


def test_t1_7_a_set_descriptor_carries_its_derived_value():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286", "b0.hdist=30", "b0.btype=1"])
    p = parse(t)
    rows = {r["address"]: r for r in fields(p, build(p))}
    assert rows["b0.hlit"]["derived"] == 257 and rows["b0.hdist"]["derived"] == 2
    assert rows["b0.btype"]["derived"] == 2
    assert "derived" not in rows["b0.hclen"]           # not set: nothing to compare


def test_t1_13_question_marks_under_hand_set_ops_are_one_problem_a_table():
    t = ("irriflate 3\nblock dynamic final\n  hlit 257\n  hdist 1\n  litlen 0..255 ?\n"
         "  dist 0 ?\n  lens 8*256 8 1\n  end\n")
    assert odd(t) == ["litlen 0..255 are ? but the hand-set length ops decide every length here",
                      "dist 0 is ? but the hand-set length ops decide every length here"]


def test_t1_13_freezing_the_ops_writes_question_marks_as_their_lengths():
    built = build(parse(LONG)).blocks[0]
    t, _ = apply(LONG, "", "freeze", ["b0.ops"])
    assert "?" not in t and odd(t) == []
    p = parse(t)
    assert [v.value for s, v in sorted(p.blocks[0].litlen.items())] == built.litlen
    # Releasing the ops gives back the same table, now hand-set.
    t2, _ = apply(t, "", "release", ["b0.ops"])
    b2 = build(parse(t2)).blocks[0]
    assert (b2.litlen, b2.dist) == (built.litlen, built.dist)


def test_t1_10_fill_is_remembered():
    freqs = {s: 0 for s in range(280)}
    freqs[256] = 1
    t0 = time.time()
    first = fill_lengths(freqs, 1 << 15, 15)
    slow = time.time() - t0
    t0 = time.time()
    again = fill_lengths(dict(reversed(list(freqs.items()))), 1 << 15, 15)
    assert again == first and again is not first
    assert time.time() - t0 < max(slow / 10, 0.01)
    with pytest.raises(Exception, match="no symbols"):
        fill_lengths({}, 100, 15)
    with pytest.raises(Exception, match="no symbols"):           # remembered errors too
        fill_lengths({}, 100, 15)


# ---- the TUI ---------------------------------------------------------------------------

def test_t1_2_help_wraps_under_its_own_column():
    console = Console(width=70, color_system=None, record=True)
    console.print(help_renderable())
    text = console.export_text()
    lines = text.splitlines()
    # Every description line starts at column 20 or is a key row; nothing of a
    # description falls to the margin.
    for line in lines:
        if line.startswith("  ") and not line.startswith(" " * 20) and len(line) > 20 \
                and line[18:20] == "  ":
            continue                                   # a key row
        assert not re.match(r"^\S+[.,]?\s*$", line) or line.strip() in (
            "colours", "PNG", "blocks", "bits", "gzip", "moving", "files") or line.startswith(
            ("editing", "Everything")), line
    assert "match L D [sym S]" in " ".join(text.split())  # not eaten as markup
    assert "ctrl+←" in text and "open another file" in text


@pytest.mark.asyncio
async def test_t1_3_open_and_new_from_inside(tmp_path):
    other = tmp_path / "other.irr"
    other.write_text('irriflate 3\nblock fixed final\n  literal "hi"\n  end\n')
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(140, 40)) as pilot:
        tape = app.query_one(TapeView)
        app.action_open_file()
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        await pilot.press("ctrl+u")
        app.screen.query_one(Input).value = str(other)
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.path == str(other)
        assert app.session.build.readback.output == b"hi" and tape.cursor == 0
        # An edit, then new: it asks first.
        await pilot.press("x")
        app.action_new_project()
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        await pilot.pause()
        assert app.session.path is None and app.session.build.readback.output == b""
        assert not app.session.modified
        # A file that isn't there: said, nothing changes.
        app.action_open_file()
        await pilot.pause()
        app.screen.query_one(Input).value = str(tmp_path / "nope.gz")
        await pilot.press("enter")
        await pilot.pause()
        assert "no such file" in str(app.query_one("#status").render())


@pytest.mark.asyncio
async def test_t1_4_tab_shows_the_whole_problem_in_the_right_pane():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286", "b0.hdist=30"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        for _ in range(3):
            await pilot.press("tab")
            await pilot.pause()
            if "the header says" in screen_text(app):
                break
        pane = screen_text(app)
        assert "the header says 286 + 30 = 316 code lengths" in " ".join(pane.split())
        assert "a decoder reads 57 more" in " ".join(pane.split())


@pytest.mark.asyncio
async def test_t1_5_left_pane_from_the_keyboard_and_one_click_only_selects():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        tree = app.query_one(Tree)
        await pilot.press("ctrl+left")
        await pilot.pause()
        assert app.focused is tree
        assert isinstance(tree.cursor_node.data, FieldRef)
        assert "left pane" in str(app.query_one("#status").render())
        # Down to hlit: the right pane says what it is and what it'd be.
        while tree.cursor_node.data is None or getattr(tree.cursor_node.data, "address",
                                                       "") != "b0.hlit":
            await pilot.press("down")
        await pilot.pause()
        pane = " ".join(screen_text(app).split())
        assert "b0.hlit" in pane and "derived: 257" in pane and "HLIT, 5 bits" in pane
        # One click on a field: no prompt. A double click: the set prompt.
        line = tree.cursor_node.line
        await pilot.click(tree, offset=(6, line - tree.scroll_offset.y))
        await pilot.pause()
        assert not isinstance(app.screen, PromptModal)
        await pilot.double_click(tree, offset=(6, line - tree.scroll_offset.y))
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        await pilot.press("escape")
        await pilot.pause()
        # esc goes back to the tape, and the right pane follows it again.
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.focused, TapeView)
        assert "b0.hlit" not in screen_text(app)


@pytest.mark.asyncio
async def test_t1_7_left_pane_shows_what_a_set_count_would_be():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)):
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert any(l.startswith("hlit 286  set (derived 257)") for l in labels), labels
    app = IrriflateApp(Session(EMPTY))
    async with app.run_test(size=(160, 50)):
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert "tables: all complete" in labels, labels


def _nodes(node):
    for c in node.children:
        yield c
        yield from _nodes(c)


@pytest.mark.asyncio
async def test_t1_8_t1_11_ops_tab_spells_and_keeps_its_columns():
    t, _ = apply(LONG, "", "set", BLOAT_CLC)
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        for _ in range(3):
            await pilot.press("tab")
        await pilot.pause()
        editor = app.screen
        assert isinstance(editor, TableEditor)
        heading = str(editor.query_one("#tables-budget").render())
        assert "edit one and it's anchored" in heading
        # An op edit (anchored), then the columns fit every cell.
        await pilot.press("enter")
        await pilot.pause()
        app.screen.query_one(Input).value = "lens 8*232 9*24 15 9*23 10 11 12 13 14 15 4 4 5*28"
        await pilot.press("enter")
        await pilot.pause()
        table = editor.query_one(DataTable)
        widths = {str(c.label): c.width for c in table.columns.values()}
        assert widths["op"] >= len("lens 15") and widths["code"] >= len("1111000")
        assert "all hand-set (anchored" in str(editor.query_one("#tables-budget").render())
        await pilot.press("end")
        assert table.cursor_row == 315
        await pilot.press("home")
        assert table.cursor_row == 0
        await pilot.press("r")                                # back to derived ops
        await pilot.pause()
        await pilot.press("s")                                # one op per length
        await pilot.pause()
        assert len(app.session.build.data) == 288
        assert "length ops: 316, hand-set" in str(editor.query_one("#tables-budget").render())


@pytest.mark.asyncio
async def test_t1_7_ops_tab_says_when_the_header_lies():
    t, _ = apply(EMPTY, "", "set", ["b0.hlit=286"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        for _ in range(3):
            await pilot.press("tab")
        await pilot.pause()
        heading = " ".join(str(app.screen.query_one("#tables-budget").render()).split())
        assert "but the header says 286 + 2 = 288 code lengths" in heading


@pytest.mark.asyncio
async def test_t1_14_menu_lists_what_applies():
    for container, shown, hidden in (("raw", "File", ("PNG", "gzip")),
                                     ("gzip", "gzip", ("PNG",)),
                                     ("png", "PNG", ("gzip",))):
        text = f"irriflate 3\ncontainer {container}\nblock fixed final\n  literal \"a\"\n  end\n"
        app = IrriflateApp(Session(text))
        async with app.run_test(size=(140, 30)):
            groups = {c.title.split(":")[0] for c in app.get_system_commands(app.screen)}
            assert shown in groups and not groups & set(hidden), (container, groups)
            titles = [c.title for c in app.get_system_commands(app.screen)]
            assert any(t.startswith("File: open a file") for t in titles)
            assert any(t.startswith("File: new project") for t in titles)
            assert any("every code length its own op" in t for t in titles)


# ---- trial 2: invalid on purpose ---------------------------------------------------------

CL_INCOMPLETE = bytes.fromhex("05c0ffffffffffff7fe29fb8060201")      # the user's 2a
CL_OVER = bytes.fromhex("05c025499224499224")                        # the user's 2b


def _disassembled(data: bytes) -> str:
    from irriflate.disasm import disassemble
    return disassemble(data, None, "trial")


@pytest.mark.asyncio
async def test_t2_1_left_pane_tells_a_lone_1_bit_code_from_a_broken_table():
    app = IrriflateApp(Session(_disassembled(CL_INCOMPLETE)))
    async with app.run_test(size=(160, 50)):
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert "tables: litlen lone 1-bit code (ok)" in labels, labels
        assert "tables: dist lone 1-bit code (ok)" in labels
        assert "tables: clc incomplete" in labels
        # The pane shows 35 columns after the tree's guide.
        assert all(len(l) <= 35 for l in labels if l.startswith("tables:"))


@pytest.mark.asyncio
async def test_t2_2_a_typed_value_in_walk_mode_moves_on():
    from irriflate.tui.walk import WalkScreen
    app = IrriflateApp(Session(EMPTY))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f8")
        await pilot.pause()
        walk = app.screen
        assert isinstance(walk, WalkScreen)
        for _ in range(5):                                 # to clc[16]
            await pilot.press("right")
        assert walk._current()["address"] == "b0.clc[16]"
        for _ in range(2):
            await pilot.press("2")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
        assert "clc 16:2 17:2" in app.session.text
        assert walk._current()["address"] == "b0.clc[18]"    # moved on each time
        await pilot.press("e")                               # e edits and stays
        await pilot.pause()
        app.screen.query_one(Input).value = "3"
        await pilot.press("enter")
        await pilot.pause()
        assert walk._current()["address"] == "b0.clc[18]" and "18:3" in app.session.text


def test_t2_3_ops_that_dont_add_up_are_reported_where_they_end():
    b = build(parse(_disassembled(CL_OVER)))
    ops = [p for p in b.problems if "the length ops make 0 entries" in p.message]
    assert ops and ops[0].bit == 71                       # after the 18 3-bit lengths


def test_t2_4_a_raw_stream_gets_the_gzip_only_decoders_too():
    import gzip
    import shutil
    from irriflate import decoders
    want = [n for exe, n in (("gzip", "gzip"), ("pigz", "pigz"),
                             ("busybox", "busybox gunzip"), ("7z", "7-Zip"))
            if shutil.which(exe)]
    t = 'irriflate 3\ncontainer raw\nblock dynamic final\n  text "hello hello hello"\n'
    b = build(parse(t))
    wrapped = decoders.gzip_wrap(b.deflate, b.readback.output)
    assert gzip.decompress(wrapped) == b"hello hello hello"
    rs = decoders.run("raw", b.data, b.zlib_input, b.readback.output, None, deflate=b.deflate)
    names = [r.name for r in rs]
    assert all(f"{n} (as .gz)" in names for n in want), names
    assert all(r.ok and r.same for r in rs if r.name.endswith("(as .gz)"))
    # Without the bare stream (an old caller), nothing extra runs.
    assert not any(r.name.endswith("(as .gz)") for r in
                   decoders.run("raw", b.data, b.zlib_input, b.readback.output, None))


@pytest.mark.asyncio
async def test_t2_5_table_wording_for_incomplete_code_length_codes():
    app = IrriflateApp(Session(_disassembled(CL_INCOMPLETE)))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        await pilot.press("tab", "tab")
        await pilot.pause()
        text = " ".join(str(app.screen.query_one("#tables-budget").render()).split())
        assert "every used symbol here is hand-set, so fill has nothing to spread" in text
    t, _ = apply(EMPTY, "", "set", ["b0.clc[0..18]=0", "b0.clc[1]=1"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        await pilot.press("tab", "tab")
        await pilot.pause()
        text = " ".join(str(app.screen.query_one("#tables-budget").render()).split())
        assert "zlib rejects it here" in text and "zlib accepts it" not in text


@pytest.mark.asyncio
async def test_t2_6_t2_7_no_end_of_block_reads_right():
    t = 'irriflate 3\nblock dynamic final\n  literal "hi"\n  end\n'
    t, _ = apply(t, "", "set", ["b0.litlen[256]=0"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(160, 50)) as pilot:
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert "litlen: 2 codes, 1 set" in labels, labels       # 256 at 0 isn't a code
        app.query_one(TapeView).goto(2)
        await pilot.pause()
        pane = screen_text(app)
        # One sentence, wrapped by the pane, not broken by hand.
        assert "the decoder reads these bits differently" in " ".join(pane.split())
        assert not any(line.strip() == "reads" for line in pane.splitlines())


# ---- trial 3: distance too far back ------------------------------------------------------

FAR = 'irriflate 3\ncontainer raw\nblock fixed final\n  match 258 32768\n  end\n'


@pytest.mark.asyncio
async def test_t3_2_the_tape_follows_the_cursor_when_an_edit_makes_it_scroll():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(160, 50)) as pilot:
        tape = app.query_one(TapeView)
        await pilot.press("ctrl+t")
        await pilot.pause()
        app.screen.query_one(Input).value = "258,32768"
        await pilot.press("enter")
        await pilot.pause()
        top = tape.row_of(tape.cursor) * 3
        assert tape.scroll_offset.y <= top < tape.scroll_offset.y + tape.size.height


@pytest.mark.asyncio
async def test_t3_3_history_nobody_reads_is_one_row_and_the_cursor_steps_over_it():
    app = IrriflateApp(Session(FAR))
    async with app.run_test(size=(160, 50)) as pilot:
        tape = app.query_one(TapeView)
        assert tape.reads == [(-32768, -32510)]
        assert tape.gaps == {-32510: 0}
        before = [s for s in tape.starts if s < 0]
        assert len(before) < 10                         # not 440 rows of zeros
        tape.goto(0)
        await pilot.press("left")
        assert tape.cursor == -32511                    # over the gap
        await pilot.press("right")
        assert tape.cursor == 0
        await pilot.press("up")
        assert tape.cursor < -32510                     # the gap row is skipped
        tape.goto(-100)                                 # into the gap: lands past it
        assert tape.cursor == 0
        # Small reach-backs are drawn as before: no gap.
    app = IrriflateApp(Session('irriflate 3\nblock fixed final\n  literal "XYZ"\n'
                               '  match 3 6\n  end\n'))
    async with app.run_test(size=(160, 50)):
        tape = app.query_one(TapeView)
        assert tape.gaps == {} and tape.starts[:2] == [-3, 0]


def test_t3_1_a_preset_dictionary_is_what_a_match_before_the_start_reads():
    import zlib as _z
    from irriflate import decoders
    from irriflate.verdict import zlib_verdict
    for container, wbits in (("raw", -15), ("zlib", 15)):
        t = (f'irriflate 3\ncontainer {container}\nblock fixed final\n  literal "XYZ"\n'
             '  match 3 6\n  end\n')
        t, _ = apply(t, "", "set", ['file.dictionary="abc"'])
        assert 'file.dictionary "abc"' in t
        b = build(parse(t))
        assert b.readback.output == b"XYZabc"
        assert [p.severity for p in b.problems] == ["note"]          # into the dictionary
        assert zlib_verdict(wbits, b.zlib_input, b"abc")["ok"]
        d = _z.decompressobj(wbits, zdict=b"abc")
        assert d.decompress(b.zlib_input) == b"XYZabc"
        rs = decoders.run(container, b.data, b.zlib_input, b.readback.output, None,
                          deflate=b.deflate, dictionary=b"abc")
        given = [r for r in rs if r.name.endswith("+ dictionary")]
        assert given and all(r.ok and r.same for r in given)
    # zlib: FDICT and the derived DICTID; a wrong hand-set one is odd
    assert b.data[:2] == b"\x78\x20" and int.from_bytes(b.data[2:6], "big") == _z.adler32(b"abc")
    t2, _ = apply(t, "", "set", ["zlib.dictid=5"])
    assert any("isn't file.dictionary's Adler-32" in p.message for p in build(parse(t2)).problems)
    # past the dictionary's start: an error, as zlib says
    t3 = t.replace("match 3 6", "match 3 7")
    assert any(p.severity == "error" for p in build(parse(t3)).problems)
    # a FDICT stream without the dictionary: a note says what's missing
    from irriflate.disasm import disassemble
    p = parse(disassemble(b.data, None, "x"))
    assert any("asks for a preset dictionary" in pr.message for pr in build(p).problems)
    # gzip can't name one
    g = t.replace("container zlib", "container gzip")
    assert any("gzip can't tell a decoder" in pr.message for pr in build(parse(g)).problems)


@pytest.mark.asyncio
async def test_t3_1_the_tui_sets_shows_and_explains_a_dictionary():
    app = IrriflateApp(Session('irriflate 3\nblock fixed final\n  literal "XYZ"\n'
                               '  match 3 6\n  end\n'))
    async with app.run_test(size=(160, 50)) as pilot:
        app.action_dictionary()
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "hello abc"            # bare text
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.build.readback.output == b"XYZabc"
        assert app.session.state.zlib["ok"]                       # zlib, given it, agrees
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert "dictionary: 9 bytes (preset)" in labels
        tape = app.query_one(TapeView)
        tape.goto(-2)
        await pilot.pause()
        pane = " ".join(screen_text(app).split())
        assert "byte 7 of the preset dictionary" in pane          # 'b' of "hello abc"
        app.action_dictionary()
        await pilot.pause()
        assert app.screen.query_one(Input).value == '"hello abc"'
        app.screen.query_one(Input).value = '""'                 # takes it away
        await pilot.press("enter")
        await pilot.pause()
        assert "file.dictionary" not in app.session.text


# ---- trial 4: ASCII-printable compressed data ------------------------------------------

# The user's printable stream, re-made: every code length its own 4-bit op.
PRINTABLE = (b"5 Ir$IPffffffffffffffffffffffffnnnnnnffffffnnnnffffnfffffffffffffffffffffff"
             b"ffffffffffffffffffffffffffffffffffffffffffffffnnnfffffffffffnnfVFu")
MADE = """irriflate 3
container raw

block dynamic final
  hlit 263
  hdist 1
  clc 16:4 17:4 18:4 0:4 8:3 7:4 9:4 6:4 10:4 5:4 4:4 12:2
  litlen 48,50,52,54,56,58,72,74,76,78,88,228,230,232,256,258 4
  dist 0 7
  lens 0*48 4 0 4 0 4 0 4 0 4 0 4 0*13 4 0 4 0 4 0 4 0*9 4 0*139 4 0
  lens 4 0 4 0*23 4 0 4 0*4 7
  literal "H4X"
  end
"""


def test_t4_2_a_list_of_symbols_on_a_table_line_and_in_set():
    assert build(parse(MADE)).data == PRINTABLE
    t, _ = apply('irriflate 3\nblock dynamic final\n  literal "H4X"\n  end\n', "", "set",
                 ["b0.litlen[48,50,' ','0'..'2']=4"])
    lens = build(parse(t)).blocks[0].litlen
    assert [lens[s] for s in (32, 48, 49, 50)] == [4, 4, 4, 4]
    with pytest.raises(Exception, match="not a range or a list"):
        apply(t, "", "set", ["b0.litlen[48,50]=0b0110"])
    with pytest.raises(Exception, match="empty item"):
        apply(t, "", "set", ["b0.litlen[48,,50]=4"])


def test_t4_5_a_length_set_under_hand_set_ops_goes_into_the_op():
    t, changes = apply(MADE, "", "set", ["b0.dist[0]=0"])
    b = build(parse(t))
    assert zlib.decompress(b.data, -15) == b"H4X"               # no distance codes: valid
    assert b.data == PRINTABLE[:-3] + b"fFu"
    assert not any("is set to" in p.message for p in b.problems)
    assert "op 263 (dist 0): lens 7 → lens 0" in changes[0]
    # inside a run of zeros: split around it; a repeat run is spelled out
    t, _ = apply('irriflate 3\nblock dynamic final\n  literal "hello"\n  end\n', "",
                 "freeze", ["b0.ops"])
    t, _ = apply(t, "", "set", ["b0.litlen[10]=9"])
    assert "  lens 0*10 9 0*90 2 0 0 3" not in t and "  zeros 10\n  lens 9\n  zeros 90" in t
    assert build(parse(t)).blocks[0].litlen[10] == 9
    rep = ("irriflate 3\nblock dynamic final\n  hlit 257\n  hdist 1\n  ops\n  lens 5\n"
           "  repeat 4\n  zeros 138\n  zeros 113\n  lens 0\n  literal \"a\"\n  end\n")
    t, _ = apply(rep, "", "set", ["b0.litlen[3]=7"])
    assert build(parse(t)).blocks[0].litlen[:6] == [5, 5, 5, 7, 5, 0]


def test_t4_4_spelling_after_fill_leaves_nothing_moot():
    t = ('irriflate 3\nblock dynamic final\n  fill litlen\n'
         '  litlen 48,50,54,56,58,74,76,78,228,230,232,258 4\n  literal "H4X"\n  end\n')
    t2, _ = apply(t, "", "op", ["b0", "spell"])
    assert "fill" not in t2
    assert not build(parse(t2)).problems
    t3, _ = apply(t2, "", "release", ["b0.ops"])
    assert build(parse(t3)).blocks[0].litlen == build(parse(t)).blocks[0].litlen


def test_t4_7_count_hints_say_how_to_fix_them():
    t, _ = apply(MADE, "", "set", ["b0.hlit=259"])
    msgs = [p.message for p in build(parse(t)).problems]
    assert any("(set hlit to 263 or set hdist to 5)" in m for m in msgs), msgs
    t, _ = apply(MADE, "", "release", ["b0.ops"])
    msgs = [p.message for p in build(parse(t)).problems]
    assert any("or send 4 zero lengths after litlen 258: insert `lens 0*4`" in m
               for m in msgs), msgs


def test_t4_10_a_pin_that_cant_be_met_says_to_add_symbols():
    t = ('irriflate 3\nblock dynamic final\n  litlen 32 0b0010\n'
         '  literal "H4X0R P4R4D0X"\n  end\n')
    msgs = [p.message for p in build(parse(t)).problems]
    assert any("can't pin" in m and "Add symbols" in m for m in msgs), msgs


def test_t4_8_a_backslash_shows_as_one():
    from irriflate.tui.render import show_byte
    assert (show_byte(92), show_byte(39), show_byte(65)) == ("'\\'", '"\'"', "'A'")


@pytest.mark.asyncio
async def test_t4_6_typing_a_byte_with_no_code_keeps_it_and_says_why():
    app = IrriflateApp(Session(MADE))
    async with app.run_test(size=(160, 50)) as pilot:
        app.query_one(TapeView).goto(3)
        await pilot.pause()
        for key in ("0", "R", "4"):                    # R has no code here
            await pilot.press(key)
            await pilot.pause()
        assert 'literal "H4X0R4"' in app.session.text
        assert app.session.build.readback.output == b"H4X04"
        await pilot.press("R")
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert "typed 'R': no code for it in the hand-set length ops" in status, status
        assert any("hand-set length ops decide every length" in p.message
                   for p in app.session.problems)


@pytest.mark.asyncio
async def test_t4_2_t4_9_add_takes_a_list_and_a_bad_answer_comes_back():
    app = IrriflateApp(Session('irriflate 3\nblock dynamic final\n  literal "H4X"\n  end\n'))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        await pilot.press("+")
        await pilot.pause()
        app.screen.query_one(Input).value = "48,50,' ' 4"
        await pilot.press("enter")
        await pilot.pause()
        lens = app.session.build.blocks[0].litlen
        assert [lens[s] for s in (32, 48, 50)] == [4, 4, 4]
        await pilot.press("+")
        await pilot.pause()
        app.screen.query_one(Input).value = "48,,50 4"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)              # back, with the text
        assert app.screen.query_one(Input).value == "48,,50 4"
        assert "empty item" in str(app.screen.query_one("#prompt-error").render())
        hint = app.screen.query_one("#prompt-hint")
        assert hint.size.width <= app.screen.query_one("#prompt-box").size.width


@pytest.mark.asyncio
async def test_t4_1_t4_3_ranges_are_inclusive_and_one_length_is_one():
    app = IrriflateApp(Session(MADE))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        pane = " ".join(screen_text(app).split())
        assert "deflate bits 1112..1115 (4 bits)" in pane, pane
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert any("out 0..2 (3 B)" in l for l in labels), labels
        await pilot.press("f7")
        await pilot.pause()
        for _ in range(3):
            await pilot.press("tab")
        await pilot.pause()
        heading = " ".join(str(app.screen.query_one("#tables-budget").render()).split())
        assert "then 1 distance length, each" in heading, heading
        # under hand-set ops, a typed length goes into the op
        await pilot.press("tab", "tab")                         # distance tab
        await pilot.pause()
        await pilot.press("0", "enter")
        await pilot.pause()
        assert zlib.decompress(app.session.build.data, -15) == b"H4X"


# ---- trial 5: lol.gz, an ELF whose zeros come from before the start ----------------

# lol.gz in small: matches reach 31337 back, past the start; fifteen 258s are
# sent as symbol 284 + 31, as legacy irriflate wrote them.
LOL = ('irriflate 3\ncontainer gzip\ngzip.os 5\n\nblock fixed final\n'
       '  literal "\\x7fELF\\x01\\x01\\x01\\x00"\n  match 8 31337\n'
       + '  match 258 31337 sym 284\n' * 15 + '  literal "lulwut?\\n"\n  end\n')


@pytest.mark.asyncio
async def test_t5_1_a_file_with_history_opens_where_the_cursor_is():
    app = IrriflateApp(Session(LOL))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        tape = app.query_one(TapeView)
        assert tape.cursor == 0 and any(s < 0 for s in tape.starts)
        top = tape.row_of(0) * 3
        assert tape.scroll_offset.y <= top < tape.scroll_offset.y + tape.size.height
        tape.goto(3000)
        await pilot.resize_terminal(120, 40)            # rows change; the cursor stays seen
        await pilot.pause()
        top = tape.row_of(3000) * 3
        assert tape.scroll_offset.y <= top < tape.scroll_offset.y + tape.size.height


@pytest.mark.asyncio
async def test_t5_2_t5_8_problems_alike_lead_with_their_count_and_open_with_enter():
    from irriflate.tui.panes import ProblemGroupRef, problem_counts
    app = IrriflateApp(Session(LOL))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        nodes = list(_nodes(app.query_one(Tree).root))
        groups = [n for n in nodes if isinstance(n.data, ProblemGroupRef)]
        labels = [str(g.label) for g in groups]
        assert labels[0].startswith("16 errors: distance 31337 reaches"), labels
        assert labels[1].startswith("15 odd: length 258 written as symbol 284"), labels
        assert [len(g.children) for g in groups] == [16, 15]       # every one, the first too
        status = str(app.query_one("#status").render())
        assert "16 errors · 15 odd" in status and "problems" not in status, status
        # enter on a group opens it and stays in the pane
        await pilot.press("ctrl+left")
        tree = app.query_one(Tree)
        tree.move_cursor(groups[0])
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert groups[0].is_expanded and tree.has_focus and app.tape.cursor == 0
    assert problem_counts([]) == ("", "")
    with_notes = build(parse(LOL.replace("container gzip\ngzip.os 5", "container zlib\n"
                                         "file.dictionary hex 00*31329"))).problems
    assert problem_counts(with_notes) == ("15 odd · 16 notes", "yellow")


@pytest.mark.asyncio
async def test_t5_3_prompts_remember_their_answers():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("ctrl+t")
        await pilot.pause()
        app.screen.query_one(Input).value = "258,31337 sym 284"     # T5.10
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(2):
            await pilot.press("ctrl+t")
            await pilot.pause()
            assert "↑ earlier answers" in str(app.screen.query_one("#prompt-hint").render())
            await pilot.press("up")
            assert app.screen.query_one(Input).value == "258,31337 sym 284"
            await pilot.press("down")                           # back to the empty line
            assert app.screen.query_one(Input).value == ""
            await pilot.press("up", "enter")
            await pilot.pause()
        assert app.session.text.count("match 258 31337 sym 284") == 3
        # each kind of prompt has its own
        await pilot.press("ctrl+g")
        await pilot.pause()
        await pilot.press("up")
        assert app.screen.query_one(Input).value == ""


def test_t5_4_bytes_repeat_with_a_star():
    from irriflate.project.edit import bytes_text, parse_hex
    from irriflate.project.parse import ParseError, _bytes_arg, _split

    def b(text):
        return _bytes_arg(_split(text, 0), 0, "test")
    assert b("hex 00*31329") == bytes(31329)
    assert b('0*4 "ab"*3 \'*\'*2 "a*3" hex dead*2') == b"\0" * 4 + b"ababab**a*3\xde\xad\xde\xad"
    for bad, why in (("hex 0*3", "bad hex"), ("0*0", "repeat count"),
                     ('"a"+"b"', "one quoted string"), ('"\\x0"', "truncated \\xXX escape")):
        with pytest.raises(ParseError, match=re.escape(why)):
            b(bad)
    assert parse_hex("7f 01*3 0x00*2") == b"\x7f\x01\x01\x01\0\0"
    # written back compact, and it reads back the same
    for data in (bytes(31329), b"abc" + bytes(40) + b"\xff" * 20 + b"z", b"", b"x" * 15):
        text = bytes_text(data)
        assert b(text) == data if data else text == '""'
    assert bytes_text(bytes(31329)) == "hex 00*31329"
    assert bytes_text(b"ab" + bytes(16) + b"\xff" * 16) == '"ab" hex 00*16 ff*16'
    # in a project: a dictionary of zeros makes lol's reach-backs valid zlib
    t = LOL.replace("container gzip\ngzip.os 5", "container zlib\nfile.dictionary hex 00*31329")
    built = build(parse(t))
    o = zlib.decompressobj(zdict=bytes(31329))
    assert o.decompress(built.data) == built.readback.output and o.eof
    assert built.data[2:6] == (31329 << 16 | 1).to_bytes(4, "big")   # Adler-32 of N zeros


@pytest.mark.asyncio
async def test_t5_4_t5_5_the_dictionary_prompt_comes_back_and_writes_compact():
    app = IrriflateApp(Session(LOL.replace("container gzip\ngzip.os 5", "container zlib")))
    async with app.run_test(size=(160, 50)) as pilot:
        app.action_dictionary()
        await pilot.pause()
        app.screen.query_one(Input).value = 'hex 00*31329 "x"*'
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)              # back, with why
        assert "bad string" in str(app.screen.query_one("#prompt-error").render())
        app.screen.query_one(Input).value = "hex " + "00" * 31329  # pasted, the long way
        await pilot.press("enter")
        await pilot.pause()
        assert "file.dictionary hex 00*31329" in app.session.text
        assert app.session.state.zlib["ok"]
        app.action_dictionary()
        await pilot.pause()
        assert app.screen.query_one(Input).value == "hex 00*31329"


@pytest.mark.asyncio
async def test_t5_5_prompts_come_back_when_the_answer_doesnt_take(tmp_path):
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(160, 50)) as pilot:
        for key, bad, why in (("ctrl+t", "3,4 sum 2", "isn't a token"),
                              ("ctrl+b", "zz", "not hex bytes"),
                              ("ctrl+g", "end", "not a position")):
            await pilot.press(key)
            await pilot.pause()
            app.screen.query_one(Input).value = bad
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, PromptModal), key
            assert app.screen.query_one(Input).value == bad
            assert why in str(app.screen.query_one("#prompt-error").render()), key
            await pilot.press("escape")
            await pilot.pause()
        app.action_open_file()
        await pilot.pause()
        app.screen.query_one(Input).value = str(tmp_path / "nope.gz")
        await pilot.press("enter")
        await pilot.pause()
        assert "no such file" in str(app.screen.query_one("#prompt-error").render())
    # an edit that makes the project unreadable says what's wrong, then where
    with pytest.raises(Exception) as e:
        apply(LOL, "", "set", ["file.dictionary=hex 00*31329 zz"])
    assert str(e.value).startswith("bad hex 'zz'") and "(in: file.dictionary hex" in \
        str(e.value), str(e.value)


@pytest.mark.asyncio
async def test_t5_6_t5_7_t5_9_right_pane_status_and_wording():
    app = IrriflateApp(Session(LOL))
    async with app.run_test(size=(160, 50)) as pilot:
        app.query_one(TapeView).goto(8)
        await pilot.pause()
        pane = screen_text(app)
        assert "sym 262 length base 8\n" in pane and "code 0000110" not in pane, pane
        assert "file bytes 18..21" in pane
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        # (H1.18 put derived / hand-written first: the row's end is cut at 35 columns)
        assert any(l.startswith("tokens hand-written: 16 literals, 16 matches") for l in labels)
        tape = app.query_one(TapeView)
        tape.goto(tape.hi - 1)                                   # the end of the output
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert "(appended, as literals)" in str(app.screen.query_one("#prompt-title").render())
        app.screen.query_one(Input).value = "00*4"
        await pilot.press("enter")
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert "appended 4 bytes at" in status, status              # survives the move
        await pilot.press("ctrl+t")
        await pilot.pause()
        app.screen.query_one(Input).value = "4,4"
        await pilot.press("enter")
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert "inserted 4,4 at" in status, status
        await pilot.press("ctrl+f", "home")                      # file byte 0: gzip's ID1
        await pilot.pause()
        detail = str(app.screen.query_one("#file-detail").render())
        assert "gzip.id1   file byte 0\n" in detail, detail
    one = 'irriflate 3\nblock fixed final\n  literal "A"\n  match 3 1\n  end\n'
    app = IrriflateApp(Session(one))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        labels = [str(n.label) for n in _nodes(app.query_one(Tree).root)]
        assert any(l.startswith("tokens hand-written: 1 literal, 1 match") for l in labels), \
            labels
