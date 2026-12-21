"""P3 (experiment 1c): a block's bits read from another bit, as a view.

Before, the only way to see what member A's bits say 4 bits later was a bit
patch, an edit (the file got shorter, ctrl+z took it back). The view reads
them with the block's own tables and changes nothing: project/shifted.py,
drawn by tui/shifted.py (ctrl+k "read from another bit").
"""
from pathlib import Path

import pytest
from textual.fuzzy import Matcher

from irriflate.project import build, parse
from irriflate.project.edit import apply
from irriflate.project.shifted import read_shifted
from irriflate.tui.app import IrriflateApp
from irriflate.tui.session import Session
from irriflate.tui.shifted import ShiftScreen

ROOT = Path(__file__).parent.parent


def _path(name: str) -> Path:
    """An example (examples/), or a fixture only the tests use (tests/fixtures/)."""
    p = ROOT / "examples" / name
    return p if p.exists() else Path(__file__).parent / "fixtures" / name


def _text(name: str) -> str:
    return _path(name).read_text()


def test_1c_reads_in_deflate_four_bits_later():
    b = build(parse(_text("x86-trick.irr")))
    ref = b.readback.symbols[0]
    r = read_shifted(b, ref, 4)
    assert (r.own_text, r.other_text) == (b"x86 trick\n", b"in DEFLATE\n")
    # Back in step at the newline: from there both read it, then the end.
    newline = next(s for s in b.readback.symbols if s.block == 0 and s.literal == 0x0a)
    assert (r.why, r.meet, r.count, r.lag) == ("stop", newline.bit_start, 10, 1)
    assert [t.kind for t in r.other if t.same] == ["literal", "end"]
    assert r.outcome.startswith(f"back in step at bit {newline.bit_start} after 10 tokens")
    assert r.outcome.endswith("the second's output 1 byte later")


@pytest.mark.parametrize("name", ["1a-manpage.irr", "x86-trick.irr", "1a-fixed.irr"])
def test_the_second_reading_is_what_a_bit_patch_makes_a_decoder_read(name):
    # The view's promise: what a decoder that skipped N bits at that token
    # reads. A bit patch (`bits b0.tok@P delete N`) makes the read-back do
    # exactly that, up to where the view says the two are back in step (or
    # the read stops), over the bits both have: the patch also takes N bits
    # off the end, so a read that runs into the padding after b0's last code
    # sees N fewer zeros there (1c: seven zeros hold one more 5-bit space).
    text = _text(name)
    b = build(parse(text))
    syms = [s for s in b.readback.symbols if s.kind != "eob"]
    data_end = max(s.bit_end for s in b.readback.symbols if s.block == 0)
    checked = 0
    for ref in syms[:12:3]:
        for n in (1, 3, 5):
            r = read_shifted(b, ref, n)
            mine = b"".join(t.out for t in r.other if not t.same and t.end <= data_end)
            patched = build(parse(apply(text, "x.irr", "bits",
                                        [f"b0.tok@{ref.out_pos}", "delete", str(n)])[0]))
            got = patched.readback.output
            assert got[:ref.out_pos] == b.readback.output[:ref.out_pos]
            assert got[ref.out_pos:ref.out_pos + len(mine)] == mine, (ref.out_pos, n)
            checked += 1
    assert checked == 12


def test_it_meets_where_tokens_at_says():
    from irriflate.mcp_server import tokens_at
    path = str(_path("1a-manpage.irr"))
    b = build(parse(_text("1a-manpage.irr")))
    for ref in b.readback.symbols[:30:7]:
        for n in range(1, 8):
            r = read_shifted(b, ref, n)
            said = tokens_at(path, ref.bit_start + n, count=4096, until_in_step=True)
            assert r.meet == said["in_step_bit"], (ref.bit_start, n)


def test_a_code_that_means_nothing_and_a_negative_shift():
    b = build(parse(_text("1a-fixed.irr")))
    r = read_shifted(b, b.readback.symbols[0], 2)
    assert r.why == "bad-symbol" and r.other[-1].kind == "error" and r.other[-1].value == 30
    assert "distance symbol 30" in r.outcome and r.outcome.endswith("a decoder stops there")
    b = build(parse(_text("x86-trick.irr")))
    r = read_shifted(b, b.readback.symbols[0], -3)
    assert r.start == b.readback.symbols[0].bit_start - 3
    assert r.own[0].kind == "gap" and r.own[0].words == "b0 header"
    assert r.other_text.endswith(b"in DEFLATE\n")


def test_the_menu_finds_it_by_the_words_a_shift_has():
    title = next(f"{g}: {t}" for g, t, a, _k in IrriflateApp.COMMANDS_MENU if a == "shifted")
    for query in ("read from another bit", "skip bits", "shift", "bit offset", "shifted"):
        assert Matcher(query).match(title) > 0, query


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(160, 50), (80, 24)])
async def test_the_view_moves_with_arrows_and_changes_nothing(size):
    text = _text("x86-trick.irr")
    app = IrriflateApp(Session(text, "1c-x86.irr"))
    async with app.run_test(size=size) as pilot:
        app.action_shifted()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ShiftScreen)
        assert screen.reading.shift == 1
        for _ in range(3):
            await pilot.press("right")
        await pilot.pause()
        head = str(screen.query_one("#shift-head").render())
        assert "4 bits later" in head and "in DEFLATE" in head and "back in step" in head
        body = str(screen.query_one("#shift-body").render())
        assert "▲ back in step" in body or "back in step ▲" in body
        await pilot.press("shift+left")
        await pilot.pause()
        assert screen.reading.shift == -4
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ShiftScreen)
        assert app.session.text == text and not app.session.undo_stack


@pytest.mark.asyncio
async def test_a_stored_block_says_why_not():
    text = 'irriflate 3\nblock stored final\n  data "plain bytes"\n'
    app = IrriflateApp(Session(text))
    async with app.run_test(size=(80, 24)) as pilot:
        app.action_shifted()
        await pilot.pause()
        assert not isinstance(app.screen, ShiftScreen)
        said = str(app.query_one("#status").render())
        assert "b0 is stored" in said and "not codes" in said
