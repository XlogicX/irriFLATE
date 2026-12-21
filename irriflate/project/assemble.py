"""Turn a project into bytes.

Everything the project hand-sets is built exactly as written. Everything it
leaves out is derived (docs/manual/projects.md):

- `text` becomes tokens by LZ77, reaching back into everything before it.
  Hand-written tokens stay where they are; order is the anchor. A block with
  `text` and no `end` gets its end-of-block derived.
- A dynamic block's header is derived the way zlib would write it for these
  tokens: code lengths, length ops, code-length code, HLIT/HDIST/HCLEN.
  Hand-set code lengths replace their own entries and nothing else moves
  ("keep").
- Descriptors (BFINAL, BTYPE, HLIT, HDIST, HCLEN, LEN, NLEN, checksums, ...)
  are derived from what was built, never from another descriptor. A hand-set
  descriptor changes only its own bits.

Two cases for a dynamic header:

- Length ops derived: tokens are encoded with the intended tables, split at
  the derived HLIT. A hand-set HLIT then lies without touching anything else.
- Length ops hand-set (legacy style): the ops are the lengths. Tokens are
  encoded with the tables a decoder builds from them, split at HLIT as
  written. Ops are all hand-set or all derived for now; mixing them is a
  dragon still to slay.

Something that can't be encoded (a token whose symbol has no code) writes no
bits and is reported. Nothing is dropped silently.
"""
from __future__ import annotations

import gc
import re
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import accumulate, islice

from ..core.bitwriter import BitWriter, Span
from ..core.events import Item, Problem, Trace
from ..core.huffman import HuffmanTable, fixed_tables
from ..core.inflate import inflate
from ..core.policy import PERMISSIVE, Policy
from ..core.tables import (CODE_LENGTH_ORDER, DISTANCE_BASE, DISTANCE_EXTRA,
                           END_OF_BLOCK, LENGTH_BASE, LENGTH_EXTRA, MAX_WINDOW,
                           distance_reading, length_reading)
from ..derive.fill import FillError, fill_lengths
from ..derive.lz77 import Matcher
from ..derive.pin import PinError, solve as solve_pins, suggest as suggest_pins
from ..derive.zlibtrees import build_lengths, clc_lengths, length_ops
from .containers import Part, wrap, zdict_of
from .model import BTYPE_OF, Block, Op, Patch, Project, Token
from ..core.words import char_word, nof


class BuildError(Exception):
    """The project can't be built at all (as opposed to building something odd)."""

    def __init__(self, line: int, message: str):
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.message = message


@dataclass
class BlockBuild:
    """What one block turned into, including everything that was derived.
    The editing commands (freeze, fill, cut, ...) work from this."""
    kind: str
    out_start: int                  # intended output positions
    out_end: int
    tokens: list[Token] = field(default_factory=list)   # resolved; from_text marks derived
    litlen: list[int] = field(default_factory=list)     # intended lengths (dynamic)
    dist: list[int] = field(default_factory=list)
    clc: list[int] = field(default_factory=list)
    ops: list[Op] = field(default_factory=list)
    hlit: int = 0                   # as derived (what's true, not what's written)
    hdist: int = 0
    hclen: int = 0
    litlen_counts: list[int] = field(default_factory=list)
    dist_counts: list[int] = field(default_factory=list)
    # Symbols whose derived length came from fill rather than keep, per table.
    filled: dict[str, set[int]] = field(default_factory=dict)
    # Pinned codes that were met, per table: symbol -> code.
    pinned: dict[str, dict[int, str]] = field(default_factory=dict)
    # Around pins, when every symbol the data uses is pinned or hand-set, the
    # `?` symbols are spares and only the fewest get codes (P2): the others.
    spares: dict[str, set[int]] = field(default_factory=dict)
    # Lengths an anchored op makes other than the derived ones, per table:
    # symbol -> (the op's entry, the derived length). The fields list says
    # them as the op's (H5.30).
    by_op: dict[str, dict[int, tuple[int, int]]] = field(default_factory=dict)
    # PNG image data this block took: (output start, length, offset in the image data).
    image: list[tuple[int, int, int]] = field(default_factory=list)


@dataclass
class Build:
    data: bytes                     # the finished file
    deflate: bytes                  # just the DEFLATE stream
    deflate_offset: int             # where it starts in `data`
    spans: list[Span]               # bit spans inside the DEFLATE stream
    parts: list[Part]               # byte ranges of the container fields
    readback: Trace                 # what the read-back decoder made of it
    problems: list[Problem] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)   # what was written, comparably
    blocks: list[BlockBuild] = field(default_factory=list)
    intended: bytes = b""           # what the tokens are meant to produce
    zlib_input: bytes = b""         # what real zlib is handed (a PNG's IDATs joined)
    image_data: bytes = b""         # PNG: the filtered data an `image` group derives
    image_rows: list = field(default_factory=list)      # what each scanline got (RowOut)
    # gzip members: (bit, output position) where each starts; [] for one stream.
    member_cuts: list = field(default_factory=list)
    # Blocks no decoder reads: they come after a final block (T6.2).
    unread: set = field(default_factory=set)
    # Raw bit patches, one per `patch` line (pN): where each landed and what
    # a decoder makes of it (T7.2-T7.5).
    patches: list = field(default_factory=list)
    # A file.truncate cut: the file as built before it, and its parts (a
    # field the cut clips still has its whole value: T9.6). Empty: not cut.
    uncut: bytes = b""
    uncut_parts: list = field(default_factory=list)
    # gzip members as the read-back read them: (first deflate byte, end, first
    # output byte, end of output) each; [] for one stream. member_cuts says
    # where each starts in what the tokens intend, this in what a decoder
    # reads (a patch can make them differ: E1.3).
    member_reads: list = field(default_factory=list)

    # The DEFLATE stream is one run of file bytes, except in a PNG whose IDAT
    # is split: then chunk headers sit inside it. These map between offsets
    # in the stream and offsets in the file.

    @property
    def segments(self) -> list[tuple[int, int, int]]:
        """(file start, stream start, length) for each run of stream bytes."""
        segs = getattr(self, "_segments", None)
        if segs is None:
            segs, k = [], 0
            for p in self.parts:
                if p.label == "deflate" and p.end > p.start:
                    segs.append((p.start, k, p.end - p.start))
                    k += p.end - p.start
            self._segments = segs
        return segs

    def file_offset(self, k: int) -> int:
        """File offset of stream byte k (past the end: as if contiguous)."""
        for fs, ks, n in self.segments:
            if ks <= k < ks + n:
                return fs + k - ks
        if self.segments:
            fs, ks, n = self.segments[-1]
            return fs + k - ks
        return self.deflate_offset + k

    def stream_index(self, offset: int) -> int | None:
        """Stream byte at file offset, or None if that byte isn't the stream's."""
        for fs, ks, n in self.segments:
            if fs <= offset < fs + n:
                return ks + offset - fs
        return None


def length_code(length: int) -> tuple[int, int]:
    """(symbol, extra bits value) an encoder would use. 258 is symbol 285."""
    li = bisect_right(LENGTH_BASE, length) - 1
    return 257 + li, length - LENGTH_BASE[li]


def distance_code(distance: int) -> tuple[int, int]:
    di = bisect_right(DISTANCE_BASE, distance) - 1
    return di, distance - DISTANCE_BASE[di]


def match_symbols(t: Token) -> tuple[int, int, int, int, int, int]:
    """A match token's (length symbol, its extra value, its extra bits,
    distance symbol, its extra value, its extra bits): an encoder's, or the
    ones `sym` and `dsym` pick. A symbol with no meaning (286, 287; distance
    30, 31) is written as libdeflate reads it (P15). A length or distance
    the picked symbol can't carry is a BuildError, said with what it can."""
    lsym, lextra = length_code(t.length)
    lnx = LENGTH_EXTRA[lsym - 257]
    if t.sym is not None:
        lsym = t.sym
        base, lnx = length_reading(lsym)
        lextra = t.length - base
        if not 0 <= lextra < (1 << lnx):
            raise BuildError(t.line, f"length {t.length} can't be written as symbol {lsym} "
                             + (f"(it has no meaning: libdeflate reads it as 258, no extra "
                                "bits, and so does irriflate's permissive read; 7-Zip reads "
                                f"it as 3): write match 258 {t.distance} sym {lsym}" if lsym > 285
                                else f"(base {base}, {nof(lnx, 'extra bit')})"))
    dsym, dextra = distance_code(t.distance)
    dnx = DISTANCE_EXTRA[dsym]
    if t.dsym is not None:
        dsym = t.dsym
        base, dnx = distance_reading(dsym)
        dextra = t.distance - base
        if not 0 <= dextra < (1 << dnx):
            raise BuildError(t.line, f"distance {t.distance} can't be written as distance "
                             f"symbol {dsym} " +
                             ("(it has no meaning: libdeflate reads it as 29, distances "
                              "24577..32768 in 13 extra bits, and so does irriflate's permissive "
                              "read)"
                              if dsym > 29 else
                              f"(base {base}, {nof(dnx, 'extra bit')}"
                              + (f", {base}..{base + (1 << dnx) - 1})" if dnx else ")")))
    return lsym, lextra, lnx, dsym, dextra, dnx


def match_lengths(can) -> tuple[int, ...]:
    """The match lengths 3..258 whose length symbol `can("litlen", sym)` codes."""
    return tuple(n for n in range(3, 259) if can("litlen", length_code(n)[0]))


_ALL_LENGTHS = tuple(range(3, 259))


def cover(n: int, lengths: tuple[int, ...]) -> list[int | None]:
    """A copy run of n bytes as match lengths taken from `lengths` (the ones
    a table has codes for), in order: fewest bytes left as literals (None,
    one byte each) first, then fewest matches. A table with every length is
    258s and a last piece; a sparse one is worked out exactly over the last
    few hundred bytes, the bulk in its longest length."""
    if n < 3 or not lengths:
        return [None] * n
    if lengths == _ALL_LENGTHS:
        k, r = divmod(n, 258)
        if r == 0:
            return [258] * k
        if r >= 3:
            return [258] * k + [r]
        return [258] * (k - 1) + [255 + r, 3]        # 259 = 256 + 3, 260 = 257 + 3
    top = lengths[-1]
    out: list[int | None] = []
    while n > 2 * 258 + top:
        out.append(top)
        n -= top
    how = _cover_table(lengths)
    tail = []
    while n:
        step = how[n]
        tail.append(step)
        n -= step or 1
    return out + tail[::-1]


@lru_cache(maxsize=16)
def _cover_table(lengths: tuple[int, ...]) -> list[int | None]:
    """For every run of k <= 2 * 258 + 258 bytes, its last piece in the best
    cover (None: a literal)."""
    size = 3 * 258
    best = [(0, 0)] + [(1 << 30, 0)] * size
    how: list[int | None] = [None] * (size + 1)
    for k in range(1, size + 1):
        lit, tok = best[k - 1]
        best[k], how[k] = (lit + 1, tok + 1), None
        for L in lengths:
            if L > k:
                break
            lit, tok = best[k - L]
            if (lit, tok + 1) < best[k]:
                best[k], how[k] = (lit, tok + 1), L
    return how


def _op_code(op: Op) -> tuple[int, int, int]:
    """(code-length symbol, extra value, extra bits) for a length op."""
    if op.kind == "lens":
        return op.n, 0, 0
    if op.kind == "repeat":
        return 16, op.n - 3, 2
    if op.kind == "zeros17" or (op.kind == "zeros" and op.n <= 10):
        return 17, op.n - 3, 3
    return 18, op.n - 11, 7


def _split_fix(total: int, hlit: int, hdist: int) -> str:
    """How to make hlit + hdist match `total` length entries, keeping one of
    the two as it is (when the other then fits its range)."""
    fixes = []
    if 257 <= total - hdist <= 288:
        fixes.append(f"set hlit to {total - hdist}")
    if 1 <= total - hlit <= 32:
        fixes.append(f"set hdist to {total - hlit}")
    return f" ({' or '.join(fixes)})" if fixes else ""


def _last_nonzero(lengths: list[int]) -> int:
    return max((i for i, l in enumerate(lengths) if l), default=-1)


def _spans(syms: list[int]) -> str:
    """Sorted symbols as ranges: 0..255, 257..285."""
    out, i = [], 0
    while i < len(syms):
        j = i
        while j + 1 < len(syms) and syms[j + 1] == syms[j] + 1:
            j += 1
        out.append(str(syms[i]) if i == j else f"{syms[i]}..{syms[j]}")
        i = j + 1
    return ", ".join(out)


class _Sink(list):
    """A list that keeps nothing: the lean build's items and spans."""

    def append(self, _x) -> None:
        pass


class _Assembler:
    def __init__(self, project: Project, lean: bool = False):
        self.p = project
        self.w = BitWriter()
        self.problems: list[Problem] = []
        self.lean = lean
        self.hand_ops = False           # this block's lengths come from hand-set ops
        self.items: list[Item] = _Sink() if lean else []
        if lean:
            self.w.spans = _Sink()
        # What the tokens so far are meant to produce, across blocks. LZ77
        # matches for `text` are found in here.
        self.history = bytearray()
        # Where the current gzip member's output starts: a decoder starts each
        # member with an empty window, so nothing before this can be copied.
        self.base = 0
        # A preset dictionary (file.dictionary): what a copy from before the
        # start reads, as the read-back reads it (E3.1: these were zeros, so
        # `text` never matched into it, could derive a match that copies
        # other bytes than the text's, and `release` and quick_build's
        # trailer saw zeros). `text` matches into it where zlib's deflate
        # takes one: raw and zlib, not gzip (deflateSetDictionary refuses).
        v = project.fields.get("file.dictionary")
        self.dictionary = bytes(v.value) if v is not None else b""
        self.lz_dictionary = self.dictionary[-MAX_WINDOW:] \
            if project.container != "gzip" else b""
        self.members: list[tuple[int, int, int, int]] = []
        self.blocks: list[BlockBuild] = []
        self.bb: BlockBuild | None = None
        # A PNG `image` group: its filtered data, handed out to the blocks
        # that say `image` (or, if none does, to the first block with nothing in it).
        self.image_data, self.image_rows, self.image_at = b"", [], 0
        self.image_block: int | None = None
        if project.image is not None:
            from ..derive.pngfilter import image_data, layout_from_fields
            from .image import MAX_PIXELS
            lay = layout_from_fields(project.fields)
            if lay is not None and lay.width * lay.height > MAX_PIXELS:
                # Pixels past counting can't be made into data (H4.20: a width
                # of 2^32-1 hung the build).
                raise BuildError(project.image.line, f"the image is {lay.width}x{lay.height}, "
                                 f"too big to make its data (over {MAX_PIXELS} pixels): set "
                                 "png.ihdr.width and height smaller (`image off` needs them "
                                 "back first)")
            self.image_data, self.image_rows, notes = image_data(project.image, lay)
            for n in notes:
                self.problems.append(Problem("note", n, "image", None, project.image.line))
            said = any(t.kind == "image" for b in project.blocks for t in b.tokens) or \
                any(b.image_take is not None for b in project.blocks)
            if not said:
                self.image_block = next(
                    (i for i, b in enumerate(project.blocks)
                     if not b.tokens and b.data is None and b.kind != "reserved"), None)
                if self.image_block is None:
                    self.problems.append(Problem(
                        "note", "the image isn't in any block: add `image` to one, or a "
                        "block with nothing in it", "image", None, project.image.line))

    def take_image(self, n: int, out_pos: int) -> bytes:
        """The next n bytes of the image data (-1: the rest), for output at out_pos."""
        start = self.image_at
        end = len(self.image_data) if n < 0 else min(len(self.image_data), start + n)
        self.image_at = end
        if end - start:
            self.bb.image.append((out_pos, end - start, start))
        return self.image_data[start:end]

    def int(self, value: int, n: int, label: str, key: tuple) -> None:
        start = self.w.pos
        self.w.int(value, n, label)
        self.items.append(Item(start, self.w.pos, key, label))

    def problem(self, severity: str, message: str, where: str, line: int | None) -> None:
        self.problems.append(Problem(severity, message, where, self.w.pos, line))

    def setv(self, b: Block, name: str, derived: int) -> int:
        v = b.set.get(name)
        return v.value if v is not None else derived

    # ---- blocks -----------------------------------------------------------

    def block(self, i: int, b: Block, last: bool) -> None:
        a = f"b{i}"
        for name in ("hlit", "hdist", "hclen"):
            if name in b.set and b.kind != "dynamic":
                raise BuildError(b.set[name].line, f"{name} is for dynamic blocks")
        for name in ("len", "nlen", "pad"):
            if name in b.set and b.kind != "stored":
                raise BuildError(b.set[name].line, f"{name} is for stored blocks")
        if (b.litlen or b.dist or b.clc is not None or b.ops_set) and b.kind != "dynamic":
            raise BuildError(b.line, "code lengths and length ops are for dynamic blocks")

        self.bb = BlockBuild(b.kind, len(self.history), len(self.history))
        self.hand_ops = b.kind == "dynamic" and b.ops_set
        self.blocks.append(self.bb)
        bfinal = self.setv(b, "bfinal", 1 if last else 0)
        btype = self.setv(b, "btype", BTYPE_OF[b.kind])
        self.int(bfinal, 1, f"{a}.bfinal", ("bfinal", bfinal))
        self.int(btype, 2, f"{a}.btype", ("btype", btype))
        self.final = bfinal

        if b.kind == "stored":
            self.stored(a, b)
            self.bb.out_end = len(self.history)
            return
        tokens = self.resolve(b)
        self.bb.tokens = tokens
        if b.kind == "fixed":
            litlen, dist = fixed_tables()
        elif b.kind == "dynamic":
            litlen, dist = self.dynamic_header(a, b, tokens)
        else:
            # Reserved: no decoder reads past the header. Only raw bits mean
            # anything here.
            litlen = dist = None
        self.tokens(a, tokens, litlen, dist)
        self.bb.out_end = len(self.history)
        if b.kind != "reserved" and not any(t.kind in ("end", "code", "bits")
                                             for t in tokens):
            # E4.2: only `text` gets its end derived. `block fixed final` alone
            # is 3 bits (twice written for an empty block: the fuzzer's author
            # in HUNT.md and experiment 4a), and nothing said why it ran out.
            self.problem("note", f"{a} has no end-of-block, so decoders read what "
                         f"follows as more of {a}: `end` is derived only after `text`; "
                         "write `end` to end it here", a, b.line)

    def stored(self, a: str, b: Block) -> None:
        w = self.w
        data = b.data or b""
        take = -1 if self.image_block == len(self.blocks) - 1 else b.image_take
        if take is not None:
            data = self.take_image(take, len(self.history))
        if len(data) > 0xFFFF:
            raise BuildError(b.data_line, f"a stored block holds at most 65535 bytes, "
                             f"this one has {len(data)}")
        npad = w.pad_bits()
        pad = self.setv(b, "pad", 0)
        if pad >= (1 << npad):
            raise BuildError(b.set["pad"].line,
                             f"pad {pad} doesn't fit: there are {npad} padding bits here")
        self.int(pad, npad, f"{a}.pad", ("pad", pad))
        ln = self.setv(b, "len", len(data))
        nln = self.setv(b, "nlen", ~len(data) & 0xFFFF)
        self.int(ln, 16, f"{a}.len", ("len", ln))
        if ln != len(data):
            # A LEN that lies, said in what a decoder does (as for hlit).
            n = len(data)
            if ln > n:
                tell = (f"a decoder copies these and {nof(ln - n, 'byte')} more, from "
                        "what's built after them")
            elif self.final:
                tell = (f"a decoder copies {ln} and stops (the block is final): the "
                        f"other {n - ln} {'is' if n - ln == 1 else 'are'} never read")
            else:
                tell = (f"a decoder copies {ln} and reads the other {n - ln} as the "
                        "next block's header")
            self.problem("odd", f"LEN {ln} is set, the data is {nof(n, 'byte')}: {tell}",
                         f"{a}.len", b.set["len"].line)
        self.int(nln, 16, f"{a}.nlen", ("nlen", nln))
        for i, byte in enumerate(data):
            self.int(byte, 8, f"{a}.data[{i}]", ("literal", byte))
        self.history += data
        for t in b.tokens:                        # raw bits after the data
            start = w.pos
            w.bitstr(t.bits, f"{a}.bits")
            self.items.append(Item(start, w.pos, ("raw", t.bits), f"{a}.bits"))

    # ---- tokens from text ---------------------------------------------------

    def resolve(self, b: Block) -> list[Token]:
        """The block's tokens with every `text` run turned into tokens."""
        out: list[Token] = []
        produced = bytearray(self.history[self.base:])
        has_text = False
        can = lengths = dist_ok = None
        matcher, fed = None, 0          # one LZ77 matcher for the block's text (H4.6)
        written = b.tokens
        if self.image_block == len(self.blocks) - 1:
            written = [Token("image", b.line, length=-1)]
        k = 0
        while k < len(written):
            t = written[k]
            if t.kind not in ("text", "image"):
                out.append(t)
                _produce(produced, t, 0, self.dictionary)
                k += 1
                continue
            # Consecutive `text` lines are one text (H5.15): a match runs on
            # from one into the next, as in `text "abcdef"`. Each was
            # tokenized alone, and `matches` / `release` write a block's text
            # 48 bytes a line, so every match stopped at 48 (5-made.gz: 305
            # bytes of DEFLATE where zlib's fixed block makes 172).
            segs: list[Token] = []
            while k < len(written) and written[k].kind in ("text", "image"):
                u = written[k]
                if u.kind == "image":
                    at = self.base + len(produced) + sum(len(x.data) for x in segs)
                    u = Token("text", u.line, data=self.take_image(u.length, at))
                segs.append(u)
                k += 1
            data = b"".join(x.data for x in segs)
            ends = list(accumulate(len(x.data) for x in segs))
            has_text = True
            if can is None:
                own = _ops_coder(b)
                can = own or (lambda table, sym: True)
                lengths = match_lengths(can)
                dist_ok = (lambda d: can("dist", distance_code(d)[0])) if own else None
            if matcher is None:
                matcher = Matcher(self.lz_dictionary + bytes(produced), b.lz77,
                                  dist_ok=dist_ok)
            else:
                matcher.feed(bytes(produced[fed:]))
            run = bytearray()
            run_line = 0

            def line_of(j: int) -> int:
                """The `text` line byte j of the run comes from (a token
                that starts there is that line's)."""
                return segs[min(bisect_right(ends, j), len(segs) - 1)].line

            def literal(j: int) -> None:
                nonlocal run, run_line
                line = line_of(j)
                if run and line != run_line:        # each line's literals its own
                    out.append(Token("literal", run_line, data=bytes(run), from_text=True))
                    run = bytearray()
                run_line = line
                run.append(data[j])

            j = 0                                   # where in the text each token starts
            for tok in matcher.tokenize(data):
                if tok[0] == "literal":
                    literal(j)
                    j += 1
                    continue
                n, d = tok[1], tok[2]
                # The file's own table (hand-set length ops) has codes for
                # some lengths and distances only: a match it can't code is
                # split into lengths it can, or left as literals (T8.3).
                pieces = cover(n, lengths) if can("dist", distance_code(d)[0]) else [None] * n
                for piece in pieces:
                    if piece is None:
                        literal(j)
                        j += 1
                        continue
                    if run:
                        out.append(Token("literal", run_line, data=bytes(run), from_text=True))
                        run = bytearray()
                    out.append(Token("match", line_of(j), length=piece, distance=d,
                                     from_text=True))
                    j += piece
            if run:
                out.append(Token("literal", run_line, data=bytes(run), from_text=True))
            produced += data
            fed = len(produced)
        if has_text and not any(t.kind == "end" for t in out):
            out.append(Token("end", b.line, from_text=True))
        return out

    # ---- dynamic header -------------------------------------------------------

    def dynamic_header(self, a: str, b: Block,
                       tokens: list[Token]) -> tuple[HuffmanTable, HuffmanTable]:
        lf, df = [0] * 288, [0] * 32
        for t in tokens:
            if t.kind == "literal":
                for byte in t.data:
                    lf[byte] += 1
            elif t.kind == "end":
                lf[END_OF_BLOCK] += 1
            elif t.kind == "match":
                lf[t.sym if t.sym is not None else length_code(t.length)[0]] += 1
                df[t.dsym if t.dsym is not None else distance_code(t.distance)[0]] += 1
        # zlib's trees are over 286 and 30 symbols. 286, 287, 30 and 31 mean
        # nothing, and count only when a token sends one (P15): the derived
        # table then gives it a code, and HLIT or HDIST says so.
        if not (lf[286] or lf[287]):
            del lf[286:]
        if not (df[30] or df[31]):
            del df[30:]
        self.bb.litlen_counts, self.bb.dist_counts = lf, df
        if b.ops_set:
            return self._header_from_ops(a, b)

        # Derived: zlib's lengths for these tokens, with hand-set entries
        # replacing their own values and nothing else.
        ll, _ = build_lengths(lf, 15)
        dl, _ = build_lengths(df, 15)
        ll += [0] * (288 - len(ll))              # room for hand-set 286, 287
        dl += [0] * (32 - len(dl))               # and 30, 31
        for name, table, written, counts in (("litlen", ll, b.litlen, lf),
                                             ("dist", dl, b.dist, df)):
            entries = {s: v.value for s, v in written.items()}
            for s, v in entries.items():
                table[s] = len(v) if isinstance(v, str) else (v or 0)
            if any(isinstance(v, str) for v in entries.values()):
                self._pins(a, b, name, table, entries, counts, 15)
            elif name in b.fill or any(v is None for v in entries.values()):
                # `?` symbols need a length chosen, and only fill chooses one.
                self._fill(a, b, name, table, entries, counts, 15)
        nlit = max(257, _last_nonzero(ll) + 1)
        ndist = max(1, _last_nonzero(dl) + 1)
        ll, dl = ll[:nlit], dl[:ndist]

        if b.ops:                                # anchored ops: the pair rule
            ops, ll, dl = self._anchored_ops(a, b, ll, dl)
        else:
            ops = [Op(k, n, b.line) for k, n in
                   length_ops(ll, nlit - 1) + length_ops(dl, ndist - 1)]
        derived_clc, _ = clc_lengths([(_kind(o), o.n) for o in ops])
        self._write_header(a, b, nlit, ndist, derived_clc, ops)
        self.bb.litlen, self.bb.dist = ll, dl
        self.bb.hlit, self.bb.hdist = nlit, ndist
        return HuffmanTable(tuple(ll)), HuffmanTable(tuple(dl))

    def _anchored_ops(self, a: str, b: Block, ll: list[int], dl: list[int]):
        """Hand-set ops anchored at their length entries, derived ops (zlib's
        run-length encoding of the intended lengths) in the gaps. Returns the
        ops and the lengths a decoder gets from them: where an anchor says
        something else than the intended lengths, the anchor wins, and that's
        reported. An anchor that starts inside the one before is pushed back
        to where that one ends (reported too)."""
        nlit = len(ll)
        want = ll + dl
        total = len(want)
        eff: list[int] = []                      # what the ops make, so far
        ops: list[Op] = []

        def gap(upto: int) -> None:
            while len(eff) < upto:
                at = len(eff)
                # Runs don't cross from the literal/length table into the
                # distance table in zlib's encoding; neither do derived gaps.
                end = min(upto, nlit) if at < nlit else upto
                seg = [want[i] if i < total else 0 for i in range(at, end)]
                prev = -1 if at in (0, nlit) else eff[-1]
                ops.extend(Op(k, n, b.line) for k, n in length_ops(seg, len(seg) - 1, prev))
                eff.extend(seg)

        for op in sorted(b.ops, key=lambda o: o.at):
            if op.at < len(eff):
                self.problem("odd", f"the op anchored at entry {op.at} starts inside the "
                             f"one before; it's pushed back to entry {len(eff)}",
                             f"{a}.ops@{op.at}", op.line)
            gap(op.at)
            start = len(eff)
            if op.kind == "lens":
                vals = [op.n]
            elif op.kind == "repeat":
                # With nothing before it, the read-back says so, and which
                # readers repeat a 0 (E6.2: this said it a second time).
                vals = [eff[-1] if eff else 0] * op.n
            else:
                vals = [0] * op.n
            ops.append(op)
            eff.extend(vals)
            wrong = [i for i, v in enumerate(vals, start) if i < total and want[i] != v]
            for i in wrong:          # named by its line's anchor: `@85 lens 5*20`
                name, sym = ("litlen", i) if i < nlit else ("dist", i - nlit)
                head = min(o.at for o in b.ops if o.line == op.line)
                self.bb.by_op.setdefault(name, {})[sym] = (head, want[i])
            if wrong:
                i = wrong[0]
                sym = f"litlen {i}" if i < nlit else f"dist {i - nlit}"
                self.problem("odd", f"the op at entry {op.at} ({_kind(op)} {op.n}) makes "
                             f"{nof(len(wrong), 'length')} differ from the derived ones, first "
                             f"entry {i} ({sym}): {eff[i]}, not {want[i]}",
                             f"{a}.ops@{op.at}", op.line)
        gap(total)
        # With hlit or hdist hand-set, _count_lie weighs what the ops make
        # against what the header says (E6.1: this said "hlit + hdist is 266"
        # where the header said 261 + 31 = 292, the 292 the ops made).
        if len(eff) > total and "hlit" not in b.set and "hdist" not in b.set:
            self.problem("error", f"the length ops make {len(eff)} entries but hlit + hdist "
                         f"is {total}: a decoder stops at the extra ones"
                         f"{_split_fix(len(eff), nlit, total - nlit)}", f"{a}.ops",
                         b.ops[-1].line)
        return ops, eff[:nlit], eff[nlit:total]

    def _pins(self, a: str, b: Block, name: str, table: list[int], entries: dict,
              counts: list[int], max_bits: int) -> None:
        """Pinned codes: solve the derived lengths so every pin gets its code
        and the table is complete. If it can't be done, say so, with codes
        that would work, and keep the keep lengths."""
        pins = {s: v for s, v in entries.items() if isinstance(v, str)}
        fixed = {s: v for s, v in entries.items() if isinstance(v, int)}
        freqs = _solve_for(entries, counts)
        try:
            lengths = solve_pins(len(table), freqs, fixed, pins, max_bits)
        except PinError as e:
            # Suggest codes for the pin written last: the one just added.
            lines = {} if name == "clc" else {s: v.line for s, v in getattr(b, name).items()}
            last = max(pins, key=lambda s: (lines.get(s, 0), s))
            tip = suggest_pins(len(table), freqs, fixed, pins, last, max_bits)
            more = (f"; for symbol {last}, {len(pins[last])}-bit codes that work: "
                    + ", ".join(tip)) if tip else ""
            self.problem("error", f"can't pin {name} codes: {e}{more}", f"{a}.{name}", b.line)
            return
        for s in range(len(table)):
            if not isinstance(entries.get(s), (int, str)):   # derived, or ?
                table[s] = lengths.get(s, 0)
        self.bb.filled[name] = set(lengths)
        self.bb.pinned[name] = dict(pins)
        if not any(freqs.values()):
            self.bb.spares[name] = {s for s in freqs if s not in lengths}

    def _fill(self, a: str, b: Block, name: str, table: list[int], written: dict,
              counts: list[int], max_bits: int) -> None:
        """Fill mode: the derived, used symbols take exactly the space the
        hand-set ones leave. If that can't be done, the table keeps its keep
        lengths and the problem says why."""
        full = 1 << max_bits
        used = sum(full >> l for l in written.values() if isinstance(l, int) and l)
        freqs = _solve_for(written, counts)
        if not freqs and used == full:
            # E6.6: nothing to fill with and no space left: the hand-set
            # lengths are the whole table, so every derived length is 0. (It
            # said "can't fill: no symbols to fill with" and kept the keep
            # lengths, zlib's dummy code for symbol 0 among them, which
            # oversubscribed a table the hand-set lengths had made complete.)
            for s in range(len(table)):
                if not isinstance(written.get(s), int):
                    table[s] = 0
            self.bb.filled[name] = set()
            return
        try:
            lengths = fill_lengths(freqs, full - used, max_bits)
        except FillError as e:
            self.problem("odd", f"can't fill {name}: {e}; its derived lengths are kept "
                         "instead", f"{a}.{name}", b.line)
            return
        for s in range(len(table)):
            if not isinstance(written.get(s), int):
                table[s] = lengths.get(s, 0)
        self.bb.filled[name] = set(lengths)

    def _header_from_ops(self, a: str, b: Block) -> tuple[HuffmanTable, HuffmanTable]:
        seq = _ops_seq(b.ops)
        total = len(seq)

        hlit_v, hdist_v = b.set.get("hlit"), b.set.get("hdist")
        if hlit_v is None and hdist_v is None:
            raise BuildError(b.line, f"the length ops make {total} entries; set hlit or "
                             "hdist so they can be split into literal/length and distance")
        hlit = hlit_v.value if hlit_v else total - hdist_v.value
        hdist = hdist_v.value if hdist_v else total - hlit
        for name, v, lo, hi in (("hlit", hlit, 257, 288), ("hdist", hdist, 1, 32)):
            if not lo <= v <= hi:
                raise BuildError(b.line, f"the length ops make {total} entries, which leaves "
                                 f"{name} at {v}; it holds {lo}..{hi}")
        derived_clc, _ = clc_lengths([(_kind(o), o.n) for o in b.ops])
        self._write_header(a, b, hlit, hdist, derived_clc, b.ops)
        # Said where the ops end: where a decoder runs out of them (or stops).
        if hlit + hdist != total:
            self.problem("error", f"the length ops make {total} entries but hlit + hdist "
                         f"is {hlit + hdist}{_split_fix(total, hlit, hdist)}", f"{a}.ops",
                         b.ops[0].line if b.ops else b.line)

        for name in ("litlen", "dist"):
            if name in b.fill:
                self.problem("odd", f"fill {name} does nothing here: the hand-set length "
                             "ops are the lengths", f"{a}.{name}", b.line)
        seq = (seq + [0] * (hlit + hdist))[:hlit + hdist]
        self.bb.litlen, self.bb.dist = seq[:hlit], seq[hlit:]
        self.bb.hlit, self.bb.hdist = hlit, hdist
        litlen = HuffmanTable(tuple(seq[:hlit]))
        dist = HuffmanTable(tuple(seq[hlit:]))
        for name, table, written in (("litlen", litlen, b.litlen), ("dist", dist, b.dist)):
            # `?` entries are moot while the ops are hand-set (they come back
            # into play when the ops are released): one problem a table.
            moot = sorted(s for s, v in written.items() if v.value is None)
            if moot:
                one = len(moot) == 1
                self.problem("odd", f"{name} {_spans(moot)} {'is' if one else 'are'} ? but "
                             "the hand-set length ops decide every length here",
                             f"{a}.{name}[{moot[0]}]" if one else f"{a}.{name}",
                             written[moot[0]].line)
            for s, v in written.items():
                got = table.lengths[s] if s < len(table.lengths) else 0
                if v.value is None:
                    continue
                if isinstance(v.value, str):
                    code = table.code_str(s) if s in table.codes else "none"
                    if code != v.value:
                        self.problem("error", f"{name} {s} is pinned to {v.value} but the "
                                     f"hand-set length ops give it {code}",
                                     f"{a}.{name}[{s}]", v.line)
                    continue
                if got != v.value:
                    self.problem("error", f"{name} {s} is set to {v.value} but the length "
                                 f"ops make it {got}", f"{a}.{name}[{s}]", v.line)
        return litlen, dist

    def _count_lie(self, a: str, b: Block, hlit: int, hdist: int, nlit: int,
                   ndist: int, ops: list[Op]) -> None:
        """A hand-set hlit / hdist that doesn't match what the length ops send.
        A lie moves only its own bits, so say what a decoder will do with it.
        `nlit` / `ndist` are the tables' own counts; the ops can send more
        (an anchored op past the last entry: E6.1), and what they send is
        what a decoder gets."""
        said = hlit + hdist
        sent = sum(1 if o.kind == "lens" else o.n for o in ops)
        if said == sent and hlit == nlit:
            return                  # the anchored entries past the end are what hdist says

        def after(entry: int, n: int) -> str:
            # The op whose lengths end at `entry`: the insert goes after it.
            at = 0
            for k, o in enumerate(ops):
                at += 1 if o.kind == "lens" else o.n
                if at == entry:
                    return (f": insert `lens {'0*' + str(n) if n > 1 else '0'}` after op "
                            f"{k}, the op that writes it")
                if at > entry:
                    break
            return ""

        if said > sent:
            n = hlit - nlit if hlit > nlit else hdist - ndist
            fix = ""
            if sent == nlit + ndist and hlit > nlit:
                fix = (f" (to really send {hlit}, give litlen {hlit - 1} a length, or send "
                       f"{nof(n, 'zero length')} after litlen {nlit - 1}"
                       f"{after(nlit, n)})")
            elif sent == nlit + ndist and hdist > ndist:
                fix = (f" (to really send {hdist}, give dist {hdist - 1} a length, or send "
                       f"{nof(n, 'zero length')} after dist {ndist - 1}"
                       f"{after(sent, n)})")
            what = f"a decoder reads {said - sent} more from the bits after them{fix}"
        elif said < sent:
            at = 0
            for o in ops:
                n = 1 if o.kind == "lens" else o.n
                if at < said < at + n:
                    # E6.3: a run past the last entry is one op; a decoder
                    # reads it and stops there (every reader 6a ran), and the
                    # read-back says so at its bit.
                    return
                at += n
            what = (f"a decoder stops after {said} and reads the {sent - said} left over "
                    "as the block's data")
        elif hlit < nlit:
            n = nlit - hlit
            what = (f"a decoder reads the last literal/length length as a distance length"
                    if n == 1 else f"a decoder reads the last {n} literal/length lengths as "
                    "distance lengths")
        else:
            n = hlit - nlit
            what = (f"a decoder reads the first distance length as a literal/length length"
                    if n == 1 else f"a decoder reads the first {n} distance lengths as "
                    "literal/length lengths")
        name = "hlit" if hlit != nlit else "hdist"
        v = b.set.get(name)
        sends = f"{nlit} + {ndist} = {sent}" if sent == nlit + ndist else f"{sent}"
        self.problem("odd", f"the header says {hlit} + {hdist} = {said} code lengths, the "
                     f"length ops send {sends}: {what}", f"{a}.{name}",
                     v.line if v is not None else b.line)

    def _write_header(self, a: str, b: Block, nlit: int, ndist: int,
                      derived_clc: list[int], ops: list[Op]) -> None:
        clc = list(derived_clc)
        if b.clc is not None:
            for s, l in b.clc.items():
                clc[s] = len(l) if isinstance(l, str) else (l or 0)
        if b.clc and any(isinstance(v, str) for v in b.clc.values()):
            counts = [0] * 19
            for op in ops:
                counts[_op_code(op)[0]] += 1
            self._pins(a, b, "clc", clc, dict(b.clc), counts, 7)
        elif "clc" in b.fill or (b.clc and any(v is None for v in b.clc.values())):
            counts = [0] * 19
            for op in ops:
                counts[_op_code(op)[0]] += 1
            self._fill(a, b, "clc", clc, dict(b.clc or {}), counts, 7)
        last = max((k for k, s in enumerate(CODE_LENGTH_ORDER) if clc[s]), default=-1)
        hlit = self.setv(b, "hlit", nlit)
        hdist = self.setv(b, "hdist", ndist)
        if (hlit, hdist) != (nlit, ndist):
            self._count_lie(a, b, hlit, hdist, nlit, ndist, ops)
        hclen = self.setv(b, "hclen", max(4, last + 1))
        self.bb.clc, self.bb.ops, self.bb.hclen = clc, list(ops), max(4, last + 1)

        self.int(hlit - 257, 5, f"{a}.hlit", ("hlit", hlit))
        self.int(hdist - 1, 5, f"{a}.hdist", ("hdist", hdist))
        self.int(hclen - 4, 4, f"{a}.hclen", ("hclen", hclen))
        for k in range(hclen):
            s = CODE_LENGTH_ORDER[k]
            self.int(clc[s], 3, f"{a}.clc[{s}]", ("clc", s, clc[s]))
        for k in range(hclen, 19):
            s = CODE_LENGTH_ORDER[k]
            if clc[s]:
                # T11.7: filed under what does it, so f3 on it releases HCLEN.
                self.problem("error", f"clc {s}:{clc[s]} isn't sent: hclen {hclen} stops "
                             "before it", f"{a}.hclen", b.clc_line or b.line)

        clt = HuffmanTable(tuple(clc))
        w = self.w
        for k, op in enumerate(ops):
            label = f"{a}.ops[{k}]"
            sym, extra, nx = _op_code(op)
            code = clt.codes.get(sym)
            if code is None:
                # T11.6: say the way out when the code-length code is hand-set.
                self.problem("error", f"length op {op.kind} {op.n} needs code-length "
                             f"symbol {sym}, which has no code; nothing written"
                             + (" (the code-length code is hand-set: f7's code-length code "
                                "tab, R derives it from the ops)" if b.clc else ""),
                             label, op.line)
                continue
            start = w.pos
            with w.span(label):
                w.code(*code)
                w.int(extra, nx)
            self.items.append(Item(start, w.pos, ("op", sym, op.n), label))

    # ---- tokens -----------------------------------------------------------------

    def tokens(self, a: str, tokens: list[Token], litlen: HuffmanTable | None,
               dist: HuffmanTable | None) -> None:
        w = self.w
        for t in tokens:
            label = f"{a}.tok@{len(self.history)}"
            if t.kind in ("code", "bits"):
                start = w.pos
                w.bitstr(t.bits, label)
                self.items.append(Item(start, w.pos, ("raw", t.bits), label))
                continue
            if litlen is None:
                self.problem("error", f"a reserved block has no tables; {t.kind} written as "
                             "nothing (use bits)", label, t.line)
                _produce(self.history, t, self.base, self.dictionary)
                continue
            if t.kind == "literal":
                codes, items, history = litlen.codes, self.items, self.history
                if self.lean:
                    pat = _code_bits(litlen)
                    if all(byte in pat for byte in t.data):
                        bits = w.bits
                        for byte in t.data:
                            bits += pat[byte]
                        history += t.data
                        continue
                for byte in t.data:
                    label = f"{a}.tok@{len(history)}"
                    if byte in codes or self._code(litlen, byte, "literal", label, t,
                                                   _ch(byte)):
                        start = w.pos
                        w.code(*codes[byte], label)
                        items.append(Item(start, w.pos, ("literal", byte), label))
                    history.append(byte)
            elif t.kind == "end":
                if self._code(litlen, END_OF_BLOCK, "literal/length", label, t,
                              "end-of-block"):
                    start = w.pos
                    w.code(*litlen.codes[END_OF_BLOCK], label)
                    self.items.append(Item(start, w.pos, ("eob",), label))
            else:
                lsym, lextra, lnx, dsym, dextra, dnx = match_symbols(t)
                what = f"match {t.length} {t.distance}"
                ok = self._code(litlen, lsym, "literal/length", label, t, what)
                ok = self._code(dist, dsym, "distance", label, t, what) and ok
                if ok:
                    start = w.pos
                    with w.span(label):
                        w.code(*litlen.codes[lsym])
                        w.int(lextra, lnx)
                        w.code(*dist.codes[dsym])
                        w.int(dextra, dnx)
                    self.items.append(Item(start, w.pos,
                                           ("match", t.length, t.distance, lsym, dsym), label))
                _produce(self.history, t, self.base, self.dictionary)

    def _code(self, table: HuffmanTable, sym: int, tname: str, label: str,
              t: Token, what: str) -> bool:
        if sym in table.codes:
            return True
        # The way out, said (T8.5): a disassembled file's table is its own.
        why = (" (the hand-set length ops decide every length: give it one on the length "
               f"ops tab, or release them: f3 {label.split('.')[0]}.header)"
               if self.hand_ops else "")
        self.problem("error", f"{what}: {tname} symbol {sym} has no code in this "
                     f"block's table{why}; nothing written", label, t.line)
        return False


def _solve_for(entries: dict, counts: list[int]) -> dict[int, int]:
    """The symbols fill or the pin solver chooses lengths for: every used
    symbol nobody hand-set, and every `?` symbol, at frequency 0 if unused
    (so they get the longest codes that fit)."""
    freqs = {s: c for s, c in enumerate(counts) if c and s not in entries}
    for s, v in entries.items():
        if v is None:
            freqs[s] = counts[s] if s < len(counts) else 0
    return freqs


def _kind(op: Op) -> str:
    return "zeros" if op.kind.startswith("zeros") else op.kind


def _produce(out: bytearray, t: Token, base: int = 0, before: bytes = b"") -> None:
    """Append what a token is meant to produce. Raw bits produce nothing known;
    copies from before the start (of this gzip member: `base`) read `before`,
    a preset dictionary, back from its end, then zeros, like the read-back."""
    if t.kind == "literal":
        out += t.data
    elif t.kind == "match":
        n, d = t.length, t.distance
        start = len(out) - d
        if start >= base:
            # A copy is periodic with period d (it may read what it writes):
            # the d bytes it starts from, repeated, cut to its length.
            src = out[start:start + d]
            out += (src * (n // d + 1))[:n] if d < n else src[:n]
            return
        for _ in range(n):
            src = len(out) - d
            back = base - src                  # 1: the dictionary's last byte
            out.append(out[src] if src >= base else
                       before[-back] if back <= len(before) else 0)


def _ops_seq(ops: list[Op]) -> list[int]:
    """The code lengths a run of length ops writes, in order."""
    seq: list[int] = []
    for op in ops:
        if op.kind == "lens":
            seq.append(op.n)
        elif op.kind == "repeat":
            seq.extend([seq[-1] if seq else 0] * op.n)
        else:
            seq.extend([0] * op.n)
    return seq


def _ops_coder(b: Block):
    """For a dynamic block whose length ops are hand-set (a disassembled
    file's own table): `can(table, sym)`, whether that table has a code for
    `sym`. The ops don't depend on the tokens, so this is known before
    them. None when the lengths are derived (they code whatever is used) or
    hlit / hdist can't split them."""
    if b.kind != "dynamic" or not b.ops_set:
        return None
    seq = _ops_seq(b.ops)
    hlit_v, hdist_v = b.set.get("hlit"), b.set.get("hdist")
    if hlit_v is None and hdist_v is None:
        return None
    hlit = hlit_v.value if hlit_v else len(seq) - hdist_v.value
    hdist = hdist_v.value if hdist_v else len(seq) - hlit
    if hlit < 0 or hdist < 0:
        return None
    seq = (seq + [0] * (hlit + hdist))[:hlit + hdist]
    tables = {"litlen": seq[:hlit], "dist": seq[hlit:]}

    def can(table: str, sym: int) -> bool:
        have = tables[table]
        return sym < len(have) and have[sym] > 0
    return can


def _code_bits(table: HuffmanTable) -> dict[int, bytes]:
    """Each symbol's code as the bits the writer appends (made once a table)."""
    pat = getattr(table, "_irr_bits", None)
    if pat is None:
        pat = {}
        for sym, (code, n) in table.codes.items():
            pat[sym] = bytes((code >> i) & 1 for i in range(n - 1, -1, -1))
        table._irr_bits = pat
    return pat


def _ch(v: int) -> str:
    return char_word(v)                  # plainly: '\' (not '\\'); "'" for a quote


@dataclass
class PatchMark:
    """Where a raw bit patch landed, and what it did (T7.2).

    The fields a patch touches keep their names and what was built (an
    overwrite used to turn them into raw bits labelled "patch@LINE", so a
    patched HLIT left the field list and ctrl+f called the rest of a
    patched code "(padding)"). This says which bits changed instead.
    """
    index: int                  # pN: patch lines counted from 0, in file order
    text: str                   # as written, after `patch `
    op: str                     # overwrite / insert / delete
    line: int
    start: int = 0              # its bits in the patched stream, [start, end);
    end: int = 0                # a delete is where the bits were (start == end)
    old: str = ""               # the bits it replaced or deleted ("" for an insert)
    pad: int = 0                # an overwrite past the stream's end: how many of its
                                # bits were the zero padding after it (E6.8)
    new: str = ""               # the bits it wrote ("" for a delete)
    # (label, how, meaning) of the fields it changed: how is "part" (some
    # bits) or "whole" (a delete took all of them); an insert between
    # fields names the one after it: "before".
    hits: list = field(default_factory=list)
    applied: bool = False
    effect: dict = field(default_factory=dict)   # what a decoder makes of it


def patch_text(p: Patch) -> str:
    anchor = p.address + (f"+{p.offset}" if p.offset else "")
    return f"{anchor} delete {p.count}" if p.op == "delete" else f"{anchor} {p.op} 0b{p.bits}"


def _bitstr(bits) -> str:
    return "".join("1" if b else "0" for b in bits)


def _apply_patches(asm: _Assembler, patches: list[Patch], cuts: list | None = None,
                   member_ends: list[int] | None = None) -> list[PatchMark]:
    """Raw bit edits, applied last. Each is anchored to a field's first bit
    plus an offset. Later positions first, so earlier ones don't move.

    In a gzip with members (`cuts`: each one's first bit and output start,
    `member_ends`: where each one's bits end, before its padding), a patch
    stays in the member its field is in: a delete stops at the member's end,
    an overwrite past it makes the member longer, and a member that gets
    longer or shorter is padded again to a byte boundary, so the members
    after it move by whole bytes and `cuts` (updated here) still says where
    each starts (E1.3: a delete in member 0 shifted member 1's bits).

    The assembler's items (what was written, for the divergence check) keep
    what was built: an overwrite leaves them as they were (their bits
    changed, which the returned marks say), an insert inside a field makes
    it longer and one between fields is raw bits of its own (labelled pN),
    a delete trims what it cuts into and drops what it takes whole, and
    whatever comes after an insert or delete shifts with it.
    """
    from ..verdict import describe
    w = asm.w
    starts = {}
    for s in w.spans:
        starts.setdefault(s.label, s.start)
    marks = [PatchMark(k, patch_text(p), p.op, p.line) for k, p in enumerate(patches)]
    m_start = [c[0] for c in cuts] if cuts else [0]
    m_end = list(member_ends) if member_ends else [w.pos]
    several = len(m_start) > 1

    def member_of(bit: int) -> int:
        return max(i for i, c in enumerate(m_start) if c <= bit)
    placed = []
    for k, p in enumerate(patches):
        if p.address not in starts:
            asm.problems.append(Problem(
                "error", f"{marks[k].text}: {p.address} isn't in the stream (any more); "
                "not applied", f"p{k}", None, p.line))
            continue
        placed.append((starts[p.address] + p.offset, k, p))
    for pos, k, p in sorted(placed, key=lambda x: -x[0]):
        m = marks[k]
        mi = member_of(starts[p.address])
        old_end = m_end[mi]
        if pos > old_end:
            whose = f"member {mi}'s stream" if several else "the stream"
            asm.problems.append(Problem("error", f"{m.text}: bit {pos} is past the end of "
                                        f"{whose} ({nof(old_end - m_start[mi], 'bit')}); "
                                        "not applied", f"p{k}", None, p.line))
            continue
        new = bytearray(ord(c) - 48 for c in p.bits)
        items: list[Item] = []
        if p.op == "overwrite":
            end = pos + len(new)
            m.old = _bitstr(w.bits[pos:min(end, old_end)])
            if end > old_end:          # E6.8: past the end, first the byte's padding
                m.pad = min(end, old_end + (-old_end) % 8) - old_end
            # Past the member's end, its bits get longer (and what follows moves).
            w.bits[pos:min(end, old_end)] = new
            shift, cut = max(0, end - old_end), old_end
            for it in asm.items:
                if it.end > pos and it.start < end and it.start < old_end:
                    m.hits.append((it.label, "part", describe(it.key)))
                    if it.key[0] == "raw":
                        it = Item(it.start, it.end, ("raw", _bitstr(w.bits[it.start:it.end])),
                                  it.label)
                elif shift and it.start >= old_end:
                    it = Item(it.start + shift, it.end + shift, it.key, it.label)
                items.append(it)
            if end > old_end:              # written on past the end: bits of its own
                items.append(Item(old_end, end, ("raw", _bitstr(w.bits[old_end:end])),
                                  f"p{k}"))
        elif p.op == "insert":
            n = len(new)
            w.bits[pos:pos] = new
            shift, cut = n, pos
            inside = False
            for it in asm.items:
                if it.end <= pos:
                    items.append(it)
                elif it.start < pos:       # inside a field: the field gets longer
                    inside = True
                    m.hits.append((it.label, "part", describe(it.key)))
                    key = ("raw", _bitstr(w.bits[it.start:it.end + n])) \
                        if it.key[0] == "raw" else it.key
                    items.append(Item(it.start, it.end + n, key, it.label))
                else:
                    if not inside and not m.hits:
                        m.hits.append((it.label, "before", describe(it.key)))
                    items.append(Item(it.start + n, it.end + n, it.key, it.label))
            if not inside:
                items.append(Item(pos, pos + n, ("raw", p.bits), f"p{k}"))
        else:
            end = min(pos + p.count, old_end)
            n = end - pos
            m.old = _bitstr(w.bits[pos:end])
            del w.bits[pos:end]
            shift, cut = -n, end
            for it in asm.items:
                if it.end <= pos:
                    items.append(it)
                elif it.start >= end:
                    items.append(Item(it.start - n, it.end - n, it.key, it.label))
                elif pos <= it.start and it.end <= end:
                    m.hits.append((it.label, "whole", describe(it.key)))   # gone with the bits
                else:
                    m.hits.append((it.label, "part", describe(it.key)))
                    gone = min(it.end, end) - max(it.start, pos)
                    a = min(it.start, pos)
                    key = ("raw", _bitstr(w.bits[a:it.end - gone])) \
                        if it.key[0] == "raw" else it.key
                    items.append(Item(a, it.end - gone, key, it.label))
        items.sort(key=lambda it: (it.start, it.end))
        asm.items = items
        m.applied = True
        m.start, m.end = pos, pos + len(new)
        m.new = p.bits
        # Marks placed already (later in the stream) move with this one.
        for o in marks:
            if o is m or not o.applied or not shift:
                continue
            if o.start >= cut:
                o.start += shift
                o.end += shift
            elif o.start >= pos and shift < 0:         # deleted under it
                o.start = pos
                o.end = max(pos, o.end + shift)
        for s in w.spans:
            if s.start >= cut:
                s.start += shift
                s.end += shift
        if not shift:
            continue
        m_end[mi] = old_end + shift
        if mi + 1 < len(m_start):
            # The member's padding again, so the next one starts on a byte.
            end2 = m_end[mi]
            pad_old = m_start[mi + 1] - old_end
            pad_new = (-end2) % 8
            w.bits[end2:end2 + pad_old] = bytes(pad_new)
            more = pad_new - pad_old
            if more:
                asm.items = [it if it.start < end2 else
                             Item(it.start + more, it.end + more, it.key, it.label)
                             for it in asm.items]
                for o in marks:
                    if o.applied and o is not m and o.start >= end2:
                        o.start += more
                        o.end += more
                for s in w.spans:
                    if s.start >= end2:
                        s.start += more
                        s.end += more
            for j in range(mi + 1, len(m_start)):
                m_start[j] += shift + more
                m_end[j] += shift + more
    if cuts:
        cuts[:] = [(m_start[j], c[1]) for j, c in enumerate(cuts)]
    return marks


_TOK_AT = re.compile(r"^b\d+\.tok@(\d+)$")


def _out_len(key: tuple) -> int:
    return 1 if key[0] == "literal" else key[1] if key[0] == "match" else 0


def _bits_word(a: int, n: int) -> str:
    return f"bit {a}" if n == 1 else f"bits {a}..{a + n - 1}"


def _were(m: PatchMark, n: int) -> str:
    """What an overwrite's n bits were: the stream's own bits, then past its
    end the zero padding to the byte boundary, then nothing (bits that make
    the stream longer). E6.8: past the end it said "they were 0b", an empty
    string, over a final block's padding bits (ctrl+f x on one)."""
    k = len(m.old)
    if k == n:
        return f"{'it was' if n == 1 else 'they were'} {m.old if n == 1 else '0b' + m.old}"
    more = n - k - m.pad
    pad = f"padding after the stream's end, {'0' if m.pad == 1 else '0b' + '0' * m.pad}"
    if not k and not more:
        return f"{'it was' if n == 1 else 'they were'} {pad}"
    said = [f"{k} {'was' if k == 1 else 'were'} {m.old if k == 1 else '0b' + m.old}"] if k \
        else []
    if m.pad:
        said.append(f"{m.pad} {'was' if m.pad == 1 else 'were'} {pad}")
    if more:
        said.append(f"{more} {'is' if more == 1 else 'are'} new: the stream gets "
                    f"{nof((more + 7) // 8, 'byte')} longer")
    return "; ".join(said)


def _patch_effects(marks: list[PatchMark], built: list[Item], trace: Trace,
                   intended: bytes) -> list[Problem]:
    """What a decoder makes of each patch, as a problem (T7.4, T7.5): what it
    reads where the patch is, whether it gets back in step and where, how
    far the output moved. A flipped bit in a man page's first code was
    "diverges at bit 460" (four bits after it) and "problems (0)": nothing
    said a decoder read ' ' where '.' was built, then five bytes nobody
    built, then the rest one byte later."""
    from bisect import bisect_right as after
    from ..verdict import describe
    read = trace.items
    read_at: dict[int, Item] = {}
    for r in read:
        read_at.setdefault(r.start, r)
    rstarts = [r.start for r in read]
    live = [b for b in built if b.end > b.start]
    bends = [b.end for b in live]

    def matched(b: Item) -> bool:
        if b.key[0] == "raw":
            # Raw bits mean nothing of their own: they're read as built if what
            # a decoder reads from them stays inside them.
            i = after(rstarts, b.start - 1)
            while i < len(read) and read[i].start < b.end:
                if read[i].end > b.end:
                    return False
                i += 1
            return True
        r = read_at.get(b.start)
        return r is not None and r.end == b.end and r.key == b.key

    ok = [matched(b) for b in live]
    bstarts = [b.start for b in live]
    applied = sorted((m for m in marks if m.applied), key=lambda m: (m.start, m.index))
    out = []
    for n_, m in enumerate(applied):
        nxt = next((o.start for o in applied[n_ + 1:] if o.start > m.start), None)
        stop = len(live) if nxt is None else after(bstarts, nxt - 1)
        first = after(bends, m.start)              # first field that ends after it
        hi = max(m.end, m.start + 1)
        touched = [k for k in range(first, min(stop, len(live))) if live[k].start < hi]
        check = touched + ([touched[-1] + 1] if touched and touched[-1] + 1 < stop else
                           [first] if not touched and first < stop else [])
        div = next((k for k in check if not ok[k]), None)
        hits = m.hits
        what = ", ".join(f"{lab} ({mean})" for lab, _, mean in hits[:2]) + (
            f" and {nof(len(hits) - 2, 'more field')}" if len(hits) > 2 else "")
        if m.op == "overwrite":
            n = len(m.new)
            same = m.old == m.new[:len(m.old)] and len(m.old) == n
            does = (f"changes nothing: {_bits_word(m.start, n)} "
                    f"{'is' if n == 1 else 'are'} already {m.new if n == 1 else '0b' + m.new}"
                    if same else
                    f"sets {_bits_word(m.start, n)} to {m.new if n == 1 else '0b' + m.new} "
                    f"({_were(m, n)})" + (f", in {what}" if what else ""))
        elif m.op == "insert":
            n = len(m.new)
            where = next((h for h in hits), None)
            does = (f"puts {nof(n, 'bit')} (0b{m.new}) at bit {m.start}"
                    + (f", inside {where[0]} ({where[2]})" if where and where[1] == "part" else
                       f", before {where[0]} ({where[2]})" if where else ", after everything"))
        else:
            n = len(m.old)
            whole = [f"{lab} ({mean})" for lab, how, mean in hits if how == "whole"]
            part = [f"{lab} ({mean})" for lab, how, mean in hits if how == "part"]
            bits = f"{nof(n, 'bit')} at bit {m.start}" if n else "nothing (the stream ends there)"
            does = f"deletes {bits}" + (
                ": all of " + ", ".join(whole[:3]) + (" ..." if len(whole) > 3 else "")
                if whole else "") + (
                ("; " if whole else ": ") + "part of " + ", ".join(part[:2]) if part else "")
        m.effect = {"does": does, "diverge": None, "resync": None}
        if div is None:
            tail = "" if m.op == "overwrite" and same else \
                "; a decoder reads the rest as built"
            if m.end > m.start and tail:
                # Bits of its own, read in step: say what they read as.
                got = [describe(r.key) for r in read if m.start <= r.start and r.end <= m.end]
                if got:
                    tail = ("; a decoder reads them as " + ", ".join(got[:3])
                            + (f" and {nof(len(got) - 3, 'more code')}" if len(got) > 3 else "")
                            + ", then the rest as built")
            m.effect["text"] = does + tail
            out.append(Problem("note", f"{m.text} {does}{tail}", f"p{m.index}", m.start,
                               m.line))
            continue
        b = live[div]
        # What a decoder has where things part: for raw bits, the first thing
        # it reads from them that runs on past them; for a field, what it
        # reads over the field's first bit (or next, if it stopped short).
        if b.key[0] == "raw":
            i = after(rstarts, b.start - 1)
            while i < len(read) and read[i].end <= b.end:
                i += 1
            r = read[i] if i < len(read) and read[i].start < b.end else None
        else:
            j = after(rstarts, b.start) - 1
            r = read[j] if 0 <= j < len(read) and read[j].end > b.start else \
                read[j + 1] if j + 1 < len(read) else None
        d = min(b.start, r.start) if r is not None else b.start
        m.effect["diverge"] = d
        if r is None:
            msg = (f"a decoder stops before bit {d} ({trace.error or 'the stream ends'}), "
                   f"where you built {describe(b.key)} ({b.label})")
        else:
            msg = f"a decoder reads {describe(r.key)} at bit {d}"
            if b.key[0] != "raw" and r.start == b.start:
                msg += f" where you built {describe(b.key)}"
            # Back in step: from some field on, everything up to the next
            # patch (or the end) is read as built.
            k = stop
            while k > div and ok[k - 1]:
                k -= 1
            if k < stop and k > div and (nxt is not None or trace.status == "end" or
                                         trace.bit_end >= live[stop - 1].end):
                R = live[k]
                between = after(rstarts, R.start - 1) - after(rstarts, d - 1)
                m.effect["resync"] = R.start
                msg += (f", then {nof(between - 1, 'more code')} you didn't build,"
                        if between > 1 else ",")
                msg += f" and is back in step at bit {R.start} ({R.label})"
                rr = read_at.get(R.start)
                pb = _TOK_AT.match(R.label)
                pr = _TOK_AT.match(rr.label) if rr is not None else None
                if pb and pr:
                    delta = int(pr.group(1)) - int(pb.group(1))
                    span = sum(_out_len(x.key) for x in live[k:stop])
                    a, c = int(pr.group(1)), int(pb.group(1))
                    got, want = trace.output[a:a + span], intended[c:c + span]
                    nd = sum(1 for x, y in zip(got, want) if x != y) + abs(len(got) - len(want))
                    m.effect["shift"] = delta
                    msg += ": from there it makes what you built" + (
                        f", {nof(abs(delta), 'byte')} {'later' if delta > 0 else 'earlier'}"
                        if delta else "") + (
                        f", but {nof(nd, 'byte')} of it differ{'s' if nd == 1 else ''} "
                        "(matches that copy from what changed)" if nd else "")
                if trace.status != "end" and trace.bit_end >= R.start:
                    msg += f"; it stops at bit {trace.bit_end}: {trace.error}"
            elif trace.status != "end" and trace.bit_end >= d:
                msg += (f" and doesn't get back in step: it stops at bit {trace.bit_end}: "
                        f"{trace.error}")
            else:
                msg += (" and doesn't get back in step before "
                        + ("the next patch" if nxt is not None else "the end"))
        m.effect["text"] = msg
        out.append(Problem("odd", f"{m.text}: {msg}", f"p{m.index}", d, m.line))
    return out


def _with_dictionary(project: Project, policy: Policy) -> Policy:
    """A preset dictionary (file.dictionary) is what a match before the start
    reads; past its start is an error, as in zlib."""
    v = project.fields.get("file.dictionary")
    return policy if v is None else policy.with_(too_far="dictionary", dictionary=v.value)


@contextmanager
def no_gc():
    """Python's cycle collector off while a build makes its objects (E4.8):
    it re-scans every object alive each time it runs, and with earlier
    builds held (undo, the cache) that was half a 1,000-block build's time.
    A build leaves no cycles to collect; plain reference counting frees it."""
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was:
            gc.enable()


def build(project: Project, policy: Policy = PERMISSIVE) -> Build:
    with no_gc():
        return _build(project, policy)


def _build(project: Project, policy: Policy = PERMISSIVE) -> Build:
    policy = _with_dictionary(project, policy)
    asm = _Assembler(project)
    if not project.blocks:
        raise BuildError(1, "no blocks: a DEFLATE stream has at least one")
    starts = [0] + [m.value for m in project.members]         # first block of each member
    ends = starts[1:] + [len(project.blocks)]
    cuts: list[tuple[int, int]] = []                           # (bit start, output start)
    member_ends: list[int] = []
    for k, (first, stop) in enumerate(zip(starts, ends)):
        if k:
            # A member's stream ends on a byte boundary; its header follows.
            asm.w.int(0, asm.w.pad_bits())
            asm.base = len(asm.history)
        cuts.append((asm.w.pos, len(asm.history)))
        for i in range(first, stop):
            asm.block(i, project.blocks[i], i == stop - 1)
        member_ends.append(asm.w.pos)
    marks = _apply_patches(asm, project.patches, cuts, member_ends) if project.patches else []
    deflate = asm.w.to_bytes()
    if len(cuts) == 1:
        trace = inflate(deflate, policy)
        members = None
    else:
        trace, members = inflate_members(deflate, cuts, policy)
    problems = asm.problems + trace.problems
    data, parts, offset, zlib_input = wrap(project, deflate, trace.output, problems, members)
    uncut, uncut_parts = b"", []
    cut = project.fields.get("file.truncate")
    if cut is not None:
        if cut.value >= len(data):
            problems.append(Problem("note", f"file.truncate {cut.value} is at or past the end "
                                    f"({nof(len(data), 'byte')}): nothing is cut", "file.truncate",
                                    None, cut.line))
        else:
            # Build it all (trailers are derived from the whole stream), then
            # cut, and read back only what survives: what a decoder of the
            # truncated file gets.
            gone = len(data) - cut.value
            uncut, uncut_parts = data, parts
            data, parts, deflate, zlib_input = _truncate(project, data, parts, deflate,
                                                         cut.value)
            if len(cuts) == 1:
                trace = inflate(deflate, policy)
            else:
                trace, members = inflate_members(
                    deflate, [c for c in cuts if c[0] < 8 * len(deflate)] or cuts[:1], policy)
            problems = asm.problems + trace.problems + [
                p for p in problems if p not in asm.problems and p.bit is None]
            problems.append(Problem("note", f"the file is cut at {nof(cut.value, 'byte')}: {nof(gone, 'byte')} "
                                    f"of what's built {'is' if gone == 1 else 'are'} left off", "file.truncate",
                                    None, cut.line))
    unread: set[int] = set()
    if marks:
        # Before what follows from them: a patch is the cause of the
        # errors a decoder then runs into.
        problems = _patch_effects(marks, asm.items, trace, bytes(asm.history)) + problems
    problems += _unread_problems(asm.items, trace, cuts, deflate, project.container, unread)
    if len(cuts) == 1:
        problems += _reads_on(project.container, deflate, trace, parts, zlib_input, policy)
    if project.container == "zlib" and asm.dictionary:
        problems += _cinfo_dictionary(data, parts, asm.items)
    if project.container == "png":
        ends = _png_ends(data, parts, trace)
        problems += _chunk_problems(data, parts, cut is None or cut.value >= len(uncut or data),
                                    ends)
        problems += _image_problems(data, trace, parts)
        _adler_in_png(problems, data, parts, ends)
        _ancillary_crcs(problems, data, parts)
        if project.image is not None and asm.image_at < len(asm.image_data):
            problems.append(Problem(
                "note", f"the blocks take {asm.image_at} of the image's "
                f"{nof(len(asm.image_data), 'byte')}", "image", None, project.image.line))
    return Build(data, deflate, offset, asm.w.spans, parts, trace, problems, asm.items,
                 asm.blocks, bytes(asm.history), zlib_input, asm.image_data, asm.image_rows,
                 cuts if len(cuts) > 1 else [], unread, marks, uncut, uncut_parts,
                 list(members or []))


def _cinfo_dictionary(data: bytes, parts: list[Part], items: list[Item]) -> list[Problem]:
    """A zlib header whose window (CINFO) is smaller than a match's reach
    into the preset dictionary (E3.5). A one-shot inflate copies from its
    own output, so the window never matters there; the dictionary sits in
    the window, and a decoder that sizes its window from the header (node's
    zlib by default, python's with wbits 0, as libpng asks) keeps only the
    dictionary's last bytes."""
    cmf = next((data[p.start] for p in parts if p.label == "zlib.cmf"), None)
    if cmf is None or cmf >> 4 >= 7 or cmf & 15 != 8:
        return []
    window = 1 << ((cmf >> 4) + 8)
    for it in items:
        if it.key[0] != "match" or "@" not in it.label:
            continue
        back = it.key[2] - int(it.label.rsplit("@", 1)[1])
        if back > window:
            return [Problem(
                "odd", f"zlib.cmf 0x{cmf:02x} says a {window}-byte window (CINFO "
                f"{cmf >> 4}), and match {it.key[1]} {it.key[2]} reaches {back} bytes back "
                f"into the preset dictionary: a decoder that sizes its window from the "
                f"header keeps only the dictionary's last {window} bytes and stops here "
                "(\"invalid distance too far back\"): node's zlib (its default), python's "
                "with wbits 0. With a 32 KB window (python's default, Perl's, Tcl's) it reads",
                it.label, it.start)]
    return []


_BLOCK_OF = re.compile(r"^b(\d+)\.")


def _unread_problems(items: list[Item], trace: Trace, cuts: list, deflate: bytes,
                     container: str, unread: set[int]) -> list[Problem]:
    """What's built after the final block a decoder reads: it stops there,
    so the rest is never read (T6.2: a first block that says it's the last
    left b1 unread with "problems (0)", and as gzip zlib's "incorrect data
    check" said nothing of why). Per gzip member: each has its own end."""
    out = []
    starts = [c[0] for c in cuts]
    ends = starts[1:] + [8 * len(deflate)]
    for k, (lo, hi) in enumerate(zip(starts, ends)):
        mine = [b for b in trace.blocks if lo <= b.bit_start < hi]
        if not mine or mine[-1].status != "eob" or not mine[-1].bfinal:
            continue                    # stopped on an error: that problem says why
        stop = mine[-1].bit_end
        left = [it for it in items if stop <= it.start < hi and it.end > it.start]
        if not left:
            continue
        before = [it for it in items if it.end <= stop and _BLOCK_OF.match(it.label)]
        last = int(_BLOCK_OF.match(before[-1].label).group(1)) if before else None
        whole, part, raw = [], [], False
        for it in left:
            m = _BLOCK_OF.match(it.label)
            if m is None:
                raw = True
                continue
            bi = int(m.group(1))
            if it.label == f"b{bi}.bfinal":
                whole.append(bi)
            elif bi not in part and bi not in whole:
                part.append(bi)
        unread.update(whole)
        what = [f"the rest of b{bi}" for bi in part if bi not in whole]
        if whole:
            what.append(f"b{whole[0]}" if len(whole) == 1 else
                        f"b{whole[0]}..b{whole[-1]}" if whole == list(range(whole[0],
                                                                         whole[-1] + 1))
                        else ", ".join(f"b{bi}" for bi in whole))
        if raw:
            what.append("raw bits")
        many = len(what) > 1 or len(whole) > 1 or what == ["raw bits"]   # E6.9
        who = f"the end of b{last} (final)" if last is not None else "the end of a final block"
        # The gist first: the left pane shows a problem row's first 35 columns.
        msg = (f"{' and '.join(what)} {'are' if many else 'is'} never read: a decoder "
               f"stops at bit {stop}, {who}")
        rest = hi // 8 - (stop + 7) // 8
        if all(it.end <= (stop + 7) // 8 * 8 for it in left):
            # E6.7 (6b): bits in the final byte's padding, set or not, are
            # ignored by every reader (RFC 1951 never reads them).
            msg += ("; all of it is in the padding of its last byte, which every reader "
                    "here ignores")
        if rest > 0:
            if container == "gzip":
                msg += ("; gzip reads its CRC and size from the 8 bytes after it, "
                        "not from the trailer")
            elif container in ("zlib", "png"):
                msg += ("; zlib reads its Adler-32 from the 4 bytes after it, "
                        "not from the trailer")
            else:
                msg += f"; {nof(rest, 'byte')} after it {'is' if rest == 1 else 'are'} left over"
        member = f"member {k}: " if k else ""
        out.append(Problem("odd", member + msg,
                           f"b{last}.bfinal" if last is not None else "", stop))
    return out


def _chunk_problems(data: bytes, parts: list, whole: bool,
                    ends: tuple[int | None, int | None] = (None, None)) -> list[Problem]:
    """The chunk rules PNG readers hold a file to (T10.10): IHDR first and
    once, IDATs together, PLTE where it's needed, IEND, chunk types, APNG's
    fcTL and fdAT before the image data (E2.11)."""
    from .containers import png_chunks
    from .image import chunk_problems
    return [Problem(sev, msg, where) for sev, msg, where in
            chunk_problems(png_chunks(parts, data), data, whole, ends)]


def _png_ends(data: bytes, parts: list, trace: Trace) -> tuple[int | None, int | None]:
    """File offsets of the byte that holds the image's last bit (None when the
    stream doesn't make the whole image) and of the zlib stream's last byte,
    the Adler-32's: what a reader has read when it has the image, and when it
    has the stream (E2.10, E2.12)."""
    from bisect import bisect_right
    from .image import layout
    segs, k = [], 0
    for p in parts:
        if p.label == "deflate" and p.end > p.start:
            segs.append((p.start, k, p.end - p.start))
            k += p.end - p.start

    def file_at(sk: int) -> int | None:
        return next((fs + sk - ks for fs, ks, n in segs if ks <= sk < ks + n), None)

    image_end = None
    lay = layout(data)
    if lay is not None and lay.size and len(trace.output) >= lay.size:
        last = lay.size - 1
        block = next((b for b in trace.blocks if b.out_start <= last < b.out_end), None)
        if block is not None and block.btype == 0:
            # stored: the data is the block's last bytes
            image_end = file_at(block.bit_end // 8 - block.stored_len + last - block.out_start)
        elif trace.symbols:
            starts = [sym.out_pos for sym in trace.symbols]
            sym = trace.symbols[max(0, bisect_right(starts, last) - 1)]
            image_end = file_at((sym.bit_end - 1) // 8)
    adler = next((p for p in parts if p.label == "trailer.adler"), None)
    stream_end = adler.end - 1 if adler is not None and adler.end > adler.start else None
    return image_end, stream_end


def _ancillary_crcs(problems: list[Problem], data: bytes, parts: list) -> None:
    """A hand-set CRC on an ancillary chunk (lower case first letter): libpng
    warns and skips the chunk; Pillow checks CRCs only before the image data,
    and not an fdAT it takes as image data ("PNG readers check it" was
    critical chunks' words: E2.13, 2c's fdat-badcrc drew in both)."""
    from .containers import png_chunks
    from .image import pillow_source
    chunks = png_chunks(parts, data)
    first = next((i for i, c in enumerate(chunks) if c["type"] == b"IDAT"), len(chunks))
    taken = pillow_source(data)
    for k, p in enumerate(problems):
        m = re.match(r"^(png\.chunk\[\d+\])\.crc$", p.where)
        if not m or not p.message.endswith("; PNG readers check it"):
            continue
        i = next((j for j, c in enumerate(chunks) if c["name"] == m.group(1)), None)
        if i is None or not chunks[i]["type"][:1].islower():
            continue
        t = chunks[i]["type"].decode("latin-1")
        if taken is not None and t == "fdAT" and i < first:
            pillow = "Pillow takes it as image data and doesn't check it"
        elif i < first:
            pillow = f"Pillow checks it before the image data and stops (\"broken PNG file\")"
        else:
            pillow = "Pillow doesn't check it after the image data"
        problems[k] = Problem(p.severity, p.message[:-len("PNG readers check it")]
                              + f"{t} is ancillary: libpng warns and skips the chunk "
                              f"(\"{t}: CRC error\"); {pillow}", p.where, p.bit, p.line)


def _adler_in_png(problems: list[Problem], data: bytes, parts: list,
                  ends: tuple[int | None, int | None]) -> None:
    """A hand-set Adler-32 in a PNG is only checked by a reader that has it
    in the same read as the image's last byte (E2.10): Pillow stops when the
    image is whole, reading each IDAT 64 KB at a time; libpng reads to the
    stream's end after the last row, reading 8 KB at a time, and an error
    there is only a warning. So "zlib checks it" says what each does."""
    from .containers import png_chunks
    at = next((i for i, p in enumerate(problems) if p.where == "trailer.adler"
               and p.message.endswith("; zlib checks it")), None)
    image_end, stream_end = ends
    if at is None or image_end is None or stream_end is None:
        return
    chunks = png_chunks(parts, data)

    def read(off: int, size: int):
        for i, c in enumerate(chunks):
            a, b = c["data"]
            if a <= off < b:
                return i, (off - a) // size
        return None
    pillow = read(image_end, 65536) == read(stream_end, 65536)
    libpng = read(image_end, 8192) == read(stream_end, 8192)
    if pillow and libpng:
        return
    words = ("zlib checks it when it reads it, and here it's in an IDAT after the image's "
             "last byte: " if not pillow else "zlib checks it; here it's in a later read than "
             "the image's last byte: ")
    words += ("Pillow stops when the image is whole and never reads it; " if not pillow else
              "Pillow checks it and stops; ")
    words += ("libpng reads it after the last row and only warns (\"incorrect data check\"); "
              if not libpng else "libpng checks it and stops; ")
    words += "a stream decoder (zlib on the IDATs joined) stops"
    p = problems[at]
    problems[at] = Problem(p.severity, p.message[:-len("zlib checks it")] + words, p.where,
                           p.bit, p.line)


def _image_problems(data: bytes, trace: Trace, parts: list | None = None) -> list[Problem]:
    """What a PNG reader would object to in the inflated data: its size against
    the IHDR, filter types over 4, an IHDR no reader accepts, a palette index
    past the PLTE, a match past the window the zlib header declares (E2.9)."""
    from bisect import bisect_right
    from .image import check, layout, palette_overflow, png_chunk_data
    lay = layout(data)
    if lay is None:
        return []
    starts = [s.out_pos for s in trace.symbols]
    out = []
    if parts is not None:
        out += _window_problems(data, parts, trace, lay)
    for severity, message, pos in check(lay, trace.output):
        bit = None
        if pos is not None and trace.symbols:
            i = max(0, bisect_right(starts, pos) - 1)
            bit = trace.symbols[i].bit_start
        out.append(Problem(severity, message, "png.image", bit))
    plte = png_chunk_data(data, b"PLTE")
    if lay.color == 3 and plte:
        n, at, idx = palette_overflow(lay, trace.output, len(plte) // 3)
        if n:
            pos = lay.offset_of(*at)
            bit = None
            if pos is not None and trace.symbols:
                bit = trace.symbols[max(0, bisect_right(starts, pos) - 1)].bit_start
            out.append(Problem(
                "error", f"{nof(n, 'pixel')} with an index past the PLTE's "
                f"{nof(len(plte) // 3, 'colour')} (the first at {at[0]},{at[1]}: {idx}): "
                "libpng stops (\"invalid colormap index\"); Pillow draws them black, the "
                "preview magenta", "png.image", bit))
    return out


def _window_problems(data: bytes, parts: list, trace: Trace, lay) -> list[Problem]:
    """A zlib header whose window (CINFO) is smaller than a distance the data
    uses (E2.9): libpng takes the window from the header and inflates a row at
    a time, so it stops where a match reaches back past both the row's start
    and the window; Pillow, the browsers and GdkPixbuf use a 32 KB window."""
    from .containers import png_chunks
    from .image import libpng_window
    chunks = png_chunks(parts, data)
    first = next((i for i, c in enumerate(chunks) if c["type"] == b"IDAT"), None)
    if first is None:
        return []
    idats = []
    for c in chunks[first:]:
        if c["type"] != b"IDAT":
            break
        idats.append(data[c["data"][0]:c["data"][1]])
    hit = libpng_window(lay, idats)
    if hit is None:
        return []
    r, start, window = hit
    row = next(islice(lay.iter_rows(), r, None))
    keep = min(window, start)
    sym = next((m for m in trace.symbols if m.kind == "match" and (
        (m.out_pos >= start and m.distance > m.out_pos - start + keep) or
        (m.out_pos < start < m.out_pos + m.length and m.distance > keep))), None)
    where = f"pass {row.pass_}, row {row.y}" if row.pass_ else f"row {row.y}"
    what = (f"the match at byte {sym.out_pos} reaches back {sym.distance}" if sym is not None
            else "a match reaches back further")
    return [Problem(
        "error", f"zlib.cmf says a window of {window} bytes (CINFO {data[chunks[first]['data'][0]] >> 4}), "
        f"and {what}: libpng takes the window from the header and inflates a row at a time, "
        f"so it stops in {where} (\"invalid distance too far back\": ImageMagick, netpbm); "
        "Pillow opens zlib with a 32 KB window and draws it", "zlib.cmf",
        sym.bit_start if sym is not None else None)]


def _reads_on(container: str, deflate: bytes, trace: Trace, parts: list, zlib_input: bytes,
              policy: Policy) -> list[Problem]:
    """The read-back decodes the stream's own bytes. Where its last block
    runs on past them, a decoder handed the file reads on into what follows
    (a gzip trailer, the Adler-32, file.tail) and may end the block there:
    say what it makes (H4.14: "ran out of bits" while zlib took the file;
    trial 6 said it for a stored LEN past the end). PNG and members aside."""
    if trace.ok or container == "png":
        return []
    seg = [p for p in parts if p.label == "deflate"]
    if len(seg) != 1 or trace.bit_end < 8 * len(deflate) - 7:
        return []                       # it stopped before the stream's last byte
    head_end = next((p.end for p in parts if p.label == "file.head"), 0)
    after = zlib_input[seg[0].end - head_end:]
    if not after:
        return []
    t = inflate(deflate + after, policy)
    n = (t.bit_end + 7) // 8 - len(deflate)
    if n <= 0:
        return []
    into = []
    for p in parts:
        if p.start < seg[0].end + n and p.end > seg[0].end and p.label not in into:
            into.append(p.label)
    made = len(t.output) - len(trace.output)
    ends = "ends there" if t.ok else \
        f"still doesn't end ({t.error})" if t.error else "still doesn't end"
    more = f"{nof(made, 'byte')} more ({len(t.output)} in all)" if made else \
        f"no more bytes ({len(t.output)} in all)"
    # What matters first: the left pane shows a problem row's first 30 columns.
    return [Problem("note", f"decoders read {', '.join(into) or 'on'} too: the last block "
                    f"runs past the stream's own bytes into the {nof(n, 'byte')} after it, "
                    f"and {ends}, making {more}; the read-back stops where the stream's "
                    f"bytes do", into[0] if into else "", trace.bit_end)]


def inflate_members(deflate: bytes, cuts: list[tuple[int, int]], policy: Policy):
    """Read back each gzip member's stream on its own, as a decoder does, and
    put the traces together: bit positions in the joined streams, output
    positions in the joined output. Returns (trace, member ranges)."""
    from dataclasses import replace
    starts = [c[0] // 8 for c in cuts]
    ends = starts[1:] + [len(deflate)]
    output = bytearray()
    blocks, symbols, problems, items = [], [], [], []
    status, error = "end", None
    members = []
    for k, (a, b) in enumerate(zip(starts, ends)):
        t = inflate(deflate[a:b], policy)
        dbit, dout, dblk = 8 * a, len(output), len(blocks)

        def field(f):
            return replace(f, start=f.start + dbit, end=f.end + dbit)
        for s in t.symbols:
            symbols.append(replace(s, out_pos=s.out_pos + dout, bit_start=s.bit_start + dbit,
                                   bit_end=s.bit_end + dbit, block=s.block + dblk,
                                   fields=tuple(field(f) for f in s.fields)))
        for bi in t.blocks:
            blocks.append(replace(
                bi, index=bi.index + dblk, bit_start=bi.bit_start + dbit,
                bit_end=bi.bit_end + dbit, out_start=bi.out_start + dout,
                out_end=bi.out_end + dout, fields=[field(f) for f in bi.fields],
                clen_ops=[replace(o, bit_start=o.bit_start + dbit, bit_end=o.bit_end + dbit)
                          for o in bi.clen_ops]))
        for it in t.items:
            items.append(replace(it, start=it.start + dbit, end=it.end + dbit))
        for p in t.problems:
            problems.append(replace(p, bit=p.bit + dbit if p.bit is not None else None,
                                    message=p.message if not k else f"member {k}: {p.message}"))
        output += t.output
        last_end = t.bit_end + dbit
        members.append((a, b, dout, len(output)))
        if t.status != "end" and status == "end":
            status, error = t.status, (t.error if not k else f"member {k}: {t.error}")
    trace = Trace(deflate, 0, last_end, blocks, symbols, bytes(output), status, error,
                  problems, items)
    return trace, members


def _truncate(project: Project, data: bytes, parts: list, deflate: bytes, n: int):
    """Cut the built file to n bytes: (data, parts, the stream bytes that are
    left, what zlib gets)."""
    from .containers import Part, png_chunks, stream_bytes
    kept = bytearray()
    for p in parts:
        if p.label == "deflate" and p.start < n:
            kept += data[p.start:min(p.end, n)]
    clipped = [Part(p.label, p.start, min(p.end, n)) for p in parts if p.start < n]
    data = data[:n]
    if project.container == "png":
        z = bytearray()
        for c in png_chunks(clipped, data):
            if c["type"] == b"IDAT":
                a, b = c["data"]
                z += data[a:min(b, n)]
        return data, clipped, bytes(kept), bytes(z)
    return data, clipped, bytes(kept), stream_bytes(data, clipped)


@dataclass
class QuickBuild:
    """What a search loop needs, without the bit-by-bit record: the bytes,
    what the tokens are meant to make, and real zlib's verdict."""
    data: bytes
    deflate: bytes
    output: bytes                   # what the tokens intend (a valid stream makes this)
    problems: list[Problem]         # the assembler's (no read-back problems)
    zlib_ok: bool
    zlib_error: str | None
    zlib_output: bytes


def quick_build(project: Project) -> QuickBuild:
    """build(), lean: no items, spans or read-back, so several times faster.
    The verdict is real zlib's on the built bytes. For the full picture (where
    every bit is, what irriflate's own decoder reads), use build()."""
    from ..verdict import _WBITS, zlib_verdict
    # Raw bit patches are anchored to fields' positions, so with patches the
    # positions are kept.
    asm = _Assembler(project, lean=not project.patches)
    if not project.blocks:
        raise BuildError(1, "no blocks: a DEFLATE stream has at least one")
    starts = [0] + [m.value for m in project.members]
    ends = starts[1:] + [len(project.blocks)]
    cuts: list[tuple[int, int]] = []
    member_ends: list[int] = []
    for k, (first, stop) in enumerate(zip(starts, ends)):
        if k:
            asm.w.int(0, asm.w.pad_bits())
            asm.base = len(asm.history)
        cuts.append((asm.w.pos, len(asm.history)))
        for i in range(first, stop):
            asm.block(i, project.blocks[i], i == stop - 1)
        member_ends.append(asm.w.pos)
    if project.patches:
        _apply_patches(asm, project.patches, cuts, member_ends)
    deflate = asm.w.to_bytes()
    out = bytes(asm.history)
    members = None
    if len(cuts) > 1:
        ds = [c[0] // 8 for c in cuts] + [len(deflate)]
        os_ = [c[1] for c in cuts] + [len(out)]
        members = [(ds[k], ds[k + 1], os_[k], os_[k + 1]) for k in range(len(cuts))]
    problems = list(asm.problems)
    read = out
    if project.patches:
        # A patch changes what a decoder reads, and build's trailers (CRC-32,
        # ISIZE, Adler-32) follow what it reads, so here too (E1.4: they
        # followed the tokens, and the file differed from build's).
        policy = _with_dictionary(project, PERMISSIVE)
        if len(cuts) == 1:
            read = inflate(deflate, policy).output
        else:
            trace, members = inflate_members(deflate, cuts, policy)
            read = trace.output
    data, parts, _offset, zlib_input = wrap(project, deflate, read, problems, members)
    cut = project.fields.get("file.truncate")
    if cut is not None and cut.value < len(data):
        data, parts, deflate, zlib_input = _truncate(project, data, parts, deflate, cut.value)
    z = zlib_verdict(_WBITS[project.container], zlib_input, zdict_of(project))
    return QuickBuild(data, deflate, out, problems, z["ok"], z["error"], z["output"])
