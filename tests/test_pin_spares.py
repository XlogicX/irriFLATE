"""P2 (experiments/TRACKER.md, 2026-12-07): pinned codes with `?` spares.

When every symbol the data uses is pinned or hand-set, the table's `?`
symbols are spares: the pin solver gives codes to the fewest of them that
complete the table, fast, and exactly (it says no only when nothing works).
Before, the exact DP placed every `?` and gave up on big tables (1b's member
0: 12 pins, 78 spares, "too big to solve exactly around a pin").
"""
import itertools
import random
import time
import zlib

import pytest
from textual.widgets import DataTable

from irriflate.core.huffman import HuffmanTable
from irriflate.derive.pin import PinError, solve, solve_spares
from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply, fields
from irriflate.tui.app import IrriflateApp
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor


def _fewest(n, spares, fixed, pins, M):
    """Brute force: the fewest spares with codes, or None."""
    full, best = 1 << M, None
    for ls in itertools.product(range(M + 1), repeat=len(spares)):
        used = sum(1 for l in ls if l)
        if best is not None and used >= best:
            continue
        table = [0] * n
        for s, l in fixed.items():
            table[s] = l
        for s, c in pins.items():
            table[s] = len(c)
        for s, l in zip(spares, ls):
            table[s] = l
        if sum(full >> l for l in table if l) != full:
            continue
        codes = HuffmanTable(tuple(table)).codes
        if all(format(codes[p][0], f"0{len(c)}b") == c for p, c in pins.items()):
            best = used
    return best


def _complete_table(n, M, rng):
    leaves = [1, 1]
    while len(leaves) < rng.randint(2, n):
        cand = [i for i, l in enumerate(leaves) if l < M]
        if not cand:
            break
        l = leaves.pop(rng.choice(cand))
        leaves += [l + 1, l + 1]
    table = [0] * n
    for s, l in zip(rng.sample(range(n), len(leaves)), leaves):
        table[s] = l
    return table


def test_spares_match_brute_force():
    """Pins from a random complete table, the spare pool thinned (from one
    end too, so the spares above a pin run short), sometimes a hand-set
    length: solved exactly when brute force finds a way, with as few codes,
    and refused when it finds none."""
    rng = random.Random(7)
    solved = short = 0
    for _ in range(500):
        M = rng.choice([4, 5])
        n = rng.randint(5, 10)
        table = _complete_table(n, M, rng)
        codes = HuffmanTable(tuple(table)).codes
        have = [s for s in range(n) if table[s]]
        pins = {s: format(codes[s][0], f"0{table[s]}b")
                for s in rng.sample(have, rng.randint(1, min(4, len(have))))}
        rest = [s for s in range(n) if s not in pins]
        fixed = {}
        if rest and rng.random() < 0.2:
            s = rng.choice(rest)
            fixed[s] = rng.randint(1, M)
            rest.remove(s)
        if rng.random() < 0.5:
            cut = rng.randint(0, 2)
            rest = rest[:len(rest) - cut] if rng.random() < 0.5 else rest[cut:]
        while (M + 1) ** len(rest) > 50_000:
            rest.pop(rng.randrange(len(rest)))
        want = _fewest(n, rest, fixed, pins, M)
        try:
            got = solve_spares(n, {s: 0 for s in rest}, fixed, pins, M)
        except PinError:
            assert want is None, (n, M, pins, fixed, rest)
            continue
        assert want is not None and len(got) == want, (n, M, pins, fixed, rest, got, want)
        solved += 1
        everyone = [s for s in range(n) if s not in pins and s not in fixed]
        try:
            short += len(solve_spares(n, {s: 0 for s in everyone}, fixed, pins, M)) < len(got)
        except PinError:
            pass
    assert solved > 50 and short > 3, (solved, short)    # the sample has teeth


# 1b's member 0 (experiments/1b-codebook.irr): every symbol 'Hello, world!\n'
# uses is pinned, so its data bits are 1b's.
HELLO_PINS = """  litlen 10 0b11111110111000
  litlen 32 0b1011
  litlen '!' 0b1111111011010
  litlen 44 0b11110
  litlen 'H' 0b111110
  litlen 'd' 0b111111100
  litlen 'e' 0b1101
  litlen 'l' 0b100
  litlen 'o' 0b0
  litlen 'r' 0b1111110
  litlen 'w' 0b1110
  litlen 256 0b11111111011111
"""
HELLO = ("irriflate 3\nblock dynamic final\n" + HELLO_PINS
         + '  dist 0..7 3\n  literal "Hello, world!\\n"\n  end\n')


def test_every_other_symbol_spare_fills_1b_around_its_pins():
    t, said = apply(HELLO, "", "set", ["b0.litlen[0..285]=?"])
    assert "12 pinned codes kept" in said[0]
    assert "the pins needed 78 of them" in said[1]
    t0 = time.monotonic()
    b = build(parse(t))
    assert time.monotonic() - t0 < 2
    assert not b.problems
    table = b.readback.blocks[0].litlen
    assert table.complete and table.code_str(ord("H")) == "111110"
    assert zlib.decompress(b.data, -15) == b"Hello, world!\n"
    states = [r["state"] for r in fields(parse(t), b) if r["address"].startswith("b0.litlen")]
    assert states.count("derived (solved)") == 78 and states.count("pinned") == 12
    assert "derived (spare, not needed)" in states


def test_1b_spares_as_question_marks_were_too_big_and_now_build():
    spares = "0,11..31,34..43,45..52,247..255,257..285"
    t = HELLO.replace("  dist 0..7 3", f"  litlen {spares} ?\n  dist 0..7 3")
    b = build(parse(t))
    assert not b.problems
    table = b.readback.blocks[0].litlen
    assert table.complete
    assert all(table.lengths[s] for s in range(286) if s in {0, 11, 31, 247, 285})


def test_without_spares_it_says_how_to_add_them():
    t = 'irriflate 3\nblock dynamic final\n  literal "abcab"\n  end\n'
    t, _ = apply(t, "", "set", ["b0.litlen['a']=0b0", "b0.litlen['b']=0b10",
                                "b0.litlen['c']=0b110", "b0.litlen[256]=0b11100"])
    msg = " ".join(p.message for p in build(parse(t)).problems)
    assert "leave 3/32 of the code space" in msg and "no ? symbols" in msg
    t, _ = apply(t, "", "set", ["b0.litlen[0..285]=?"])
    b = build(parse(t))
    assert not b.problems and zlib.decompress(b.data, -15) == b"abcab"
    table = b.readback.blocks[0].litlen
    # 256 is 11100, so 3/32 is left after it: three 5-bit codes above 256.
    assert [table.code_str(s) for s in (257, 258, 259)] == ["11101", "11110", "11111"]


def test_a_tight_spot_names_the_gap():
    # 'e' and 'n' pinned 3-bit codes one apart: the code between them goes
    # to a symbol numbered between them, and none is a spare.
    t = ('irriflate 3\nblock dynamic final\n  litlen 10 0b000\n  litlen 98 0b001\n'
         '  litlen 100 0b010\n  litlen 101 0b011\n  litlen 110 0b101\n  litlen 111 0b110\n'
         '  litlen 256 0b111\n  litlen 0..9,112..120 ?\n  literal "bdeno\\n"\n  end\n')
    msg = " ".join(p.message for p in build(parse(t)).problems)
    assert "between symbol 101's code and symbol 110's code" in msg
    assert "symbol numbered 102..109" in msg and "no ? symbol is there" in msg
    t = t.replace("0..9,112..120 ?", "0..9,102,112..120 ?")
    b = build(parse(t))
    assert not b.problems and b.readback.blocks[0].litlen.code_str(102) == "100"


def test_a_range_keeps_pins_and_one_symbol_overwrites():
    t, _ = apply(HELLO, "", "set", ["b0.litlen['a'..'z']=7"])
    assert "litlen 'e' 0b1101" in t or "litlen 101 0b1101" in t
    t, _ = apply(t, "", "set", ["b0.litlen['e']=4"])
    assert "0b1101" not in t
    with pytest.raises(EditError, match="every symbol in that range is pinned"):
        apply(HELLO, "", "set", ["b0.litlen['l'..'l',111]=?"])


def test_a_used_symbol_left_derived_keeps_every_question_mark():
    """Not every used symbol pinned: the exact solver, as before, and every
    `?` gets a code."""
    t = ("irriflate 3\nblock dynamic\n  litlen 's' 0b0100\n  litlen 'A'..'Z' ?\n"
         '  text "this is just a test"\n')
    b = build(parse(t))
    table = b.readback.blocks[0].litlen
    assert not b.problems and all(table.lengths[s] for s in range(65, 91))
    assert "litlen" not in b.blocks[0].spares


def test_bigger_tables_past_brute_force():
    """Pins from a random complete table with 7-bit codes, its other
    symbols the spares: one way is the table itself, so the solver finds
    one, with no more codes than it had."""
    rng = random.Random(3)
    for _ in range(200):
        M, n = 7, rng.randint(10, 40)
        table = _complete_table(n, M, rng)
        codes = HuffmanTable(tuple(table)).codes
        have = [s for s in range(n) if table[s]]
        pins = {s: format(codes[s][0], f"0{table[s]}b")
                for s in rng.sample(have, rng.randint(1, len(have) - 1))}
        spares = [s for s in range(n) if s not in pins]
        got = solve(n, {s: 0 for s in spares}, {}, pins, M)
        assert len(got) <= len(have) - len(pins)


@pytest.mark.asyncio
async def test_the_table_editor_says_which_spares_got_codes():
    t, _ = apply(HELLO, "", "set", ["b0.litlen[0..285]=?"])
    app = IrriflateApp(Session(t))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("f7")
        await pilot.pause()
        ed = app.screen
        assert isinstance(ed, TableEditor)
        mode = str(ed.query_one("#tables-budget").render())
        assert "spares: 78 of 274 got codes, the fewest" in mode, mode
        await pilot.press("a")                     # every symbol, not just the used
        await pilot.pause()
        row = ed.query_one(DataTable).get_row_at(ed.rows.index(200))
        assert "spare, not needed" in str(row[-1])
