"""Anchored length ops: hand-set ops pinned at a length entry, derived ops around them."""
import random
import zlib

import pytest

from irriflate.project import ParseError, build, parse
from irriflate.project.edit import apply
from irriflate.derive.zlibtrees import length_ops

TEXT = 'irriflate 3\nblock dynamic final\n  text "hello hello hello world, here be dragons everywhere"\n'


def with_ops(lines: str, text: str = TEXT) -> str:
    return text.replace("final\n", "final\n" + lines)


def problems(t):
    return [(p.severity, p.message) for p in build(parse(t)).problems]


def test_no_anchor_is_zlibs_own_encoding():
    b = build(parse(TEXT))
    bb = b.blocks[0]
    want = [(k, n) for k, n in length_ops(bb.litlen, bb.hlit - 1) +
            length_ops(bb.dist, bb.hdist - 1)]
    assert [(o.kind if not o.kind.startswith("zeros") else "zeros", o.n)
            for o in bb.ops] == want


def test_an_anchor_that_agrees_changes_the_ops_not_the_lengths():
    base = build(parse(TEXT)).blocks[0]
    t = with_ops("  @0 zeros 3\n")
    b = build(parse(t))
    assert b.problems == []
    assert b.blocks[0].litlen == base.litlen and b.blocks[0].dist == base.dist
    assert b.blocks[0].ops[0].n == 3 and b.blocks[0].ops[0].at == 0
    assert zlib.decompress(b.data, -15) == b"hello hello hello world, here be dragons everywhere"


def test_a_random_agreeing_anchor_always_decodes():
    rng = random.Random(9)
    words = ["hello", "world", "dragons", "zz", "abc", "xyzzy", "  ", "!!"]
    for _ in range(300):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(2, 30)))
        base = 'irriflate 3\nblock dynamic final\n  text "%s"\n' % text
        bb = build(parse(base)).blocks[0]
        want = bb.litlen + bb.dist
        e = rng.randrange(len(want))
        if want[e] == 0:
            run = 1
            while e + run < len(want) and want[e + run] == 0 and \
                    (e < bb.hlit) == (e + run < bb.hlit):
                run += 1
            if run < 3:
                continue
            op = f"zeros {rng.randint(3, min(run, 138))}"
        else:
            op = f"lens {want[e]}"
        t = with_ops(f"  @{e} {op}\n", base)
        b = build(parse(t))
        assert b.blocks[0].litlen + b.blocks[0].dist == want, (text, e, op)
        assert b.problems == [], (text, e, op, [str(p) for p in b.problems])
        assert zlib.decompress(b.data, -15) == text.encode()


def test_a_gap_that_carries_on_a_run_repeats_three_to_six():
    # Carried on from an equal length, send_tree may only repeat it 3..6
    # times (16's two extra bits); before, a run of 7 became "repeat 7".
    assert length_ops([8] * 7, 6, prevlen=8) == [("repeat", 6), ("lens", 8)]
    for n in range(1, 40):
        ops = length_ops([8] * n, n - 1, prevlen=8)
        assert all(3 <= c <= 6 for k, c in ops if k == "repeat"), (n, ops)
        made = []
        for k, c in ops:
            made += [c] if k == "lens" else [8] * c
        assert made == [8] * n, (n, ops)


def test_an_anchor_inside_a_long_run_builds():
    # trials/TRACKER.md T1.6: every symbol present makes long runs of equal
    # lengths; setting op 1 in the TUI's table editor crashed the build
    t = ('irriflate 3\nblock dynamic final\n  litlen 0..255 ?\n  litlen 256 15\n'
         '  litlen 257..285 ?\n  dist 0..29 ?\n  end\n')
    t2, _ = apply(t, "", "op", ["b0", "set", "1", "lens", "8*6"])
    b = build(parse(t2))
    assert b.problems == []
    assert zlib.decompress(b.data, -15) == b""


def test_an_anchor_that_disagrees_wins_and_says_so():
    # 'e' (101) has a code; a lens 0 anchored there takes it away.
    t = with_ops("  @101 lens 0\n")
    ps = problems(t)
    assert any(s == "odd" and "entry 101 (litlen 101): 0, not" in m for s, m in ps)
    assert any("no code" in m for _s, m in ps)                    # the 'e's can't be written
    assert build(parse(t)).blocks[0].litlen[101] == 0


def test_displaced_overflowing_and_lonely_repeat():
    ps = problems(with_ops("  @0 zeros 40\n  @10 lens 3\n"))
    assert any("pushed back to entry 40" in m for _s, m in ps)
    b = build(parse(TEXT)).blocks[0]
    end = b.hlit + b.hdist
    ps = problems(with_ops(f"  @{end - 1} zeros 10\n"))
    assert any(f"but hlit + hdist is {end}" in m for _s, m in ps)
    ps = problems(with_ops("  @0 repeat 3\n"))
    assert any("no length before it to repeat" in m for _s, m in ps)


def test_several_anchors_and_a_multi_value_lens():
    # litlen[32] (the space) is 4 under zlib's parse ("hello h" then 11,6:
    # zlib never copies from the first byte, E3.7); 3 under the one before
    t = with_ops("  @0 zeros 3\n  @3 zeros 29\n  @32 lens 4\n")
    b = build(parse(t))
    assert b.problems == [] and [o.at for o in b.blocks[0].ops if o.at is not None] == [0, 3, 32]
    t = with_ops("  @97 lens 0 0 0\n")
    assert [o.at for o in parse(t).blocks[0].ops] == [97, 98, 99]


@pytest.mark.parametrize("lines, why", [
    ("  lens 3\n  @5 lens 3\n", "all hand-set"),
    ("  @5 lens 3\n  lens 3\n", "anchored ops"),
    ("  @5\n", "usage"),
    ("  @5 hello\n", "usage"),
    ("  @999 lens 3\n", "doesn't fit"),
])
def test_parse_refusals(lines, why):
    with pytest.raises(ParseError, match=why):
        parse(with_ops(lines))


def test_freeze_writes_every_op_without_anchors():
    t = with_ops("  @0 zeros 3\n")
    t2, _ = apply(t, "", "freeze", ["b0.ops"])
    p = parse(t2)
    assert p.blocks[0].ops_set and all(o.at is None for o in p.blocks[0].ops)
    assert build(p).data == build(parse(t)).data


def test_release_all_anchors():
    t = with_ops("  @0 zeros 3\n  @32 lens 3\n")
    t2, _ = apply(t, "", "release", ["b0.ops"])
    assert t2 == TEXT
