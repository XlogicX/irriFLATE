"""A block's bits read from another bit: what the TUI's "read from another
bit" view shows (P3, experiment 1c).

A decoder that slips N bits at one of a block's tokens (starts that token N
bits later, or earlier) reads other tokens out of the same bits. This reads
them with the block's own tables (core.tokenbits.decode_at), from the
token's first bit plus N, until the read is back in step with the block's
own read (from there it reads what the block says), reads an end-of-block,
a code that means nothing, or runs out of bits. Nothing is built or
changed: a bit patch (`bits b0.tok@P delete N`) is the edit that makes a
decoder do this; this only looks.

The window is the block's own output up to that token: a decoder that
slipped there had made it. Before the start of the data it's the preset
dictionary, then zeros, as the tape draws it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core.tokenbits import decode_at
from ..core.words import char_word, nof

MAX_TOKENS = 4096


@dataclass
class Tok:
    """One box on a row: a token over its bits, or (the block's own row)
    bits that are no token: a header, padding."""
    start: int
    end: int
    kind: str                   # literal | match | end | error | gap
    value: int | None = None    # literal: the byte; error: the symbol (None: no code)
    length: int | None = None
    distance: int | None = None
    table: str = ""             # error: 'litlen' | 'dist'
    words: str = ""             # gap: what the bits are ("b1 header")
    out: bytes = b""            # what it makes
    same: bool = False          # the second reading, back in step: the block's own token


@dataclass
class Reading:
    block: int                  # whose tables
    ref: object                 # the read-back symbol it slips at
    shift: int                  # bits after that symbol's first (negative: before)
    start: int                  # the bit the second reading starts at
    why: str = "eof"            # decode_at's: stop end eof bad-code bad-symbol max
    meet: int | None = None     # where it's back in step (why 'stop')
    own: list[Tok] = field(default_factory=list)
    other: list[Tok] = field(default_factory=list)
    lo: int = 0                 # the bits shown: [lo, hi)
    hi: int = 0
    own_text: bytes = b""       # what each reading makes over them
    other_text: bytes = b""
    count: int = 0              # the second reading's tokens before it stopped
    lag: int = 0                # back in step: its output this many bytes later (< 0 earlier)
    outcome: str = ""           # in words
    member: int | None = None   # the gzip member it reads in (its bits only), if several


def shift_words(n: int) -> str:
    """'4 bits later', '1 bit earlier', 'the same bit'."""
    if n == 0:
        return "the same bit"
    return f"{nof(abs(n), 'bit')} {'later' if n > 0 else 'earlier'}"


def tok_words(t: Tok) -> str:
    """A box in words, for the screen's notes."""
    if t.kind == "literal":
        return f"literal {char_word(t.value)}"
    if t.kind == "match":
        return f"match {t.length},{t.distance}"
    if t.kind == "end":
        return "end-of-block"
    if t.kind == "error":
        alpha = "literal/length" if t.table == "litlen" else "distance"
        return (f"no {alpha} code" if t.value is None else
                f"{alpha} symbol {t.value}, which means nothing")
    return t.words


def _own_tokens(b, syms: list) -> list[Tok]:
    out = b.readback.output
    toks = []
    for s in syms:
        if s.kind == "literal":
            toks.append(Tok(s.bit_start, s.bit_end, "literal", s.literal,
                            out=bytes([s.literal])))
        elif s.kind == "match":
            toks.append(Tok(s.bit_start, s.bit_end, "match", length=s.length,
                            distance=s.distance, out=out[s.out_pos:s.out_pos + s.length]))
        else:
            toks.append(Tok(s.bit_start, s.bit_end, "end"))
    return toks


def _gap_words(b, a: int) -> str:
    """What bits no symbol covers are: a block's header, the end."""
    rb = b.readback
    for blk in rb.blocks:
        first = next((s.bit_start for s in rb.symbols if s.block == blk.index), blk.bit_end)
        if blk.bit_start <= a < first:
            return f"b{blk.index} header" if blk.btype_name != "stored" else \
                f"b{blk.index}, stored"
    return "after the end" if a >= rb.bit_end else "padding"


def _filled(b, toks: list[Tok], lo: int, hi: int) -> list[Tok]:
    """The block's own row over [lo, hi): its tokens, and what's between them."""
    rows, at = [], lo
    for t in toks:
        if t.end <= lo or t.start >= hi or t.end == t.start:
            continue
        if t.start > at:
            rows.append(Tok(at, t.start, "gap", words=_gap_words(b, at)))
        rows.append(t)
        at = max(at, t.end)
    if at < hi:
        rows.append(Tok(at, hi, "gap", words=_gap_words(b, at)))
    return rows


def read_shifted(b, ref, shift: int, history: bytes = b"", follow: int = 3) -> Reading:
    """The bits of the build `b` read from `shift` bits after the read-back
    symbol `ref`'s first bit, with its block's tables, beside the block's own
    read. `history`: the bytes before the start of the data (a preset
    dictionary). `follow`: how many of the block's own tokens to show after
    the two readings are back in step."""
    rb = b.readback
    info = rb.blocks[ref.block]
    # A gzip member's bits are its own: a decoder reading one sees its
    # trailer and the next member's header after them, never the next
    # member's DEFLATE bits, so the read stays inside the member.
    first, nbits, member = 0, len(rb.data) * 8, None
    for k, (lo_byte, hi_byte, _o, _e) in enumerate(b.member_reads):
        if lo_byte * 8 <= ref.bit_start < hi_byte * 8:
            first, nbits, member = lo_byte * 8, hi_byte * 8, k
    start = max(first, ref.bit_start + shift)
    r = Reading(ref.block, ref, start - ref.bit_start, start, member=member)
    syms = list(rb.symbols)
    index = {id(s): i for i, s in enumerate(syms)}
    mine = [s for s in syms if s.block == ref.block]
    starts = {s.bit_start: s for s in mine}
    dstarts = {f.start: s for s in mine if s.kind == "match"
               for f in s.fields if f.label == "dist code"}
    toks: list[dict] = []
    if info.litlen is not None and start < nbits:
        toks, r.why = decode_at(rb.data, start, info.litlen, info.dist, MAX_TOKENS,
                                end_bit=nbits, stop_at=starts, stop_at_dist=dstarts)

    # The second reading, and what it makes from the output before ref on.
    window = bytearray(history) + bytearray(rb.output[:ref.out_pos])
    for t in toks:
        s, e = t["bits"]
        if t["kind"] == "literal":
            window.append(t["literal"])
            r.other.append(Tok(s, e, "literal", t["literal"], out=bytes([t["literal"]])))
        elif t["kind"] in ("match", "length"):
            dist = t.get("distance")
            if t["kind"] == "length":
                # Its distance code is one of the block's: in step from there.
                own = dstarts[e]
                dist, e = own.distance, own.bit_end
            made = bytearray()
            for _ in range(t["length"]):
                src = len(window) - dist
                made.append(window[src] if src >= 0 else 0)
                window.append(made[-1])
            r.other.append(Tok(s, e, "match", length=t["length"], distance=dist,
                               out=bytes(made)))
        elif t["kind"] == "end":
            r.other.append(Tok(s, e, "end"))
        else:
            at = t["at"]
            if "length" in t:                   # a match's length, then this
                r.other.append(Tok(s, at, "match", length=t["length"]))
            if t["symbol"] is None:
                # Bits that are no code: show as many as the table's longest.
                table = info.litlen if t["table"] == "litlen" else info.dist
                longest = max((n for _c, n in table.codes.values()), default=1)
                e = max(e, at + longest)
            r.other.append(Tok(at, max(min(e, nbits), at + 1), "error", t["symbol"],
                               table=t["table"]))
    r.count = sum(1 for t in toks if t["kind"] in ("literal", "match", "length"))

    own = _own_tokens(b, syms)
    if r.why == "stop":
        # From here the second reading is the block's own: a few of its tokens.
        if toks and toks[-1]["kind"] == "length":
            r.meet = toks[-1]["bits"][1]
            sym = dstarts[r.meet]
            k = index[id(sym)] + 1
            at_out = sym.out_pos + sym.length
        else:
            r.meet = toks[-1]["bits"][1] if toks else start
            k = index[id(starts[r.meet])]
            at_out = starts[r.meet].out_pos
        r.lag = len(window) - len(history) - at_out
        for s in syms[k:k + follow]:
            if s.block != ref.block:
                break
            t = own[index[id(s)]]
            r.other.append(Tok(t.start, t.end, t.kind, t.value, t.length, t.distance,
                               out=t.out, same=True))
            if s.kind == "eob":
                break

    # The bits shown: from the earlier start to where the second reading
    # stops, widened to whole tokens of the block's own reading.
    lo = min(start, ref.bit_start)
    hi = max([ref.bit_end] + [t.end for t in r.other])
    for t in own:
        if t.start < lo < t.end:
            lo = t.start
        if t.start < hi < t.end:
            hi = t.end
    r.lo, r.hi = lo, max(min(hi, nbits), lo)
    r.own = _filled(b, own, r.lo, r.hi)
    r.own_text = b"".join(t.out for t in r.own if t.start >= ref.bit_start)
    r.other_text = b"".join(t.out for t in r.other)
    r.outcome = _outcome(r, rb, toks)
    return r


def _outcome(r: Reading, rb, toks: list[dict]) -> str:
    n = nof(r.count, "token")
    if r.why == "stop":
        if not r.count:
            return (f"in step from the start: one of b{r.block}'s own tokens starts at bit "
                    f"{r.start}, so both read the same")
        lag = (f", the second's output {nof(abs(r.lag), 'byte')} "
               f"{'later' if r.lag > 0 else 'earlier'}" if r.lag else "")
        return (f"back in step at bit {r.meet} after {n}: from there both read the same "
                f"tokens{lag}")
    after = f"after {n} " if r.count else ""
    if r.why == "end":
        return (f"not back in step: {after}it reads an end-of-block at bit "
                f"{toks[-1]['bits'][0]}, a false end (a decoder reads what follows as the "
                "next block's header)")
    if r.why in ("bad-code", "bad-symbol"):
        t = toks[-1]
        alpha = "literal/length" if t["table"] == "litlen" else "distance"
        what = (f"bits at bit {t['at']} that are no {alpha} code in b{r.block}'s table"
                if t["symbol"] is None else
                f"{alpha} symbol {t['symbol']} at bit {t['at']}, which means nothing")
        return f"not back in step: {after}it reads {what}; a decoder stops there"
    if r.why == "eof":
        bits = "the stream's bits" if r.member is None else f"member {r.member}'s bits"
        if r.start >= r.hi:
            return f"bit {r.start} is past the end of {bits}"
        return f"not back in step: {after}{bits} run out"
    return f"not back in step in {n}"
