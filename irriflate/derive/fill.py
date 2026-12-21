"""Fill: lengths for some symbols that use up exactly the code space left.

The table editor's `fill` command: some lengths are hand-set, and the rest
(the derived symbols that are actually used) should take whatever code space
the hand-set ones leave, no more and no less, as cheaply as possible.

Space is counted in units of 2**-L, so a whole table is 2**L units, and the
space left is a sum of free slots: one at depth d for every bit of the space
that's set (3/4 of a table is a slot at depth 1 and one at depth 2).

Solved exactly by dynamic programming down the tree, one depth at a time.
At depth d there are `a` open slots and `i` symbols placed so far (the most
frequent first: an optimal code never gives a more frequent symbol a longer
code). Some k of the open slots become leaves for the next k symbols; the rest
split into two slots each at depth d+1, joined by depth d+1's free slot if the
space has one. Cost is counted as each depth adding the frequency of every
symbol not yet placed, which totals frequency times length.

(An earlier version used package-merge. That's exact for a whole table, but
for an arbitrary amount of space its cheapest coin set can skip levels for a
symbol, which isn't a length at all.)
"""
from __future__ import annotations

from ..core.words import nof


class FillError(Exception):
    pass


_MEMO: dict[tuple, dict[int, int] | str] = {}
_MEMO_SIZE = 64


def fill_lengths(freqs: dict[int, int], space: int, max_bits: int = 15) -> dict[int, int]:
    """Lengths for `freqs` (symbol -> frequency) using exactly `space` units.

    Raises FillError when no exact fit exists: no space left, fewer symbols
    than the space needs (one symbol can't fill 3/4), or more symbols than
    fit even at max_bits.

    Remembered: a whole table of `?` takes the solver a second or two, and
    every edit rebuilds, mostly with the same table.
    """
    key = (tuple(sorted(freqs.items())), space, max_bits)
    hit = _MEMO.get(key)
    if hit is None:
        try:
            hit = _fill_lengths(freqs, space, max_bits)
        except FillError as e:
            hit = str(e)
        if len(_MEMO) >= _MEMO_SIZE:
            _MEMO.pop(next(iter(_MEMO)))
        _MEMO[key] = hit
    if isinstance(hit, str):
        raise FillError(hit)
    return dict(hit)


def _fill_lengths(freqs: dict[int, int], space: int, max_bits: int) -> dict[int, int]:
    L = max_bits
    full = 1 << L
    syms = sorted(freqs, key=lambda s: (-freqs[s], s))
    n = len(syms)
    if n == 0:
        raise FillError("no symbols to fill with")
    if space <= 0:
        raise FillError("no code space left: the hand-set lengths already use all of it")
    if space > full:
        raise FillError("more space than a whole table")
    if n > space:
        verb = "doesn't" if n == 1 else "don't"     # requires-python 3.10: no \ in {}
        raise FillError(f"{nof(n, 'symbol')} {verb} fit in what's left, even at "
                        f"{nof(L, 'bit')}")
    if n < bin(space).count("1"):
        raise FillError(f"{nof(n, 'symbol')} can't fill exactly what's left "
                        f"({space}/{full}); that needs at least {bin(space).count('1')}")

    f = [max(freqs[s], 0) for s in syms]
    suffix = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix[i] = suffix[i + 1] + f[i]

    def slot(d: int) -> int:
        return (space >> (L - d)) & 1

    # layer[(i, a)] = (cost so far, back-pointer) at the start of a depth
    # Open slots at depth 1. A whole table is one slot at depth 0, so two here.
    layer: dict[tuple[int, int], tuple[int, tuple | None]] = {(0, space >> (L - 1)): (0, None)}
    history = []
    best = None
    for d in range(1, L + 1):
        history.append(layer)
        nxt: dict[tuple[int, int], tuple[int, tuple | None]] = {}
        rest_empty = space % (1 << (L - d)) == 0        # no free slots deeper
        s = slot(d + 1) if d < L else 0
        for (i, a), (cost, _) in layer.items():
            cost += suffix[i]
            rest = n - i
            if a == rest:                 # every symbol left a leaf here: done
                if rest_empty and (best is None or cost < best[0]):
                    best = (cost, d, i, a, rest)
            if d == L:
                continue
            # k leaves here, the a - k other slots split: every open slot at
            # the next depth needs a symbol, 2(a - k) + s <= rest - k, so
            # k >= 2a + s - rest (H4.6: the loop tried every k from 0, two
            # to three seconds a solve for a whole `?` table).
            for k in range(max(0, 2 * a + s - rest), min(a, rest - 1) + 1):
                key = (i + k, 2 * (a - k) + s)
                old = nxt.get(key)
                if old is None or cost < old[0]:
                    nxt[key] = (cost, (i, a, k))
        layer = nxt
        if not layer:
            break
    if best is None:
        raise FillError(f"no exact fit for {nof(n, 'symbol')} in {space}/{full}")

    # Walk the back-pointers to recover how many leaves each depth took.
    _, d, i, a, k = best
    counts = {d: k}
    while d > 1:
        _, back = history[d - 1][(i, a)]
        i, a, k = back
        d -= 1
        counts[d] = k
    lengths, pos = {}, 0
    for depth in sorted(counts):
        for _ in range(counts[depth]):
            lengths[syms[pos]] = depth
            pos += 1
    assert pos == n and sum(full >> l for l in lengths.values()) == space
    return lengths
