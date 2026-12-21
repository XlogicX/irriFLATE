"""Huffman statistics (ctrl+u): the numbers (project/huffstats.py) and the
screen (tui/stats.py).

The costs are checked against builds: what the statistics say a block would
cost as stored, fixed or dynamic is what irriflate writes when the block is
made that type. zlib's pick is checked against zlib's own first block."""
from __future__ import annotations

import math
import random
import zlib

import pytest

from irriflate.core.huffman import HuffmanTable
from irriflate.project.assemble import build
from irriflate.project.huffstats import (block_stats, changes, stored_bits, token_counts,
                                         zlib_dynamic)
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.session import Session

BIRD = "abracadabra, said the abracadabra bird"
DICKENS = ("It was the best of times, it was the worst of times, it was the age of wisdom, "
           "it was the age of foolishness, it was the epoch of belief, it was the epoch of "
           "incredulity, it was the season of Light, it was the season of Darkness")


def _escaped(data: bytes) -> str:
    return "".join(chr(b) if 0x20 <= b < 0x7F and b not in (0x22, 0x5C) else f"\\x{b:02x}"
                   for b in data)


def project(text: str, kind: str = "dynamic", before: str = "") -> str:
    return (f"irriflate 3\ncontainer raw\n{before}block {kind} final\n"
            f"  text \"{text}\"\n")


def stats(text: str, kind: str = "dynamic", before: str = ""):
    b = build(parse(project(text, kind, before)))
    return block_stats(b, len(b.blocks) - 1), b


NOISE = _escaped(random.Random(7).randbytes(300))


# ---- the costs --------------------------------------------------------------------

@pytest.mark.parametrize("text", [BIRD, DICKENS, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab", "x",
                                  NOISE])
def test_each_type_costs_what_it_builds(text):
    """The prediction for each block type is what irriflate builds when the
    block is that type (for fixed and dynamic: the same tokens)."""
    dyn, _ = stats(text, "dynamic")
    fix, _ = stats(text, "fixed")
    sto, _ = stats(text, "stored")
    assert dyn.cost.actual == dyn.cost.dynamic
    assert fix.cost.actual == fix.cost.fixed == dyn.cost.fixed
    assert sto.cost.actual == sto.cost.stored == dyn.cost.stored == fix.cost.stored
    assert fix.cost.dynamic == dyn.cost.dynamic
    assert sum(n for _p, n in dyn.cost.parts) == dyn.cost.actual


def test_the_bird_numbers():
    st, _ = stats(BIRD)
    c = st.cost
    # zlib's parse (E3.7: it never copies from the first byte): "abracada",
    # 3,7, ", said the a", 10,22, " bird"; as a fixed block, zlib -6's bytes
    assert (c.actual, c.stored, c.fixed, c.dynamic) == (297, 344, 238, 297)
    assert c.parts == [("block header", 3), ("table sizes", 14), ("code-length code", 54),
                       ("code lengths", 119), ("data", 107)]
    assert (c.header, c.data, c.dynamic_header) == (190, 107, 190)
    assert (st.literals, st.matches, st.ends) == (25, 2, 1)


def test_a_stored_block_pads_from_where_it_starts():
    """A stored block after a fixed one: its padding depends on the bit it
    starts at, and the prediction from the dynamic block counts it."""
    before = 'block fixed\n  text "abc"\n'
    dyn, _ = stats(DICKENS, "dynamic", before)
    sto, b = stats(DICKENS, "stored", before)
    assert dyn.start_bit == sto.start_bit == 34
    assert dict(sto.cost.parts)["padding"] == 3
    assert dyn.cost.stored == sto.cost.actual


def test_stored_splits_past_65535_bytes():
    assert stored_bits(0, 0) == 3 + 5 + 32
    assert stored_bits(10, 1) == 3 + 4 + 32 + 80
    assert stored_bits(70000, 0) == (3 + 5 + 32 + 8 * 65535) + (3 + 5 + 32 + 8 * 4465)


def test_token_counts_are_the_assemblers():
    _st, b = stats(DICKENS)
    lf, df, raw = token_counts(b.blocks[0].tokens)
    assert lf[:286] == b.blocks[0].litlen_counts
    assert df[:30] == b.blocks[0].dist_counts
    assert raw == 0
    bits, header, ll, dl = zlib_dynamic(lf, df, raw)
    assert ll == b.blocks[0].litlen and dl == b.blocks[0].dist


@pytest.mark.parametrize("text,kind", [(BIRD, "fixed"), (DICKENS, "dynamic"),
                                       (NOISE, "stored")])
def test_zlib_pick_is_zlibs(text, kind):
    """What the screen says zlib picks is the type of zlib's own block, and
    irriflate's dynamic build of these texts is zlib's (so the tokens are)."""
    from irriflate.tui.stats import zlib_pick
    st, b = stats(text)
    raw = b.intended
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    z = c.compress(raw) + c.flush()
    btype = (z[0] >> 1) & 3
    assert {0: "stored", 1: "fixed", 2: "dynamic"}[btype] == kind
    assert zlib_pick(st) == kind


# ---- one code ------------------------------------------------------------------------

def test_a_derived_code_is_within_a_bit_of_the_entropy():
    st, _ = stats(DICKENS)
    for a in st.alphabets:
        assert a.budget.state == "complete"
        assert a.entropy <= a.average + 1e-9 < a.entropy + 1
        assert abs(sum(share for _L, _n, share in a.per_length) - 1) < 1e-12
        assert sum(r.count for r in a.rows) == a.total
        counts = [r.count for r in a.rows]
        assert counts == sorted(counts, reverse=True)
        table = HuffmanTable(tuple(a.lengths))
        for r in a.rows:
            if r.count:
                assert math.isclose(r.ideal, -math.log2(r.count / a.total))
            if r.bits:
                assert r.code == table.code_str(r.sym)
                assert r.space == 2.0 ** -r.bits


def test_rows_name_symbols_and_extra_bits():
    st, _ = stats(BIRD)
    lit = st.alphabet("litlen")
    names = {r.sym: (r.name, r.extra) for r in lit.rows}
    assert names[32] == ("' '", 0)
    assert names[256] == ("end of block", 0)
    assert names[257] == ("length 3", 0) and names[264] == ("length 10", 0)
    dist = st.alphabet("dist")
    assert {r.name: r.extra for r in dist.rows} == {"distance 7-8": 1, "distance 17-24": 3}
    clc = st.alphabet("clc")
    assert clc.total == len(build(parse(project(BIRD))).blocks[0].ops)
    assert any(r.name == "zeros ×11-138" and r.extra == 7 for r in clc.rows)


def test_a_fixed_block_lists_only_what_it_uses():
    st, _ = stats(BIRD, "fixed")
    lit = st.alphabet("litlen")
    assert not lit.sent and lit.n_codes == 288
    assert len(lit.rows) == 15 and all(r.count for r in lit.rows)
    assert {r.bits for r in lit.rows} == {7, 8}
    assert [a.key for a in st.alphabets] == ["litlen", "dist"]


def test_a_stored_block_has_its_bytes():
    st, _ = stats(BIRD, "stored")
    [a] = st.alphabets
    assert a.key == "bytes" and a.total == len(BIRD)
    assert a.row(ord("a")).count == 11 and a.row(ord("a")).code == "01100001"


def test_hand_set_lengths_overspend_and_lose_a_code():
    from irriflate.project.edit import apply
    text = project(BIRD)
    text, _ = apply(text, "", "set", ["b0.litlen[101]=2"])
    text, _ = apply(text, "", "set", ["b0.litlen[116]=0"])
    b = build(parse(text))
    st = block_stats(b, 0)
    lit = st.alphabet("litlen")
    assert lit.budget.state == "oversubscribed"
    assert [r.name for r in lit.no_code] == ["'t'"]
    assert st.cost.actual != st.cost.dynamic         # zlib's own tables differ
    assert lit.average < lit.entropy                 # only an unreadable code can


def test_changes_after_a_key():
    before, _ = stats(BIRD[:-1])
    after, _ = stats(BIRD)
    assert changes(before, after) == [("code-length cl 4", 2, 3, 4), ("'d'", 4, 3, 3),
                                      ("code-length cl 3", 5, 3, 2), ("','", 4, 5, 1),
                                      ("'t'", 4, 5, 1), ("code-length cl 2", 5, 4, 1)]


# ---- the screen ----------------------------------------------------------------------

def test_the_glance_names_the_block_when_it_is_cheapest():
    from rich.text import Text
    from irriflate.tui.stats import glance
    st, _ = stats(DICKENS)
    t = Text()
    glance(t, st, 200)
    line = t.plain.rstrip()
    assert line.endswith("; b0 is cheapest as it is"), line
    assert "(this is cheapest)" not in line
    st, _ = stats(BIRD)
    t = Text()
    glance(t, st, 200)
    assert t.plain.rstrip().endswith("(cheaper)"), t.plain


def _app(text: str) -> IrriflateApp:
    return IrriflateApp(Session(text))


def _plain(screen) -> str:
    from rich.console import Console
    w = screen.query_one("#stats-scroll").size.width - 2
    body = screen._body(screen.stats, w)
    if hasattr(body, "plain"):
        body = body.plain
    else:
        c = Console(width=w, color_system=None, record=True)
        c.print(body)
        body = c.export_text()
    return "\n".join([screen._head(screen.stats, w + 2).plain,
                      screen._strip(screen.stats, w).plain, body])


@pytest.mark.asyncio
async def test_ctrl_u_opens_it_and_typing_there_edits_the_stream():
    from irriflate.tui.stats import StatsScreen
    app = _app(project(BIRD[:-1]))
    async with app.run_test(size=(80, 24)) as pilot:
        app.tape.goto(len(BIRD) - 1)
        await pilot.press("ctrl+u")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen)
        assert "b0 is 292 bits" in _plain(app.screen)
        await pilot.press("d")
        await pilot.pause()
        assert app.session.build.readback.output == BIRD.encode()
        text = _plain(app.screen)
        assert "typed 'd': b0 292 → 297 bits (+5) · " in text and "'d' 4→3" in text
        assert "b0 is 297 bits (190 header + 107 data); as stored 344, fixed 238 (cheaper)" \
            in text
        await pilot.press("backspace")
        await pilot.pause()
        assert app.session.build.readback.output == BIRD[:-1].encode()
        assert "backspace: b0 297 → 292 bits (-5)" in _plain(app.screen)
        await pilot.press("ctrl+z")
        await pilot.pause()
        assert app.session.build.readback.output == BIRD.encode()
        assert "undo: b0 292 → 297 bits (+5)" in _plain(app.screen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, StatsScreen)
        assert app.session.build.readback.output == BIRD.encode()


@pytest.mark.asyncio
async def test_tabs_follow_the_block_type():
    app = _app(project(BIRD))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        scr = app.screen
        seen = []
        for _ in range(3):
            seen.append(scr.tab)
            await pilot.press("tab")
            await pilot.pause()
        assert seen == ["litlen", "dist", "clc"] and scr.tab == "litlen"
        await pilot.press("f6")                 # the block type prompt, over this
        await pilot.pause()
        from irriflate.tui.modals import PromptModal
        from textual.widgets import Input
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "stored"
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen is scr and scr.stats.kind == "stored" and scr.tab == "bytes"
        assert "f6: b0 297 → 344 bits (+47); now stored" in _plain(scr)


@pytest.mark.asyncio
async def test_the_cursor_symbol_is_marked_and_moves():
    app = _app(project(BIRD))
    async with app.run_test(size=(80, 24)) as pilot:
        app.tape.goto(0)
        await pilot.press("ctrl+u")
        await pilot.pause()
        scr = app.screen
        assert scr._here(scr.stats) == {ord("a")}
        await pilot.press("right")
        await pilot.pause()
        assert app.tape.cursor == 1 and scr._here(scr.stats) == {ord("b")}
        assert "▸ 'b'" in _plain(scr)
        await pilot.press("tab")                # distance: the cursor's a literal
        await pilot.pause()
        assert scr._here(scr.stats) == set()


@pytest.mark.asyncio
async def test_f7_from_it_and_back():
    from irriflate.tui.stats import StatsScreen
    from irriflate.tui.tables import TableEditor
    app = _app(project(BIRD))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        await pilot.press("f7")
        await pilot.pause()
        assert isinstance(app.screen, TableEditor)
        app.screen._edit("set", ["b0.litlen[101]=2"])     # as typing 2, enter on 'e'
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen)
        text = _plain(app.screen)
        assert "f7: b0 297 → " in text and "oversubscribed" in text
    app = _app(project(BIRD, "fixed"))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        await pilot.press("f7")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen)
        assert "b0 is fixed" in str(app.screen.query_one("#stats-hint").render())


@pytest.mark.asyncio
async def test_typing_mode_switches_inside_it():
    app = _app(project("abc", "fixed"))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        assert not app.find_matches
        await pilot.press("ctrl+l")
        await pilot.pause()
        assert app.find_matches
        assert "finds matches" in str(app.screen.query_one("#stats-hint").render())


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(80, 24), (120, 36), (160, 45)])
async def test_it_draws_at_every_size(size):
    app = _app(project(DICKENS))
    async with app.run_test(size=size) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        scr = app.screen
        for _ in range(3):
            text = _plain(scr)
            assert "what b0 costs as each block type" in text
            await pilot.press("tab")
            await pilot.pause()
        w = scr.query_one("#stats-scroll").size.width - 2
        two = not hasattr(scr._body(scr.stats, w), "plain")
        assert two == (w >= 140)


@pytest.mark.asyncio
async def test_an_empty_project():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("ctrl+u")
        await pilot.pause()
        text = _plain(app.screen)
        assert "b0 is 10 bits" in text and "-0.00" not in text
