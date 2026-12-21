"""Bug hunt approach 5 (trials/HUNT.md): a tester agent that doesn't know the
code, given the TUI over tmux, f1 and a goal. Finding ids are H5.n.

Run 1's goal: "make a gzip file containing 'hello world' whose CRC is
wrong". It got there (ctrl+k "change the format", typed the text, set
trailer.crc in the left pane, ctrl+w) and logged where it stumbled.
"""
import subprocess
import sys

import pytest
from textual.widgets import Input, Static, Tree

from irriflate.decoders import Result
from irriflate.project.assemble import build
from irriflate.project.containers import shown_value
from irriflate.project.edit import apply
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp, _names_go
from irriflate.tui.matrix import MatrixScreen
from irriflate.tui.modals import HELP_TEXT, ChoiceModal, PromptModal
from irriflate.tui.panes import StructurePane, prompt_value
from irriflate.tui.session import Session

HELLO = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "hello world"\n  end\n')
LIE = HELLO + "\ntrailer.crc 0xdeadbeef\n"


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


def _status(app) -> str:
    return str(app.query_one("#status").render())


def _line_of(tree: Tree, test) -> int:
    line = 0
    while (node := tree.get_node_at_line(line)) is not None:
        if test(node):
            return line
        line += 1
    raise AssertionError("no such row")


async def _to_row(app, pilot, starts: str) -> Tree:
    await pilot.press("ctrl+left")
    await _settle(pilot)
    tree = app.query_one(StructurePane).query_one(Tree)
    tree.move_cursor_to_line(_line_of(tree, lambda n: str(n.label).startswith(starts)))
    await _settle(pilot)
    return tree


# ---- H5.1: f2 on a problem row offered "trailer.crc=None" --------------------------------

@pytest.mark.asyncio
async def test_h5_1_f2_on_a_problem_row_offers_the_fields_value():
    app = IrriflateApp(Session(LIE, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await _to_row(app, pilot, "error: trailer.crc")
        await pilot.press("f2")
        await _settle(pilot)
        assert isinstance(app.screen, PromptModal)
        assert app.screen.query_one(Input).value == "trailer.crc=0xdeadbeef"
        await pilot.press("enter")                # unchanged: it takes, nothing changes
        await _settle(pilot)
        assert "expected a number" not in _status(app)
        assert app.session.text == LIE


# ---- H5.2: a cancelled prompt's error stayed on the status line ---------------------------

@pytest.mark.asyncio
async def test_h5_2_giving_up_after_a_bad_answer_clears_its_error():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await _to_row(app, pilot, "trailer.crc")
        await pilot.press("enter")
        await _settle(pilot)
        app.screen.query_one(Input).value = "trailer.crc=zz"
        await pilot.press("enter")
        await _settle(pilot)
        assert "expected a number, got 'zz'" in _status(app)
        assert isinstance(app.screen, PromptModal)          # it came back to fix
        await pilot.press("escape")
        await _settle(pilot)
        assert "expected a number" not in _status(app)
        assert app.session.text == HELLO


# ---- H5.3: typing a new value took the address away too -----------------------------------

@pytest.mark.asyncio
async def test_h5_3_the_set_prompt_selects_only_the_value():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await _to_row(app, pilot, "trailer.crc")
        await pilot.press("enter")
        await _settle(pilot)
        inp = app.screen.query_one(Input)
        assert inp.value == "trailer.crc=0x0d4a1185"
        sel = inp.selection
        assert (min(sel), max(sel)) == (len("trailer.crc="), len(inp.value))
        await pilot.press("1", "2", "3", "4")
        await _settle(pilot)
        assert inp.value == "trailer.crc=1234"
        await pilot.press("backspace", "backspace", "backspace", "backspace", "0", "x", "1")
        assert inp.value == "trailer.crc=0x1"
        await pilot.press("enter")
        await _settle(pilot)
        assert "trailer.crc 0x1" in app.session.text


@pytest.mark.asyncio
async def test_h5_3_a_bare_prefix_is_added_to_not_replaced():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app._prompt_set("b0.")
        await _settle(pilot)
        inp = app.screen.query_one(Input)
        await pilot.press("b", "f", "i", "n", "a", "l")
        assert inp.value == "b0.bfinal"


# ---- H5.4: a CRC shown as 222957957 ----------------------------------------------------------

def test_h5_4_checksums_and_magic_bytes_are_shown_in_hex():
    assert shown_value("trailer.crc", 222957957) == "0x0d4a1185"
    assert shown_value("trailer[1].crc", 5) == "0x00000005"
    assert shown_value("gzip.hcrc", 0xabc) == "0x0abc"
    assert shown_value("gzip.id1", 31) == "0x1f" and shown_value("gzip.id2", 139) == "0x8b"
    assert shown_value("gzip.flg", 8) == "0x08"
    assert shown_value("zlib.cmf", 0x78) == "0x78" and shown_value("zlib.flg", 0xda) == "0xda"
    assert shown_value("zlib.dictid", 1) == "0x00000001"
    assert shown_value("trailer.adler", 0x1234) == "0x00001234"
    for crc in ("png.ihdr.crc", "png.idat.crc", "png.idat[2].crc", "png.chunk[11].crc",
                "png.iend.crc"):
        assert shown_value(crc, 7) == "0x00000007"
    # Counts, sizes, times and codes stay decimal.
    for addr, v in (("gzip.os", 255), ("gzip.mtime", 5), ("gzip.cm", 8), ("trailer.isize", 11),
                    ("png.ihdr.width", 21), ("png.idat.length", 9), ("b0.hlit", 260)):
        assert shown_value(addr, v) == str(v)


def test_h5_4_the_value_as_shown_sets_back_to_the_same_file():
    """H1.19's rule: a set prompt's value, entered, leaves the file as it is."""
    for text in (HELLO, HELLO.replace("gzip", "zlib"),
                 HELLO + "\ngzip.flg 0x10\ngzip.comment \"hi\"\ngzip.hcrc 0x1234\n"):
        p = parse(text)
        b = build(p)
        from irriflate.project.edit import fields
        for r in fields(p, b):
            if "bytes" not in r or isinstance(r["value"], str):
                continue
            v = prompt_value(r, p)
            if r["address"] in ("trailer.crc", "trailer.adler", "gzip.id1", "zlib.cmf"):
                assert v.startswith("0x"), (r["address"], v)
            out = apply(text, "t.irr", "set", [f"{r['address']}={v}"])[0]
            assert build(parse(out)).data == b.data, r["address"]


@pytest.mark.asyncio
async def test_h5_4_the_left_and_right_panes_show_the_crc_in_hex():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tree = await _to_row(app, pilot, "trailer.crc")
        assert str(tree.cursor_node.label).startswith("trailer.crc 0x0d4a1185")
        assert "0x0d4a1185  derived" in str(app.query_one("#bits-body", Static).render())


def test_h5_4_cli_fields_shows_the_crc_in_hex(tmp_path):
    f = tmp_path / "h.irr"
    f.write_text(LIE)
    out = subprocess.run([sys.executable, "-m", "irriflate", "fields", str(f)],
                         capture_output=True, text=True).stdout
    row = next(l for l in out.splitlines() if l.startswith("trailer.crc"))
    assert "0xdeadbeef" in row
    assert next(l for l in out.splitlines() if l.startswith("gzip.id1")).split()[2] == "0x1f"
    assert next(l for l in out.splitlines() if l.startswith("gzip.os")).split()[2] == "255"


# ---- H5.5: f1 didn't say how to make a new project gzip ------------------------------------

def test_h5_5_help_says_how_to_change_the_format():
    assert 'ctrl+k "change the format"' in HELP_TEXT
    assert "a new project is raw DEFLATE" in HELP_TEXT
    gzip = HELP_TEXT[HELP_TEXT.index("[b]gzip[/b]"):]
    assert "change the format" in gzip[:200]


# ---- H5.6: still in the left pane after an edit made there, and nothing said so ----------

@pytest.mark.asyncio
async def test_h5_6_the_status_line_says_while_the_left_pane_has_the_keys():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        assert "left pane" not in _status(app)
        await _to_row(app, pilot, "trailer.crc")
        assert _status(app).lstrip().startswith("left pane · esc: tape")
        await pilot.press("enter")
        await _settle(pilot)
        app.screen.query_one(Input).value = "trailer.crc=0xdeadbeef"
        await pilot.press("enter")
        await _settle(pilot)
        status = _status(app)
        assert "set trailer.crc 0xdeadbeef" in status
        assert status.lstrip().startswith("left pane · esc: tape")   # still there: it says so
        await pilot.press("escape")
        await _settle(pilot)
        assert "left pane" not in _status(app)


@pytest.mark.asyncio
async def test_h5_6_at_80_columns_the_tag_comes_with_the_folded_pane():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot, 5)
        assert _status(app).lstrip().startswith("left pane · esc: tape")
        await pilot.press("escape")
        await _settle(pilot)
        assert "left pane ·" not in _status(app)


# ---- H5.7: "write the stream as which format?" read as writing a file --------------------

@pytest.mark.asyncio
async def test_h5_7_the_format_prompt_says_it_changes_the_format():
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.action_container()
        await _settle(pilot)
        assert isinstance(app.screen, ChoiceModal)
        title = str(app.screen.query_one("#prompt-title", Static).render())
        assert "change the format to" in title and "write the stream" not in title


# ---- H5.8: "untitled.gz", relative to what? -------------------------------------------------

@pytest.mark.asyncio
async def test_h5_8_save_and_write_say_where_a_bare_name_goes(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert _names_go().endswith(f"goes in {tmp_path})") or "goes in ~" in _names_go()
    app = IrriflateApp(Session(HELLO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        for key in ("ctrl+w", "ctrl+s"):
            await pilot.press(key)
            await _settle(pilot)
            title = str(app.screen.query_one("#prompt-title", Static).render())
            assert "(a name alone goes in " in title, title
            await pilot.press("escape")
            await _settle(pilot)


# ---- H5.9: the matrix's columns had no names ----------------------------------------------

@pytest.mark.asyncio
async def test_h5_9_the_matrix_names_its_columns():
    app = IrriflateApp(Session(LIE, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        screen = MatrixScreen()
        await app.push_screen(screen)
        await _settle(pilot)
        screen.show("gzip", [Result("gzip", "stream", False, b"hello world",
                                    error="crc error"),
                             Result("python gzip module", "stream", False, None,
                                    error="CRC check failed")])
        await _settle(pilot)
        body = str(screen.query_one("#matrix-body", Static).render()).splitlines()
        head = body[0]
        assert head.split() == ["decoder", "exit", "output", "result"]
        assert head.index("output") + len("output") == body[1].index(" B") + 2
        foot = str(screen.query_one("#matrix-foot", Static).render())
        assert "output is what it gave before it stopped (-: none at all)" in foot


# ---- run 2: "a raw DEFLATE stream with a dynamic block where 'e' has a 1-bit code" -------

DYN = 'irriflate 3\ncontainer raw\n\nblock dynamic final\n  literal "see the tree here"\n  end\n'


def _said(text: str, command: str, *args: str) -> list[str]:
    return apply(text, "t.irr", command, list(args))[1]


# ---- H5.10: a length set in keep mode broke the table, and nothing said fill mode -------

def test_h5_10_set_says_when_a_length_breaks_a_keep_mode_table():
    said = _said(DYN, "set", "b0.litlen[101]=1")
    assert said[0] == "set b0.litlen[101] 1"
    assert said[1].startswith("b0.litlen is oversubscribed now (20/16 of the code space)")
    assert "Fill mode (fill b0.litlen, f5)" in said[1]
    assert "incomplete now (14/16" in _said(DYN, "set", "b0.litlen['e']=3")[1]
    # Says nothing when it fits, in fill mode, or with nothing derived to fill.
    assert _said(DYN, "set", "b0.litlen['e']=2") == ["set b0.litlen['e'] 2"]
    filled = apply(DYN, "t.irr", "fill", ["b0.litlen"])[0]
    assert _said(filled, "set", "b0.litlen[101]=1") == ["set b0.litlen[101] 1"]
    frozen = apply(DYN, "t.irr", "freeze", ["b0.litlen"])[0]
    assert len(_said(frozen, "set", "b0.litlen[101]=1")) == 1


@pytest.mark.asyncio
async def test_h5_10_the_problem_says_the_way_out_on_tab_and_in_the_pane():
    broke = apply(DYN, "t.irr", "set", ["b0.litlen[101]=1"])[0]
    app = IrriflateApp(Session(broke, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("tab")
        await _settle(pilot)
        right = str(app.query_one("#bits-body", Static).render())
        assert "oversubscribed (20/16 of the code" in right.replace("\n", " ")
        assert "Fill mode (fill b0.litlen, f5)" in right.replace("\n", " ")
        await _to_row(app, pilot, "error: literal/length")
        right = str(app.query_one("#bits-body", Static).render())
        assert "Fill mode (fill b0.litlen, f5)" in right.replace("\n", " ")
        await pilot.press("escape", "f5")
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot)
        assert "fill litlen" in app.session.text and not app.session.problems


# ---- H5.11: undone, a message that says a state read backwards -------------------------

def test_h5_11_undo_says_what_was_done_not_the_state_it_left():
    from irriflate.tui.session import _undo_note
    filled = apply(DYN, "t.irr", "fill", ["b0.litlen"])[0]
    for text, command, args, note in (
            (DYN, "fill", ["b0.litlen"], "put b0.litlen in fill mode"),
            (filled, "fill", ["b0.litlen", "off"], "put b0.litlen back in keep mode"),
            (DYN, "kind", ["b0", "fixed"], "made b0 fixed"),
            (DYN, "container", ["gzip"], "changed the format from raw DEFLATE to gzip"),
            (DYN, "literals", ["b0"], "spelled b0 out as literals")):
        assert _undo_note(_said(text, command, *args), command) == note
    assert _undo_note(["set b0.litlen[101] 1"], "set") == "set b0.litlen[101] 1"


@pytest.mark.asyncio
async def test_h5_11_ctrl_z_on_a_mode_switch():
    filled = apply(DYN, "t.irr", "fill", ["b0.litlen"])[0]
    app = IrriflateApp(Session(filled, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app._edit("fill", ["b0.litlen", "off"])
        await _settle(pilot)
        await pilot.press("ctrl+z")
        await _settle(pilot)
        assert "undone: put b0.litlen back in keep mode" in _status(app)
        assert "fill litlen" in app.session.text


# ---- H5.12: ctrl+k "dynamic" or "huffman" found nothing -----------------------------------

def test_h5_12_the_menu_has_the_words_a_goal_has():
    menu = {action: title for _g, title, action, _k in IrriflateApp.COMMANDS_MENU}
    assert "dynamic" in menu["kind"] and "Huffman" in menu["kind"]
    assert "Huffman" in menu["tables"] and "dynamic" in menu["tables"]


# ---- H5.13: save-as after ctrl+w offered untitled.irr -------------------------------------

def test_h5_13_save_as_names_the_project_after_the_written_file(tmp_path):
    s = Session(DYN, None)
    assert s.suggested_path() == "untitled.irr"
    s.write_output(str(tmp_path / "e1bit.deflate"))
    assert s.suggested_path() == str(tmp_path / "e1bit.irr")
    s.save(str(tmp_path / "other.irr"))
    assert s.suggested_path() == str(tmp_path / "other.irr")


# ---- H5.14: "unknown statement ... in a fixed block" for a dynamic block ------------------

def test_h5_14_a_bad_token_isnt_blamed_on_a_fixed_block():
    from irriflate.project.edit import EditError
    with pytest.raises(EditError) as e:
        apply(DYN, "t.irr", "set", ["b0.tok@0=b0.litlen['e']=1"])
    assert "fixed block" not in str(e.value)
    assert "isn't a token: a token is like 3,4 (a match)" in str(e.value)


# ---- H5.3, again: ctrl+u took only the selected value ------------------------------------

@pytest.mark.asyncio
async def test_h5_3_ctrl_u_clears_the_whole_set_prompt():
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("f2")
        await _settle(pilot)
        inp = app.screen.query_one(Input)
        assert inp.value == 'b0.tok@0=literal "s"'
        await pilot.press("ctrl+u")
        assert inp.value == ""
        await pilot.press(*"b0.hlit=270")
        await pilot.press("enter")
        await _settle(pilot)
        assert "hlit 270" in app.session.text


# ---- run 3: "open trials/5-made.gz and find out why gzip rejects it" ---------------------
# (5-made.gz is trial 5's re-make of lol.gz: a fixed block whose matches
# reach 31,337 back. These tests make a small one of their own.)

import zlib as _zlib

from irriflate.disasm import disassemble

ELFISH = bytes(range(32)) * 3 + b"\0" * 600 + b"lulwut?\n" * 4


def _made() -> bytes:
    """A gzip file of ELFISH, then one match 300 back before the start."""
    c = _zlib.compressobj(6, _zlib.DEFLATED, 31)
    return c.compress(ELFISH) + c.flush()


# ---- H5.15: matches stopped at each 48-byte text line --------------------------------------

def test_h5_15_consecutive_text_lines_are_one_text():
    one = 'irriflate 3\ncontainer raw\n\nblock fixed final\n  text "abcabcabcabcabc"\n'
    two = ('irriflate 3\ncontainer raw\n\nblock fixed final\n  text "abcabcab"\n'
           '  text "cabcabc"\n')
    assert build(parse(two)).deflate == build(parse(one)).deflate
    # A token is the line its first byte is from: here the match starts in
    # the first line and runs on through the second.
    p = parse(two)
    first, second = (t.line for t in p.blocks[0].tokens)
    toks = build(p).blocks[0].tokens
    assert [(t.kind, t.line) for t in toks] == [("literal", first), ("match", first),
                                                ("end", p.blocks[0].line)]
    # Literals keep to their own line.
    lit = ('irriflate 3\ncontainer raw\n\nblock fixed final\n  text "ab"\n  text "cd"\n')
    p = parse(lit)
    first, second = (t.line for t in p.blocks[0].tokens)
    toks = build(p).blocks[0].tokens
    assert [(t.kind, t.data, t.line) for t in toks[:2]] == [("literal", b"ab", first),
                                                           ("literal", b"cd", second)]


def test_h5_15_find_matches_isnt_cut_at_each_line():
    data = _made()
    text = disassemble(data, "gzip", "made.gz")
    out = apply(text, "t.irr", "matches", ["b0"])[0]
    assert '  text "' in out and out.count('  text "') > 1        # 48 bytes a line
    b = build(parse(out))
    one = ('irriflate 3\ncontainer raw\n\nblock fixed final\n  text "'
           + "".join(f"\\x{c:02x}" for c in ELFISH) + '"\n')
    assert b.deflate == build(parse(one)).deflate                # as if one line
    assert max(s.length for s in b.readback.symbols if s.kind == "match") == 258
    # 5-made.gz's own data (zeros, and code from lol.gz's ELF) came out as
    # zlib -6 with fixed codes makes it: 173 bytes of DEFLATE, was 305.


# ---- H5.16: what the read-back is; typing can be undone ------------------------------------

def test_h5_16_help_says_what_the_read_back_is():
    top = HELP_TEXT[:HELP_TEXT.index("[b]colours[/b]")]
    assert "read-back" in top and "not that the file is valid" in top
    assert "ctrl+z" in top.split("\n\n")[0]


# ---- H5.17: what a gzip / zlib / PNG field is ----------------------------------------------

def test_h5_17_container_fields_say_what_they_are():
    from irriflate.tui.panes import field_about
    assert "5 Atari TOS" in field_about("gzip.os") and "3 Unix" in field_about("gzip[1].os")
    assert field_about("trailer[2].crc").startswith("CRC32")
    assert "Adler-32" in field_about("trailer.adler")
    for crc in ("png.ihdr.crc", "png.idat[3].crc", "png.chunk[1].crc", "png.iend.crc"):
        assert "CRC-32" in field_about(crc)
    assert "length" in field_about("png.idat[2].length")
    assert field_about("b0.hlit") == ""
    walk = HELP_TEXT[HELP_TEXT.index("  f8 "):HELP_TEXT.index("  f9 ")]
    assert "a block's header" in walk and "every header field" not in walk


@pytest.mark.asyncio
async def test_h5_17_the_right_pane_says_it_and_what_derived_means(tmp_path):
    f = tmp_path / "made.gz"
    f.write_bytes(_made())
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await _to_row(app, pilot, "gzip.os")
        right = str(app.query_one("#bits-body", Static).render()).replace("\n", " ")
        assert "OS, the system it was made on" in right
        await _to_row(app, pilot, "trailer.crc")
        right = str(app.query_one("#bits-body", Static).render()).replace("\n", " ")
        assert "the file's own was right" in right


# ---- H5.18: no way back from a followed match ---------------------------------------------

@pytest.mark.asyncio
async def test_h5_18_esc_goes_back_after_enter_follows_a_match():
    text = 'irriflate 3\ncontainer raw\n\nblock fixed final\n  literal "abc"\n  match 6 3\n  end\n'
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(5)
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot)
        assert app.tape.cursor == 0
        assert "match 6,3 at 3 copies from 0: esc goes back" in _status(app)
        await pilot.press("enter")                            # a literal: says the way back
        await _settle(pilot)
        assert "esc goes back to the match at 5" in _status(app)
        await pilot.press("escape")
        await _settle(pilot)
        assert app.tape.cursor == 5 and "back at the match at 5" in _status(app)
        await pilot.press("escape")                           # nothing left: stays
        await _settle(pilot)
        assert app.tape.cursor == 5


# ---- H5.19 / H5.20: which bits, which bytes, which way round ----------------------------

@pytest.mark.asyncio
async def test_h5_19_20_the_right_pane_says_deflate_bits_and_low_bit_first(tmp_path):
    f = tmp_path / "made.gz"
    f.write_bytes(_made())
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        sym = next(s for s in app.session.build.readback.symbols
                   if s.kind == "match" and s.distance >= 9)       # 2+ extra bits
        app.tape.goto(sym.out_pos)
        await _settle(pilot)
        right = str(app.query_one("#bits-body", Static).render())
        assert f"deflate bits {sym.bit_start}..{sym.bit_end - 1}" in right
        assert "dist extra  (low bit first)" in right
        first = min(app.session.build.file_offset(k) for k in
                    range(sym.bit_start // 8, (sym.bit_end - 1) // 8 + 1))
        assert f"\n{max(0, first - 2)}: " in right


# ---- H5.21: at 80 columns the first screen had no problem count -----------------------------

@pytest.mark.asyncio
async def test_h5_21_opening_a_file_says_its_problems(tmp_path):
    bad = (b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
           + build(parse('irriflate 3\ncontainer raw\n\nblock fixed final\n'
                         '  literal "ab"\n  match 3 300\n  end\n')).deflate
           + b"\0" * 8)
    f = tmp_path / "bad.gz"
    f.write_bytes(bad)
    app = IrriflateApp(Session.open(str(f)))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        assert "tab goes to the first" in _status(app).replace("\n", " ")
        assert "error" in _status(app)


# ---- H5.22: "find matches" found ctrl+l first ---------------------------------------------

def test_h5_22_only_the_block_command_says_find_matches():
    hits = [t for _g, t, _a, _k in IrriflateApp.COMMANDS_MENU if "find matches" in t]
    assert hits == ["find matches in this block (irriflate picks the pairs)"]


# ---- found by a short fuzz run (new seeds) after H5.15, both there before it ------------

def test_h5_23_matches_on_an_empty_block_doesnt_take_the_image():
    t = open("tests/fixtures/10-frown.irr").read()
    for cmd, args in (("end", ["0"]), ("set", ["b0.ops[3]=lens 0"]), ("matches", ["b0"])):
        t = apply(t, "t.irr", cmd, args)[0]
        assert len(build(parse(t)).intended) == 0, cmd


def test_h5_24_a_set_as_shown_leaves_a_token_patch_where_it_is():
    from irriflate.project.edit import EditError, fields
    t = disassemble(open("tests/golden/legacy/dynamic.bin", "rb").read(), "raw", "d.bin")
    for cmd, args in (("kind", ["b0", "fixed"]), ("delete", ["1"]), ("cut", ["3"]),
                      ("cut", ["5"]), ("delete", ["4"]), ("bits", ["b2.tok@4", "delete", "3"])):
        t = apply(t, "t.irr", cmd, args)[0]
    p = parse(t)
    b = build(p)
    for r in fields(p, b):
        if r["address"].endswith((".btype", ".bfinal")):
            out, said = apply(t, "t.irr", "set", [f"{r['address']}={prompt_value(r, p)}"])
            assert build(parse(out)).data == b.data, (r["address"], said)
            assert not any("follows its field" in x for x in said)
    # A cut before it still renumbers it with its block.
    out, said = apply(t, "t.irr", "cut", ["1"])
    assert "p0 follows its field: b2.tok@4 is b3.tok@4 now" in said
    assert "patch b3.tok@4 delete 3" in out


# ---- the fuzz check after P15 (2026-12-09; its cases, now deleted, were trials/fuzz-p15/) ---
# 23 cases, every one older than P15: a crash and a set-as-shown change in a
# session (H5.25), disassemblies that rebuilt different bytes (H5.26), and
# 2b-zerogap's read-back, which differs from zlib on purpose (P7, said in a
# problem): the fuzzer's check didn't know those words, fixed in fuzz.py.

SESSION = "examples/session.irr"      # blocks: message, flush, message, flush, ...


def _out(text: str) -> bytes:
    return build(parse(text)).readback.output


def test_h5_25_kind_rewrites_a_session_message_line():
    # `kind b4 stored` crashed (IndexError): a message's line is `message`,
    # its kind word optional, and set_kind wrote words[1].
    from irriflate.project.edit import EditError
    t = open(SESSION).read()
    out, said = apply(t, "s.irr", "kind", ["b4", "stored"])
    assert said == ["b4 is now stored"]
    assert out.split("\n").count("message stored") == 1
    assert _out(out) == _out(t)
    out, said = apply(t, "s.irr", "kind", ["b0", "dynamic"])
    assert "message dynamic" in out and _out(out) == _out(t)
    # The fuzz case itself, step by step.
    for cmd, args in (("set", ["b2.tok@55=10,2", "b0.tok@22=end"]),
                      ("bits", ["b0.tok@0+-1", "insert", "0b2"]), ("bytes", ["22", "41", "*3"]),
                      ("kind", ["b4", "stored"])):
        try:
            t = apply(t, "s.irr", cmd, args)[0]
        except EditError:
            pass


def test_h5_25_a_session_sync_flush_has_no_line_to_write():
    # `set b3.btype=0` (its value as shown) wrote `btype 0` under the next
    # `message` line: b4 became stored and the file changed. `kind b1 fixed`
    # rewrote message 1's line, `freeze b1` wrote LEN under it.
    from irriflate.project.edit import EditError
    t = apply(open(SESSION).read(), "s.irr", "literals", ["b4"])[0]
    for cmd, args in (("set", ["b3.btype=0"]), ("set", ["b1.bfinal=1"]),
                      ("set", ["b5.len=0"]), ("kind", ["b1", "fixed"]), ("kind", ["b5", "stored"]),
                      ("freeze", ["b3"]), ("freeze", ["b1.header"]), ("fill", ["b5.litlen"]),
                      ("op", ["b3", "spell"]), ("align", ["b1", "0"])):
        with pytest.raises(EditError) as e:
            apply(t, "s.irr", cmd, args)
        assert "'s sync flush, derived: an empty stored block" in str(e.value), (cmd, args)
        assert "A raw bit patch changes its bits (ctrl+k)" in str(e.value)
    with pytest.raises(EditError) as e:
        apply(t, "s.irr", "set", ["b3.btype=1"])
    assert "bits b3.btype overwrite 0b10" in str(e.value)      # its lowest bit first
    # The patch it names works: the flush's bits are anyone's to change.
    out, said = apply(t, "s.irr", "bits", ["b3.btype", "overwrite", "0b10"])
    assert "patch b3.btype overwrite 0b10" in out


def test_h5_25_merge_and_cut_in_a_session_join_and_split_messages():
    # merge b4 deleted message 2's last token line (the last flush borrows
    # it): the output lost it. merge b0 joined two messages, said as an
    # empty block merged away; cut said "a session is written with
    # `message`, not `block` (in: block fixed)", a line nobody wrote. The
    # user's call (2026-12-09): merge joins a message to the next, cut
    # splits one in two, the output the same.
    from irriflate.project.edit import EditError
    t = open(SESSION).read()
    whole = _out(t)
    for bi in ("b0", "b1"):               # its block, or its sync flush
        out, said = apply(t, "s.irr", "merge", [bi])
        assert said == ["joined message 1 to message 0: b2's tokens are b0's now; the sync "
                        "flush between them (b1) went"]
        assert _out(out) == whole and len(parse(out).messages) == 2
    with pytest.raises(EditError, match="message 2 is the last: there's no message after"):
        apply(t, "s.irr", "merge", ["b4"])
    out, said = apply(t, "s.irr", "cut", ["60"])
    assert said == ["cut message 1 at output position 60: message 2 (b4) starts there, "
                    "after a sync flush (b3)"]
    assert _out(out) == whole and len(parse(out).messages) == 4
    assert 'message\n  text "{\\"method\\":\\"subscri"\nmessage\n  text "be' in out
    assert build(parse(apply(out, "s.irr", "merge", ["b2"])[0])).data == build(parse(t)).data
    # At a message edge: an empty message, and merged away again.
    out, said = apply(t, "s.irr", "cut", ["42"])
    assert said[0].startswith("message 1 (b2) is a new empty fixed message at output position 42")
    assert _out(out) == whole
    out, said = apply(out, "s.irr", "cut", ["126"])
    assert "message 4 (b8) is a new empty fixed message" in said[0] and _out(out) == whole
    out, _ = apply(t, "s.irr", "cut", ["0"])
    assert apply(out, "s.irr", "merge", ["b0"])[0] == t


def test_h5_25_end_and_typing_in_a_sessions_last_message():
    # `end 100` made 85 bytes (the last flush's borrowed line was message
    # 2's token line, and went), and typing at the end was refused with
    # "data is for stored blocks" (it went into the flush, under message 2).
    t = open(SESSION).read()
    whole = _out(t)
    out, said = apply(t, "s.irr", "end", ["100"])
    assert _out(out) == whole[:100]
    assert said == ["ended the output at 100: message 2 (b4) ends there and is the last "
                    "message; dropped 26 bytes after it"]
    out, said = apply(t, "s.irr", "end", ["60"])
    assert _out(out) == whole[:60] and out.split("\n").count("message") == 2
    assert said[0].endswith("dropped 66 bytes after it, message 2")
    out, _ = apply(t, "s.irr", "type", ["126", "65"])
    assert _out(out) == whole + b"A"
    out, _ = apply(t, "s.irr", "bytes", ["126", "21", "21"])
    assert _out(out) == whole + b"!!"


def test_h5_26_an_empty_code_length_code_disassembles_back_to_itself():
    # E5.2 reads each length after an empty code-length code from one bit,
    # as zlib does; the disassembly wrote them `lens 0*89`, which a build
    # writes as nothing (no code), so it "rebuilt different bytes". Now the
    # bits go out raw after an empty `ops`, and read back the same.
    for name in ("tests/fixtures/clc-empty.irr",
                 "tests/fixtures/clc-empty-padded.irr"):
        b = build(parse(open(name).read()))
        text = disassemble(b.data, None, name)
        assert "  ops\n  bits 0b" in text
        again = build(parse(text))
        assert again.data == b.data
        assert again.readback.output == b.readback.output
        assert again.readback.status == b.readback.status
    # The fuzz case: a flipped bit in the gzip header's MTIME.
    data = bytes.fromhex("1f8b08000000000800ffcacfb652009410008006fc0339e2441804000000")
    assert build(parse(disassemble(data))).data == data


# ---- the set-as-shown finds (seed 1900, and the check after the P15 fixes) --------------
# The user's calls (2026-12-09): fix the op one; a table's last `?` keeps fill
# mode; a length an anchored op makes is shown as the op's.

def _shown_set(t: str, address: str) -> tuple[str, list[str]]:
    from irriflate.project.edit import fields
    p = parse(t)
    row = next(r for r in fields(p, build(p)) if r["address"] == address)
    return apply(t, "t.irr", "set", [f"{address}={prompt_value(row, p)}"])


def test_h5_28_set_an_op_as_shown_after_an_op_insert():
    # After `op b0 insert 19 lens 8*6` the anchors overlap, and op 236 is at
    # length entry 230; `set b0.ops[236]=lens 8` (as shown) wrote entry 236,
    # a 9, and the file changed.
    t = apply(open("examples/long-nothing.irr").read(), "t.irr", "op",
              ["b0", "insert", "19", "lens", "8*6"])[0]
    out, said = _shown_set(t, "b0.ops[236]")
    assert build(parse(out)).data == build(parse(t)).data
    assert said == ["b0: op anchored at length entry 230: lens 8 (the other ops stay derived)"]


def test_h5_29_setting_a_tables_last_question_mark_keeps_fill_mode():
    # `set b0.clc[2]=2`, shown "2 derived (fill)", took the code-length
    # code's last `?`: keep mode, clc[18] 2 -> 1, the file changed.
    t = open("tests/fixtures/10-frown.irr").read()
    for cmd, args in (("end", ["0"]), ("token", ["0", "181,1"]), ("set", ["b0.clc[2]=?"])):
        t = apply(t, "t.irr", cmd, args)[0]
    out, said = _shown_set(t, "b0.clc[2]")
    assert build(parse(out)).data == build(parse(t)).data
    assert "  fill clc" in out and "b0.clc stays in fill mode (fill clc)" in said[1]
    back, said = apply(out, "t.irr", "fill", ["b0.clc", "off"])    # keep mode, asked for
    assert "back in keep mode" in said[0] and build(parse(back)).data != build(parse(t)).data


def test_h5_30_a_length_an_anchored_op_makes_is_the_ops():
    # `@85 lens 5*20` over fill's 8s: litlen[104] showed "5 derived (fill)",
    # and set as shown, the 5 took room fill had given others (77 -> 78 B).
    from irriflate.project.edit import fields
    t = open("examples/long-nothing-292.irr").read()
    for cmd, args in (("release", ["b0.ops"]), ("op", ["b0", "insert", "14", "lens", "5*20"])):
        t = apply(t, "t.irr", cmd, args)[0]
    p = parse(t)
    rows = {r["address"]: r["state"] for r in fields(p, build(p))}
    assert rows["b0.litlen[85]"] == rows["b0.litlen[104]"] == "from op @85"
    assert rows["b0.litlen[105]"] == "derived (fill)"
    out, said = _shown_set(t, "b0.litlen[104]")
    assert out == t
    assert said == ["unchanged: the op anchored at entry 85 (@85) makes b0.litlen[104] 5 "
                    "already (the table gives it 8); op b0 changes the op"]
    out, said = apply(t, "t.irr", "set", ["b0.litlen[104]=6"])          # another value sets
    assert "  litlen 104 6" in out


def test_h5_27_a_png_claiming_a_billion_rows_builds_at_once():
    # The fuzz check after H5.25 / H5.26 fixed: pal1.png with one bit of its
    # height flipped (1,073,741,826 rows) hung the build, which listed every
    # row the IHDR claims to check the zlib window (E2.9). The alarm makes a
    # hang a failure (1.2 GB of rows in 3 s on the old code).
    import signal

    def hung(*_):
        raise TimeoutError("the build hung")

    data = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000003400000020103000000a7baf45900000006504c54"
        "000000000000006ca1fd8e0000000c4944415408d7636060780000a6e400e17aedc77b0000000049"
        "454e44ae426082")
    old = signal.signal(signal.SIGALRM, hung)
    signal.alarm(3)
    try:
        text = disassemble(data, None, "x.png")
        assert "png.ihdr.height 1073741826" in text
        assert build(parse(text)).data == data
        t = disassemble(open("tests/golden/png/heart.png", "rb").read(), None, "heart.png")
        b = build(parse(apply(t, "h.irr", "set", ["png.ihdr.height=2147483647"])[0]))
        assert any("the image needs 105226698703 bytes of data" in p.message
                   for p in b.problems)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


# ---- the user's call (2026-12-05): f6 in the footer -------------------------------------
# "Manually switching to a dynamic block is something I do early on (well
# before it would be necessary for compression)." f6 shows always, as
# "btype" (the left pane's and the RFC's word), so no footer gets a row more.

@pytest.mark.asyncio
async def test_f6_is_in_the_footer_and_costs_no_row():
    from textual.widgets._footer import FooterKey
    from irriflate.tui.footer import WrapFooter
    # The rows each had before f6 joined: a new project, one with a dynamic
    # block (f7 shows), trial 10's PNG (^e shows).
    png = open("tests/fixtures/10-frown.irr").read()
    for text, rows in ((HELLO, {80: 2, 160: 1}), (DYN, {80: 2, 160: 1}),
                       (png, {80: 3, 160: 2})):
        for width, height in ((80, 24), (160, 50)):
            app = IrriflateApp(Session(text, None))
            async with app.run_test(size=(width, height)) as pilot:
                await _settle(pilot)
                footer = app.query_one(WrapFooter)
                keys = {k.key_display: k.description for k in footer.query(FooterKey)}
                assert keys.get("f6") == "btype", keys
                assert ("f7" in keys) == ("block dynamic" in text)
                assert footer.size.height == rows[width], (width, text[:40])


@pytest.mark.asyncio
async def test_f6_works_on_a_dynamic_block_from_the_tape_and_the_pane():
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("f6")
        await _settle(pilot)
        assert isinstance(app.screen, PromptModal)
        assert "b0 is dynamic; make it" in str(app.screen.query_one("#prompt-title",
                                                                     Static).render())
        await pilot.press("escape")
        await _settle(pilot)
        await _to_row(app, pilot, "b0  dynamic")
        await pilot.press("f6")
        await _settle(pilot)
        assert isinstance(app.screen, PromptModal)
