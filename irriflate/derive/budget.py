"""The code-space budget of a Huffman table, said plainly.

Legacy irriflate showed a running subscription count while you typed lengths,
and it confused novices and sometimes experts. A Kraft fraction is exact but
says nothing about what to do. This says three things instead:

- the state, and the one zlib exception (a lone 1-bit code is fine),
- what's actually free, as slots ("one 3-bit slot, one 5-bit slot"), or where
  an oversubscribed table runs out ("the 1- and 2-bit codes already need 5/4
  of the space") and which codes collide,
- a bar: the whole code space left to right in canonical order, each symbol as
  wide as its share. Canonical codes are handed out in (length, symbol) order
  from code 0 up, so the bar *is* the code values: the left edge is all
  zeros, the right edge all ones.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core.huffman import HuffmanTable
from ..core.words import char_word


@dataclass
class Budget:
    lengths: list[int]
    max_bits: int                   # the table's limit: 15, or 7 for the code-length code
    used: int                       # in units of 2**-max_bits
    full: int
    n_codes: int
    state: str                      # 'empty' | 'complete' | 'incomplete' | 'oversubscribed'
    lone: bool = False              # a single 1-bit code: incomplete, but zlib takes it
                                    # (a literal/length or distance code; E5.4)
    alphabet: str = ""              # 'litlen', 'dist', 'clc', or '' (any code)
    free_slots: list[int] = field(default_factory=list)   # lengths of the free slots
    over_at: int | None = None      # first length whose codes overflow the space
    wrapped: list[int] = field(default_factory=list)      # symbols whose codes collide

    @property
    def fraction(self) -> str:
        """used/total, reduced to the table's longest code (3/4, 449/512)."""
        longest = max((l for l in self.lengths if l), default=0)
        if not longest:
            return f"0/1"
        shift = self.max_bits - longest
        return f"{self.used >> shift}/{self.full >> shift}"

    def lines(self) -> list[str]:
        """What the budget means, in a sentence or two."""
        if self.state == "empty":
            return ["no codes at all"]
        if self.state == "complete":
            return [f"complete: {self.n_codes} codes use exactly all of the code space"]
        if self.state == "incomplete":
            slots = _slot_text(self.free_slots)
            out = [f"incomplete: {self.fraction} used; free: {slots}"]
            if self.lone:
                out.append(self._lone_words())
            else:
                out.append("zlib rejects incomplete tables; fill gives the free space "
                           "to the derived symbols")
            return out
        out = [f"oversubscribed: the codes need {self.fraction} of the code space"]
        if self.over_at is not None:
            bits = "bit" if self.over_at == 1 else "bits"
            out.append(f"it runs out at length {self.over_at}: the codes up to "
                       f"{self.over_at} {bits} already need more than all of it")
        if self.wrapped:
            shown = ", ".join(str(s) for s in self.wrapped[:8])
            more = f" and {len(self.wrapped) - 8} more" if len(self.wrapped) > 8 else ""
            out.append(f"codes that collide with others: {shown}{more}")
        return out


    def _lone_words(self) -> str:
        """zlib's one exception, said only where it holds (E5.4: ctrl+u said
        "zlib accepts it" of a lone code-length code and of a lone literal,
        both of which zlib stops at)."""
        if self.alphabet == "clc":
            return ("a single 1-bit code: incomplete, and zlib rejects it here (the "
                    "code-length code has to be complete)")
        sym = next(s for s, l in enumerate(self.lengths) if l)
        if self.alphabet == "litlen" and sym != 256:
            what = f"literal {char_word(sym)}" if sym < 256 else f"length symbol {sym}"
            return (f"a single 1-bit code, for {what}, not end-of-block: the block can't "
                    "end, so zlib stops at the header (missing end-of-block)")
        return "a single 1-bit code: incomplete, and zlib accepts it"


def _slot_text(slots: list[int]) -> str:
    counts: dict[int, int] = {}
    for l in slots:
        counts[l] = counts.get(l, 0) + 1
    parts = [f"{'one' if n == 1 else n} {l}-bit slot{'s' if n > 1 else ''}"
             for l, n in sorted(counts.items())]
    return ", ".join(parts) or "nothing"


def analyze(lengths: list[int], max_bits: int = 15, alphabet: str = "") -> Budget:
    """`alphabet`: 'litlen', 'dist' or 'clc' says which of zlib's rules for a
    lone 1-bit code holds; '' words it as for any code."""
    lengths = list(lengths)
    full = 1 << max_bits
    used_l = [l for l in lengths if l]
    used = sum(full >> l for l in used_l)
    n = len(used_l)
    if not n:
        return Budget(lengths, max_bits, 0, full, 0, "empty")
    if used == full:
        state = "complete"
    elif used < full:
        state = "incomplete"
    else:
        state = "oversubscribed"
    b = Budget(lengths, max_bits, used, full, n, state, alphabet=alphabet)
    if state == "incomplete":
        b.lone = n == 1 and used_l[0] == 1
        left = full - used
        b.free_slots = [max_bits - k for k in range(max_bits, -1, -1) if left >> k & 1]
        b.free_slots.sort()
    elif state == "oversubscribed":
        total = 0
        for L in range(1, max_bits + 1):
            total += used_l.count(L) * (full >> L)
            if total > full:
                b.over_at = L
                break
        if max(used_l) <= 15:
            b.wrapped = list(HuffmanTable(tuple(lengths)).wrapped)
    return b


@dataclass
class Cell:
    char: str
    kind: str          # 'one' (a single symbol), 'part' (one symbol, partly free),
                       # 'many' (several codes in one cell), 'free', 'over'
    syms: tuple[int, ...] = ()


def bar(lengths: list[int], width: int, max_bits: int = 15, label=None) -> list[Cell]:
    """The code space as `width` cells, plus overflow cells past the end.

    `label(sym)` is the one character a symbol is drawn with when it has a
    cell to itself.
    """
    label = label or (lambda s: "•")
    full = 1 << max_bits
    order = sorted((l, s) for s, l in enumerate(lengths) if l)
    spans = []
    at = 0
    for l, s in order:
        size = full >> l
        spans.append((at, at + size, s))
        at += size
    end = at
    cells_total = width
    if end > full:
        cells_total = width + min(width, -(-(end - full) * width // full))
    cells = []
    j = 0
    for i in range(cells_total):
        lo = i * full // width
        hi = (i + 1) * full // width
        while j < len(spans) and spans[j][1] <= lo:
            j += 1
        here = []
        covered = 0
        k = j
        while k < len(spans) and spans[k][0] < hi:
            a, b_, s = spans[k]
            here.append(s)
            covered += min(b_, hi) - max(a, lo)
            k += 1
        over = lo >= full
        if not here:
            cells.append(Cell("░", "over" if over else "free"))
        elif len(here) == 1:
            kind = "over" if over else ("one" if covered >= hi - lo else "part")
            cells.append(Cell(label(here[0]), kind, (here[0],)))
        else:
            cells.append(Cell("▒", "over" if over else "many", tuple(here)))
    return cells
