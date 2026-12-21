"""Containers around a DEFLATE stream: raw, zlib, gzip, PNG.

Every header and trailer field is a field like any other: derived unless the
project sets it. Checksums and lengths are derived from what the read-back
decoder got out of the stream, so they describe the bytes a decoder will see.
"""
from __future__ import annotations

import re
import struct
import zlib as _zlib
from dataclasses import dataclass

from ..core.events import Problem
from .model import Chunk, Project, Value
from ..core.words import nof

CONTAINERS = ("raw", "zlib", "gzip", "png", "session")

# address -> width. An int is a byte count; 'str' is a NUL-terminated string;
# 'bytes:N' is an N-byte blob; 'bytes' is any number of bytes.
_ZLIB = {
    "zlib.cmf": 1, "zlib.flg": 1, "zlib.dictid": 4, "trailer.adler": 4,
}
# file.head: bytes before everything, the file a stream sits in (a PDF, a
# zip: trial 11, the user's call "Stream + keep file"). file.tail: bytes
# after everything. file.truncate: the file ends after this
# many bytes, whatever was built after them (a truncated download, a cut
# stream). file.dictionary: a preset dictionary, the bytes a decoder has before
# the start (zlib's FDICT; raw DEFLATE can have one too): matches can reach
# into it. Neither of the last two is bytes in the file, so neither has a part.
_TAIL = {"file.head": "bytes", "file.tail": "bytes", "file.truncate": "int",
         "file.dictionary": "bytes"}


def zdict_of(project) -> bytes | None:
    """The project's preset dictionary: None for none, b"" for an empty one
    (E3.6: an empty one is a dictionary too, FDICT with DICTID 1, and zlib
    handed b"" reads it; both were b"" and handed nothing)."""
    v = project.fields.get("file.dictionary")
    return v.value if v is not None else None
FIELDS: dict[str, dict[str, object]] = {
    "raw": {**_TAIL},
    # A session (P11): raw DEFLATE framing, but several `message` members that
    # share one LZ77 window (context takeover). No preset dictionary -- the
    # window is the earlier messages' output, not bytes a decoder is handed.
    "session": {"file.head": "bytes", "file.tail": "bytes", "file.truncate": "int"},
    "zlib": {**_ZLIB, **_TAIL},
    "gzip": {
        "gzip.id1": 1, "gzip.id2": 1, "gzip.cm": 1, "gzip.flg": 1,
        "gzip.mtime": 4, "gzip.xfl": 1, "gzip.os": 1,
        "gzip.xlen": 2, "gzip.extra": "bytes",
        "gzip.name": "str", "gzip.comment": "str", "gzip.hcrc": 2,
        "trailer.crc": 4, "trailer.isize": 4, **_TAIL,
    },
    "png": {
        "png.signature": "bytes:8",
        "png.ihdr.length": 4, "png.ihdr.width": 4, "png.ihdr.height": 4,
        "png.ihdr.depth": 1, "png.ihdr.color": 1, "png.ihdr.compression": 1,
        "png.ihdr.filter": 1, "png.ihdr.interlace": 1, "png.ihdr.crc": 4,
        "png.idat.length": 4, "png.idat.crc": 4,
        "png.idat.split": "ints", "png.idat.size": 4, "png.idat.tail": "bytes",
        "png.iend.length": 4, "png.iend.crc": 4,
        **_ZLIB, **_TAIL,
    },
}


# Shown in hex wherever a value is shown (the TUI, `irriflate fields`): a
# checksum, or a byte that's a magic number or bit flags, as the problems,
# the RFCs and every hex dump give them. H5.4: a CRC-32 shown as 222957957
# had to be converted to be compared with the problem's 0x0d4a1185 or xxd.
# The width in bytes, by the field's last name: member and chunk copies too.
_HEX_WIDTH = {"crc": 4, "adler": 4, "dictid": 4, "hcrc": 2,
              "id1": 1, "id2": 1, "cmf": 1, "flg": 1}
_HEX_FIELD = re.compile(r"^(?:gzip(?:\[\d+\])?\.(?:id1|id2|flg|hcrc)|zlib\.(?:cmf|flg|dictid)"
                        r"|trailer(?:\[\d+\])?\.(?:crc|adler)"
                        r"|png\.(?:[a-z]+|(?:idat|chunk)\[\d+\])\.crc)$")


def shown_value(address: str, value) -> str:
    """A field's value as it's shown and offered back to `set`: checksums
    and magic / flag bytes in hex (0x0d4a1185, 0x1f), the rest as is."""
    if isinstance(value, int) and not isinstance(value, bool) and _HEX_FIELD.match(address):
        width = _HEX_WIDTH[address.rsplit(".", 1)[1]]
        return f"0x{value:0{2 * width}x}"
    return str(value)


class ContainerError(Exception):
    def __init__(self, line: int, message: str):
        super().__init__(message)
        self.line = line


# Fields that come in numbered copies: the pieces of a split IDAT, and the
# chunks a project writes itself (`chunk TYPE ...`, numbered in file order).
_INDEXED = re.compile(r"^png\.(idat|chunk)\[(\d+)\]\.(length|crc)$")


_MEMBER = re.compile(r"^(gzip|trailer)\[\d+\]\.")


# P7: bytes between two gzip members, written after member N-1's trailer
# and before member N's header (zero padding: python's gzip module skips
# it and reads on, every other reader here stops there). From member 1 on;
# before member 0 they're file.head.
_BEFORE = re.compile(r"^gzip\[([1-9]\d*)\]\.before$")
BEFORE_MEMBER_0 = ("bytes before member 0 are file.head (the file a stream sits in: "
                   "decoders get the stream without it); gzip[N].before is the bytes "
                   "between member N-1's trailer and member N's header, from member 1 on")


def field_spec(container: str, address: str):
    """How wide a field is (see FIELDS), or None if this container hasn't got it."""
    spec = FIELDS[container].get(address)
    if spec is None and container == "png" and _INDEXED.match(address):
        spec = 4
    if spec is None and container == "gzip" and _BEFORE.match(address):
        return "bytes"
    if spec is None and container == "gzip" and _MEMBER.match(address):
        spec = FIELDS["gzip"].get(_MEMBER.sub(r"\1.", address))    # member k's own copy
    return spec


def check_field(container: str, address: str, v: Value) -> None:
    """Refuse a field this container doesn't have, or a value it can't hold."""
    spec = field_spec(container, address)
    if spec is None and container == "gzip" and address in ("gzip.before", "gzip[0].before"):
        raise ContainerError(v.line, BEFORE_MEMBER_0)
    if spec is None:
        known = ", ".join(FIELDS[container]) or "none"
        raise ContainerError(v.line, f"{container} has no field {address} (it has: {known})")
    if isinstance(spec, int):
        if not isinstance(v.value, int) or not 0 <= v.value < (1 << (8 * spec)):
            raise ContainerError(v.line, f"{address} is {nof(spec, 'byte')}: "
                                 f"0..{(1 << (8 * spec)) - 1}")
    elif spec == "str":
        if not isinstance(v.value, bytes) or b"\0" in v.value:
            raise ContainerError(v.line, f"{address} is a string without NUL bytes")
    elif spec == "int":
        if not isinstance(v.value, int) or v.value < 0:
            raise ContainerError(v.line, f"{address} is a byte count, 0 or more")
    elif spec == "ints":
        if not isinstance(v.value, tuple):
            raise ContainerError(v.line, f"{address} is byte offsets: {address} 100 200")
    elif spec == "bytes":
        if not isinstance(v.value, bytes):
            raise ContainerError(v.line, f"{address} is bytes (\"text\" or hex ...)")
    else:
        n = int(str(spec).split(":")[1])
        if not isinstance(v.value, bytes) or len(v.value) != n:
            raise ContainerError(v.line, f"{address} is exactly {nof(n, 'byte')}")


@dataclass(slots=True)
class Part:
    """A labelled run of bytes in the finished file."""
    label: str
    start: int
    end: int


# Descriptors: fields that state a fact about other bytes. Hand-set to
# something else, they're a lie, and a decoder that checks will object.
_DESCRIPTORS = {
    "zlib.flg": "the header check (FCHECK) fails",
    "trailer.adler": "zlib checks it",
    "trailer.crc": "gzip checks it",
    "trailer.isize": "gzip checks it",
    "gzip.flg": "it doesn't match the optional fields present",
    "gzip.xlen": "it isn't the length of the extra field",
    "gzip.hcrc": "gzip checks it",
    "png.ihdr.length": "", "png.idat.length": "", "png.iend.length": "",
    "png.ihdr.crc": "PNG readers check it",
    "png.idat.crc": "PNG readers check it",
    "png.iend.crc": "PNG readers check it",
}


class _Out:
    def __init__(self, project: Project, problems: list[Problem] | None = None):
        self.fields = project.fields
        self.buf = bytearray()
        self.parts: list[Part] = []
        self.problems = problems if problems is not None else []

    def get(self, address: str, derived):
        v = self.fields.get(address)
        return v.value if v is not None else derived

    def put(self, label: str, data: bytes) -> None:
        start = len(self.buf)
        self.buf += data
        self.parts.append(Part(label, start, len(self.buf)))

    def int(self, address: str, derived: int, width: int, order: str) -> int:
        value = self.get(address, derived)
        key = _MEMBER.sub(r"\1.", _INDEXED.sub(lambda m: f"png.idat.{m.group(3)}", address))
        if value != derived and key in _DESCRIPTORS:
            why = _DESCRIPTORS[key]
            w = 2 * width
            self.problems.append(Problem(
                "error", f"set to 0x{value:0{w}x}, but the data says 0x{derived:0{w}x}"
                + (f"; {why}" if why else ""), address, line=self.fields[address].line))
        self.put(address, value.to_bytes(width, order))
        return value


def _magic(o: _Out, address: str, value: int, why: str) -> None:
    """A hand-set constant that no reader takes (H4.16: a gzip magic, method
    or zlib CMF set to anything had no problem at all, while every decoder
    stopped there)."""
    o.problems.append(Problem("error", f"set to 0x{value:02x}: {why}", address,
                              line=o.fields[address].line))


def _zlib_wrap(o: _Out, deflate: bytes, output: bytes) -> None:
    cmf = o.int("zlib.cmf", 0x78, 1, "big")
    if "zlib.cmf" in o.fields:
        if cmf & 15 != 8:
            _magic(o, "zlib.cmf", cmf, f"its low 4 bits (CM) are {cmf & 15}, and 8 (DEFLATE) "
                   "is zlib's only method; zlib stops there (\"unknown compression method\")")
        elif cmf >> 4 > 7:
            _magic(o, "zlib.cmf", cmf, f"its high 4 bits (CINFO) are {cmf >> 4}, a window of "
                   f"{1 << ((cmf >> 4) + 8)} bytes, and 7 (32 KB) is the most there is; zlib "
                   "stops there (\"invalid window size\")")
    # FLG's check bits make the header a multiple of 31. Derived from the CMF
    # actually written, set or not: it's a check over the real header.
    dictionary = o.fields.get("file.dictionary")
    hand = o.fields.get("zlib.flg")
    # FLEVEL (the top two bits) is only a note about how hard the encoder
    # tried; any value is honest. FDICT says whether a DICTID follows, and a
    # DICTID follows when it says so (or zlib.dictid is hand-set), so it's
    # honest too (E3.3: a hand-set FLG without FDICT was "FCHECK fails",
    # its DICTID written all the same). A hand-set FLG keeps both, and the
    # check bits are worked out around them: only they can be wrong.
    flevel = hand.value & 0xC0 if hand is not None else 0
    fdict = hand.value & 0x20 if hand is not None else \
        0x20 if "zlib.dictid" in o.fields or dictionary is not None else 0
    fcheck = (31 - (cmf * 256 + flevel + fdict) % 31) % 31
    flg = o.int("zlib.flg", flevel | fdict | fcheck, 1, "big")
    if flg & 0x20 or "zlib.dictid" in o.fields:
        # The dictionary itself isn't in the file; its Adler-32 is.
        o.int("zlib.dictid", _zlib.adler32(dictionary.value) if dictionary else 1, 4, "big")
    if hand is not None and not flg & 0x20:
        if "zlib.dictid" in o.fields:
            o.problems.append(Problem(
                "error", f"zlib.dictid is written after FLG 0x{flg:02x}, whose FDICT bit "
                "(0x20) is clear: a decoder takes its 4 bytes for the start of the "
                "DEFLATE stream", "zlib.dictid", line=o.fields["zlib.dictid"].line))
        elif dictionary is not None:
            o.problems.append(Problem(
                "note", f"FLG 0x{flg:02x} has FDICT (0x20) clear: no DICTID is written, "
                "and zlib only takes a preset dictionary when FDICT asks for one, so a "
                "decoder handed file.dictionary doesn't use it; a match before the start "
                "stops it (\"invalid distance too far back\"). Only the read-back reads "
                "file.dictionary", "zlib.flg", line=hand.line))
    o.put("deflate", deflate)
    o.int("trailer.adler", _zlib.adler32(output), 4, "big")


def wrap(project: Project, deflate: bytes, output: bytes,
         problems: list[Problem], members: list[tuple[int, int, int, int]] | None = None
         ) -> tuple[bytes, list[Part], int, bytes]:
    """Put the deflate stream in its container.

    Returns (file bytes, labelled parts, byte offset of the deflate stream,
    what to hand real zlib: the file, or for a PNG every IDAT's data joined,
    the way a PNG reader collects it). A part's label can appear more than
    once: in a PNG, a field or the stream itself can be cut by a chunk
    boundary.
    Hand-set descriptors that disagree with the data go into `problems`.
    """
    o = _Out(project, problems)
    kind = project.container
    if "file.head" in o.fields:
        o.put("file.head", o.fields["file.head"].value)
    if kind in ("raw", "session"):
        o.put("deflate", deflate)
    elif kind == "zlib":
        _zlib_wrap(o, deflate, output)
    elif kind == "gzip":
        # One member per stream piece: (deflate start, end, output start, end).
        for k, (ds, de, os_, oe) in enumerate(members or [(0, len(deflate), 0, len(output))]):
            if k and f"gzip[{k}].before" in o.fields:
                _gzip_before(o, k)
            _gzip_member(o, k, deflate[ds:de], output[os_:oe])
    elif kind == "png":
        zlib_input = _png(o, project, deflate, output, problems)
    else:
        raise ValueError(f"unknown container {kind}")
    if "file.tail" in o.fields:
        o.put("file.tail", o.fields["file.tail"].value)
    _dictionary_notes(project, problems)
    offset = next(p.start for p in o.parts if p.label == "deflate")
    data = bytes(o.buf)
    if kind != "png":
        _head_notes(project, data, o.parts, output, problems)
    return data, o.parts, offset, zlib_input if kind == "png" else stream_bytes(data, o.parts)


def stream_bytes(data: bytes, parts: list[Part]) -> bytes:
    """What a stream decoder gets of a raw / zlib / gzip file: the file,
    without a file.head; with one, without the file.tail too (the rest of
    the file the stream sits in, not bytes after the stream)."""
    head = next((p for p in parts if p.label == "file.head"), None)
    if head is None:
        return data
    tail = next((p for p in parts if p.label == "file.tail"), None)
    return data[head.end:tail.start if tail is not None else len(data)]


def outer_kind(head: bytes) -> str:
    """What the file around a stream is, from the bytes before it."""
    if head.startswith(b"%PDF"):
        return "a PDF"
    if head.startswith(b"PK\x03\x04"):
        return "a zip"
    return f"{nof(len(head), 'byte')} of another file"


_PDF_LENGTH = re.compile(rb"/Length\s+(\d+)(?!\d)(?!\s+\d+\s+R)")    # not "5 0 R"


def _head_notes(project: Project, data: bytes, parts: list[Part], output: bytes,
                problems: list[Problem]) -> None:
    """A stream with a file.head: the file around it has its own fields
    about it that irriflate doesn't keep (the user's call: say so). Checked
    where they're easy to find: a PDF stream's /Length, a zip entry's local
    header (CRC-32, sizes)."""
    v = project.fields.get("file.head")
    if v is None:
        return
    head = v.value
    stream = stream_bytes(data, parts)
    if head.startswith(b"%PDF"):
        obj = head.rfind(b"obj")                  # the stream's object: "1 0 obj <<"
        m = _PDF_LENGTH.search(head, obj) if obj >= 0 else None
        if m and int(m.group(1)) != len(stream):
            problems.append(Problem(
                "note", f"the PDF's /Length {int(m.group(1))} (in file.head) isn't the "
                f"stream's {nof(len(stream), 'byte')} now: a reader that trusts it reads "
                "the stream wrong (most PDF readers find endstream and recover). irriflate "
                "doesn't keep the PDF's fields: set file.head to fix it",
                "file.head", line=v.line))
    elif head.rfind(b"PK\x03\x04") >= 0:
        at = head.rfind(b"PK\x03\x04")
        if len(head) - at < 30:
            return
        crc, csize, usize, nlen, xlen = struct.unpack("<IIIHH", head[at + 14:at + 30])
        if at + 30 + nlen + xlen != len(head):
            return
        want = (_zlib.crc32(output), len(stream), len(output))
        if (crc, csize, usize) != want and not head[at + 6] & 0x08:
            said = []
            if crc != want[0]:
                said.append(f"CRC-32 0x{crc:08x} (the output's is 0x{want[0]:08x})")
            if csize != want[1]:
                said.append(f"{csize} compressed bytes (the stream is {want[1]})")
            if usize != want[2]:
                said.append(f"{usize} out (it makes {want[2]})")
            problems.append(Problem(
                "note", "the zip's local header (in file.head) says " + ", ".join(said)
                + ": unzip reports the entry bad, and the central directory (in file.tail) "
                "says the same. irriflate doesn't keep the zip's fields: set file.head and "
                "file.tail to fix them", "file.head", line=v.line))


def _dictionary_notes(project: Project, problems: list[Problem]) -> None:
    """A preset dictionary the header and the project don't agree on, or a
    dictionary file that couldn't be read (P9)."""
    d = project.fields.get("file.dictionary")
    if d is not None and d.error:
        problems.append(Problem("error", f"file.dictionary: {d.error}; the dictionary is "
                                "empty", "file.dictionary", None, d.line))
    dictid = project.fields.get("zlib.dictid")
    flg = project.fields.get("zlib.flg")
    # With FDICT clear zlib never reads a DICTID (_zlib_wrap says what it does).
    if project.container in ("zlib", "png") and dictid is not None and \
            (flg is None or flg.value & 0x20):
        if d is None:
            problems.append(Problem(
                "note", f"the zlib header asks for a preset dictionary (FDICT; its Adler-32 "
                f"is 0x{dictid.value:08x}); without file.dictionary the read-back has zeros "
                "before the start", "zlib.dictid", None, dictid.line))
        elif dictid.value != _zlib.adler32(d.value):
            problems.append(Problem(
                "odd", f"zlib.dictid 0x{dictid.value:08x} isn't file.dictionary's Adler-32 "
                f"(0x{_zlib.adler32(d.value):08x}): zlib refuses that dictionary for it",
                "zlib.dictid", None, dictid.line))
    if project.container == "gzip" and d is not None:
        problems.append(Problem(
            "note", "gzip can't tell a decoder about a preset dictionary: only the "
            "read-back uses file.dictionary", "file.dictionary", None, d.line))


IHDR_FIELDS = (("width", 4, 1), ("height", 4, 1), ("depth", 1, 8), ("color", 1, 2),
               ("compression", 1, 0), ("filter", 1, 0), ("interlace", 1, 0))


def member_name(address: str, k: int) -> str:
    """gzip.os -> gzip[2].os for member 2 (member 0 keeps the plain names)."""
    if not k:
        return address
    return re.sub(r"^(gzip|trailer)\.", lambda m: f"{m.group(1)}[{k}].", address)


def _gzip_flg(o: _Out, address: str, derived: int, k: int) -> int:
    """FLG, and what's wrong with a hand-set one, bit by bit (E2.3: bit 5
    set was "it doesn't match the optional fields present", and FTEXT, a
    hint readers ignore, was an error). Bits 1-4 say which optional fields
    follow; bits 5-7 are reserved, and zlib and gzip -d refuse a member with
    any of them (gzip calls bit 5 "encrypted"), where python's gzip module
    and busybox ignore them, as the read-back does; bit 0, FTEXT, is a
    guess that the data is text: any value is honest, like zlib's FLEVEL."""
    flg = o.get(address, derived)
    if address in o.fields:
        whys = []
        honest = derived | flg & 0x01                   # with its own FTEXT
        if (flg ^ derived) & 0x1E:
            whys.append(f", but the data says 0x{honest:02x}; it doesn't match the optional "
                        "fields present")
        bits = [b for b in (5, 6, 7) if flg >> b & 1]
        if bits:
            said = "\"encrypted -- not supported\"" if 5 in bits else \
                f"\"has flags 0x{flg & 0xE0:02x} -- not supported\""
            where = "the file" if not k else f"member {k}, after member {k - 1}'s output"
            one = len(bits) == 1
            listed = ", ".join(map(str, bits[:-1])) + " and " * (not one) + str(bits[-1])
            whys.append(f"{'; ' if whys else ': '}{'bit' if one else 'bits'} "
                        f"{listed} {'is' if one else 'are'} reserved "
                        f"(0 in RFC 1952): zlib and gzip -d refuse {where} (zlib: \"unknown "
                        f"header flags set\", gzip: {said}); python's gzip module and busybox "
                        f"ignore {'it' if one else 'them'}, and so does the read-back")
        if whys:
            o.problems.append(Problem("error", f"set to 0x{flg:02x}" + "".join(whys), address,
                                      line=o.fields[address].line))
    o.put(address, flg.to_bytes(1, "little"))
    return flg


def _gzip_before(o: _Out, k: int) -> None:
    """P7: member k's `before` bytes, and what readers make of them (2b's
    measurements, the 13 readers here)."""
    address = f"gzip[{k}].before"
    v = o.fields[address]
    gap = v.value
    o.put(address, gap)
    if not gap:
        return
    if not gap.strip(b"\0"):
        what = (f"{nof(len(gap), 'zero byte')} between member {k - 1} and member {k}: "
                f"python's gzip module skips zeros after a member and reads member {k} "
                "(and so does the read-back); no other reader here reads past them (gzip "
                "-d stops there: \"decompression OK, trailing garbage ignored\", exit 2)")
    else:
        what = (f"{nof(len(gap), 'byte')} between member {k - 1} and member {k}, not all "
                "zeros: no reader here reads past them (gzip -d stops there: \"trailing "
                "garbage ignored\", exit 2), and python's gzip module and node refuse the "
                f"file; the read-back reads member {k} as built")
    o.problems.append(Problem("odd", what, address, line=v.line))


def _gzip_member(o: _Out, k: int, deflate: bytes, output: bytes) -> None:
    n = lambda a: member_name(a, k)                                  # noqa: E731
    head = len(o.buf)
    name = o.get(n("gzip.name"), None)
    comment = o.get(n("gzip.comment"), None)
    extra = o.get(n("gzip.extra"), None)
    hcrc_set = n("gzip.hcrc") in o.fields
    id1 = o.int(n("gzip.id1"), 0x1F, 1, "little")
    id2 = o.int(n("gzip.id2"), 0x8B, 1, "little")
    cm = o.int(n("gzip.cm"), 8, 1, "little")
    # (H4.16) Readers stop at a member they can't take: the first, "not in
    # gzip format"; a later one, gzip -d calls it trailing garbage.
    garbage = "readers stop there" if not k else \
        f"gzip -d takes it and what follows as trailing garbage (it stops after member " \
        f"{k - 1}), and zlib stops there too; the read-back reads it as built"
    method = "readers stop there" if not k else \
        f"gzip -d and zlib stop there (\"unknown method\"), after member {k - 1}; the " \
        "read-back reads it as built"
    for field, v, want, what in (("gzip.id1", id1, 0x1F, "a gzip member starts 1f 8b"),
                                 ("gzip.id2", id2, 0x8B, "a gzip member starts 1f 8b"),
                                 ("gzip.cm", cm, 8, "8 (DEFLATE) is gzip's only method")):
        if v != want:
            _magic(o, n(field), v, f"{what}; "
                   + (method if field == "gzip.cm" and (id1, id2) == (0x1F, 0x8B) else garbage))
    flg = ((0x04 if extra is not None else 0) | (0x08 if name is not None else 0)
           | (0x10 if comment is not None else 0) | (0x02 if hcrc_set else 0))
    flg = _gzip_flg(o, n("gzip.flg"), flg, k)
    o.int(n("gzip.mtime"), 0, 4, "little")
    o.int(n("gzip.xfl"), 0, 1, "little")
    o.int(n("gzip.os"), 255, 1, "little")
    # Optional fields are written when given, whatever FLG claims, so FLG
    # can lie about them.
    if extra is not None:
        o.int(n("gzip.xlen"), len(extra), 2, "little")
        o.put(n("gzip.extra"), extra)
    if name is not None:
        o.put(n("gzip.name"), name + b"\0")
    if comment is not None:
        o.put(n("gzip.comment"), comment + b"\0")
    if flg & 0x02 or hcrc_set:
        o.int(n("gzip.hcrc"), _zlib.crc32(bytes(o.buf[head:])) & 0xFFFF, 2, "little")
    o.put("deflate", deflate)
    o.int(n("trailer.crc"), _zlib.crc32(output), 4, "little")
    o.int(n("trailer.isize"), len(output) & 0xFFFFFFFF, 4, "little")


def _ihdr(o: _Out) -> tuple[bytes, list[Part]]:
    body, parts = bytearray(), []
    for name, width, default in IHDR_FIELDS:
        a = f"png.ihdr.{name}"
        parts.append(Part(a, len(body), len(body) + width))
        body += o.get(a, default).to_bytes(width, "big")
    return bytes(body), parts


def idat_name(j: int) -> str:
    """Piece 0 keeps the plain name, so one-IDAT projects read as before."""
    return "png.idat" if j == 0 else f"png.idat[{j}]"


def png_layout(chunks: list[Chunk]) -> list[Chunk]:
    """The chunk statements with the unwritten ones placed by default: IHDR
    first, IEND last, IDAT just before IEND."""
    order = list(chunks)
    kinds = {c.kind for c in order}
    if "ihdr" not in kinds:
        order.insert(0, Chunk("ihdr", 0))
    if "iend" not in kinds:
        order.append(Chunk("iend", 0))
    if "idat" not in kinds:
        at = next(i for i, c in enumerate(order) if c.kind == "iend")
        order.insert(at, Chunk("idat", 0))
    return order


def idat_cuts(o: _Out, size: int) -> list[int]:
    """Where the zlib stream is cut into IDAT pieces."""
    split = o.get("png.idat.split", None)
    if split is not None:
        cuts = [min(c, size) for c in split]
        if any(c > size for c in split):
            o.problems.append(Problem(
                "note", f"split offsets past the end of the zlib stream ({size} bytes) "
                "cut at its end", "png.idat.split", line=o.fields["png.idat.split"].line))
        return cuts
    every = o.get("png.idat.size", 0)
    return list(range(every, size, every)) if every else []


# P8: `stream FILE` appends another project's zlib stream to a chunk. The
# referenced project is built on each build; the result is cached by (path,
# mtime) so the TUI's rebuild-per-keystroke doesn't rebuild it every time,
# and a stack of paths being built catches a cycle (A's stream is B, B's is A).
_STREAM_CACHE: dict = {}
_BUILDING: list[str] = []


def _resolve_path(path: str, base: str) -> str:
    import os
    if base and not os.path.isabs(path):
        return os.path.join(os.path.dirname(os.path.abspath(base)), path)
    return path


def _chunk_stream(path: str, base: str, problems: list[Problem], name: str,
                  line: int) -> bytes:
    """Build the project at `path` (relative to this project's file) and return
    its zlib stream: a PNG's IDATs joined, else the stream a reader is handed.
    Problems in it become one note on the chunk; a missing file, a parse error
    or a cycle is an error, and nothing is appended."""
    import os
    ref = _resolve_path(path, base)
    show = os.path.basename(path) or path
    # Its own file, or one already building above it: a cycle. (The second
    # catches A -> B -> A; the first, A -> A, at the point it's written.)
    if (base and os.path.abspath(ref) == os.path.abspath(base)) \
            or os.path.abspath(ref) in _BUILDING:
        problems.append(Problem("error", f"stream {show}: it builds itself (a cycle)",
                                name, line=line))
        return b""
    try:
        mtime = os.path.getmtime(ref)
    except OSError:
        problems.append(Problem("error", f"stream {show}: no such file", name, line=line))
        return b""
    key = (os.path.abspath(ref), mtime)
    cached = _STREAM_CACHE.get(key)
    if cached is None:
        from .assemble import build as _build
        from .parse import ParseError
        from .parse import parse as _parse
        _BUILDING.append(os.path.abspath(ref))
        try:
            text = open(ref, encoding="utf-8").read()
            b = _build(_parse(text, ref))
            errs = sum(1 for p in b.problems if p.severity == "error")
            cached = (b.zlib_input, errs)
        except (OSError, UnicodeDecodeError) as e:
            cached = (None, f"can't read it ({e.__class__.__name__})")
        except ParseError as e:
            cached = (None, e.message)
        finally:
            _BUILDING.pop()
        _STREAM_CACHE[key] = cached
    data, info = cached
    if data is None:
        problems.append(Problem("error", f"stream {show}: {info}", name, line=line))
        return b""
    if info:
        problems.append(Problem("note", f"stream {show}: {nof(info, 'error')} in it, "
                                "its stream is built all the same", name, line=line))
    return data


def chunk_stream_len(chunk, base: str) -> int | None:
    """How many bytes a chunk's `stream` lines add, for the left pane; None if
    they can't all be built (a missing file, a cycle)."""
    import os
    total = 0
    for path, _line in chunk.streams:
        ref = _resolve_path(path, base)
        try:
            key = (os.path.abspath(ref), os.path.getmtime(ref))
        except OSError:
            return None
        cached = _STREAM_CACHE.get(key)
        if cached is None or cached[0] is None:
            return None
        total += len(cached[0])
    return total


def _png(o: _Out, project: Project, deflate: bytes, output: bytes,
         problems: list[Problem]) -> bytes:
    o.put("png.signature", o.get("png.signature", b"\x89PNG\r\n\x1a\n"))
    z = _Out(project, problems)
    _zlib_wrap(z, deflate, output)
    if "png.idat.tail" in o.fields:
        z.put("png.idat.tail", o.fields["png.idat.tail"].value)
    zbuf = bytes(z.buf)
    cuts = idat_cuts(o, len(zbuf))
    bounds = [0] + cuts + [len(zbuf)]
    pieces = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
    order = png_layout(project.chunks)
    last_idat = max(i for i, c in enumerate(order) if c.kind == "idat")
    seen_idat = 0                       # pieces placed so far
    raw_n = 0
    joined = bytearray()                # every IDAT's data, as a reader sees it
    for i, c in enumerate(order):
        if c.kind == "raw":
            name = f"png.chunk[{raw_n}]"
            extra = b"".join(_chunk_stream(path, project.path, problems, name, ln)
                             for path, ln in c.streams)
            body = _png_chunk(o, name, c.ctype, c.data + extra)
            if c.ctype == b"IDAT":
                joined += body
            raw_n += 1
        elif c.kind in ("ihdr", "iend"):
            if not c.omit:
                body, inner = _ihdr(o) if c.kind == "ihdr" else (b"", [])
                _png_chunk(o, f"png.{c.kind}", c.kind.upper().encode(), body, inner)
        else:
            take = pieces[seen_idat:] if i == last_idat else pieces[seen_idat:seen_idat + 1]
            if not take:
                problems.append(Problem("note", "an idat line with no piece of the zlib "
                                        "stream left for it (split it more)", "png.idat",
                                        line=c.line or None))
            for start, end in take:
                inner = [Part(p.label, max(p.start, start) - start, min(p.end, end) - start)
                         for p in z.parts if p.start < end and p.end > start
                         or (p.start == p.end == start and start < end)]
                body = _png_chunk(o, idat_name(seen_idat), b"IDAT", zbuf[start:end], inner)
                joined += body
                seen_idat += 1
    return bytes(joined)


def _png_chunk(o: _Out, name: str, ctype: bytes, body: bytes,
               inner_parts: list[Part] | None = None) -> bytes:
    """Write a chunk; returns its data as written."""
    o.int(f"{name}.length", len(body), 4, "big")
    o.put(f"{name}.type", ctype)
    base = len(o.buf)
    o.buf += body
    if inner_parts is not None:
        for p in inner_parts:
            o.parts.append(Part(p.label, base + p.start, base + p.end))
    else:
        o.parts.append(Part(f"{name}.data", base, len(o.buf)))
    o.int(f"{name}.crc", _zlib.crc32(ctype + body), 4, "big")
    return body


_CHUNK_TYPE = re.compile(r"^(png\.(?:ihdr|iend|idat(?:\[\d+\])?|chunk\[\d+\]))\.type$")


def png_chunks(parts: list[Part], data: bytes) -> list[dict]:
    """The chunks of a built PNG, in file order: name (its address), type,
    start (of its length field), data [start, end), end (after its CRC)."""
    out = []
    for p in parts:
        m = _CHUNK_TYPE.match(p.label)
        if not m:
            continue
        length_at = p.start - 4
        n = int.from_bytes(data[length_at:p.start], "big")
        # The length field may lie; the data is what was written up to the CRC.
        crc_part = next((q for q in parts if q.label == f"{m.group(1)}.crc" and q.start >= p.end),
                        None)
        # No CRC: the file was cut inside this chunk, so its data runs to the end.
        data_end = crc_part.start if crc_part else len(data)
        out.append({"name": m.group(1), "type": data[p.start:p.end], "start": length_at,
                    "data": [p.end, data_end], "end": crc_part.end if crc_part else data_end,
                    "length": n})
    return out


def zlib_offset(parts: list[Part], data: bytes, offset: int) -> int | None:
    """The offset in the zlib stream of file byte `offset`, if an IDAT piece
    (one irriflate built, not a `chunk IDAT`) holds it."""
    at = 0
    for c in png_chunks(parts, data):
        if not c["name"].startswith("png.idat"):
            continue
        a, b = c["data"]
        if a <= offset < b:
            return at + offset - a
        at += b - a
    return None
