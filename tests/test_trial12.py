"""Trial 12 (bug hunt approach 3, trials/TRACKER.md): freeze (f4) and fill
(f5), through DeepFlate's workflows re-made by hand: a DF-framed message in
a table (`wedge`, `cover`), split pairs (`variants`). Finding ids are T12.n.

The trial used this machine's yes(1) man page; these tests make their own
streams: `yes | head -64` whose second block's table codes the literals
that spell DeepFlate's frame of "no" (DeflateDefector's `--rip` channel:
literal p coded <=> bit p of the message, MSB first).
"""
import struct
import zlib

import pytest
from textual.widgets import Input, Static, Tree

from irriflate.disasm import disassemble
from irriflate.project.assemble import build
from irriflate.project.edit import EditError, apply
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import PromptModal
from irriflate.tui.panes import StructurePane
from irriflate.tui.session import Session


def ed(text: str, command: str, *args: str) -> str:
    return apply(text, "t.irr", command, list(args))[0]


def said(text: str, command: str, *args: str) -> list[str]:
    return apply(text, "t.irr", command, list(args))[1]


def _b(text: str):
    return build(parse(text))


def _errors(text: str) -> list[str]:
    return [p.message for p in _b(text).problems if p.severity == "error"]


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


def _status(app) -> str:
    return str(app.query_one("#status").render())


FRAMED = b"DF\x01" + struct.pack(">I", 2) + b"no"
NO = [s for s in range(256) if s // 8 < len(FRAMED) and FRAMED[s // 8] >> (7 - s % 8) & 1]
SYMS = ",".join(map(str, NO))


def _cover(lengths: str = "?", extra: str = "") -> str:
    """`yes | head -64`: b0 fixed ("y\\ny": zlib never copies from byte 0, so
    with "y\\n" alone the rest would start with a literal y, E3.7), b1
    dynamic, the rest one match, its table given the message's literals at
    `lengths`."""
    return ("irriflate 3\ncontainer raw\n\nblock fixed\n  text \"y\\ny\"\nblock dynamic final\n"
            + extra + "".join(f"  litlen {s} {lengths}\n" for s in NO)
            + "  text \"\\n" + "y\\n" * 62 + "\"\n")


YESNO = _cover()

# A block with the message's literals at 8 bits and enough derived symbols
# to fill the 238/256 they leave ('y', '\n', a..h, a length, end-of-block).
FILLABLE = ("irriflate 3\ncontainer raw\nblock dynamic final\n"
            + "".join(f"  litlen {s} 8\n" for s in NO)
            + "  text \"" + "y\\n" * 20 + "abcdefgh\"\n")


def presence(lengths: list[int]) -> bytes:
    bits = "".join("1" if s < len(lengths) and lengths[s] else "0" for s in range(256))
    return bytes(int(bits[i:i + 8], 2) for i in range(0, 256, 8))


def test_the_cover_remake_carries_the_frame():
    built = _b(YESNO)
    assert zlib.decompress(built.data, -15) == b"y\n" * 64
    assert presence(built.blocks[1].litlen) == FRAMED.ljust(32, b"\0")
    assert not _errors(YESNO)


# ---- T12.1: a table with ? symbols is filled, and says so --------------------------------------

def test_t12_1_fill_on_or_off_a_table_with_question_marks_says_why():
    with pytest.raises(EditError, match="fills already: its \\? symbols"):
        ed(YESNO, "fill", "b1.litlen")
    with pytest.raises(EditError, match="fills because it has \\? symbols"):
        ed(YESNO, "fill", "b1.litlen", "off")
    # With a fill line too: the line goes, and it says the table still fills.
    both = _cover(extra="  fill litlen\n")
    out = said(both, "fill", "b1.litlen", "off")[0]
    assert "still fills" in out and "keep" not in out.split("still fills")[0]
    assert _b(ed(both, "fill", "b1.litlen", "off")).data == _b(both).data


@pytest.mark.asyncio
async def test_t12_1_f7_says_fill_for_question_marks_and_f_explains():
    app = IrriflateApp(Session(YESNO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(10)
        await pilot.press("f7")
        await _settle(pilot)
        budget = str(app.screen.query_one("#tables-budget", Static).render())
        assert "mode: fill, because of the ? symbols" in budget
        assert "mode: keep" not in budget
        before = app.session.text
        await pilot.press("f")
        await _settle(pilot)
        assert app.session.text == before
        assert "fills because it has ? symbols" in str(
            app.screen.query_one("#tables-hint", Static).render())


# ---- T12.2 / T12.5: what fill did, in words ------------------------------------------------------

def test_t12_2_fill_says_what_it_did_in_words():
    assert _errors(FILLABLE)                     # keep: oversubscribed
    out = said(FILLABLE, "fill", "b0.litlen")[0]
    assert out == ("b0.litlen is in fill mode: its 12 derived codes (3 to 7 bits) take the "
                   "119/128 of the code space the hand-set ones leave (7 lengths changed)")
    assert not _errors(ed(FILLABLE, "fill", "b0.litlen"))
    # Too few derived symbols for the space left: refused, with why.
    with pytest.raises(EditError, match="2 symbols can't fill exactly what's left"):
        ed(_cover("8"), "fill", "b1.litlen")


def test_t12_5_fill_on_a_table_with_nothing_hand_set_says_so():
    plain = ("irriflate 3\ncontainer raw\nblock dynamic final\n  text \""
             + "the quick brown fox jumps over the lazy dog " * 3 + "\"\n")
    out = said(plain, "fill", "b0.litlen")[0]
    assert "nothing in it is hand-set yet" in out and "fill matters once" in out
    assert len(out) < 200


# ---- T12.3: freeze says what it did, once --------------------------------------------------------

def test_t12_3_freezing_a_filled_table_doesnt_say_keep():
    filled = ed(FILLABLE, "fill", "b0.litlen")
    out = said(filled, "freeze", "b0.litlen")
    assert out == ["froze b0.litlen: every length is hand-set now, as built (its fill line "
                   "went: nothing is left to fill)"]
    assert _b(ed(filled, "freeze", "b0.litlen")).data == _b(filled).data
    out = said(YESNO, "freeze", "b1")
    assert len(out) == 1 and out[0].startswith("froze b1: its header, tokens and btype are "
                                               "hand-set now, as built")


# ---- T12.4 / T12.7: f7's mode line for a frozen table and a fill that doesn't fit ---------------

@pytest.mark.asyncio
async def test_t12_4_a_frozen_table_isnt_called_keep():
    frozen = ed(YESNO, "freeze", "b1.litlen")
    app = IrriflateApp(Session(frozen, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(10)
        await pilot.press("f7")
        await _settle(pilot)
        budget = str(app.screen.query_one("#tables-budget", Static).render())
        assert "mode: nothing here is derived" in budget and "mode: keep" not in budget
        await pilot.press("f")
        await _settle(pilot)
        assert "release one" in str(app.screen.query_one("#tables-hint", Static).render())


@pytest.mark.asyncio
async def test_t12_7_a_fill_that_doesnt_fit_says_so_in_f7():
    text = ("irriflate 3\ncontainer raw\nblock dynamic final\n  fill litlen\n"
            "  litlen 'a' 1\n  litlen 'b' 1\n  text \"abcabcxyz\"\n")
    assert any(p.message.startswith("can't fill litlen") for p in _b(text).problems)
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("f7")
        await _settle(pilot)
        budget = str(app.screen.query_one("#tables-budget", Static).render())
        assert "mode: fill, but no fill fits (no code space left" in budget


# ---- T12.6: f5 says the table's mode and switches it --------------------------------------------

@pytest.mark.asyncio
async def test_t12_6_f5_says_the_mode_and_takes_it_back_to_keep():
    filled = ed(FILLABLE, "fill", "b0.litlen")
    app = IrriflateApp(Session(filled, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(10)
        await _settle(pilot)
        await pilot.press("f5")
        await _settle(pilot)
        modal = app.screen
        assert isinstance(modal, PromptModal)
        assert modal.query_one(Input).value == "b0.litlen off"
        assert "is in fill mode" in str(modal.query_one("#prompt-title", Static).render())
        await pilot.press("enter")
        await _settle(pilot)
        assert "litlen" not in parse(app.session.text).blocks[0].fill
        assert "back in keep mode" in _status(app)


@pytest.mark.asyncio
async def test_t12_6_f5_on_a_fixed_block_says_so_first():
    app = IrriflateApp(Session(YESNO, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(0)
        await _settle(pilot)
        await pilot.press("f5")
        await _settle(pilot)
        modal = app.screen
        assert "b0 is fixed" in str(modal.query_one("#prompt-title", Static).render())
        assert modal.query_one(Input).value == ""


@pytest.mark.asyncio
async def test_t12_6_f4_and_f5_take_the_left_panes_table():
    app = IrriflateApp(Session(_cover("8"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(10)
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)

        def line_of(test) -> int:
            line = 0
            while (node := tree.get_node_at_line(line)) is not None:
                if test(str(node.label)):
                    return line
                line += 1
            raise AssertionError("no such row")
        tree.move_cursor_to_line(line_of(lambda t: t.startswith("b1  dynamic")))
        await pilot.press("right")
        await _settle(pilot)
        tree.move_cursor_to_line(line_of(lambda t: t.startswith("dist:")))
        await _settle(pilot)
        await pilot.press("f5")
        await _settle(pilot)
        assert app.screen.query_one(Input).value == "b1.dist"
        await pilot.press("escape")
        await _settle(pilot)
        await pilot.press("f4")
        await _settle(pilot)
        assert app.screen.query_one(Input).value == "b1.dist"


# ---- T12.8: freezing what's frozen, and edits that change nothing -------------------------------

def test_t12_8_freezing_twice_is_refused_with_why():
    once = ed(YESNO, "freeze", "b1")
    with pytest.raises(EditError, match="b1 is already frozen"):
        ed(once, "freeze", "b1")
    with pytest.raises(EditError, match="already"):
        ed(once, "freeze", "b1.header")


def test_t12_8_an_edit_that_changes_nothing_is_no_undo_step():
    s = Session(YESNO, None)
    s.edit("set", ["b1.bfinal=1"])
    steps = len(s.undo_stack)
    s.edit("set", ["b1.bfinal=1"])               # the same again: nothing changes
    assert len(s.undo_stack) == steps


# ---- T12.9: freeze then release gives the same table --------------------------------------------

@pytest.mark.parametrize("text,bi", [(YESNO, 1), (ed(FILLABLE, "fill", "b0.litlen"), 0),
                                     (_cover("?", extra="  fill litlen\n"), 1)])
def test_t12_9_freeze_then_release_the_ops_gives_the_same_table(text, bi):
    before = _b(text)
    frozen = ed(text, "freeze", f"b{bi}")
    assert _b(frozen).data == before.data
    back = ed(frozen, "release", f"b{bi}.ops")
    assert not _errors(back), _errors(back)
    assert _b(back).blocks[bi].litlen == before.blocks[bi].litlen
    assert _b(back).data == before.data


# ---- T12.10: undo names everything a short edit did ---------------------------------------------

def test_t12_10_undo_names_every_change_of_a_short_edit():
    s = Session(ed(FILLABLE, "fill", "b0.litlen"), None)
    s.edit("set", ["b0.litlen[1]=9", "b0.litlen[5]=9"])
    what, _where = s.undo()
    assert "litlen[1]" in what and "litlen[5]" in what


# ---- T12.11: a cut says what it did to the tables ------------------------------------------------

def test_t12_11_a_cut_says_the_first_part_keeps_its_table():
    data = zlib.compress(b"to be or not to be, that is the question: whether tis nobler "
                         b"in the mind to suffer " * 4, 9)
    text = disassemble(data)
    out = said(text, "cut", "60")[0]
    assert "b1's tables are derived from its tokens, b0 keeps its hand-set ones (" in out
    assert "of their codes unused now" in out
    # A block with a derived table: nothing to say.
    plain = "irriflate 3\ncontainer raw\nblock dynamic final\n  text \"abcabcabcxyz\"\n"
    assert said(plain, "cut", "6") == ["cut b0 at output position 6: b1 starts there"]


# ---- T12.12: keeping the rest where a frozen table can't (the user's call) -------------------

def test_t12_12_a_frozen_match_its_table_cant_keep_is_left_and_said():
    frozen = ed(YESNO, "freeze", "b1")
    # typed at 2: b1's match (at 3, distance 2) copies from 1 on (E3.7)
    after, out = apply(frozen, "t.irr", "type", ["2", str(ord("Y"))])
    kept = next(c for c in out if c.startswith("kept the rest"))
    assert kept.startswith("kept the rest as it was, except in b1: its hand-set table has no "
                           "code for 0x0a and 'y', so its match at 3 still copies from 1 and "
                           'makes "\\nY\\nY\\nY"... there')
    # The frozen tokens and table stay; the stream is valid and says "Y\n" all along.
    def toks(text):
        return [(t.kind, t.length, t.distance) for t in parse(text).blocks[1].tokens]
    assert toks(after) == toks(frozen)
    built = _b(after)
    assert not _errors(after)
    assert zlib.decompress(built.data, -15) == b"y\n" + b"Y\n" * 63
    assert presence(built.blocks[1].litlen) == FRAMED.ljust(32, b"\0")
    # Unfrozen, the table follows the tokens: the rest is kept, 'y' gets a code.
    out = said(YESNO, "type", "2", str(ord("Y")))
    assert not any("except" in c for c in out)
    assert zlib.decompress(_b(ed(YESNO, "type", "2", str(ord("Y")))).data, -15) == \
        b"y\nY" + b"\ny" * 62 + b"\n"
