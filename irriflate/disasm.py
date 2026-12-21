"""Disassemble a file into a project that rebuilds it byte for byte.

Every field is written out hand-set, so the project doesn't depend on how
irriflate derives anything: it rebuilds the same bytes whatever derivation does
later. That's the guarantee, and `disassemble()` checks it before returning.
The one exception is a check value the file has right (a gzip member's CRC-32
and size, a zlib Adler-32): it's left derived, since it has only the one
right value, so an edit keeps it right (T8.4, the user's call: "Derived when
right"). A wrong one is written, hand-set: a lie worth keeping.

The read-back decoder (permissive policy) does the reading. Its item list is
turned into statements one for one. Wherever it couldn't make sense of the bits
(a code that isn't in the table, a header cut short), the rest is written as
raw `bits`, so even a broken stream comes back exactly.
"""
from __future__ import annotations

from .core.events import Item, Trace
from .core.inflate import inflate
from .core.policy import PERMISSIVE
from .core.tokenbits import match_text
from .fileformat import FormatError, Unwrapped, unwrap
from .project.containers import field_spec, member_name, outer_kind
from .core.words import nof

# How fields print: these read better in hex, at their full width.
_HEX_FIELDS = {"zlib.cmf", "zlib.flg", "zlib.dictid", "trailer.adler", "trailer.crc",
               "gzip.id1", "gzip.id2", "gzip.flg", "gzip.hcrc",
               "png.ihdr.crc", "png.idat.crc", "png.iend.crc"}
_BLOCK_KIND = {0: "stored", 1: "fixed", 2: "dynamic", 3: "reserved"}
_LINE_BYTES = 48            # bytes per literal/data line
_LINE_BITS = 64             # bits per raw `bits` line


def quote(data: bytes) -> str:
    """Bytes as a project string: printable ASCII as is, the rest escaped."""
    out = []
    for c in data:
        if c == 0x22:
            out.append('\\"')
        elif c == 0x5C:
            out.append("\\\\")
        elif c == 0x0A:
            out.append("\\n")
        elif c == 0x09:
            out.append("\\t")
        elif 0x20 <= c < 0x7F:
            out.append(chr(c))
        else:
            out.append(f"\\x{c:02x}")
    return '"' + "".join(out) + '"'


def _value(container: str, address: str, v: int | bytes | tuple) -> str:
    if isinstance(v, tuple):
        return " ".join(str(x) for x in v)
    if isinstance(v, bytes):
        if all(0x20 <= c < 0x7F for c in v):
            return quote(v)
        if address in ("file.head", "file.tail") and \
                2 * sum(0x20 <= c < 0x7F or c in b"\t\n\r" for c in v) >= len(v):
            return quote(v)                     # a PDF's text, its newlines escaped
        return "hex " + v.hex()
    if address in _HEX_FIELDS or address.endswith(".crc"):
        width = field_spec(container, address)
        return f"0x{v:0{2 * width}x}"
    return str(v)


def _bits_of(data: bytes, start: int, end: int) -> str:
    return "".join(str((data[p >> 3] >> (p & 7)) & 1) for p in range(start, end))


class _Writer:
    def __init__(self, deflate: bytes):
        self.deflate = deflate
        self.lines: list[str] = []

    def add(self, s: str) -> None:
        self.lines.append(s)

    def raw(self, start: int, end: int) -> None:
        bits = _bits_of(self.deflate, start, end)
        for i in range(0, len(bits), _LINE_BITS):
            self.add(f"  bits 0b{bits[i:i + _LINE_BITS]}")

    def literals(self, kw: str, data: bytearray) -> None:
        for i in range(0, len(data), _LINE_BYTES):
            self.add(f"  {kw} {quote(bytes(data[i:i + _LINE_BYTES]))}")
        data.clear()


def _split_blocks(items: list[Item]) -> list[list[Item]]:
    blocks: list[list[Item]] = []
    for it in items:
        if it.key[0] == "bfinal":
            blocks.append([])
        blocks[-1].append(it)
    return blocks


def _header_complete(kind: int, items: list[Item]) -> bool:
    keys = [it.key[0] for it in items]
    if kind == 0:
        return "len" in keys and "nlen" in keys
    if kind in (1,):
        return True
    if kind == 2:
        if not {"hlit", "hdist", "hclen"} <= set(keys):
            return False
        hclen = next(it.key[1] for it in items if it.key[0] == "hclen")
        return keys.count("clc") == hclen
    return False


def _block(w: _Writer, items: list[Item], is_last: bool, derive: bool = True) -> int:
    """Write one block's statements. Returns the bit position after them.
    With `derive`, a stored block's LEN and NLEN that are right (what its
    data gives) are left out: derived, so an edit to the data keeps them
    right (T11.3; a byte typed into a disassembled stored block kept LEN
    at the old count, and the decoder read the last byte as a header)."""
    bfinal = items[0].key[1]
    btype_item = items[1] if len(items) > 1 and items[1].key[0] == "btype" else None
    kind = btype_item.key[1] if btype_item else 3
    complete = btype_item is not None and _header_complete(kind, items[2:])

    if not complete:
        # A header that broke off: write the block as reserved, hand-set BTYPE
        # to what the file says, and the rest as raw bits.
        w.add("block reserved" + (" final" if bfinal else ""))
        if not bfinal and is_last:
            w.add("  bfinal 0")
        if btype_item is None:
            raise FormatError("stream ends between BFINAL and BTYPE")
        if kind != 3:
            w.add(f"  btype {kind}")
        return btype_item.end

    w.add(f"block {_BLOCK_KIND[kind]}" + (" final" if bfinal else ""))
    if not bfinal and is_last:
        w.add("  bfinal 0")
    pos = btype_item.end
    lits = bytearray()
    lens: list[int] = []
    clc: list[str] = []
    lit_kw = "data" if kind == 0 else "literal"
    # E5.2: with no code-length codes a decoder reads each length as 0 from
    # one bit, whatever the bit. No op says which bit it was (a build writes
    # nothing for an op with no code), so those bits go out raw after an
    # empty `ops`, and the read-back reads them as lengths again (the fuzz
    # find after P15: 5a's clc-empty rebuilt different bytes).
    empty_clc = kind == 2 and all(it.key[2] == 0 for it in items if it.key[0] == "clc")

    def flush_lens() -> None:
        if not lens:
            return
        parts, i = [], 0
        while i < len(lens):
            j = i
            while j < len(lens) and lens[j] == lens[i]:
                j += 1
            n = j - i
            parts.append(f"{lens[i]}*{n}" if n > 2 else " ".join([str(lens[i])] * n))
            i = j
        line = []
        for p in parts:                       # keep lines a sane length
            line.append(p)
            if len(" ".join(line)) > 60:
                w.add("  lens " + " ".join(line))
                line = []
        if line:
            w.add("  lens " + " ".join(line))
        lens.clear()

    for it in items[2:]:
        if empty_clc and it.key[0] == "op":
            continue                          # raw bits: written where pos is behind
        if it.start != pos:                   # bits nobody accounted for
            w.literals(lit_kw, lits)
            flush_lens()
            w.raw(pos, it.start)
        k = it.key
        if k[0] != "literal" and lits:
            w.literals(lit_kw, lits)
        if k[0] != "op" or k[1] >= 16:
            flush_lens()
        if k[0] != "clc" and clc:
            w.add("  clc " + " ".join(clc))
            clc.clear()
        if k[0] in ("len", "nlen") and derive:
            n = sum(1 for x in items if x.key[0] == "literal")
            if k[1] != (n if k[0] == "len" else ~n & 0xFFFF):
                w.add(f"  {k[0]} {k[1]}")
        elif k[0] in ("hlit", "hdist", "hclen", "len", "nlen"):
            w.add(f"  {k[0]} {k[1]}")
        elif k[0] == "pad":
            if k[1]:
                w.add(f"  pad 0b{k[1]:0{it.end - it.start}b}")
        elif k[0] == "clc":
            clc.append(f"{k[1]}:{k[2]}")
            sent = next(x.key[1] for x in items if x.key[0] == "hclen")
            if len(clc) == sent:
                # Hand-set the ones HCLEN doesn't send as well, so none of
                # the code-length code is left to derivation.
                from .core.tables import CODE_LENGTH_ORDER
                clc.extend(f"{s}:0" for s in CODE_LENGTH_ORDER[sent:])
        elif k[0] == "op":
            sym, n = k[1], k[2]
            if sym < 16:
                lens.append(n)
            elif sym == 16:
                w.add(f"  repeat {n}")
            else:
                w.add(f"  zeros {n}")      # 17 and 18 cover disjoint counts
        elif k[0] == "literal":
            lits.append(k[1])
        elif k[0] == "match":
            w.add("  " + match_text(*k[1:5]))
        elif k[0] == "eob":
            w.add("  end")
        pos = it.end
    w.literals(lit_kw, lits)
    flush_lens()
    if clc:
        w.add("  clc " + " ".join(clc))
    if kind == 2 and (empty_clc or not any(it.key[0] == "op" for it in items)):
        _insert_after_clc(w)
    return pos


def _insert_after_clc(w: _Writer) -> None:
    """The header ended before its first length op: say the ops are hand-set
    (and there are none), or the builder would derive some."""
    for i in range(len(w.lines) - 1, -1, -1):
        if w.lines[i].startswith("  clc "):
            w.lines.insert(i + 1, "  ops")
            return


def _chunk_line(ctype: bytes, data: bytes) -> list[str]:
    t = ctype.decode("latin-1") if ctype.isalnum() else quote(ctype)
    if not data:
        return [f"chunk {t}"]
    rows = [data[i:i + _LINE_BYTES] for i in range(0, len(data), _LINE_BYTES)]
    # Mostly text (tEXt's keyword NUL and all) reads better quoted.
    texty = sum(0x20 <= c < 0x7F or c in (0, 9, 10) for c in data) * 4 >= len(data) * 3
    show = (lambda b: quote(b)) if texty else (lambda b: "hex " + b.hex())
    if len(rows) == 1:
        return [f"chunk {t} {show(rows[0])}"]
    return [f"chunk {t}"] + [f"  data {show(r)}" for r in rows]


def _cut_crc(c: dict) -> int:
    """A CRC the file cuts off: the bytes it has, zeros for the rest (past the cut)."""
    return int.from_bytes(c["crc_bytes"] + bytes(4 - len(c["crc_bytes"])), "big")


def _png_chunks(u: Unwrapped, derive: bool = True,
                stream_goes_on: bool = False) -> tuple[dict, list[str]]:
    """The PNG's fields and chunk statements. Every chunk writes a length or
    CRC only when it's wrong (or cut off): a right one is left derived, so it
    stays right when the image is edited (T10.1, the rule trial 8 set for
    CRC-32, ISIZE and Adler-32). `derive=False` writes IHDR's, the first
    IDAT's and IEND's all the same (disassemble's fallback).
    `stream_goes_on`: the file stops before the zlib stream does, so when it
    stops after an IDAT's data the stream is split there (the project's
    stream goes on past that IDAT's data)."""
    import zlib as _z
    chunks = u.png_chunks
    fields: dict = {"png.signature": u.fields["png.signature"]}
    # A chunk the file cuts off is written as a chunk of its own (its CRC is gone).
    ihdr_i = next((i for i, c in enumerate(chunks) if c["type"] == b"IHDR"
                   and len(c["data"]) == 13 and not c.get("partial")), None)
    iend_i = next((i for i, c in enumerate(chunks) if c["type"] == b"IEND"
                   and not c["data"] and not c.get("partial")), None)
    stmts: list = []
    pieces = []
    raw_n = 0
    for i, c in enumerate(chunks):
        if i == ihdr_i:
            stmts.append("ihdr")
            if not derive or c.get("length", 13) != 13:
                fields["png.ihdr.length"] = c.get("length", 13)    # (a lie: H4.5)
            for k in ("width", "height", "depth", "color", "compression", "filter",
                      "interlace"):
                fields[f"png.ihdr.{k}"] = u.fields[f"png.ihdr.{k}"]
            if not derive or c["crc"] != _z.crc32(b"IHDR" + c["data"]):
                fields["png.ihdr.crc"] = c["crc"]
        elif c["type"] == b"IDAT" or (
                # The file stops in the header of a chunk after an IDAT while the
                # stream goes on: it's the next IDAT (what's there of its type
                # says IDAT, or none of it is there).
                stream_goes_on and pieces and "cut_header" in c
                and b"IDAT".startswith(c["type"][:max(0, c["cut_header"] - 4)])):
            stmts.append("idat")
            pieces.append(c)
        elif i == iend_i:
            stmts.append("iend")
        else:
            stmts.append(("raw", c))
            if c.get("partial"):
                fields[f"png.chunk[{raw_n}].length"] = c["length"]   # what the cut-off one said
                if c["crc_bytes"]:
                    fields[f"png.chunk[{raw_n}].crc"] = _cut_crc(c)
            else:
                if "length" in c:                     # its length lies (H4.5)
                    fields[f"png.chunk[{raw_n}].length"] = c["length"]
                if c["crc"] != _z.crc32(c["type"] + c["data"]):
                    fields[f"png.chunk[{raw_n}].crc"] = c["crc"]
            raw_n += 1
    for j, c in enumerate(pieces):
        name = "png.idat" if j == 0 else f"png.idat[{j}]"
        if j == 0:
            n = c.get("length", len(c["data"]))
            if not derive or c.get("partial") or n != len(c["data"]):
                fields["png.idat.length"] = n
            if c["crc"] is not None:
                if not derive or c["crc"] != _z.crc32(b"IDAT" + c["data"]):
                    fields["png.idat.crc"] = c["crc"]
            elif c["crc_bytes"]:
                fields["png.idat.crc"] = _cut_crc(c)
        elif c.get("partial"):
            fields[f"{name}.length"] = c["length"]
            if c["crc_bytes"]:
                fields[f"{name}.crc"] = _cut_crc(c)
        else:
            if c.get("length", len(c["data"])) != len(c["data"]):
                fields[f"{name}.length"] = c["length"]          # a lie (H4.5)
            if c["crc"] != _z.crc32(b"IDAT" + c["data"]):
                fields[f"{name}.crc"] = c["crc"]
    # A file that stops after the last IDAT's data (in its CRC, after it, in
    # the next chunk's header) while the stream goes on: the project's stream
    # goes on too, so that IDAT is split off where the file's ended.
    last = pieces[-1] if pieces else None
    in_crc = last is not None and stream_goes_on and \
        len(last["data"]) == last.get("length", len(last["data"]))
    if len(pieces) > 1 or in_crc:
        sizes = [len(c["data"]) for c in pieces]
        ends = sizes if in_crc else sizes[:-1]
        n = sizes[0]
        if n and all(x == n for x in ends) and (in_crc or 0 < sizes[-1] <= n):
            fields["png.idat.size"] = n           # what encoders do: every N bytes
        else:
            cuts, at = [], 0
            for x in ends:
                at += x
                cuts.append(at)
            fields["png.idat.split"] = tuple(cuts)
    if iend_i is not None and "length" in chunks[iend_i]:
        fields["png.iend.length"] = chunks[iend_i]["length"]     # a lie (H4.5)
    if iend_i is not None and (not derive or chunks[iend_i]["crc"] != _z.crc32(b"IEND")):
        if not derive:
            fields["png.iend.length"] = chunks[iend_i].get("length", 0)
        fields["png.iend.crc"] = chunks[iend_i]["crc"]
    if not pieces:
        stmts.append("idat")                  # cut before any IDAT: the stream goes after
    elif stream_goes_on and stmts[-1] != "idat":
        # The file stops in (or after) a chunk after the last IDAT while the
        # stream goes on: the rest of it goes after that chunk, where the cut
        # takes it away (H4.13: an IDAT whose length lies, then a garbage
        # chunk the file ends in; one `idat` line put the rest of the stream
        # right after the first piece, and the file didn't rebuild).
        stmts.append("idat")
    # The last `idat` takes every piece left, so a closing run of IDATs is one line.
    last = max(i for i, x in enumerate(stmts) if x == "idat")
    while last > 0 and stmts[last - 1] == "idat":
        del stmts[last - 1]
        last -= 1
    if ihdr_i is None:
        stmts.insert(0, "ihdr omit")
    if iend_i is None and not any(c.get("partial") for c in chunks):
        stmts.append("iend omit")             # (a cut file keeps it: the cut removes it)
    raws = [x for x in stmts if isinstance(x, tuple)]
    default = ["ihdr"] + raws + ["idat", "iend"]
    if stmts == default:
        stmts = raws                          # the placeholders are where they'd go anyway
    lines = []
    for x in stmts:
        lines += _chunk_line(x[1]["type"], x[1]["data"]) if isinstance(x, tuple) else [x]
    return fields, lines


def _stream(rest: bytes, T: int, container: str, policy=PERMISSIVE):
    """Read back a stream that has a T-byte trailer after it.
    Returns (trace, where the stream ends in bytes, trailer, what follows)."""
    trace: Trace = inflate(rest, policy)
    items_end = trace.items[-1].end if trace.items else 0
    if trace.ok:
        end = (trace.bit_end + 7) // 8
    else:
        # The stream didn't end cleanly, so where it ends isn't known. Take
        # everything up to the trailer as stream, if there's room for one
        # after what was read; if not, the file was cut inside the stream
        # and has no trailer at all.
        end = len(rest) - T
        if end * 8 < items_end or end < 0:
            end = len(rest)
    # A trailer that's short (or missing): the file was cut. The caller
    # writes what there is of it and a file.truncate.
    return trace, end, rest[end:end + T], rest[end + T:]


def _blocks(lines: list[str], rest: bytes, end: int, trace: Trace, cut: bool = False,
            derive: bool = True) -> None:
    w = _Writer(rest[:end])
    blocks = _split_blocks(trace.items)
    if not blocks and cut and end == 0:
        # Cut just where the stream would start: any block will do, the cut
        # takes all of it.
        lines += ["", "block fixed final", "  end"]
        return
    if not blocks:
        raise FormatError("no DEFLATE block could be read at all")
    pos = 0
    for i, items in enumerate(blocks):
        w.add("")
        if items[0].start != pos:
            w.raw(pos, items[0].start)
        pos = _block(w, items, i == len(blocks) - 1, derive)
    # Whatever's left: the last byte's padding bits if they aren't zero, or
    # everything the read-back couldn't parse.
    left = _bits_of(rest, pos, end * 8)
    if left.strip("0") or not trace.ok and len(left) >= 8:
        w.raw(pos, end * 8)
    lines += w.lines


_TRAILERS = {"gzip": (("trailer.crc", 0, 4, "little"), ("trailer.isize", 4, 8, "little")),
             "zlib": (("trailer.adler", 0, 4, "big"),), "png": (("trailer.adler", 0, 4, "big"),)}


def _trailer_fields(container: str, trailer: bytes) -> dict:
    """The trailer's fields from its bytes. A field the file has none of is
    left out (derived, and cut off with the rest); one it has some of is
    hand-set to them, the missing bytes zero (they're past the cut)."""
    out = {}
    for a, lo, hi, order in _TRAILERS.get(container, ()):
        got = trailer[lo:hi]
        if not got:
            continue
        out[a] = int.from_bytes(got + bytes(hi - lo - len(got)), order)
    return out


def _true_checks(container: str, out: bytes) -> dict:
    """The check values a build derives from a stream's output."""
    import zlib as _z
    if container == "gzip":
        return {"trailer.crc": _z.crc32(out), "trailer.isize": len(out) & 0xFFFFFFFF}
    if container in ("zlib", "png"):
        return {"trailer.adler": _z.adler32(out)}
    return {}


def _derive_true(fields: dict, container: str, trace: Trace, trailer: bytes,
                 size: int) -> None:
    """Leave out the trailer fields the file has right (whole, and from a
    stream that read cleanly): the build derives the same values."""
    if not trace.ok or len(trailer) < size:
        return
    for a, v in _true_checks(container, trace.output).items():
        if fields.get(a) == v:
            del fields[a]


def _gzip_members(tail: bytes, first_ok: bool) -> tuple[list, bytes]:
    """The gzip members after the first: [(Unwrapped, trace, end, trailer,
    gap)], and the bytes after the last of them. A member is taken while what
    follows a stream that ended cleanly starts 1f 8b and reads as one, after
    any zero bytes (P7: python's gzip module skips them and reads on; `gap`
    holds them, written gzip[N].before)."""
    from .fileformat import _gzip
    out = []
    ok = first_ok
    while ok:
        zeros = len(tail) - len(tail.lstrip(b"\0"))
        if tail[zeros:zeros + 2] != b"\x1f\x8b":
            break
        try:
            m = _gzip(tail[zeros:])
            if m.fields.get("gzip.cm", 8) != 8:
                break                   # not a member gzip would read: trailing bytes
            trace, end, trailer, after = _stream(m.deflate, 8, "gzip")
        except (FormatError, IndexError, ValueError):
            break
        out.append((m, trace, end, trailer, tail[:zeros]))
        tail, ok = after, trace.ok and len(trailer) == 8
    return out, tail


def disassemble_unwrapped(u: Unwrapped, source: str = "", derive_checks: bool = True,
                          head: bytes = b"", dictionary: tuple[str, bytes] | None = None
                          ) -> str:
    """`head`: the bytes before the stream in the file it was opened from
    (a PDF, a zip), written as file.head (trial 11). `dictionary`: (its path,
    its bytes), a preset dictionary the stream reads (P9): the read-back
    reads it, and the project names the file (`file.dictionary file PATH`)."""
    rest, T = u.deflate, u.trailer_size
    policy = PERMISSIVE if dictionary is None else \
        PERMISSIVE.with_(too_far="dictionary", dictionary=dictionary[1])
    trace, end, trailer, tail = _stream(rest, T, u.container, policy)
    more, tail = _gzip_members(tail, trace.ok) if u.container == "gzip" else ([], tail)

    w = _Writer(b"")
    status = "ok" if trace.ok and all(m[1].ok for m in more) else \
        f"{trace.status}: {trace.error}" if not trace.ok else "a later member didn't end cleanly"
    out_len = len(trace.output) + sum(len(m[1].output) for m in more)
    w.add(f"# disassembled by irriflate from {source or 'a file'}: {u.container}, "
          f"{nof(len(u.data), 'byte')}" + (f", {1 + len(more)} gzip members" if more else "")
          + (f", at byte {len(head)} of {outer_kind(head)}" if head else ""))
    w.add(f"# read-back: {status}; {nof(out_len, 'byte')} out")
    w.add("irriflate 3")
    w.add(f"container {u.container}")

    fields = {"file.head": head, **u.fields} if head else dict(u.fields)
    chunk_lines: list[str] = []
    if u.container == "png":
        png_fields, chunk_lines = _png_chunks(u, derive_checks, len(trailer) < T)
        rest_fields = {a: v for a, v in fields.items() if not a.startswith("png.")}
        fields = {**png_fields, **rest_fields}
        if tail:
            fields["png.idat.tail"] = tail    # bytes after the Adler-32, inside IDAT
    fields.update(_trailer_fields(u.container, trailer))
    if derive_checks:
        _derive_true(fields, u.container, trace, trailer, T)
    png_cut = any(c.get("partial") for c in u.png_chunks) or (
        u.container == "png" and len(trailer) < T and not any(
            c["type"] == b"IEND" for c in u.png_chunks))
    cut = len(trailer) < T or png_cut or any(len(m[3]) < 8 for m in more) or u.header_cut
    if u.container == "png" and len(trailer) < T and not png_cut:
        raise FormatError("the zlib stream stops before its Adler-32 inside IDATs that are "
                          "whole: projects can't say that yet (only a file cut short)")
    if u.container != "png" and tail:
        fields["file.tail"] = tail
    if cut:
        # The file stops before the build would: a truncated download, say.
        fields["file.truncate"] = len(head) + len(u.data)
    trailing = [a for a in fields if a.startswith(("trailer.", "file.")) and a != "file.head"]
    for a, v in fields.items():
        if a not in trailing:
            w.add(f"{a} {_value(u.container, a, v)}")
    if chunk_lines:
        w.add("")
        for line in chunk_lines:
            w.add(line)

    _blocks(w.lines, rest, end, trace, cut and not more, derive_checks)
    # With more members, each one's trailer goes right after its blocks.
    member_trailer = [a for a in trailing if a.startswith("trailer.")] if more else []
    if member_trailer:
        w.add("")
        for a in member_trailer:
            w.add(f"{a} {_value(u.container, a, fields[a])}")
    for k, (m, mtrace, mend, mtrailer, gap) in enumerate(more, 1):
        w.add("")
        w.add(f"member  # {k + 1} of {1 + len(more)}")
        if gap:
            from .project.edit import bytes_text
            w.add(f"gzip[{k}].before {bytes_text(gap)}")
        mf = dict(m.fields)
        mf.update(_trailer_fields("gzip", mtrailer))
        if derive_checks:
            _derive_true(mf, "gzip", mtrace, mtrailer, 8)
        for a, v in mf.items():
            if not a.startswith("trailer."):
                w.add(f"{member_name(a, k)} {_value('gzip', a, v)}")
        _blocks(w.lines, m.deflate, mend, mtrace, cut and k == len(more), derive_checks)
        w.add("")
        for a in ("trailer.crc", "trailer.isize"):
            if a in mf:
                w.add(f"{member_name(a, k)} {_value('gzip', a, mf[a])}")
    rest_trailing = [a for a in trailing if a not in member_trailer]
    if rest_trailing or dictionary is not None:
        w.add("")
        for a in rest_trailing:
            w.add(f"{a} {_value(u.container, a, fields[a])}")
        if dictionary is not None:
            w.add(f"file.dictionary file {quote(dictionary[0].encode())}")
    return "\n".join(w.lines) + "\n"


def disassemble(data: bytes, container: str | None = None, source: str = "",
                at: int = 0, dictionary: tuple[str, bytes] | None = None) -> str:
    """A project that rebuilds `data` exactly. Raises FormatError if it can't.
    `at`: where the stream starts, in a file around it (a PDF, a zip); the
    bytes before it are file.head, those after it file.tail. `dictionary`:
    (path, bytes) of a preset dictionary (P9; the path must open from here,
    so absolute is safest: the CLI writes the one the user gave after)."""
    from .project import BuildError, ParseError, build, parse
    if not 0 <= at < len(data):
        raise FormatError(f"byte {at} isn't in the file (it has {nof(len(data), 'byte')})")
    head = data[:at]
    u = unwrap(data[at:], container)
    refused = None
    if u.container == "png":
        # A chunk length that lies (H4.5): read the chunks as they were
        # written, each to where its CRC is, the length said as a lie. First,
        # when a CRC shows one: a reader's reading of such a file can rebuild
        # it too, but as a stream cut after a byte or two and the rest inside
        # a garbage chunk, which no edit gets anywhere with.
        u2 = unwrap(data[at:], "png", lengths_lie=True)
        if any("length" in c and not c.get("partial") for c in u2.png_chunks):
            for derive_checks in (True, False):
                try:
                    t2 = disassemble_unwrapped(u2, source, derive_checks=derive_checks,
                                               head=head)
                    if build(parse(t2)).data == data:
                        return t2
                except FormatError as e:
                    refused = e                # what that reading can't say, in words
                    break
    text = disassemble_unwrapped(u, source, head=head, dictionary=dictionary)
    try:
        rebuilt = build(parse(text)).data
    except (ParseError, BuildError) as e:
        # What was written can't be read back: a bug, said as one (H4.12),
        # not a traceback.
        raise FormatError(f"internal error: the disassembly doesn't build ({e}). "
                          "Please report it with the file.") from None
    if rebuilt != data:
        # A check value left derived came out different after all (a
        # read-back that isn't what the build derives from): write them all.
        text = disassemble_unwrapped(u, source, derive_checks=False, head=head,
                                     dictionary=dictionary)
        rebuilt = build(parse(text)).data
    if rebuilt != data and refused is not None:
        raise refused
    if rebuilt != data:
        n = next((i for i, (a, b) in enumerate(zip(rebuilt, data)) if a != b),
                 min(len(rebuilt), len(data)))
        raise FormatError(f"internal error: the disassembly rebuilds different bytes "
                          f"(first difference at byte {n}). Please report it with the file.")
    return text
