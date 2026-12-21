"""Tokens and their bits under a pair of tables, from any bit position.

The read-back decoder walks a stream from its start. Crafting (the quine,
desync tricks) also needs the other questions: what do these bits mean if a
decoder starts reading at bit p instead, and what are the bits of this token
under this table. Neither needs an output buffer: a match is reported by its
length and distance, nothing is copied.
"""
from __future__ import annotations

from .bitreader import BitEOF, BitReader
from .huffman import HuffmanError, HuffmanTable
from .tables import DISTANCE_BASE, DISTANCE_EXTRA, END_OF_BLOCK, LENGTH_BASE, LENGTH_EXTRA


def decode_at(data: bytes, bit: int, litlen: HuffmanTable, dist: HuffmanTable,
              max_tokens: int | None = 64, end_bit: int | None = None,
              stop_at=None, stop_at_dist=None) -> tuple[list[dict], str]:
    """Decode tokens from `bit` on. Returns (tokens, why it stopped): 'end'
    (an end-of-block), 'eof', 'bad-code', 'bad-symbol', 'stop' or 'max'.

    Each token: kind, bits [start, end), and what it is:
      literal  "literal": the byte
      match    "length", "distance", "sym" and "dist_sym" (the symbols that
               carried them), "parts": {"length": [s, m], "distance": [m, e]}
               (each code with its extra bits)
      end      an end-of-block
      error    the last token when why is 'bad-code' or 'bad-symbol': "table"
               ('litlen' | 'dist'), "symbol" (None: the bits are no code in
               that table), "at" (where that code starts); bits run from the
               token's start to where the read failed (after a symbol that
               means nothing, before bits that are no code); a failure in a
               match's distance keeps the "length" and "sym" it read first
      length   the last token when a match's distance code starts at a bit in
               `stop_at_dist`: the length half; "length", "sym"

    max_tokens None reads on to an end, an error or the end of the bits.
    end_bit: the read stops there, as if the bits ended at that bit.
    stop_at: bits where a token start means stop: the read stops before the
    token, why 'stop'. stop_at_dist: the same for a match's distance code (two
    reads about to read a distance code at the same bit are the same read
    from there). Give a block's own token starts and distance-code starts and
    'stop' means in step with the block's read, at the last token's end (at
    `bit`, with no tokens). Any container with `in` will do; sets are fast.
    """
    if end_bit is not None and end_bit < len(data) * 8:
        # Exact: bits from end_bit on read as absent (zeros to a peek, the end
        # to a read), as the end of the data does.
        cut = bytearray(data[:(end_bit + 7) // 8])
        if end_bit & 7:
            cut[-1] &= (1 << (end_bit & 7)) - 1
        br = BitReader(bytes(cut), bit)
        br.nbits = end_bit
    else:
        br = BitReader(data, bit)
    out: list[dict] = []
    while max_tokens is None or len(out) < max_tokens:
        start = br.pos
        if stop_at is not None and start in stop_at:
            return out, "stop"
        table = "litlen"
        try:
            sym, _n, _c = litlen.decode(br)
            if sym < 256:
                out.append({"kind": "literal", "bits": [start, br.pos], "literal": sym})
                continue
            if sym == END_OF_BLOCK:
                out.append({"kind": "end", "bits": [start, br.pos]})
                return out, "end"
            if sym > 285:
                out.append({"kind": "error", "bits": [start, br.pos], "table": "litlen",
                            "symbol": sym, "at": start})
                return out, "bad-symbol"
            li = sym - 257
            length = LENGTH_BASE[li] + br.read(LENGTH_EXTRA[li])
            mid = br.pos
            if stop_at_dist is not None and mid in stop_at_dist:
                out.append({"kind": "length", "bits": [start, mid], "length": length,
                            "sym": sym})
                return out, "stop"
            table, lsym = "dist", sym
            sym, _n, _c = dist.decode(br)
            if sym > 29:
                out.append({"kind": "error", "bits": [start, br.pos], "table": "dist",
                            "symbol": sym, "at": mid, "length": length, "sym": lsym})
                return out, "bad-symbol"
            distance = DISTANCE_BASE[sym] + br.read(DISTANCE_EXTRA[sym])
            out.append({"kind": "match", "bits": [start, br.pos], "length": length,
                        "distance": distance, "sym": lsym, "dist_sym": sym,
                        "parts": {"length": [start, mid], "distance": [mid, br.pos]}})
        except HuffmanError:
            err = {"kind": "error", "bits": [start, br.pos], "table": table, "symbol": None,
                   "at": start}
            if table == "dist":
                err.update(at=mid, length=length, sym=lsym)
            out.append(err)
            return out, "bad-code"
        except BitEOF:
            return out, "eof"
    return out, "max"


def _lsb(value: int, n: int) -> list[int]:
    return [(value >> i) & 1 for i in range(n)]


def _code(table: HuffmanTable, sym: int) -> list[int]:
    code, n = table.codes.get(sym, (0, 0))
    if not n:
        raise ValueError(f"symbol {sym} has no code in this table")
    return [(code >> (n - 1 - i)) & 1 for i in range(n)]


def length_symbol(length: int) -> tuple[int, int]:
    """(symbol, extra value) zlib would use for a match length 3..258."""
    if length == 258:
        return 285, 0
    for i in range(28, -1, -1):
        if LENGTH_BASE[i] <= length:
            return 257 + i, length - LENGTH_BASE[i]
    raise ValueError(f"length {length} out of range")


def distance_symbol(distance: int) -> tuple[int, int]:
    for i in range(29, -1, -1):
        if DISTANCE_BASE[i] <= distance:
            return i, distance - DISTANCE_BASE[i]
    raise ValueError(f"distance {distance} out of range")


def match_text(length: int, distance: int, sym: int | None = None,
               dsym: int | None = None) -> str:
    """A match as a project line says it: `match 258 1`, with `sym` and
    `dsym` only where they aren't the symbols an encoder would use (258 as
    284 + 31; 286 and 287, distance 30 and 31: P15)."""
    out = f"match {length} {distance}"
    if sym is not None and sym != length_symbol(length)[0]:
        out += f" sym {sym}"
    if dsym is not None and dsym != distance_symbol(distance)[0]:
        out += f" dsym {dsym}"
    return out


def token_bits(token: tuple, litlen: HuffmanTable, dist: HuffmanTable) -> list[int]:
    """The bits of a token, in stream order: ('literal', v), ('end',) or
    ('match', length, distance). Raises ValueError if a symbol has no code."""
    if token[0] == "literal":
        return _code(litlen, token[1])
    if token[0] == "end":
        return _code(litlen, END_OF_BLOCK)
    _, length, distance = token
    s, e = length_symbol(length)
    ds, de = distance_symbol(distance)
    return (_code(litlen, s) + _lsb(e, LENGTH_EXTRA[s - 257])
            + _code(dist, ds) + _lsb(de, DISTANCE_EXTRA[ds]))
