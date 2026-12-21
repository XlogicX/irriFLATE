"""LZ77: turn bytes into literals and matches.

A plain hash-chain matcher, nothing clever. It doesn't try to match zlib's
choices (zlib's lazy evaluation is tuned per level), only to give a sensible
derived tokenization. Matches can reach back into `history`, the output of
earlier tokens and blocks, up to the 32 KiB window, and can overlap the bytes
they produce, as DEFLATE allows.

mode: 'none' (literals only), 'greedy', or 'lazy' (if the next position has a
longer match, emit a literal and take that one instead).
"""
from __future__ import annotations

from ..core.tables import MAX_WINDOW

MIN_MATCH, MAX_MATCH = 3, 258
MODES = ("none", "greedy", "lazy")


def tokenize(data: bytes, history: bytes = b"", mode: str = "lazy",
             max_chain: int = 256, dist_ok=None) -> list[tuple]:
    """Tokens for `data`: ('literal', byte) and ('match', length, distance).
    `dist_ok(distance)`, if given, says which distances can be used (a
    block whose table is hand-set codes only some): others are passed over
    for a farther copy that can."""
    return Matcher(history, mode, max_chain, dist_ok).tokenize(data)


class Matcher:
    """tokenize, for one run of text after another with what's between
    them given too (`feed`): the hash chains are kept, so each byte goes in
    once, not the whole window again for every run (H4.6: a disassembled
    block released to 3,600 text runs took 18 s, 106 million inserts).
    Positions go into the chains in the order a fresh tokenize puts them,
    and a chain is walked only as far as the window, so every run comes
    out as tokenize(run, everything before it) would make it."""

    def __init__(self, history: bytes = b"", mode: str = "lazy", max_chain: int = 256,
                 dist_ok=None):
        if mode not in MODES:
            raise ValueError(f"lz77 mode is one of {', '.join(MODES)}")
        self.buf = bytearray(history[-MAX_WINDOW:])
        # zlib's hash chains end at position 0 (its NIL), so the window's
        # first byte (a preset dictionary's, or the stream's own) is never a
        # match's source: zlib writes it as a literal and copies from the byte
        # after (E3.7; trials/HUNT.md's 65,32 where zlib makes 64,32). Only
        # while the buffer starts at the stream's first byte: past 32 KB
        # zlib's window slides and its NIL moves (not followed here).
        self.nil = 0 if len(history) <= MAX_WINDOW else -1
        self.mode, self.max_chain, self.dist_ok = mode, max_chain, dist_ok
        self.head: dict[int, int] = {}      # three bytes as one number -> latest position
        self.prev: list[int] = []
        self.done = 0                       # positions 0..done-1 are in the chains

    def feed(self, data: bytes) -> None:
        """Bytes made by something other than text (a hand-written token)."""
        self.buf += data

    def tokenize(self, data: bytes) -> list[tuple]:
        start = len(self.buf)
        self.buf += data
        if self.mode == "none" or len(data) < MIN_MATCH:
            return [("literal", b) for b in data]
        buf, head, prev, dist_ok = self.buf, self.head, self.prev, self.dist_ok
        end = len(buf)
        prev.extend([-1] * (end - len(prev)))
        max_chain = self.max_chain

        def insert(p: int) -> None:
            if p + MIN_MATCH <= end:
                k = buf[p] << 16 | buf[p + 1] << 8 | buf[p + 2]
                prev[p] = head.get(k, -1)
                head[k] = p
                self.done = p + 1

        def longest(p: int) -> tuple[int, int]:
            if p + MIN_MATCH > end:
                return 0, 0
            best_len, best_dist = 0, 0
            limit = min(MAX_MATCH, end - p)
            cand = head.get(buf[p] << 16 | buf[p + 1] << 8 | buf[p + 2], -1)
            chain = max_chain
            nil = self.nil
            while cand > nil and p - cand <= MAX_WINDOW and chain:
                if dist_ok is not None and not dist_ok(p - cand):
                    cand = prev[cand]
                    chain -= 1
                    continue
                n = 0
                while n < limit and buf[cand + n] == buf[p + n]:
                    n += 1
                if n > best_len:
                    best_len, best_dist = n, p - cand
                    if n == limit:
                        break
                cand = prev[cand]
                chain -= 1
            return (best_len, best_dist) if best_len >= MIN_MATCH else (0, 0)

        for p in range(max(self.done, start - MAX_WINDOW, 0), start):
            insert(p)

        out: list[tuple] = []
        p = start
        mode = self.mode
        while p < end:
            length, dist = longest(p)
            if length and mode == "lazy" and p + 1 < end:
                insert(p)
                nlen, ndist = longest(p + 1)
                if nlen > length:
                    out.append(("literal", buf[p]))
                    p += 1
                    length, dist = nlen, ndist
                else:
                    # undo nothing: p is already inserted, so skip its insert below
                    out.append(("match", length, dist))
                    for q in range(p + 1, p + length):
                        insert(q)
                    p += length
                    continue
            if length:
                for q in range(p, p + length):
                    insert(q)
                out.append(("match", length, dist))
                p += length
            else:
                insert(p)
                out.append(("literal", buf[p]))
                p += 1
        return out


def expand(tokens: list[tuple], history: bytes = b"") -> bytes:
    """What the tokens produce after `history`. Distances past the start of
    everything produce zeros (the read-back's permissive default)."""
    out = bytearray(history)
    base = len(history)
    for t in tokens:
        if t[0] == "literal":
            out.append(t[1])
        else:
            _, length, dist = t[:3]
            for _ in range(length):
                src = len(out) - dist
                out.append(out[src] if src >= 0 else 0)
    return bytes(out[base:])
