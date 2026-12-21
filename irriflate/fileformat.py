"""Reading a finished file: find the DEFLATE stream and check its container.

Used by `irriflate check` on files irriflate didn't build (or did, and you
want a second look). Detection is by magic: gzip, PNG, then a zlib header
whose check bits work out, else raw DEFLATE. `--container` overrides it.

Field names in problems are the same addresses a project uses.
"""
from __future__ import annotations

import struct
import zlib as _zlib
from dataclasses import dataclass, field

from .core.events import Problem, Trace
from .core.words import nof

PNG_SIG = b"\x89PNG\r\n\x1a\n"


class FormatError(Exception):
    pass


@dataclass
class Unwrapped:
    container: str
    data: bytes
    deflate: bytes              # from the start of the DEFLATE stream to the end
    deflate_offset: int         # in `data`
    zlib_input: bytes           # what to hand real zlib
    problems: list[Problem] = field(default_factory=list)
    gzip_flg: int = 0
    # Every header field read, by project address, as found in the file.
    fields: dict[str, int | bytes] = field(default_factory=dict)
    trailer_size: int = 0       # bytes of trailer after the DEFLATE stream
    # PNG only: every whole chunk in file order, as
    # {"type": bytes, "data": bytes, "crc": int, "offset": file offset of the data}.
    png_chunks: list[dict] = field(default_factory=list)
    header_cut: bool = False    # gzip: the file ends inside the header


def detect(data: bytes) -> str:
    if data[:2] == b"\x1f\x8b":
        return "gzip"
    if data[:8] == PNG_SIG:
        return "png"
    if len(data) >= 2 and data[0] & 0x0F == 8 and data[0] >> 4 <= 7 \
            and (data[0] * 256 + data[1]) % 31 == 0:
        return "zlib"
    return "raw"


def unwrap(data: bytes, container: str | None = None, lengths_lie: bool = False) -> Unwrapped:
    """`lengths_lie`: a PNG read as its writer wrote it, not as a reader
    reads it: see _true_end (the disassembler's second try)."""
    kind = container or detect(data)
    if kind == "raw":
        return Unwrapped("raw", data, data, 0, data)
    if kind == "zlib":
        u = Unwrapped("zlib", data, b"", 0, data, trailer_size=4)
        u.deflate_offset = _zlib_header(data, u.problems, u.fields)
        u.deflate = data[u.deflate_offset:]
        return u
    if kind == "gzip":
        return _gzip(data)
    if kind == "png":
        return _png(data, lengths_lie)
    raise FormatError(f"unknown container {kind}")


def _zlib_header(z: bytes, problems: list[Problem], fields: dict) -> int:
    if len(z) < 2:
        raise FormatError("too short for a zlib header")
    cmf, flg = z[0], z[1]
    fields["zlib.cmf"], fields["zlib.flg"] = cmf, flg
    if cmf & 0x0F != 8:
        problems.append(Problem("error", f"compression method {cmf & 0x0F}, not 8 (deflate)",
                                "zlib.cmf"))
    if (cmf * 256 + flg) % 31:
        problems.append(Problem("error", "header check bits (FCHECK) are wrong", "zlib.flg"))
    if flg & 0x20:
        problems.append(Problem("note", "FDICT set: the stream uses a preset dictionary",
                                "zlib.flg"))
        if len(z) < 6:
            raise FormatError("FDICT set but no room for DICTID")
        fields["zlib.dictid"] = struct.unpack(">I", z[2:6])[0]
        return 6
    return 2


def _gzip(data: bytes) -> Unwrapped:
    """A gzip member's header. A file cut inside the header still reads: every
    field gets the bytes there are (zeros for the rest, which are past the
    cut), and `header_cut` says the header ran out."""
    if len(data) < 2:
        raise FormatError("too short for a gzip header")
    u = Unwrapped("gzip", data, b"", 0, data, trailer_size=8)
    f = u.fields

    def num(at: int, width: int) -> int | None:
        got = data[at:at + width]
        if len(got) < width:
            u.header_cut = True
        return int.from_bytes(got + bytes(width - len(got)), "little") if got else None

    for a, at, width in (("gzip.id1", 0, 1), ("gzip.id2", 1, 1), ("gzip.cm", 2, 1),
                         ("gzip.flg", 3, 1), ("gzip.mtime", 4, 4), ("gzip.xfl", 8, 1),
                         ("gzip.os", 9, 1)):
        v = num(at, width)
        if v is not None:
            f[a] = v
    if f.get("gzip.id1", 0x1F) != 0x1F or f.get("gzip.id2", 0x8B) != 0x8B:
        u.problems.append(Problem("error", "not the gzip magic 1f 8b", "gzip.id1"))
    if f.get("gzip.cm", 8) != 8:
        u.problems.append(Problem("error", f"compression method {f['gzip.cm']}, not 8",
                                  "gzip.cm"))
    flg = f.get("gzip.flg", 0)
    u.gzip_flg = flg
    i = 10
    if not u.header_cut and flg & 0x04:                       # FEXTRA
        xlen = num(i, 2)
        if xlen is not None:
            f["gzip.xlen"] = xlen
            # (an extra field, if empty, so XLEN gets written: its bytes are here)
            f["gzip.extra"] = b""
        if not u.header_cut:
            f["gzip.extra"] = data[i + 2:i + 2 + xlen]
            u.header_cut = len(f["gzip.extra"]) < xlen
        i += 2 + (xlen or 0)
    for bit, name in ((0x08, "gzip.name"), (0x10, "gzip.comment")):
        if not u.header_cut and flg & bit:
            end = data.find(b"\0", i)
            if end < 0:
                if i < len(data):
                    f[name] = data[i:]                    # cut before its NUL
                u.header_cut = True
                break
            f[name] = data[i:end]
            i = end + 1
    if not u.header_cut and flg & 0x02:                        # FHCRC
        v = num(i, 2)
        if v is not None:
            f["gzip.hcrc"] = v
        if not u.header_cut:
            want = _zlib.crc32(data[:i]) & 0xFFFF
            if v != want:
                u.problems.append(Problem(
                    "error", f"set to 0x{v:04x}, but the header says 0x{want:04x}; "
                    "gzip checks it", "gzip.hcrc"))
        i += 2
    if flg & 0xE0:
        u.problems.append(Problem("odd", f"reserved FLG bits set (0x{flg & 0xE0:02x})",
                                  "gzip.flg"))
    if u.header_cut:
        u.problems.append(Problem("error", "the file ends inside the gzip header", ""))
        i = len(data)
    u.deflate_offset = i
    u.deflate = data[i:]
    return u


def _true_end(data: bytes, start: int, ctype: bytes) -> int | None:
    """Where a chunk whose data starts at `start` really ends, if its length
    field lies: the first end whose next 4 bytes are the CRC of the type and
    the data up to it (H4.5: an IDAT with `png.idat.length 1` hand-set holds
    the whole zlib stream; a reader takes 1 byte of it and a garbage chunk
    after, which no project can say, so the file irriflate wrote wouldn't
    open again)."""
    crc = _zlib.crc32(ctype)
    for end in range(start, len(data) - 3):
        if int.from_bytes(data[end:end + 4], "big") == crc:
            return end
        crc = _zlib.crc32(data[end:end + 1], crc)
    return None


def _png(data: bytes, lengths_lie: bool = False) -> Unwrapped:
    if len(data) < 8:
        # (H4.12: with --container png, the short signature was written into
        # a project that couldn't be read back, and the CLI showed a traceback.)
        raise FormatError(f"a PNG starts with an 8-byte signature; this has "
                          f"{nof(len(data), 'byte')}")
    u = Unwrapped("png", data, b"", 0, b"", trailer_size=4)
    f = u.fields
    f["png.signature"] = data[:8]
    i = 8
    idat = bytearray()
    idat_at: list[tuple[int, int]] = []      # (file offset, length) of each IDAT's data
    seen_iend = False
    while i + 8 <= len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        ctype = data[i + 4:i + 8]
        name = ctype.decode("latin-1").lower()
        said = n
        if lengths_lie and (i + 12 + n > len(data) or
                            data[i + 8 + n:i + 12 + n] != _zlib.crc32(ctype + data[i + 8:i + 8 + n]
                                                                      ).to_bytes(4, "big")):
            end = _true_end(data, i + 8, ctype)
            if end is not None:
                n = end - i - 8
        if i + 12 + n > len(data):
            u.problems.append(Problem("error", f"{ctype!r} chunk runs past the end of the file",
                                      f"png.{name}.length"))
            # Keep what's there of it: the file was cut inside this chunk.
            body = data[i + 8:i + 8 + n]
            u.png_chunks.append({"type": ctype, "data": body, "crc": None, "offset": i + 8,
                                 "length": n, "partial": True,
                                 "crc_bytes": data[i + 8 + n:i + 12 + n]})
            if ctype == b"IDAT":
                idat_at.append((i + 8, len(body)))
                idat += body
            i = len(data)
            break
        body = data[i + 8:i + 8 + n]
        crc, = struct.unpack(">I", data[i + 8 + n:i + 12 + n])
        want = _zlib.crc32(ctype + body)
        u.png_chunks.append({"type": ctype, "data": body, "crc": crc, "offset": i + 8})
        if said != n:
            u.png_chunks[-1]["length"] = said         # the lie, written as it was
        if ctype == b"IHDR" and n == 13 and "png.ihdr.width" not in f:
            (f["png.ihdr.width"], f["png.ihdr.height"], f["png.ihdr.depth"],
             f["png.ihdr.color"], f["png.ihdr.compression"], f["png.ihdr.filter"],
             f["png.ihdr.interlace"]) = struct.unpack(">IIBBBBB", body)
        if crc != want:
            u.problems.append(Problem(
                "error", f"set to 0x{crc:08x}, but the data says 0x{want:08x}; "
                f"PNG readers check it", f"png.{name}.crc"))
        if ctype == b"IDAT":
            idat_at.append((i + 8, n))
            idat += body
        i += 12 + n
        if ctype == b"IEND":
            seen_iend = True
            break
    if not seen_iend:
        u.problems.append(Problem("error", "no IEND chunk", "png.iend.length"))
    if i < len(data) and not seen_iend:
        # Cut inside a chunk's 8-byte header: a chunk of its own, with the
        # length and type there are (zeros past the cut).
        left = data[i:]
        u.problems.append(Problem("error", f"the file ends inside a chunk header "
                                  f"({len(left)} of its 8 bytes)", ""))
        u.png_chunks.append({"type": left[4:8] + bytes(4 - len(left[4:8])), "data": b"",
                             "crc": None, "offset": len(data),
                             "length": int.from_bytes(left[:4] + bytes(4 - len(left[:4])),
                                                      "big"),
                             "partial": True, "crc_bytes": b"", "cut_header": len(left)})
    elif i < len(data):
        u.problems.append(Problem("odd", f"{len(data) - i} bytes after IEND"))
        f["file.tail"] = data[i:]
    if not idat and seen_iend:
        raise FormatError("no IDAT data")
    z = bytes(idat)
    u.zlib_input = z
    if not seen_iend and len(z) < 2:
        # Cut before the zlib stream got going: no stream, only what there is
        # of its header.
        if z:
            u.fields["zlib.cmf"] = z[0]
        u.deflate, u.deflate_offset = b"", len(data)
        return u
    header = _zlib_header(z, u.problems, u.fields)
    u.deflate = z[header:]
    # The stream's first byte, as a file offset: find which IDAT holds it.
    k = header
    for off, n in idat_at:
        if k < n:
            u.deflate_offset = off + k
            break
        k -= n
    return u


def check_trailer(u: Unwrapped, trace: Trace) -> None:
    """Compare the container's trailer with what the read-back produced."""
    end = (trace.bit_end + 7) // 8               # first byte after the stream
    tail = u.deflate[end:]
    out = trace.output

    def mismatch(where: str, got: int, want: int, why: str) -> None:
        u.problems.append(Problem(
            "error", f"set to 0x{got:08x}, but the data says 0x{want:08x}; {why}", where))

    if u.container in ("zlib", "png"):
        if len(tail) < 4:
            u.problems.append(Problem("error", "no room for the Adler-32", "trailer.adler"))
            return
        got, = struct.unpack(">I", tail[:4])
        if trace.ok and got != _zlib.adler32(out):
            mismatch("trailer.adler", got, _zlib.adler32(out), "zlib checks it")
        if len(tail) > 4:
            u.problems.append(Problem("odd", f"{len(tail) - 4} bytes after the Adler-32"))
    elif u.container == "gzip":
        if len(tail) < 8:
            u.problems.append(Problem("error", "no room for the CRC-32 and length",
                                      "trailer.crc"))
            return
        crc, isize = struct.unpack("<II", tail[:8])
        if trace.ok:
            if crc != _zlib.crc32(out):
                mismatch("trailer.crc", crc, _zlib.crc32(out), "gzip checks it")
            if isize != len(out) & 0xFFFFFFFF:
                mismatch("trailer.isize", isize, len(out) & 0xFFFFFFFF, "gzip checks it")
        if len(tail) > 8:
            # P7: zeros and then a member are one more member to python's
            # gzip module (and to disasm, which writes them gzip[N].before).
            rest = tail[8:]
            zeros = len(rest) - len(rest.lstrip(b"\0"))
            member = rest[zeros:zeros + 2] == b"\x1f\x8b"
            u.problems.append(Problem(
                "note" if member else "odd",
                f"{len(rest)} bytes after the gzip trailer"
                + ((f" ({nof(zeros, 'zero byte')}, then another gzip member)" if zeros else
                    " (another gzip member)") if member else "")))
    elif u.container == "raw":
        if len(tail) and trace.ok:
            u.problems.append(Problem("odd", f"{len(tail)} bytes after the last block"))


# ---- streams inside other files (trial 11) -------------------------------------------------

@dataclass
class Found:
    """A DEFLATE stream inside a file irriflate doesn't build: where it
    starts, its container, its size (trailer included) and what it makes."""
    offset: int
    container: str          # raw, zlib or gzip
    size: int
    out: int
    label: str              # "zip entry readme.txt", "PDF object 1 0", "a zlib stream"

    def describe(self) -> str:
        from .core.words import nof
        return (f"{self.label}: {self.container} at bytes {self.offset}.."
                f"{self.offset + self.size - 1} ({nof(self.size, 'byte')}), "
                f"{nof(self.out, 'byte')} out")


_WBITS = {"raw": -15, "zlib": 15, "gzip": 31, "session": -15}
_MAX_OUT = 1 << 28                      # stop counting a stream's output past 256 MB


def _inflates(mv: memoryview, at: int, container: str, upto: int | None = None):
    """(bytes the stream takes, bytes it makes) if a whole `container`
    stream starts at `at` and ends cleanly (a zlib or gzip one checked
    against its Adler-32 or CRC-32), else None. Fed in pieces, so a
    candidate that isn't one fails in its first bytes and costs nothing."""
    d = _zlib.decompressobj(_WBITS[container])
    end = len(mv) if upto is None else min(len(mv), at + upto)
    out, pos, step = 0, at, 64
    try:
        while pos < end and not d.eof:
            chunk = mv[pos:min(end, pos + step)]
            out += len(d.decompress(chunk))
            pos += len(chunk)
            step = min(step * 4, 1 << 20)
            if out > _MAX_OUT:
                return None
    except _zlib.error:
        return None
    if not d.eof:
        return None
    return pos - at - len(d.unused_data), out


def find_streams(data: bytes, limit: int = 64) -> list[Found]:
    """The DEFLATE streams in a file: zip entries stored with deflate, PDF
    streams, and zlib or gzip streams anywhere, each one inflated to be
    sure (trial 11: a PDF opened as raw DEFLATE from byte 0, "%PDF" read as
    a block header). At most `limit`, in file order."""
    import re
    mv = memoryview(data)
    found: dict[int, Found] = {}
    # zip local file headers: method 8 is deflate, raw.
    for m in re.finditer(rb"PK\x03\x04", data):
        i = m.start()
        if i + 30 > len(data):
            continue
        flags, method = struct.unpack("<HH", data[i + 6:i + 10])
        csize, _usize, nlen, xlen = struct.unpack("<IIHH", data[i + 18:i + 30])
        start = i + 30 + nlen + xlen
        if method != 8 or start >= len(data):
            continue
        got = _inflates(mv, start, "raw", None if flags & 0x08 or not csize else csize)
        if got:
            name = data[i + 30:i + 30 + nlen].decode("utf-8", "replace")
            found[start] = Found(start, "raw", got[0], got[1], f"zip entry {name}")
    # PDF streams: after "stream" and its end of line, usually zlib.
    for m in re.finditer(rb"stream(\r\n|\n|\r)", data):
        start = m.end()
        if start in found or data[m.start() - 3:m.start()] == b"end":
            continue
        got = _inflates(mv, start, "zlib")
        if got:
            obj = list(re.finditer(rb"(\d+)\s+(\d+)\s+obj", data[max(0, m.start() - 4096):
                                                                 m.start()]))
            label = (f"PDF object {obj[-1].group(1).decode()} {obj[-1].group(2).decode()}"
                     if obj else "a PDF stream")
            found[start] = Found(start, "zlib", got[0], got[1], label)
    # gzip and zlib streams anywhere else.
    taken = sorted((f.offset, f.offset + f.size) for f in found.values())

    def inside(i: int) -> bool:
        return any(a <= i < b for a, b in taken)
    for m in re.finditer(rb"\x1f\x8b\x08", data):
        i = m.start()
        if len(found) >= limit:
            break
        if i in found or inside(i):
            continue
        got = _inflates(mv, i, "gzip")
        if got:
            found[i] = Found(i, "gzip", got[0], got[1], "a gzip stream")
            taken.append((i, i + got[0]))
    for i in range(len(data) - 1):
        if len(found) >= limit:
            break
        c, f = data[i], data[i + 1]
        if c & 0x0F != 8 or c >> 4 > 7 or (c * 256 + f) % 31 or f & 0x20:
            continue
        if i in found or inside(i):
            continue
        got = _inflates(mv, i, "zlib")
        if got and got[1]:
            found[i] = Found(i, "zlib", got[0], got[1], "a zlib stream")
            taken.append((i, i + got[0]))
    return [found[k] for k in sorted(found)][:limit]


def raw_reads_whole(data: bytes) -> bool:
    """Whether the file is a raw DEFLATE stream that ends cleanly near its
    end: then it's opened as one, without asking about streams inside."""
    got = _inflates(memoryview(data), 0, "raw")
    return got is not None and len(data) - got[0] <= 8
