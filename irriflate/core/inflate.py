"""The read-back decoder: inflate that keeps its work and keeps going.

Copied from ToeKnife's decoder and changed for writing instead of carving:

- No fragment mode and no unknown bytes. irriflate reads back streams it just
  wrote, from bit 0.
- Where zlib would stop, this asks a Policy. Under the permissive policy it
  records a Problem and carries on as far as the bits allow, so one build shows
  every problem in it instead of the first.
- Output before position 0 (a match reaching too far back) is filled by
  policy: an error, zeros, or a preset dictionary.
"""
from __future__ import annotations

from .bitreader import BitEOF, BitReader
from .events import BitField, BlockInfo, CodeLengthOp, Item, Problem, Symbol, Trace
from .huffman import HuffmanError, HuffmanTable, fixed_tables
from .policy import PERMISSIVE, Policy
from .words import char_word, nof
from .tables import (
    BTYPE_DYNAMIC, BTYPE_FIXED, BTYPE_NAMES, BTYPE_RESERVED, BTYPE_STORED,
    CODE_LENGTH_ORDER, END_OF_BLOCK, distance_reading, length_reading,
)


class _Stop(Exception):
    """The policy says a real decoder would give up here."""

    def __init__(self, status: str, message: str, where: str = ""):
        super().__init__(message)
        self.status = status
        self.where = where


class Decoder:
    def __init__(self, data: bytes, policy: Policy = PERMISSIVE):
        self.data = data
        self.policy = policy
        self.problems: list[Problem] = []
        self.items: list[Item] = []
        self.out = bytearray()

    def _item(self, start: int, end: int, key: tuple, label: str) -> None:
        self.items.append(Item(start, end, key, label))

    def _problem(self, severity: str, message: str, bit: int | None, where: str = "") -> None:
        self.problems.append(Problem(severity, message, where, bit))

    # ---- entry point ------------------------------------------------------

    def stream(self, bit_pos: int = 0) -> Trace:
        br = BitReader(self.data, bit_pos)
        blocks: list[BlockInfo] = []
        symbols: list[Symbol] = []
        status, error = "end", None

        try:
            while True:
                block = BlockInfo(index=len(blocks), bit_start=br.pos,
                                  out_start=len(self.out))
                blocks.append(block)
                p = br.pos
                bfinal = br.read(1)
                block.fields.append(BitField(
                    "BFINAL", p, br.pos,
                    "last block" if bfinal else "more blocks follow"))
                a = f"b{block.index}"
                self._item(p, br.pos, ("bfinal", bfinal), f"{a}.bfinal")
                p = br.pos
                btype = br.read(2)
                block.bfinal, block.btype = bfinal, btype
                block.btype_name = BTYPE_NAMES[btype]
                block.fields.append(BitField("BTYPE", p, br.pos, block.btype_name))
                self._item(p, br.pos, ("btype", btype), f"{a}.btype")

                if btype == BTYPE_RESERVED:
                    raise _Stop("reserved-btype", "block type 3 is reserved")
                if btype == BTYPE_STORED:
                    self._stored(br, block, symbols)
                else:
                    if btype == BTYPE_FIXED:
                        litlen, dist = fixed_tables()
                    else:
                        litlen, dist = self._dynamic_tables(br, block)
                    block.litlen, block.dist = litlen, dist
                    self._symbols(br, litlen, dist, symbols, block)
                block.status = "eob"
                block.bit_end = br.pos
                block.out_end = len(self.out)
                if bfinal:
                    break
        except BitEOF:
            # A freshly-opened block that read no bits at all means the stream
            # ended exactly at a block boundary: there is no partial block to
            # show, and the real last block (non-final) did end. A valid
            # DEFLATE stream ends on a final block, so this is still truncated
            # -- but in permessage-deflate / ssh each message ends like this on
            # purpose (a sync flush, BFINAL=0); see experiments 3b.
            if blocks and not blocks[-1].fields:
                blocks.pop()
                error = ("stream ends after a block with BFINAL=0; "
                         "a DEFLATE stream ends on a final block")
            else:
                error = "ran out of bits before the last block ended"
            status = "truncated"
            self._problem("error", error, br.pos)
        except _Stop as e:
            status, error = e.status, str(e)
            # A table check says its problem, then stops: under the zlib
            # policy every refused table was said twice ("and 1 more like it").
            if not any(p.severity == "error" and p.message == error for p in self.problems):
                self._problem("error", error, br.pos, e.where)

        if blocks and not blocks[-1].bit_end:
            blocks[-1].bit_end = br.pos
            blocks[-1].out_end = len(self.out)
            blocks[-1].status = status
        return Trace(self.data, bit_pos, br.pos, blocks, symbols,
                     bytes(self.out), status, error, self.problems, self.items)

    # ---- tables -----------------------------------------------------------

    def _check_table(self, table: HuffmanTable, name: str, bit: int, where: str,
                     codelen: bool = False) -> None:
        # What each reader does is experiment 5a's map (experiments/TRACKER.md,
        # 5a-tables.png): P14, said as E4.1's HLIT and HDIST problems say it.
        pol = self.policy
        if table.oversubscribed:
            n, d = table.kraft()
            msg = (f"{name} table is oversubscribed ({n}/{d} of the code space): every "
                   "reader stops here (zlib, gzip, busybox, 7-Zip, libdeflate, funzip); "
                   "irriflate's permissive read lets the first code win")
            self._problem("error", msg, bit, where)
            if pol.oversubscribed == "reject":
                raise _Stop("bad-table", msg, where)
        elif table.incomplete:
            # zlib allows exactly one incomplete case outside the code-length
            # code: a single code of length 1.
            lone = table.n_codes == 1 and table.max_bits == 1
            if lone and not codelen:
                return
            n, d = table.kraft()
            who = ("zlib stops here (a code-length code has to be complete); 7-Zip reads it"
                   if lone else
                   "zlib, gzip, busybox, libdeflate stop here; 7-Zip and funzip read it"
                   if name == "distance" else
                   "zlib, gzip, busybox, libdeflate, funzip stop here; 7-Zip reads it")
            msg = f"{name} table is incomplete ({n}/{d} of the code space): {who}"
            self._problem("error", msg, bit, where)
            if pol.incomplete == "reject":
                raise _Stop("bad-table", msg, where)
        # An empty literal/length table is said by the end-of-block check
        # (E5.1), which zlib makes first.

    def _no_code(self, table: HuffmanTable, br: BitReader, name: str, block: BlockInfo,
                 key: str, what: str = "") -> _Stop:
        """A decode that found no code: which bits, and who does what with them
        (P14, experiment 5a: zlib stops; 7-Zip reads an incomplete table and
        stops here; libdeflate gives a lone 1-bit code, or an empty one, both
        halves)."""
        b = f"b{block.index}"
        where = f"{b}.{key}"
        if table.empty:
            msg = (f"a match, and {b} has no distance codes: zlib, gzip, busybox, 7-Zip, "
                   "funzip stop here; libdeflate reads any bit as distance symbol 0 "
                   "(distance 1)" if key == "dist" else
                   f"{what}{b}'s {name} table has no codes to read with")
            return _Stop("bad-code", msg, where)
        free = self._free_bits(table, br)
        if free is None:
            return _Stop("bad-code", f"{what or name + ': '}these bits are not a code in "
                         "the table", where)
        if table.n_codes == 1 and table.max_bits == 1:
            sym = next(iter(table.codes))
            msg = (f"{what}1 is the free half of {b}'s lone 1-bit code-length code: 7-Zip "
                   "stops here (zlib refused the table)" if key == "clc" else
                   f"1 is the free half of {b}'s lone 1-bit {name} code: zlib, gzip, busybox, "
                   f"7-Zip, funzip stop here; libdeflate reads it as {_sym_words(key, sym)} "
                   "(a lone 1-bit code gets both halves)")
        else:
            who = "7-Zip and funzip stop here" if key == "dist" else "7-Zip stops here"
            msg = (f"{what}{free} is in the free space of {b}'s incomplete {name}"
                   f"{'' if key == 'clc' else ' table'}: {who} (the other readers refused "
                   "the table)")
        return _Stop("bad-code", msg, where)

    def _free_bits(self, table: HuffmanTable, br: BitReader) -> str | None:
        """The coming bits up to where no code starts with them: the free space
        a decoder fell into ('1', '111'), or None if they run out first."""
        codes = [table.code_str(sym) for sym in table.codes]
        bits = ""
        for k in range(min(table.max_bits, br.remaining)):
            q = br.pos + k
            bits += str((self.data[q >> 3] >> (q & 7)) & 1)
            if not any(c.startswith(bits) for c in codes):
                return bits
        return None

    def _dynamic_tables(self, br: BitReader,
                        block: BlockInfo) -> tuple[HuffmanTable, HuffmanTable]:
        pol = self.policy
        f = block.fields
        a = f"b{block.index}"
        hlit_at = p = br.pos
        hlit = br.read(5) + 257
        f.append(BitField("HLIT", p, br.pos, f"{hlit - 257} → {hlit} lit/len codes"))
        self._item(p, br.pos, ("hlit", hlit), f"{a}.hlit")
        hdist_at = p = br.pos
        hdist = br.read(5) + 1
        f.append(BitField("HDIST", p, br.pos, f"{hdist - 1} → {hdist} distance codes"))
        self._item(p, br.pos, ("hdist", hdist), f"{a}.hdist")
        p = br.pos
        hclen = br.read(4) + 4
        f.append(BitField("HCLEN", p, br.pos, f"{hclen - 4} → {hclen} code-length codes"))
        self._item(p, br.pos, ("hclen", hclen), f"{a}.hclen")
        block.hlit, block.hdist, block.hclen = hlit, hdist, hclen

        # RFC 1951 gives HLIT 257..286 but HDIST 1..32: the 30 is zlib's
        # (and gzip's, busybox's, 7-Zip's), not the format's (E4.1; the
        # readers measured in experiment 4a).
        over = []
        if hlit > 286:
            over.append((f"HLIT {hlit} is over the 286 the format allows: zlib, gzip, "
                         "busybox stop there; libdeflate, 7-Zip, funzip read on",
                         hlit_at, f"{a}.hlit"))
        if hdist > 30:
            over.append((f"HDIST {hdist} is over zlib's 30 (the format allows 32): zlib, "
                         "gzip, busybox, 7-Zip stop there; libdeflate, funzip read on",
                         hdist_at, f"{a}.hdist"))
        for msg, at, where in over:
            self._problem("error", msg, at, where)
        if over and pol.over_count == "reject":
            raise _Stop("bad-table", over[0][0])

        cl = [0] * 19
        for i in range(hclen):
            p = br.pos
            v = br.read(3)
            sym = CODE_LENGTH_ORDER[i]
            cl[sym] = v
            f.append(BitField(f"CL[{sym}]", p, br.pos, nof(v, "bit")))
            self._item(p, br.pos, ("clc", sym, v), f"{a}.clc[{sym}]")
        codelen = HuffmanTable(tuple(cl))
        block.codelen = codelen
        self._check_table(codelen, "code-length code", br.pos, f"{a}.clc", codelen=True)

        # The literal/length and distance lengths are one sequence; a run may
        # cross from one into the other.
        total = hlit + hdist
        if codelen.empty:
            # E5.2: zlib builds a code with no codes as a 1-bit table whose
            # both entries say "invalid code, value 0", and its code-length
            # loop never looks at the mark: every length reads as 0, one bit
            # each, whatever the bit. It stops after them, at end-of-block.
            self._problem("odd", f"the code-length code has no codes: zlib reads each of the "
                          f"{total} lengths as 0 from one bit, whatever the bit",
                          br.pos, f"{a}.clc")
        lengths = [0] * total
        i = 0
        while i < total:
            p = br.pos
            if codelen.empty:
                br.read(1)
                block.clen_ops.append(CodeLengthOp("lens", 0, 1, i, p, br.pos, 0))
                self._item(p, br.pos, ("op", 0, 0), f"{a}.ops[{len(block.clen_ops) - 1}]")
                i += 1
                continue
            try:
                sym, _, _ = codelen.decode(br)
            except HuffmanError:
                raise self._no_code(codelen, br, "code-length code", block, "clc",
                                    f"code-length sequence, entry {i}: ")
            if sym < 16:
                lengths[i] = sym
                block.clen_ops.append(CodeLengthOp("lens", sym, 1, i, p, br.pos, sym))
                self._item(p, br.pos, ("op", sym, sym), f"{a}.ops[{len(block.clen_ops) - 1}]")
                i += 1
                continue
            if sym == 16:
                n = br.read(2) + 3
                if i == 0:
                    # E6.2: which readers do what is experiment 6a's
                    # (6a-atlas.png); said once, here (the build said it too).
                    msg = ("repeat (16) with no length before it to repeat: zlib, libdeflate, "
                           "7-Zip stop here; gzip, busybox, funzip repeat a 0")
                    self._problem("error", msg, p, f"{a}.ops[{len(block.clen_ops)}]")
                    if pol.bad_lengths == "reject":
                        raise _Stop("bad-table", msg)
                    val = 0
                else:
                    val = lengths[i - 1]
                op = "repeat"
            elif sym == 17:
                n = br.read(3) + 3
                val, op = 0, "zeros"
            else:
                n = br.read(7) + 11
                val, op = 0, "zeros"
            self._item(p, br.pos, ("op", sym, n), f"{a}.ops[{len(block.clen_ops)}]")
            if i + n > total:
                # E6.3: every reader 6a ran stops at it (zlib: "invalid bit
                # length repeat"); none cuts the run short.
                msg = (f"length run of {n} at entry {i} runs past the {total} entries: every "
                       "reader here stops at it")
                self._problem("error", msg, p, f"{a}.ops[{len(block.clen_ops)}]")
                if pol.bad_lengths == "reject":
                    raise _Stop("bad-table", msg)
                n = total - i
            for _ in range(n):
                lengths[i] = val
                i += 1
            block.clen_ops.append(CodeLengthOp(op, val, n, i - n, p, br.pos, sym))

        litlen = HuffmanTable(tuple(lengths[:hlit]))
        dist = HuffmanTable(tuple(lengths[hlit:]))
        if not lengths[END_OF_BLOCK]:
            # E5.1: zlib checks this before it builds either table, and stops
            # ("invalid code -- missing end-of-block"); the block can't end
            # anyway, so every reader fails on it sooner or later.
            # E6.4: with a complete table, gzip, busybox, libdeflate and
            # funzip read on too (experiment 6a); 5a's tables were incomplete,
            # which they refuse first (funzip lit/len ones). Nobody decodes an
            # oversubscribed one (5a).
            msg = ("literal/length table has no codes, not even end-of-block: zlib stops "
                   "here (missing end-of-block)" if litlen.empty else
                   f"end-of-block (256) has no code, so b{block.index} can't end: zlib stops "
                   "here (missing end-of-block); gzip, busybox, 7-Zip, libdeflate and funzip "
                   "read on until the bits run out" if litlen.complete else
                   f"end-of-block (256) has no code, so b{block.index} can't end: zlib stops "
                   "here (missing end-of-block); 7-Zip reads on until the bits run out"
                   if litlen.incomplete else
                   f"end-of-block (256) has no code, so b{block.index} can't end: zlib stops "
                   "here (missing end-of-block)")
            self._problem("error", msg, br.pos, f"{a}.litlen[256]")
            if pol.missing_end == "reject":
                raise _Stop("bad-table", msg, f"{a}.litlen[256]")
        self._check_table(litlen, "literal/length", br.pos, f"{a}.litlen")
        self._check_table(dist, "distance", br.pos, f"{a}.dist")
        return litlen, dist

    # ---- block bodies ------------------------------------------------------

    def _stored(self, br: BitReader, block: BlockInfo, symbols: list[Symbol]) -> None:
        p = br.pos
        pad = br.align_to_byte()
        if pad:
            v = 0
            for k in range(pad):
                v |= ((self.data[(p + k) >> 3] >> ((p + k) & 7)) & 1) << k
            block.fields.append(BitField("pad", p, br.pos,
                                         f"{nof(pad, 'bit')} to the byte boundary"))
            self._item(p, br.pos, ("pad", v), f"b{block.index}.pad")
            if v:
                self._problem("odd", f"stored block padding bits are not zero ({v:0{pad}b}): "
                              "every reader here ignores them, as RFC 1951 says to", p)
        p = br.pos
        ln = br.read(16)
        block.fields.append(BitField("LEN", p, br.pos, nof(ln, "byte")))
        self._item(p, br.pos, ("len", ln), f"b{block.index}.len")
        p = br.pos
        nln = br.read(16)
        self._item(p, br.pos, ("nlen", nln), f"b{block.index}.nlen")
        ok = ln == (~nln) & 0xFFFF
        block.fields.append(BitField(
            "NLEN", p, br.pos, "ok" if ok else f"not ~LEN (~LEN would be {(~ln) & 0xFFFF})"))
        if not ok:
            msg = (f"stored block NLEN {nln} is not the complement of LEN {ln} "
                   f"(that's {(~ln) & 0xFFFF}): every reader here stops at it")
            if self.policy.bad_nlen == "reject":
                self._problem("error", msg, p)
                raise _Stop("bad-stored-len", msg)
            # E6.7 (6b): trust-len is irriflate's own reading, no reader's.
            self._problem("error", msg + "; irriflate's permissive read copies LEN bytes "
                          "anyway", p)
        block.stored_len = ln
        # A LEN past the end of the stream: a decoder copies the bytes that
        # are there before it runs out (zlib, gzip, 7-Zip do), so the
        # read-back does too (T6.9: it used to copy none of them).
        there = max(0, len(self.data) - (br.pos >> 3))
        take = min(ln, there)
        raw = br.read_bytes(take)
        start_bit = br.pos - take * 8
        for i, b in enumerate(raw):
            symbols.append(Symbol("literal", len(self.out), start_bit + i * 8,
                                  start_bit + (i + 1) * 8, block.index, literal=b))
            self._item(start_bit + i * 8, start_bit + (i + 1) * 8, ("literal", b),
                       f"b{block.index}.data[{i}]")
            self.out.append(b)
        block.n_literals += take
        if take < ln:
            # E6.7 (6b): libdeflate checks LEN against the input first.
            raise _Stop("truncated", f"only {take} of the stored block's {nof(ln, 'byte')} "
                                     "(LEN) are there: the stream ends (zlib, gzip, busybox, "
                                     "7-Zip, funzip copy what's there first; libdeflate "
                                     "doesn't)")

    def _copy(self, distance: int, length: int, bit: int) -> None:
        out = self.out
        pol = self.policy
        start = len(out) - distance
        if start < 0:
            msg = (f"distance {distance} reaches {nof(-start, 'byte')} before the start "
                   f"of the data")
            if pol.too_far == "error":
                raise _Stop("bad-distance", msg)
            if pol.too_far == "dictionary":
                d = pol.dictionary
                if -start > len(d) and pol.past_dictionary == "error":
                    raise _Stop("bad-distance", msg + f", past the {len(d)}-byte dictionary")
                if -start > len(d):
                    self._problem("error", msg + f", past the {len(d)}-byte dictionary;"
                                  " those bytes copied as zeros", bit)
                else:
                    self._problem("note", msg + ", into the preset dictionary", bit)
            else:
                self._problem("error", msg + "; copied as zeros", bit)
        for k in range(length):
            src = start + k
            if src >= 0:
                out.append(out[src])
            elif pol.too_far == "dictionary" and -src <= len(pol.dictionary):
                out.append(pol.dictionary[src])
            else:
                out.append(0)

    def _symbols(self, br: BitReader, litlen: HuffmanTable, dist: HuffmanTable,
                 symbols: list[Symbol], block: BlockInfo) -> None:
        pol = self.policy
        while True:
            start = br.pos
            try:
                sym, nbits, code = litlen.decode(br)
            except HuffmanError:
                raise self._no_code(litlen, br, "literal/length", block, "litlen")

            if sym < 256:
                symbols.append(Symbol(
                    "literal", len(self.out), start, br.pos, block.index, literal=sym,
                    fields=(BitField("litlen code", start, br.pos,
                                     f"sym {sym} = {_ch(sym)}  code {_fmt(code, nbits)}"),),
                    code_sym=sym))
                self._item(start, br.pos, ("literal", sym), f"b{block.index}.tok@{len(self.out)}")
                self.out.append(sym)
                block.n_literals += 1
                continue

            if sym == END_OF_BLOCK:
                symbols.append(Symbol(
                    "eob", len(self.out), start, br.pos, block.index,
                    fields=(BitField("litlen code", start, br.pos,
                                     f"sym 256 end-of-block  code {_fmt(code, nbits)}"),),
                    code_sym=END_OF_BLOCK))
                self._item(start, br.pos, ("eob",), f"b{block.index}.tok@{len(self.out)}")
                return

            where = f"b{block.index}.tok@{len(self.out)}"
            if sym > 285:
                # E6.7 (6b): 7-Zip reads 286 and 287 as length 3 (base 0, no
                # extra bits), libdeflate as 258 (symbol 285's), then a
                # distance as for any length; every other reader stops. P15:
                # the permissive read reads them as libdeflate does.
                if pol.no_meaning != "libdeflate":
                    raise _Stop("bad-litlen", f"literal/length symbol {sym} has no meaning: "
                                "zlib, gzip, busybox, funzip stop here; 7-Zip reads it as "
                                "length 3, libdeflate as 258", where)
                self._problem("error", f"literal/length symbol {sym} has no meaning: "
                              "libdeflate reads it as length 258 (285's), as irriflate's "
                              "permissive read does; 7-Zip as length 3; zlib, gzip, busybox, "
                              "funzip stop here", start, where)

            base, nx = length_reading(sym)
            fields = [BitField("litlen code", start, br.pos,
                               f"sym {sym} length base {base}" +
                               (" (no meaning: libdeflate's reading)" if sym > 285 else "") +
                               f"  code {_fmt(code, nbits)}")]
            p = br.pos
            extra = br.read(nx)
            length = base + extra
            if nx:
                fields.append(BitField("length extra", p, br.pos,
                                       f"+{extra} → length {length}"))
            if sym == 284 and extra == 31:
                self._problem("odd", "length 258 written as symbol 284 + 31, not 285: every "
                              "reader here reads it as 258", start)

            p = br.pos
            try:
                dsym, dnbits, dcode = dist.decode(br)
            except HuffmanError:
                raise self._no_code(dist, br, "distance", block, "dist")
            if dsym > 29:
                # E6.7 (6b): libdeflate reads 30 and 31 as 29 (24577, 13 extra
                # bits), however much output there is; every other reader stops.
                # P15: the permissive read reads them as libdeflate does.
                if pol.no_meaning != "libdeflate":
                    raise _Stop("bad-dist", f"distance symbol {dsym} has no meaning: zlib, "
                                "gzip, busybox, 7-Zip, funzip stop here; libdeflate reads it "
                                "as 29 (24577 + 13 extra bits)", where)
                self._problem("error", f"distance symbol {dsym} has no meaning: libdeflate "
                              "reads it as 29 (24577 + 13 extra bits), as irriflate's permissive "
                              "read does; zlib, gzip, busybox, 7-Zip, funzip stop here",
                              p, where)
            dbase, nxd = distance_reading(dsym)
            fields.append(BitField("dist code", p, br.pos,
                                   f"sym {dsym} dist base {dbase}" +
                                   (" (no meaning: libdeflate's reading)" if dsym > 29 else "") +
                                   f"  code {_fmt(dcode, dnbits)}"))
            p = br.pos
            dextra = br.read(nxd)
            distance = dbase + dextra
            if nxd:
                fields.append(BitField("dist extra", p, br.pos,
                                       f"+{dextra} → distance {distance}"))

            pos = len(self.out)
            self._copy(distance, length, start)
            symbols.append(Symbol("match", pos, start, br.pos, block.index,
                                  length=length, distance=distance,
                                  fields=tuple(fields),
                                  code_sym=sym, dist_sym=dsym))
            self._item(start, br.pos, ("match", length, distance, sym, dsym),
                       f"b{block.index}.tok@{pos}")
            block.n_matches += 1


def _ch(v: int) -> str:
    return char_word(v)


def _fmt(code: int, nbits: int) -> str:
    return format(code, f"0{nbits}b")


def inflate(data: bytes, policy: Policy = PERMISSIVE) -> Trace:
    return Decoder(data, policy).stream()


def _sym_words(key: str, sym: int) -> str:
    """A symbol of a literal/length or distance code, in words."""
    if key == "dist":
        return f"distance symbol {sym}"
    if sym == END_OF_BLOCK:
        return "end-of-block"
    return f"literal {char_word(sym)}" if sym < 256 else f"length symbol {sym}"
