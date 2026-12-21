"""Pinned codes: give a symbol an exact code, and solve the table around it.

Canonical Huffman hands out codes in (length, symbol) order, counting up from
all zeros. So a code is a position in the code space: giving 'e' the 6-bit
code 111010 (58 of 64) says that exactly 58/64 of the space belongs to the
symbols canonically before 'e' (every shorter code, and the 6-bit ones
numbered below it), and the symbols after it fill what's left.

A pin therefore cuts the code space into regions, one before each pin and one
after the last. Each region is a fill problem of its own: a known amount of
space, and lengths limited to the range between its two pins. The solver
decides which derived symbols go in which region (most frequent first, since
earlier regions have shorter codes), fills each region exactly with
`fill_range`, and checks the pinned codes really come out. Lengths that
already hand-set stay put in whichever region the canonical order puts them.

Space is counted in units of 2**-max_bits throughout.
"""
from __future__ import annotations

from ..core.huffman import HuffmanTable
from ..core.words import nof


class PinError(Exception):
    """The pins can't all be met. `suggestions` holds codes that would work
    for the last pin, if any were found."""

    def __init__(self, message: str, suggestions: list[str] | None = None):
        super().__init__(message)
        self.suggestions = suggestions or []


def fill_range(freqs: list[int], space: int, lo: int, hi: int, max_bits: int
               ) -> tuple[int, list[int]] | None:
    """Lengths in lo..hi for symbols (most frequent first) that use exactly
    `space` units. Returns (cost, lengths in the same order) or None.

    The same dynamic program as fill.fill_lengths, started at depth `lo`: the
    space is so many open slots at depth lo, plus one more slot at each deeper
    depth whose bit is set.
    """
    n = len(freqs)
    if n == 0:
        return (0, []) if space == 0 else None
    if space <= 0 or space % (1 << (max_bits - hi)):
        return None
    suffix = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix[i] = suffix[i + 1] + freqs[i]

    def slot(d: int) -> int:
        return (space >> (max_bits - d)) & 1

    layer = {(0, space >> (max_bits - lo)): (0, None)}
    history = []
    best = None
    for d in range(lo, hi + 1):
        history.append(layer)
        nxt = {}
        rest_empty = space % (1 << (max_bits - d)) == 0
        for (i, a), (cost, _) in layer.items():
            cost += suffix[i]
            for k in range(0, min(a, n - i) + 1):
                j, left = i + k, a - k
                if j == n:
                    if left == 0 and rest_empty and (best is None or cost < best[0]):
                        best = (cost, d, i, a, k)
                    continue
                if d == hi:
                    continue
                na = 2 * left + slot(d + 1)
                if na > n - j:
                    continue
                key = (j, na)
                if key not in nxt or cost < nxt[key][0]:
                    nxt[key] = (cost, (i, a, k))
        layer = nxt
        if not layer:
            break
    if best is None:
        return None
    cost, d, i, a, k = best
    counts = {d: k}
    while d > lo:
        _, back = history[d - lo][(i, a)]
        i, a, k = back
        d -= 1
        counts[d] = k
    lengths = []
    for depth in sorted(counts):
        lengths += [depth] * counts[depth]
    # The DP's cost counts from depth lo; the real cost counts every bit.
    return cost + (lo - 1) * suffix[0], lengths


def solve(n_syms: int, freqs: dict[int, int], fixed: dict[int, int],
          pins: dict[int, str], max_bits: int = 15, budget: int = 3_000_000) -> dict[int, int]:
    """Lengths for every symbol in `freqs` (the derived ones that are used)
    so the table is complete and every pinned symbol gets its exact code.

    fixed: hand-set lengths. pins: symbol -> code as a bit string.

    Exact, by dynamic programming down the tree, as fill does, with one twist.
    At a pin's depth L, the open slots say how much space the shorter codes
    took, so the pin's code value says exactly how many depth-L leaves must
    be numbered below the pinned symbol. To count those, the derived symbols
    are split into classes by where their numbers fall between the pinned
    symbols. Within a class, more frequent symbols never get longer codes
    (swapping two would change nothing a pin can see), so each class is
    taken in frequency order and the DP only chooses how many of each class
    become leaves at each depth.

    When every symbol it places has frequency 0 (the table's `?` symbols, and
    no token uses them), there is nothing to minimize, and `solve_spares`
    gives codes to the fewest of them instead (P2, 2026-12-07).

    Raises PinError.
    """
    M = max_bits
    pin_list = sorted((len(c), s, int(c, 2)) for s, c in pins.items())
    for L, s, c in pin_list:
        if not 1 <= L <= M:
            raise PinError(f"symbol {s}: a code is 1 to {M} bits, not {L}")
    spans = [(c << (M - L), (c + 1) << (M - L), L, s) for L, s, c in pin_list]
    for (a0, a1, la, sa), (b0, b1, lb, sb) in zip(spans, spans[1:]):
        if b0 < a1:
            raise PinError(
                f"pins clash: canonical order puts symbol {sa} ({nof(la, 'bit')}) before symbol "
                f"{sb} ({nof(lb, 'bit')}), so {sb}'s code must come after {sa}'s")
    if pins and not any(freqs.values()):
        return solve_spares(n_syms, freqs, fixed, pins, M)

    cuts = sorted(pins)                         # class j: numbers between cuts j-1 and j
    def klass(sym: int) -> int:
        return sum(1 for p in cuts if p < sym)
    C = len(cuts) + 1
    classes: list[list[int]] = [[] for _ in range(C)]
    for sym in sorted(freqs, key=lambda x: (-freqs[x], x)):
        classes[klass(sym)].append(sym)
    f = [[max(freqs[x], 0) for x in cl] for cl in classes]
    suffix = []
    for fl in f:
        sfx = [0] * (len(fl) + 1)
        for i in range(len(fl) - 1, -1, -1):
            sfx[i] = sfx[i + 1] + fl[i]
        suffix.append(sfx)
    sizes = [len(cl) for cl in classes]

    # Leaves that are already decided, by depth: hand-set lengths and pins.
    fixed_at = [0] * (M + 2)
    for sym, l in fixed.items():
        if l:
            if not 1 <= l <= M:
                raise PinError(f"hand-set symbol {sym} has length {l}")
            fixed_at[l] += 1
    for L, sym, c in pin_list:
        fixed_at[L] += 1
    fixed_deeper = [sum(fixed_at[d + 1:]) for d in range(M + 2)]

    # At a pin's depth: what must hold. Leaves at that depth numbered below
    # the pin = code value - space the shorter codes used.
    def below_fixed(L: int, sym: int) -> int:
        n = sum(1 for t, l in fixed.items() if l == L and t < sym)
        return n + sum(1 for l2, s2, _ in pin_list if l2 == L and s2 < sym)
    checks = {}
    for L, sym, c in pin_list:
        checks.setdefault(L, []).append((sym, c, below_fixed(L, sym), klass(sym)))

    from itertools import product

    total_free = sum(sizes)
    start = (tuple([0] * C), 2)
    layer: dict = {start: (0, None)}
    history = []
    best = None
    work = 0
    for d in range(1, M + 1):
        history.append(layer)
        nxt: dict = {}
        for (idx, a), (cost, _) in layer.items():
            cost += sum(suffix[j][idx[j]] for j in range(C))
            avail = a - fixed_at[d]
            if avail < 0:
                continue
            ranges = [range(0, min(avail, sizes[j] - idx[j]) + 1) for j in range(C)]
            for ks in product(*ranges):
                work += 1
                if work > budget:
                    raise PinError("this table is too big to solve exactly around a pin "
                                   "(too many derived symbols); hand-set some lengths first")
                k = sum(ks)
                if k > avail:
                    continue
                if d in checks:
                    ok = True
                    for sym, c, fixed_below, cj in checks[d]:
                        # Classes 0..cj hold the derived symbols numbered below
                        # this pin (class cj sits just under it).
                        below = fixed_below + sum(ks[j] for j in range(cj + 1))
                        if (1 << d) - a + below != c:
                            ok = False
                            break
                    if not ok:
                        continue
                left = avail - k
                nidx = tuple(idx[j] + ks[j] for j in range(C))
                remaining = total_free - sum(nidx)
                if remaining == 0 and fixed_deeper[d] == 0:
                    if left == 0 and (best is None or cost < best[0]):
                        best = (cost, d, idx, a, ks)
                    continue
                if d == M:
                    continue
                na = 2 * left
                if na == 0 or na > remaining + fixed_deeper[d]:
                    continue
                key = (nidx, na)
                if key not in nxt or cost < nxt[key][0]:
                    nxt[key] = (cost, (idx, a, ks))
        layer = nxt
        if not layer:
            break
    if best is None:
        raise PinError(_why(pin_list, M, total_free + sum(1 for l in fixed.values() if l)))
    _, d, idx, a, ks = best
    picks = {d: ks}
    while d > 1:
        _, back = history[d - 1][(idx, a)]
        idx, a, ks = back
        d -= 1
        picks[d] = ks
    lengths: dict[int, int] = {}
    pos = [0] * C
    for depth in sorted(picks):
        for j, k in enumerate(picks[depth]):
            for sym in classes[j][pos[j]:pos[j] + k]:
                lengths[sym] = depth
            pos[j] += k
    if not _codes_ok(n_syms, list(lengths), list(lengths.values()), fixed, pins):
        raise PinError("internal error: the solved lengths don't give the pinned codes")
    return lengths


def solve_spares(n_syms: int, spares, fixed: dict[int, int], pins: dict[int, str],
                 max_bits: int = 15) -> dict[int, int]:
    """Every symbol the data uses is pinned or hand-set, and the symbols left
    to place (`spares`: the table's `?` symbols) are used by no token. Nothing
    to minimize, only space to fill: codes for the fewest spares that complete
    the table with every pin exact, the rest none. Lengths for the spares that
    get a code. Exact: PinError means no choice of spares does it.

    Canonical order is by (length, symbol), and only pins have fixed places,
    so the pins cut the code space into gaps: one before each pin, one after
    the last. A gap's size is fixed (where its pin starts, less where the pin
    before it ends and the hand-set codes canonically between them), and
    codes whose (length, symbol) fall between its two pins fill it: lengths
    from the first pin's to the second's; at the first pin's length only
    symbols above it, at the second's only symbols below it; between, any.
    The fewest codes for a gap: as many of its shortest length as fit, then
    one per set bit of what's left. The only choice that matters is how many
    of the shortest when they sit at the first pin's length (so above its
    symbol): each one fewer is two of the next length, open to any symbol (or
    to those below the second pin), one code more. Those counts are capped by
    the spares above each pin (nested limits, so taking each gap's largest in
    turn is best for every prefix of the turn: the gaps whose trade-off lands
    below their second pin go first, lowest such pin first). Then a code per
    spare, each symbol in turn to the open code with the tightest range
    (Glover's rule: it matches every code whenever any assignment can).
    """
    import heapq
    M = max_bits
    full = 1 << M
    top = n_syms - 1

    def unit(L: int) -> int:
        return 1 << (M - L)

    pool = sorted(s for s in spares if 0 <= s < n_syms)
    pin_list = sorted((len(c), s, int(c, 2)) for s, c in pins.items())
    hand = [(l, s) for s, l in fixed.items() if l]
    for l, s in hand:
        if not 1 <= l <= M:
            raise PinError(f"hand-set symbol {s} has length {l}")

    # The gaps in canonical order, bounded by (length, symbol) keys; the
    # first gap's low key and the last one's high key are outside every code.
    gaps = []
    lo, end = (0, -1), 0
    for L, s, c in pin_list + [(M + 1, n_syms, None)]:
        hi = (L, s)
        start = full if c is None else c << (M - L)
        inside = sum(unit(l) for l, t in hand if lo < (l, t) < hi)
        gaps.append((lo, hi, start - end - inside))
        if c is not None:
            lo, end = hi, start + unit(L)

    def where(g: int) -> str:
        (La, sa), (Lb, sb), _ = gaps[g]
        a = "the start" if La == 0 else f"symbol {sa}'s code"
        b = "the end of the code space" if Lb > M else f"symbol {sb}'s code"
        return f"between {a} and {b}"

    slots: list[tuple[int, int, int, int]] = []        # (low symbol, high symbol, length, gap)
    trades = []                                        # (gap, most at its low length, the trade's range)
    for g, ((La, sa), (Lb, sb), space) in enumerate(gaps):
        if space < 0:
            raise PinError(f"the hand-set lengths canonically {where(g)} take {_part(-space, full)} "
                           "more of the code space than there is between them")
        if not space:
            continue
        first, last = max(La, 1), min(Lb, M)

        def span(l: int) -> tuple[int, int]:
            return (sa + 1 if l == La else 0, sb - 1 if l == Lb else top)
        rem = space
        for l in range(first, last + 1):
            k, rem = rem // unit(l), rem % unit(l)
            if l == La and l < last and k:
                trades.append((g, k, span(l + 1)))
            else:
                slots += [(*span(l), l, g)] * k
    # Per proper suffix of the symbols (x..top, x > 0), how many more codes
    # it can feed: its spares, less the codes that can only take one of them.
    slack = [0] * (n_syms + 2)
    for s in pool:
        slack[s] += 1
    for x in range(n_syms - 1, -1, -1):
        slack[x] += slack[x + 1]
    for a, _, _, _ in slots:
        for x in range(1, a + 1):
            slack[x] -= 1
    # Each trade-off gap in turn takes as many at its low length as the
    # suffixes it sits in can still feed.
    order = sorted(trades, key=lambda t: (t[2][1] == top, t[2][1], t[0]))
    for g, most, after in order:
        (La, sa), _, _ = gaps[g]
        take = max(0, min([most] + slack[1:sa + 2]))
        for x in range(1, sa + 2):
            slack[x] -= take
        slots += [(sa + 1, top, La, g)] * take
        slots += [(*after, La + 1, g)] * (2 * (most - take))
    if slots and not pool:
        left = sum(space for _, _, space in gaps)
        raise PinError(f"the pins and hand-set lengths leave {_part(left, full)} of the code space, and "
                       "this table has no ? symbols to fill it: set symbols to ? (a range of "
                       "them keeps the pinned codes in it), and the fewest get codes")
    if len(slots) > len(pool):
        raise PinError(f"the space the pins leave needs at least {nof(len(slots), 'more code')} "
                       f"with these ? symbols, and there {'is' if len(pool) == 1 else 'are'} "
                       f"{len(pool)}: set more symbols to ? (a range of them keeps the pinned "
                       "codes in it)")
    # Glover: each spare, lowest first, to the open code whose range ends first.
    slots.sort()
    got: dict[int, int] = {}
    heap: list = []
    j = 0

    def stuck(a: int, b: int, l: int, g: int) -> PinError:
        have = sum(1 for s in pool if a <= s <= b)
        there = (f"the {nof(have, '? symbol')} there {'is' if have == 1 else 'are'} all taken"
                 if have else "no ? symbol is there")
        return PinError(f"the code space {where(g)} needs a {l}-bit code for a symbol numbered "
                        f"{a}..{b}, and {there}: add ? symbols in that range")
    for s in pool:
        while j < len(slots) and slots[j][0] <= s:
            a, b, l, g = slots[j]
            heapq.heappush(heap, (b, l, a, g))
            j += 1
        if heap and heap[0][0] < s:
            b, l, a, g = heap[0]
            raise stuck(a, b, l, g)
        if heap:
            b, l, a, g = heapq.heappop(heap)
            got[s] = l
    if heap or j < len(slots):
        b, l, a, g = heap[0] if heap else (slots[j][1], slots[j][2], slots[j][0], slots[j][3])
        raise stuck(a, b, l, g)
    table = [0] * n_syms
    for s, l in list(fixed.items()) + list(got.items()):
        table[s] = l
    for s, c in pins.items():
        table[s] = len(c)
    if sum(unit(l) for l in table if l) != full or not _codes_ok(
            n_syms, list(got), list(got.values()), fixed, pins):
        raise PinError("internal error: the spares' lengths don't give the pinned codes")
    return got


def _part(n: int, full: int) -> str:
    """n/full in lowest terms: 3/32, not 3072/32768."""
    from math import gcd
    g = gcd(n, full) or 1
    return f"{n // g}/{full // g}"


def _why(pin_list, M: int, others: int) -> str:
    """Why the pins can't be met, as concretely as can be said cheaply.

    Every code canonically after a pin is at least as long as the pin's, so
    it takes at most 1/2**L of the space: the space after the last pin needs
    at least that many symbols. The space before the first pin needs at
    least one symbol per set bit of its size.
    """
    L, s, c = pin_list[-1]
    after = (1 << L) - c - 1
    if after > others:
        return (f"a {L}-bit code at {format(c, f'0{L}b')} leaves {after}/{1 << L} of the "
                f"code space after it, and every code after it is at least {L} bits, so "
                f"that space needs at least {after} more symbols; this table has {others}. "
                f"Add symbols (a ? length lets the solver choose theirs), or pin a later "
                f"code: long codes go at the end of the code space unless the table is big")
    L0, s0, c0 = pin_list[0]
    need = bin(c0).count("1")
    if c0 and need > others:
        return (f"the {c0}/{1 << L0} of the code space before {format(c0, f'0{L0}b')} needs at "
                f"least {nof(need, 'symbol')} to fill it; this table has {others}. Add symbols (a ? "
                f"length lets the solver choose theirs)")
    return ("no way to fill the rest of the table around "
            + ", ".join(f"symbol {s} = {format(c, f'0{L}b')}" for L, s, c in pin_list)
            + " with the symbols this table uses")


def _codes_ok(n_syms: int, order: list[int], lengths: list[int], fixed: dict[int, int],
              pins: dict[int, str]) -> bool:
    table = [0] * n_syms
    for s, l in fixed.items():
        table[s] = l
    for s, c in pins.items():
        table[s] = len(c)
    for s, l in zip(order, lengths):
        table[s] = l
    codes = HuffmanTable(tuple(table)).codes
    return all(s in codes and format(codes[s][0], f"0{len(c)}b") == c for s, c in pins.items())


def suggest(n_syms: int, freqs: dict[int, int], fixed: dict[int, int], pins: dict[int, str],
            sym: int, max_bits: int = 15, want: int = 4, seconds: float = 2.0) -> list[str]:
    """Codes of the same length for `sym` that would work, nearest first.

    Each try is a full solve, so this stops after `seconds`, with what it has.
    """
    import time
    L = len(pins[sym])
    c0 = int(pins[sym], 2)
    found: list[str] = []
    stop = time.monotonic() + seconds
    for delta in range(1, 1 << L):
        for c in (c0 - delta, c0 + delta):
            if not 0 <= c < (1 << L):
                continue
            trial = dict(pins)
            trial[sym] = format(c, f"0{L}b")
            try:
                solve(n_syms, freqs, fixed, trial, max_bits, budget=300_000)
            except PinError:
                pass
            else:
                found.append(trial[sym])
                if len(found) >= want:
                    return found
            if time.monotonic() > stop:
                return found
    return found
