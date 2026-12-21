"""Huffman statistics for one block: what its codes cost, and why each code
is as long as it is. The numbers behind the statistics screen (ctrl+u).

After ToeKnife's table statistics, turned from forensics (does this table
fit its block?) to teaching (why is the table what it is?):

- what the block costs in bits as each block type, for the same tokens:
  stored, fixed, and dynamic with zlib's tables; a dynamic block's header
  (its tables) apart from its data. Short input costs less in a fixed block
  because a dynamic block's tables cost more than they save.
- for each code the block uses (literal/length, distance, the code-length
  code that sends the other two): every symbol's count, its share of the
  uses, the bits that share is worth (-log2 of it: the ideal length, if a
  code could be a fraction of a bit), the whole-bit length the code gave
  it, and the code itself. The average beside the entropy, the least any
  code can average for these counts.
- the code space by length: an n-bit code takes 1/2**n of it, a complete
  code takes all of it, and each length's codes count up from where the
  shorter ones stopped (canonical codes), which is why DEFLATE sends only
  the lengths.

Counts and lengths are the build's, as the table editor (f7) shows them: the
tokens as written and the tables they're coded with. The block's own bits
are where the build put them. Nothing here decodes or changes anything.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..core.huffman import HuffmanTable
from ..core.tables import (DISTANCE_BASE, DISTANCE_EXTRA, END_OF_BLOCK, FIXED_DIST_LENGTHS,
                           FIXED_LITLEN_LENGTHS, LENGTH_BASE, LENGTH_EXTRA,
                           distance_reading, length_reading)
from ..core.words import char_word
from ..derive.budget import Budget, analyze
from ..derive.zlibtrees import build_lengths, clc_lengths, length_ops, op_symbol
from .assemble import Build, _op_code, distance_code, length_code

MAX_STORED = 65535              # a stored block's LEN; zlib starts another past it
CLC_EXTRA = {16: 2, 17: 3, 18: 7}


# ---- names -------------------------------------------------------------------

def litlen_name(s: int) -> str:
    if s < 256:
        return char_word(s)
    if s == END_OF_BLOCK:
        return "end of block"
    i = s - 257
    if i < len(LENGTH_BASE):
        base, nx = LENGTH_BASE[i], LENGTH_EXTRA[i]
        return f"length {base}" + (f"-{base + (1 << nx) - 1}" if nx else "")
    # No meaning in RFC 1951: what irriflate reads it as, libdeflate's (P15).
    return f"{s}: length 258"


def dist_name(s: int) -> str:
    if s < len(DISTANCE_BASE):
        base, nx = DISTANCE_BASE[s], DISTANCE_EXTRA[s]
        return f"distance {base}" + (f"-{base + (1 << nx) - 1}" if nx else "")
    return f"{s}: 24577-32768"


def clc_name(s: int) -> str:
    return {16: "repeat last ×3-6", 17: "zeros ×3-10", 18: "zeros ×11-138"}.get(
        s, f"code length {s}")


def short_name(key: str, s: int) -> str:
    """A name for a list of codes: 'e', end, len 11-12, dist 5-6, rep, z3-10."""
    if key in ("litlen", "bytes"):
        if s < 256:
            return char_word(s)
        if s == END_OF_BLOCK:
            return "end"
        return litlen_name(s).replace("length ", "len ")
    if key == "dist":
        return dist_name(s).replace("distance ", "dist ")
    return {16: "rep", 17: "z3-10", 18: "z11-138"}.get(s, f"cl {s}")


NAMES = {"litlen": litlen_name, "bytes": char_word, "dist": dist_name, "clc": clc_name}


def extra_bits(key: str, s: int) -> int:
    """Raw bits that follow the symbol's code each time it's used: a length's
    or a distance's place in its range, a repeat's count."""
    # 286, 287 and distance 30, 31 as a token sends them (P15): libdeflate's
    # reading, 285's no extra bits and 29's 13.
    if key == "litlen":
        return length_reading(s)[1] if 257 <= s < 288 else 0
    if key == "dist":
        return distance_reading(s)[1] if s < 32 else 0
    if key == "clc":
        return CLC_EXTRA.get(s, 0)
    return 0


# ---- one code ------------------------------------------------------------------

@dataclass
class Row:
    sym: int
    name: str
    count: int                  # uses in the block
    bits: int                   # its code's length (0: it has no code)
    code: str                   # the code as sent, first bit first ("" without one)
    extra: int                  # raw bits after the code, each use
    share: float                # count / every use of this code in the block
    ideal: float | None         # -log2(share); None when it isn't used

    @property
    def space(self) -> float:
        """The share of the code space its code takes: 1/2**bits."""
        return 2.0 ** -self.bits if self.bits else 0.0


@dataclass
class Alphabet:
    key: str                    # 'litlen' | 'dist' | 'clc' | 'bytes' (a stored block's)
    title: str
    lengths: list[int]
    max_bits: int
    rows: list[Row]             # used or given a code (fixed: used), most used first
    total: int                  # uses of this code in the block
    budget: Budget
    entropy: float              # bits a use: the least any code could average here
    average: float              # bits a use this code averages (uses with a code)
    sent: bool                  # in the block's header (dynamic); else built in, or none
    by_length: dict[int, list[int]] = field(default_factory=dict)   # canonical order
    codes: dict[int, str] = field(default_factory=dict)     # every code, as sent

    @property
    def coded(self) -> int:
        """Uses that have a code."""
        return sum(r.count for r in self.rows if r.bits)

    @property
    def no_code(self) -> list[Row]:
        return [r for r in self.rows if r.count and not r.bits]

    @property
    def unused(self) -> list[Row]:
        return [r for r in self.rows if r.bits and not r.count]

    @property
    def n_codes(self) -> int:
        return sum(1 for l in self.lengths if l)

    @property
    def per_length(self) -> list[tuple[int, int, float]]:
        """(bits, codes of that length, their share of the code space)."""
        return [(L, len(s), len(s) * 2.0 ** -L) for L, s in sorted(self.by_length.items())]

    @property
    def code_bits(self) -> int:
        """Bits the codes take in the block (no extra bits)."""
        return sum(r.count * r.bits for r in self.rows)

    @property
    def extra_total(self) -> int:
        return sum(r.count * r.extra for r in self.rows)

    def row(self, sym: int) -> Row | None:
        return next((r for r in self.rows if r.sym == sym), None)


def alphabet(key: str, title: str, lengths, counts, max_bits: int = 15, sent: bool = True,
             unused: bool = True) -> Alphabet:
    """One code's statistics. `unused`: list codes no use takes (a fixed
    table's 288 are left out: they're the same in every fixed block)."""
    lengths = [int(l) for l in lengths]
    counts = list(counts)
    total = sum(counts)
    table = HuffmanTable(tuple(lengths)) if any(lengths) else None
    namer = NAMES[key]
    rows = []
    for s in range(max(len(lengths), len(counts))):
        c = counts[s] if s < len(counts) else 0
        L = lengths[s] if s < len(lengths) else 0
        if not c and not (L and unused):
            continue
        code = table.code_str(s) if table is not None and s in table.codes else ""
        share = c / total if total else 0.0
        rows.append(Row(s, namer(s), c, L, code, extra_bits(key, s), share,
                        0.0 - math.log2(share) if c else None))
    # Most used first; a tie by code length, then symbol. No code at all
    # goes after the same count with one.
    rows.sort(key=lambda r: (-r.count, r.bits or 99, r.sym))
    entropy = 0.0 - sum(r.share * math.log2(r.share) for r in rows if r.count)
    coded = sum(r.count for r in rows if r.bits)
    average = sum(r.count * r.bits for r in rows) / coded if coded else 0.0
    by_length: dict[int, list[int]] = {}
    for s, L in enumerate(lengths):
        if L:
            by_length.setdefault(L, []).append(s)
    codes = {s: table.code_str(s) for s in table.codes} if table is not None else {}
    return Alphabet(key, title, lengths, max_bits, rows, total,
                    analyze(lengths, max_bits, key if key in ("litlen", "dist", "clc") else ""),
                    entropy, average, sent, by_length, codes)


# ---- the block's cost ------------------------------------------------------------

@dataclass
class Cost:
    """A block's bits as built, and what the same tokens would take as each
    block type."""
    kind: str
    actual: int                 # its bits in the stream, as built
    parts: list[tuple[str, int]]  # those bits by part, in wire order ('data' last)
    stored: int                 # the same bytes in stored blocks
    fixed: int                  # the same tokens in a fixed block
    dynamic: int                # ... in a dynamic block with zlib's tables for them
    dynamic_header: int         # of which the header (the tables)
    zlib_litlen: list[int] = field(default_factory=list)   # zlib's lengths for them
    zlib_dist: list[int] = field(default_factory=list)

    @property
    def data(self) -> int:
        return dict(self.parts).get("data", 0)

    @property
    def header(self) -> int:
        return self.actual - self.data

    @property
    def cheapest(self) -> int:
        return min(self.stored, self.fixed, self.dynamic)

    def of(self, kind: str) -> int:
        return {"stored": self.stored, "fixed": self.fixed, "dynamic": self.dynamic}[kind]


_PART = {"bfinal": "block header", "btype": "block header", "pad": "padding",
         "len": "LEN and NLEN", "nlen": "LEN and NLEN", "hlit": "table sizes",
         "hdist": "table sizes", "hclen": "table sizes"}


def _part(field_name: str) -> str:
    if field_name.startswith(("tok@", "data[")):
        return "data"
    if field_name.startswith("clc["):
        return "code-length code"
    if field_name.startswith("ops["):
        return "code lengths"
    return _PART.get(field_name, "other")


def token_counts(tokens) -> tuple[list[int], list[int], int]:
    """Literal/length and distance symbol counts, as the assembler counts
    them for a dynamic block's derived tables, and the raw bits of `code` and
    `bits` tokens (they're sent as they are, whatever the block type)."""
    lf, df = [0] * 288, [0] * 32
    raw = 0
    for t in tokens:
        if t.kind == "literal":
            for b in t.data:
                lf[b] += 1
        elif t.kind == "end":
            lf[END_OF_BLOCK] += 1
        elif t.kind == "match":
            sym = t.sym if t.sym is not None else length_code(max(t.length, 3))[0]
            lf[min(sym, 287)] += 1
            dsym = t.dsym if t.dsym is not None else distance_code(max(t.distance, 1))[0]
            df[min(dsym, 31)] += 1
        elif t.kind in ("code", "bits"):
            raw += len(t.bits)
    return lf, df, raw


def _code_bits(lengths, counts, key: str) -> int:
    return sum(n * ((lengths[s] if s < len(lengths) else 0) + extra_bits(key, s))
               for s, n in enumerate(counts) if n)


def stored_bits(n: int, start_bit: int) -> int:
    """`n` bytes as stored blocks from stream bit `start_bit`: a 3-bit block
    header, padding to a byte, LEN and NLEN, the bytes; a block per 65,535."""
    bits, at, left = 0, start_bit, n
    while True:
        chunk = min(left, MAX_STORED)
        b = 3 + (-(at + 3) % 8) + 32 + 8 * chunk
        bits, at, left = bits + b, at + b, left - chunk
        if left <= 0:
            return bits


def fixed_bits(lf, df, raw: int) -> int:
    return 3 + raw + _code_bits(FIXED_LITLEN_LENGTHS, lf, "litlen") + \
        _code_bits(FIXED_DIST_LENGTHS, df, "dist")


def zlib_dynamic(lf, df, raw: int) -> tuple[int, int, list[int], list[int]]:
    """(bits, header bits, litlen lengths, distance lengths): the counts in a
    dynamic block with the tables zlib builds for them (the assembler's
    derived header: trees.c's build_tree, scan_tree, build_bl_tree)."""
    # As the assembler counts them: 286, 287, 30 and 31 only when a token
    # sends one (P15), zlib's 286 and 30 symbols otherwise.
    ll, _ = build_lengths(list(lf[:288] if any(lf[286:288]) else lf[:286]), 15)
    dl, _ = build_lengths(list(df[:32] if any(df[30:32]) else df[:30]), 15)
    nlit = max(257, max((i for i, l in enumerate(ll) if l), default=-1) + 1)
    ndist = max(1, max((i for i, l in enumerate(dl) if l), default=-1) + 1)
    ll, dl = ll[:nlit], dl[:ndist]
    ops = length_ops(ll, nlit - 1) + length_ops(dl, ndist - 1)
    clc, hclen = clc_lengths(ops)
    header = 3 + 5 + 5 + 4 + 3 * hclen + sum(clc[op_symbol(o)] + CLC_EXTRA.get(op_symbol(o), 0)
                                             for o in ops)
    data = raw + _code_bits(ll, lf, "litlen") + _code_bits(dl, df, "dist")
    return header + data, header, ll, dl


# ---- the block ------------------------------------------------------------------

@dataclass
class BlockStats:
    index: int
    kind: str
    out_start: int
    out_end: int
    start_bit: int
    cost: Cost
    literals: int               # literal bytes
    matches: int
    ends: int                   # end-of-block codes (one, normally)
    raw: int                    # raw bits of `code` / `bits` tokens
    alphabets: list[Alphabet]

    @property
    def size(self) -> int:
        return self.out_end - self.out_start

    def alphabet(self, key: str) -> Alphabet | None:
        return next((a for a in self.alphabets if a.key == key), None)


def block_stats(build: Build, bi: int) -> BlockStats:
    bb = build.blocks[bi]
    pre = f"b{bi}."
    spans = [s for s in build.spans if s.label.startswith(pre)]
    start = min((s.start for s in spans), default=0)
    end = max((s.end for s in spans), default=start)
    parts: dict[str, int] = {}
    for s in spans:
        name = _part(s.label[len(pre):].split("+")[0])
        parts[name] = parts.get(name, 0) + s.end - s.start
    if end - start > sum(parts.values()):
        parts["other"] = parts.get("other", 0) + end - start - sum(parts.values())
    order = ("block header", "padding", "LEN and NLEN", "table sizes", "code-length code",
             "code lengths", "other", "data")
    part_list = [(p, parts[p]) for p in order if parts.get(p)]

    data = build.intended[bb.out_start:bb.out_end]
    if bb.kind == "stored":
        from .model import Token
        tokens = [Token("literal", 0, data=data), Token("end", 0)]
    else:
        tokens = bb.tokens
    lf, df, raw = token_counts(tokens)
    dyn, dyn_header, zl, zd = zlib_dynamic(lf, df, raw)
    cost = Cost(bb.kind, end - start, part_list, stored_bits(len(data), start),
                fixed_bits(lf, df, raw), dyn, dyn_header, zl, zd)

    literals = sum(len(t.data) for t in tokens if t.kind == "literal") \
        if bb.kind != "stored" else len(data)
    matches = sum(1 for t in tokens if t.kind == "match")
    ends = sum(1 for t in tokens if t.kind == "end") if bb.kind != "stored" else 0

    alphabets: list[Alphabet] = []
    if bb.kind == "dynamic":
        alphabets.append(alphabet("litlen", "literal/length", bb.litlen,
                                  bb.litlen_counts or lf[:286]))
        alphabets.append(alphabet("dist", "distance", bb.dist, bb.dist_counts or df[:30]))
        ops = [0] * 19
        for op in bb.ops:
            ops[_op_code(op)[0]] += 1
        alphabets.append(alphabet("clc", "code-length code", bb.clc or [0] * 19, ops,
                                  max_bits=7))
    elif bb.kind == "fixed":
        alphabets.append(alphabet("litlen", "literal/length", FIXED_LITLEN_LENGTHS, lf,
                                  sent=False, unused=False))
        alphabets.append(alphabet("dist", "distance", FIXED_DIST_LENGTHS, df, sent=False,
                                  unused=False))
    elif bb.kind == "stored":
        counts = [0] * 256
        for b in data:
            counts[b] += 1
        alphabets.append(alphabet("bytes", "bytes", [8] * 256, counts, sent=False,
                                  unused=False))
    return BlockStats(bi, bb.kind, bb.out_start, bb.out_end, start, cost, literals, matches,
                      ends, raw, alphabets)


def changes(before: BlockStats | None, after: BlockStats) -> list[tuple[str, int, int, int]]:
    """Code lengths an edit changed in the same block: (name, was, now, uses
    now), most used first. A symbol that gained a code was 0; lost one, now 0."""
    if before is None or before.index != after.index or before.kind != after.kind:
        return []
    out = []
    for a in after.alphabets:
        b = before.alphabet(a.key)
        if b is None:
            continue
        n = max(len(a.lengths), len(b.lengths))
        for s in range(n):
            was = b.lengths[s] if s < len(b.lengths) else 0
            now = a.lengths[s] if s < len(a.lengths) else 0
            if was != now:
                row = a.row(s)
                name = short_name(a.key, s)
                if a.key == "dist":
                    name = name.replace("dist ", "distance ")
                elif a.key == "clc":
                    name = "code-length " + name
                out.append((name, was, now, row.count if row else 0))
    out.sort(key=lambda c: -c[3])
    return out
