"""P4 (experiments 1b, 1c): `align bN BIT` puts a block's data on a chosen
bit of a byte by changing only its header (hclen, two code-length symbols
trading lengths, the length ops spelled out, a distance table no match
uses), every code the data uses kept. 1b and 1c each wrote this loop by
hand (`align` in 1b-search.py and 1c-search.py)."""
from pathlib import Path

import pytest
from textual.fuzzy import Matcher
from textual.widgets import Input

from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply, data_start
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import PromptModal
from irriflate.tui.session import Session
from irriflate.verdict import zlib_verdict

ROOT = Path(__file__).parent.parent


def _path(name: str) -> Path:
    """An example (examples/), or a fixture only the tests use (tests/fixtures/)."""
    p = ROOT / "examples" / name
    return p if p.exists() else Path(__file__).parent / "fixtures" / name
DERIVED = ('irriflate 3\ncontainer gzip\nblock dynamic final\n  text "The quick brown fox '
           'jumps over the lazy dog. The quick brown fox jumps over the lazy dog again, and '
           'again.\\n"\n')
TWO = ('irriflate 3\nblock dynamic\n  text "hello hello hello world, again and again\\n"\n'
       'block dynamic final\n  text "and once more: hello world\\n"\n')
_WBITS = {"raw": -15, "zlib": 15, "gzip": 31, "png": 15}


def _bits(b, bi):
    syms = [s for s in b.readback.symbols if s.block == bi]
    d = b.readback.data
    return "".join(str((d[i >> 3] >> (i & 7)) & 1)
                   for i in range(syms[0].bit_start, syms[-1].bit_end))


def _bad(b):
    return sum(p.severity in ("error", "odd") for p in b.problems)


CASES = [("1a-manpage.irr", 0), ("x86-trick.irr", 0), ("x86-trick.irr", 1), ("codebook.irr", 1),
         ("derived", 0)]


@pytest.mark.parametrize("name,bi", CASES)
def test_every_bit_of_a_byte_lands_and_every_code_stays(name, bi):
    text = DERIVED if name == "derived" else _path(name).read_text()
    old = build(parse(text))
    container = parse(text).container
    for want in range(8):
        new_text, said = apply(text, "x.irr", "align", [f"b{bi}", str(want)])
        b = build(parse(new_text))
        assert data_start(b, bi) % 8 == want, (want, said)
        assert _bits(b, bi) == _bits(old, bi)                  # the same codes, moved
        assert b.readback.output == old.readback.output
        assert _bad(b) <= _bad(old)
        assert zlib_verdict(_WBITS[container], b.zlib_input)["ok"]
        if data_start(old, bi) % 8 == want:
            assert new_text == text and "nothing to change" in said[0]
        else:
            assert said[0].startswith(f"b{bi}'s data: bit {data_start(old, bi)}→"
                                      f"{data_start(b, bi)}"), said


def test_hclen_alone_first_then_a_trade():
    text = _path("1a-manpage.irr").read_text()
    # bit 456, a byte boundary: three more zero lengths (9 bits) is bit 1.
    new, said = apply(text, "x.irr", "align", ["b0", "1"])
    assert said == ["b0's data: bit 456→465, bit 1 of a byte: hclen 14→17 (3 more zero "
                    "lengths sent); 9 header bits more"]
    assert "hclen 17" in new
    # hclen can't make bit 5 (14 + 7 is past 19): two code-length symbols trade.
    new, said = apply(text, "x.irr", "align", ["b0", "5"])
    assert "code-length symbols 6 and 17 trade lengths (3 and 4 bits)" in said[0], said
    # A derived code-length code is written down first, and it says so.
    new, said = apply(DERIVED, "x.irr", "align", ["b0", "5"])
    assert "the code-length code, hand-set: symbols" in said[0] and "\n  clc " in new


def test_1c_lines_member_as_newline_up_without_a_script():
    # 1c's own alignment was a loop in 1c-search.py. Here: member A's data
    # 4 bits before a byte boundary goes onto one, and member B (the same
    # table, so the same codes) stays as it is.
    text = _path("x86-trick.irr").read_text()
    new, said = apply(text, "x.irr", "align", ["b0", "0"])
    b = build(parse(new))
    assert data_start(b, 0) % 8 == 0 and b.readback.output == b"x86 trick\nin DEFLATE\n"
    assert "later data moved" not in said[0]          # member B starts its own bytes


def test_later_blocks_that_move_are_said():
    old = build(parse(TWO))
    want = (data_start(old, 0) + 1) % 8
    new, said = apply(TWO, "x.irr", "align", ["b0", str(want)])
    b = build(parse(new))
    assert data_start(b, 1) % 8 != data_start(old, 1) % 8
    assert "later data moved too: b1's to" in said[0], said


@pytest.mark.parametrize("text,args,words", [
    ('irriflate 3\nblock fixed final\n  literal "hi"\n  end\n', ["b0", "0"],
     "b0 is fixed: its 3-bit header has no choices"),
    ('irriflate 3\nblock stored final\n  data "hi"\n', ["b0", "3"],
     "b0 is stored: its data always starts on a byte boundary"),
    ('irriflate 3\nblock fixed final\n  literal "hi"\n  end\n', ["b1", "0"],
     "there's no block 1"),
    ('irriflate 3\nblock fixed final\n  literal "hi"\n  end\nblock dynamic\n  text "x"\n',
     ["b1", "0"], "b1 is never read"),
    (DERIVED, ["b0", "8"], "bit 8 isn't in a byte: its bits are 0..7"),
    (DERIVED, ["b0"], "usage: align bN BIT"),
])
def test_what_it_cant_do_it_says(text, args, words):
    with pytest.raises(EditError) as e:
        apply(text, "x.irr", "align", args)
    assert words in str(e.value), str(e.value)


def test_a_stored_block_is_on_a_byte_boundary_already():
    text = 'irriflate 3\nblock stored final\n  data "hi"\n'
    new, said = apply(text, "x.irr", "align", ["b0", "0"])
    assert new == text and "already starts at" in said[0]


def test_the_cli_has_it(tmp_path, capsys):
    from irriflate.cli import main
    p = tmp_path / "a.irr"
    p.write_text(_path("x86-trick.irr").read_text())
    assert main(["align", str(p), "b0", "0"]) == 0
    assert capsys.readouterr().out.startswith("b0's data: bit 572→576, a byte boundary")
    assert data_start(build(parse(p.read_text())), 0) == 576


def test_the_menu_finds_it():
    title = next(f"{g}: {t}" for g, t, a, _k in IrriflateApp.COMMANDS_MENU if a == "align")
    for query in ("align", "byte boundary", "data start", "line up", "bit of a byte"):
        assert Matcher(query).match(title) > 0, query


@pytest.mark.asyncio
async def test_the_tui_asks_for_the_bit_and_says_what_changed():
    text = _path("x86-trick.irr").read_text()
    app = IrriflateApp(Session(text, "1c-x86.irr"))
    async with app.run_test(size=(80, 24)) as pilot:
        app.action_align()
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        said = str(app.screen.query_one("#prompt-title").render())
        assert "b0's data starts at bit 572, bit 4 of a byte" in said, said
        assert app.screen.query_one(Input).value == "0"
        await pilot.press("enter")
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert "b0's data: bit 572→576, a byte boundary" in status and "4 header bits more" \
            in status.replace("\n", " "), status
        assert app.session.undo_stack                   # an edit: ctrl+z takes it back


@pytest.mark.asyncio
async def test_a_fixed_block_says_why_without_asking():
    app = IrriflateApp(Session('irriflate 3\nblock fixed final\n  literal "hi"\n  end\n'))
    async with app.run_test(size=(80, 24)) as pilot:
        app.action_align()
        await pilot.pause()
        assert not isinstance(app.screen, PromptModal)
        assert "b0 is fixed" in str(app.query_one("#status").render())


def test_the_right_pane_says_where_a_blocks_data_starts():
    from irriflate.tui.panes import BitsPane
    shown = []
    pane = BitsPane(Session(_path("x86-trick.irr").read_text()))
    pane._update = shown.append
    pane.explain_block(0)
    words = str(shown[-1])
    assert 'data starts at bit 572, bit 4 of a byte (ctrl+k "align" moves it)' in words
