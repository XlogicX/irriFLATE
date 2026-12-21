"""A PNG's image layout: which output byte is which scanline, filter byte, pixel.

What a PNG reader does with the inflated data: split it into scanlines, each
a filter-type byte then the row's bytes, one pass after another if it's
interlaced (Adam7). The IHDR is taken from the built file the way a reader
takes it (the first IHDR chunk of 13 bytes), so a hand-set or second IHDR is
what decides the layout, lies included.
"""
from __future__ import annotations

import struct
from ..core.words import nof
from dataclasses import dataclass

# colour type -> (name, channels, depths the spec allows)
COLOR = {
    0: ("grey", 1, (1, 2, 4, 8, 16)),
    2: ("RGB", 3, (8, 16)),
    3: ("palette", 1, (1, 2, 4, 8)),
    4: ("grey+alpha", 2, (8, 16)),
    6: ("RGBA", 4, (8, 16)),
}
CHANNEL_NAMES = {0: "Y", 2: "RGB", 3: "I", 4: "YA", 6: "RGBA"}
FILTERS = ("None", "Sub", "Up", "Average", "Paeth")

# Adam7: (x start, y start, x step, y step) per pass
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2),
         (0, 1, 1, 2))


@dataclass(frozen=True)
class Row:
    pass_: int          # 0 when not interlaced, 1..7 for Adam7 passes
    y: int              # row in the image
    start: int          # output offset of the filter byte
    width: int          # pixels in this row (a pass's rows are narrower)
    nbytes: int         # bytes after the filter byte

    @property
    def end(self) -> int:
        return self.start + 1 + self.nbytes


@dataclass
class Layout:
    width: int
    height: int
    depth: int
    color: int
    interlace: int
    problems: list[str]

    @property
    def channels(self) -> int:
        return COLOR[self.color][1]

    @property
    def bits_per_pixel(self) -> int:
        return self.channels * self.depth

    @property
    def bpp(self) -> int:
        """Bytes per complete pixel, at least 1: how far back Sub and Paeth look."""
        return max(1, self.bits_per_pixel // 8)

    def row_bytes(self, width: int) -> int:
        return (width * self.bits_per_pixel + 7) // 8

    def passes(self) -> list[tuple[int, int, int, int, int]]:
        """(pass, x0, y0, dx, dy, pass width, pass height) for each pass with pixels."""
        if self.interlace != 1:
            return [(0, 0, 0, 1, 1, self.width, self.height)]
        out = []
        for i, (x0, y0, dx, dy) in enumerate(ADAM7, 1):
            w = (self.width - x0 + dx - 1) // dx if self.width > x0 else 0
            h = (self.height - y0 + dy - 1) // dy if self.height > y0 else 0
            if w and h:
                out.append((i, x0, y0, dx, dy, w, h))
        return out

    @property
    def size(self) -> int:
        """Bytes of inflated data the image needs."""
        return sum(h * (1 + self.row_bytes(w)) for *_r, w, h in self.passes())

    def iter_rows(self):
        """Every scanline the IHDR claims, one at a time: it can claim 2^31 of
        them (a 70-byte PNG with a height of 1,073,741,826 hung the build,
        which listed them all to check the window, the fuzz check after the
        P15 finds were fixed)."""
        at = 0
        for p, x0, y0, dx, dy, w, h in self.passes():
            n = self.row_bytes(w)
            for r in range(h):
                yield Row(p, y0 + r * dy, at, w, n)
                at += 1 + n

    def rows(self, limit: int) -> list[Row]:
        """Scanlines that start before output offset `limit` (an image can claim
        far more rows than the data has, so this stops there)."""
        out = []
        for row in self.iter_rows():
            if row.start >= limit:
                break
            out.append(row)
        return out

    def offset_of(self, x: int, y: int) -> int | None:
        """Output offset of the first byte of pixel (x, y)."""
        base = 0
        for p, x0, y0, dx, dy, w, h in self.passes():
            if x >= x0 and y >= y0 and (x - x0) % dx == 0 and (y - y0) % dy == 0:
                i, r = (x - x0) // dx, (y - y0) // dy
                if i < w and r < h:
                    return base + r * (1 + self.row_bytes(w)) + 1 + \
                        i * self.bits_per_pixel // 8
            base += h * (1 + self.row_bytes(w))
        return None

    def stored(self, unfiltered: bytes, x: int, y: int) -> tuple[int, ...] | None:
        """The samples pixel (x, y) holds at the image's depth (a palette index,
        a 16-bit value, a 2-bit grey), read from unfiltered data laid out as
        the output is (T10.17: 0x00ff and 0x0000 both drew #000000ff)."""
        pos = self.offset_of(x, y)
        if pos is None:
            return None
        if self.bits_per_pixel >= 8:
            step, n = self.depth // 8, self.bits_per_pixel // 8
            b = unfiltered[pos:pos + n]
            if len(b) < n:
                return None
            return tuple(int.from_bytes(b[c * step:(c + 1) * step], "big")
                         for c in range(self.channels))
        if pos >= len(unfiltered):
            return None
        i = x if self.interlace != 1 else next(
            (x - x0) // dx for x0, y0, dx, dy in ADAM7
            if x >= x0 and y >= y0 and (x - x0) % dx == 0 and (y - y0) % dy == 0)
        d = self.depth
        shift = 8 - d - (i % (8 // d)) * d
        return ((unfiltered[pos] >> shift) & ((1 << d) - 1),)

    def pixel_at(self, row: "Row", pos: int) -> tuple[int, int] | None:
        """The pixel (x, y) output byte `pos` belongs to (the first, below 8 bits)."""
        w = self.where(row, pos)
        return None if w["what"] == "filter" else (w["x"], row.y)

    def describe(self) -> str:
        name = COLOR[self.color][0]
        lace = ", Adam7" if self.interlace == 1 else ""
        return f"{self.width}x{self.height} {name} {self.depth}-bit{lace}"

    def where(self, row: Row, pos: int) -> dict:
        """What output byte `pos` (inside `row`) is."""
        k = pos - row.start
        if k == 0:
            return {"what": "filter"}
        k -= 1
        bits = self.bits_per_pixel
        if bits >= 8:
            per = bits // 8
            px, b = divmod(k, per)
            chan_bytes = self.depth // 8
            ch = b // chan_bytes
            names = CHANNEL_NAMES[self.color]
            return {"what": "pixel", "x": self._x(row, px), "pixel": px,
                    "channel": names[ch] if ch < len(names) else "?",
                    "high": self.depth == 16 and b % 2 == 0, "first": b == 0}
        per_byte = 8 // bits
        first = k * per_byte
        last = min(first + per_byte, row.width) - 1
        return {"what": "pixels", "x": self._x(row, first), "x_last": self._x(row, last),
                "pixel": first, "first": True}

    def _x(self, row: Row, i: int) -> int:
        if row.pass_ == 0:
            return i
        x0, _y0, dx, _dy = ADAM7[row.pass_ - 1]
        return x0 + i * dx


SAMPLE_NAMES = {0: ("grey",), 2: ("red", "green", "blue"), 3: ("index",),
                4: ("grey", "alpha"), 6: ("red", "green", "blue", "alpha")}


def stored_words(lay: Layout, value: tuple[int, ...] | None) -> str:
    """A pixel's stored value where its colour doesn't say it: a palette
    index, 16-bit samples, a grey under 8 bits. "" when the colour is it."""
    if value is None:
        return ""
    if lay.color == 3:
        return f"index {value[0]}" + (f" (0x{value[0]:02x})" if lay.depth == 8 else "")
    if lay.depth == 16:
        return " ".join(f"{v:04x}" for v in value)
    if lay.depth < 8:
        return f"value {value[0]} of 0..{(1 << lay.depth) - 1}"
    return ""


def pixel_hint(lay: Layout, plte_colours: int | None = None) -> str:
    """What the set-pixel prompt takes, for this image (T10.5: it said
    "1 bytes in hex, like ff8000" for a palette index and for 16-bit grey)."""
    names = SAMPLE_NAMES[lay.color]
    if lay.color == 3:
        top = (1 << lay.depth) - 1
        if lay.depth == 8:
            has = "" if not plte_colours else \
                f": the PLTE's {plte_colours} colours are 00..{plte_colours - 1:02x}"
            return f"a palette index in hex, 00..ff{has}"
        has = "" if not plte_colours else \
            f" (the PLTE has {plte_colours} colour{'s' if plte_colours > 1 else ''})"
        return f"a palette index 0..{top}{has}"
    if lay.depth < 8:
        return f"a {lay.depth}-bit grey value 0..{(1 << lay.depth) - 1}"
    one = {"grey": "80", "red": "ff", "green": "80", "blue": "00", "alpha": "c0"}
    example = "".join(one[n] * (lay.depth // 8) for n in names)
    n = lay.bits_per_pixel // 8
    return (f"{n} byte{'s' if n > 1 else ''} in hex, like {example} ("
            + ", ".join(names) + (", 2 bytes each" if lay.depth == 16 else "") + ")")


def ihdr_of(data: bytes) -> bytes | None:
    """The first IHDR chunk's data in a built PNG, if it's 13 bytes."""
    i = 8
    while i + 8 <= len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        if data[i + 4:i + 8] == b"IHDR":
            body = data[i + 8:i + 8 + n]
            return body if n == 13 and len(body) == 13 else None
        i += 12 + n
    return None


MAX_ROWS = 1 << 20


def layout(data: bytes) -> Layout | None:
    """The layout a reader would use for this PNG, or None if there's no
    usable IHDR (or its colour type isn't one PNG has)."""
    body = ihdr_of(data)
    if body is None:
        return None
    w, h, depth, color, _comp, _filt, lace = struct.unpack(">IIBBBBB", body)
    if color not in COLOR or depth == 0:
        return None
    problems = []
    if depth not in COLOR[color][2]:
        problems.append(f"bit depth {depth} isn't allowed for {COLOR[color][0]} (allowed: "
                        f"{', '.join(map(str, COLOR[color][2]))})")
    if lace not in (0, 1):
        problems.append(f"interlace method {lace} isn't 0 or 1")
    if not w or not h:
        problems.append("the image has no pixels (width or height 0)")
    return Layout(w, h, depth, color, lace, problems)


def check(lay: Layout, output: bytes) -> list[tuple[str, str, int | None]]:
    """(severity, message, output offset) for what a PNG reader objects to in
    the inflated data."""
    out = [("error", p, None) for p in lay.problems]
    need = lay.size
    if len(output) < need:
        out.append(("error", f"the image needs {need} bytes of data ({lay.describe()}); "
                    f"the stream makes {len(output)}", len(output)))
    elif len(output) > need:
        out.append(("odd", f"{nof(len(output) - need, 'byte')} past the end of the image "
                    f"({lay.describe()} needs {need}); readers ignore or warn", need))
    bad = [r for r in lay.rows(len(output)) if r.start < len(output) and output[r.start] > 4]
    for r in bad[:8]:
        out.append(("error", f"row {r.y}" + (f" (pass {r.pass_})" if r.pass_ else "")
                    + f": filter type {output[r.start]} (0-4 exist)", r.start))
    if len(bad) > 8:
        out.append(("error", f"... and {len(bad) - 8} more rows with a filter type over 4",
                    None))
    return out


# ---- the chunks: what readers stop at -----------------------------------------------------
#
# T10.10: a second IHDR, a palette image with no PLTE, an index past the
# palette were no problem at all. Measured 2026-12-04 with ImageMagick 7.1.2
# (libpng: its words are quoted) and Pillow 12.1.1 (the other reader here).

_KNOWN_CRITICAL = (b"IHDR", b"PLTE", b"IDAT", b"IEND")


def _name(t: bytes) -> str:
    return t.decode("latin-1") if all(32 < x < 127 for x in t) else t.hex()


def chunk_at(chunks: list[dict], offset: int | None) -> int | None:
    """The index of the chunk whose data holds file byte `offset`."""
    if offset is None:
        return None
    return next((i for i, c in enumerate(chunks) if c["data"][0] <= offset < c["data"][1]),
                None)


def chunk_problems(chunks: list[dict], data: bytes, whole: bool = True,
                   ends: tuple[int | None, int | None] | None = None
                   ) -> list[tuple[str, str, str]]:
    """(severity, message, address) for the chunk rules PNG readers hold a
    file to: IHDR first and once, the IDATs together, PLTE where a palette
    image needs it, tRNS it can use, IEND last, chunk types readers accept,
    APNG's fcTL and fdAT before the image data. `chunks` is
    containers.png_chunks(); `whole` is False for a file that's cut (it has
    no IEND because of the cut); `ends` the file offsets of the bytes that
    hold the image's last bit and the zlib stream's last byte, where known
    (a chunk after them between IDATs is no reader's problem: E2.12)."""
    out: list[tuple[str, str, str]] = []
    if not chunks:
        return out
    types = [c["type"] for c in chunks]

    def body(c: dict) -> bytes:
        return data[c["data"][0]:c["data"][1]]

    ihdrs = [c for c in chunks if c["type"] == b"IHDR"]
    first = chunks[0]
    if not ihdrs:
        out.append(("error", "no IHDR: readers can't open the file (libpng stops, "
                    "\"missing IHDR\"; Pillow can't identify it)", first["name"]))
    elif first["type"] != b"IHDR":
        t = _name(first["type"])
        out.append(("error", f"{t} comes before IHDR: libpng stops (\"{t}: missing IHDR\"); "
                    "Pillow reads on", first["name"]))
    idats = [i for i, t in enumerate(types) if t == b"IDAT"]
    first_idat = idats[0] if idats else len(chunks)
    for c in ihdrs[1:]:
        said = ""
        if chunks.index(c) < first_idat and len(body(c)) == 13:
            w, h, depth, color, _c, _f, lace = struct.unpack(">IIBBBBB", body(c))
            if color in COLOR:
                said = f" ({Layout(w, h, depth, color, lace, []).describe()})"
        out.append(("error", f"a second IHDR: libpng stops (\"IHDR: out of place\"); Pillow "
                    f"lays the image out by the last IHDR before the IDATs{said}; irriflate's "
                    "checks and preview use the first", c["name"]))
    gap_i = next((i for i in range(first_idat, idats[-1]) if types[i] != b"IDAT"),
                 None) if idats else None
    if gap_i is not None:
        gap, t = chunks[gap_i], _name(chunks[gap_i]["type"])
        image_i, end_i = (chunk_at(chunks, e) for e in (ends or (None, None)))
        if end_i is not None and end_i < gap_i:
            # E2.12: the stream is whole before it (after IEND the note below says so).
            if gap["type"] != b"IEND":
                out.append(("odd", f"{t} after the IDATs that hold the whole zlib stream: "
                            "readers draw the image and skip the IDATs after it (libpng warns "
                            "\"Too many IDATs found\")", gap["name"]))
        elif image_i is not None and image_i < gap_i:
            out.append(("error", f"{t} between IDATs, after the image's last byte but before "
                        f"the zlib stream's end: Pillow draws the image; libpng reads on to the "
                        f"stream's end, meets the {t} and stops (\"Not enough image data\")",
                        gap["name"]))
        else:
            out.append(("error", f"{t} between IDATs: readers take the image from the IDATs "
                        "before it and stop there (libpng \"Not enough image data\", Pillow "
                        "\"image file is truncated\")", gap["name"]))
    out += _apng_problems(chunks[:first_idat], body(ihdrs[0]) if ihdrs else b"", body)
    if b"IEND" in types:
        k = types.index(b"IEND")
        if chunks[k]["data"][1] > chunks[k]["data"][0]:
            out.append(("odd", "IEND has data: libpng warns (\"IEND: invalid\") and ignores "
                        "it", chunks[k]["name"]))
        if k + 1 < len(chunks):
            rest = ", ".join(_name(t) for t in types[k + 1:])
            out.append(("note", f"{nof(len(chunks) - k - 1, 'chunk')} after IEND ({rest}): "
                        "readers stop at IEND", chunks[k + 1]["name"]))
    elif whole:
        out.append(("error", "no IEND: libpng stops at the end of the file (\"insufficient "
                    "image data in file\"); Pillow draws it", chunks[-1]["name"]))

    head = body(ihdrs[0]) if ihdrs else b""
    color = head[9] if len(head) == 13 else None
    pltes = [c for c in chunks if c["type"] == b"PLTE"]
    for c in pltes:
        n = len(body(c))
        if n == 0 or n % 3 or n > 768:
            out.append(("error", f"PLTE has {nof(n, 'byte')}: it's 1 to 256 RGB triples; "
                        "libpng stops (\"PLTE: invalid\")", c["name"]))
    for c in pltes[1:]:
        out.append(("error", "a second PLTE: libpng stops (\"PLTE: duplicate\"); Pillow "
                    "reads on", c["name"]))
    plte_before = next((c for c in chunks[:first_idat] if c["type"] == b"PLTE"), None)
    if color == 3 and plte_before is None:
        out.append(("error", "no PLTE before the IDATs, and a palette image needs one: "
                    "libpng stops (\"Missing PLTE before IDAT\"); Pillow draws every pixel "
                    "black", "png.ihdr.color"))
    elif color in (0, 4) and pltes:
        out.append(("odd", "a PLTE in a grey image: libpng ignores it (\"PLTE: ignored in "
                    "grayscale PNG\")", pltes[0]["name"]))
    trns = next((c for c in chunks if c["type"] == b"tRNS"), None)
    if trns is not None and color == 3:
        if plte_before is None or chunks.index(trns) < chunks.index(plte_before):
            out.append(("odd", "tRNS before PLTE: libpng ignores it (\"tRNS: out of "
                        "place\"), so nothing is transparent to it; Pillow uses it",
                        trns["name"]))
        elif len(body(trns)) > len(body(plte_before)) // 3:
            out.append(("odd", f"tRNS has {len(body(trns))} entries and PLTE "
                        f"{nof(len(body(plte_before)) // 3, 'colour')}: libpng ignores it "
                        "(\"tRNS: invalid\"), so nothing is transparent to it; Pillow uses it",
                        trns["name"]))
    for c in chunks:
        t = c["type"]
        if len(t) != 4:                         # cut inside its type: the cut says so
            continue
        if not all(65 <= x <= 90 or 97 <= x <= 122 for x in t):
            out.append(("error", f"chunk type {_name(t)} isn't 4 letters: libpng stops "
                        "(\"bad header (invalid type)\")", c["name"]))
        elif 97 <= t[2] <= 122:
            out.append(("error", f"{_name(t)}: its third letter is lower case (the reserved "
                        "bit): libpng stops (\"bad header (invalid type)\"); Pillow reads on",
                        c["name"]))
        elif 65 <= t[0] <= 90 and t not in _KNOWN_CRITICAL:
            out.append(("error", f"{_name(t)} is a critical chunk (upper case first letter) "
                        "no reader knows: libpng stops (\"unhandled critical chunk\"); Pillow "
                        "skips it", c["name"]))
    return out


_RUST_PNG = "Rust's png crate (Chrome, GdkPixbuf) refuses the file"


def _apng_problems(before: list[dict], ihdr: bytes, body) -> list[tuple[str, str, str]]:
    """APNG's fcTL and fdAT before the image data (E2.11). libpng here has no
    APNG support and skips them; Pillow reads them as its APNG reader does:
    sequence numbers from 0, a frame inside the canvas, and an fdAT is image
    data, so an fdAT before the IDATs is where Pillow's image comes from."""
    out: list[tuple[str, str, str]] = []
    size = struct.unpack(">II", ihdr[:8]) if len(ihdr) >= 8 else None
    seq, frame = None, None
    for c in before:
        t, b = c["type"], body(c)
        if t == b"fcTL":
            want = 0 if seq is None else seq + 1
            if len(b) < 26:
                out.append(("error", f"fcTL has {nof(len(b), 'byte')}, and a frame control is "
                            "26: Pillow stops (\"APNG contains truncated fcTL chunk\"); libpng "
                            "skips it", c["name"]))
                return out
            s, fw, fh, fx, fy = struct.unpack(">IIIII", b[:20])
            if s != want:
                out.append(("error", f"fcTL's sequence number is {s}, and Pillow wants {want}: "
                            "Pillow can't identify the file (\"APNG contains frame sequence "
                            "errors\"); libpng skips it", c["name"]))
                return out
            if size and (fx + fw > size[0] or fy + fh > size[1]):
                out.append(("error", f"fcTL's frame, {fw}x{fh} at {fx},{fy}, runs past the "
                            f"{size[0]}x{size[1]} image: Pillow stops (\"APNG contains invalid "
                            f"frames\"); libpng skips it; {_RUST_PNG}", c["name"]))
                return out
            seq, frame = s, (c, fw, fh, fx, fy)
        elif t == b"fdAT":
            if len(b) < 4 or seq is None or int.from_bytes(b[:4], "big") != seq + 1:
                why = ("no fcTL before it" if seq is None else
                       f"its sequence number isn't {seq + 1}")
                out.append(("error", f"fdAT before the IDATs, and {why}: Pillow can't identify "
                            "the file (\"APNG contains frame sequence errors\"); libpng skips "
                            f"it; {_RUST_PNG}", c["name"]))
                return out
            out.append(("error", "fdAT before the IDATs: Pillow takes its data (after the "
                        "4-byte sequence number) as the image's zlib stream, an APNG frame, "
                        "and never reads the IDATs; libpng has no APNG here and skips it, so "
                        "ImageMagick, netpbm and Firefox draw the IDATs; "
                        f"{_RUST_PNG} (\"Unexpected restart of fdAT chunk sequence\")",
                        c["name"]))
            break
    if frame is not None and size and frame[1:] != (size[0], size[1], 0, 0):
        c, fw, fh, fx, fy = frame
        out.append(("error", f"fcTL before the image data says the frame is {fw}x{fh} at "
                    f"{fx},{fy}, and the IHDR {size[0]}x{size[1]}: Pillow reads the image data "
                    f"as that frame, scanlines {fw} pixels wide (its filter bytes fall "
                    "elsewhere; the rest of the canvas stays black); libpng skips the fcTL; "
                    f"{_RUST_PNG} (\"Sub frame is out-of-bounds\")", c["name"]))
    return out


def pillow_source(data: bytes) -> tuple[str, bytes] | None:
    """Where Pillow's image data starts, when it isn't the IDATs: an fdAT
    before them that Pillow takes (E2.11). (chunk address, its zlib bytes:
    the fdAT's data after the sequence number, and the IDATs right after it
    if the frame needs more.)"""
    chunks = raw_chunks(data)
    first_idat = next((i for i, c in enumerate(chunks) if c["type"] == b"IDAT"), len(chunks))
    for p in _apng_problems(chunks[:first_idat], chunks[0]["body"] if chunks else b"",
                            lambda c: c["body"]):
        if p[1].startswith("fdAT before the IDATs: Pillow takes"):
            i = next(k for k, c in enumerate(chunks) if c["name"] == p[2])
            stream = chunks[i]["body"][4:]
            for c in chunks[i + 1:]:
                if c["type"] not in (b"IDAT", b"fdAT"):
                    break
                stream += c["body"][4:] if c["type"] == b"fdAT" else c["body"]
            return p[2], stream
    return None


def libpng_window(lay: "Layout", idats: list[bytes]) -> tuple[int, int, int] | None:
    """Where libpng stops on a zlib header whose window (CINFO) is smaller than
    a distance the data uses (E2.9): it opens zlib with the header's window and
    inflates a row at a time, reading each IDAT 8192 bytes at a time, so a
    match that reaches back past the row's start and past the window stops it
    ("invalid distance too far back"). Pillow opens zlib with a 32 KB window.
    Run with zlib itself, called as libpng calls it: (row index, output offset
    where that call started, window) or None if libpng reads it all."""
    import zlib
    stream = b"".join(idats)
    if len(stream) < 2 or stream[0] & 15 != 8 or stream[0] >> 4 >= 7:
        return None
    pieces = iter([d[k:k + 8192] for d in idats for k in range(0, len(d), 8192)])
    d = zlib.decompressobj(0)
    pending, pos = b"", 0
    for r, row in enumerate(lay.iter_rows()):
        need = row.end - row.start
        while need:
            if not pending:
                pending = next(pieces, None)
                if pending is None:
                    return None             # the data runs out: another problem says so
            try:
                got = d.decompress(pending, need)
            except zlib.error as e:
                return (r, pos, 1 << ((stream[0] >> 4) + 8)) if "too far back" in str(e) \
                    else None
            pending = d.unconsumed_tail
            pos += len(got)
            need -= len(got)
            if d.eof:
                return None
    return None


def palette_overflow(lay: "Layout", output: bytes, colours: int) -> tuple[int, tuple, int]:
    """Pixels whose palette index is past the PLTE's `colours`: (how many,
    the first (x, y), its index), read as decode() reads them. Every build
    runs it, so it's skipped where no index can be past the palette and
    for data over 64 KB (Python unfilters it)."""
    if colours >= 1 << lay.depth or len(output) > 1 << 16 or \
            lay.width * lay.height > MAX_PIXELS:
        # (H4.20: a width of 2^32-1 padded each row to 4 GB: the build hung.)
        return 0, None, 0
    count, first, idx = 0, None, 0
    at = 0
    for _p, x0, y0, dx, dy, w, h in lay.passes():
        n = lay.row_bytes(w)
        prev = bytes(n)
        for r in range(h):
            if at >= len(output):
                return count, first, idx
            raw = output[at + 1:at + 1 + n]
            raw = raw + bytes(n - len(raw))
            row = unfilter(output[at], raw, prev, lay.bpp)
            prev = row
            at += 1 + n
            if lay.depth == 8 and max(row, default=0) < colours:
                continue
            for i, smp in enumerate(_samples(lay, row, w)):
                if smp[0] >= colours:
                    if first is None:
                        first, idx = (x0 + i * dx, y0 + r * dy), smp[0]
                    count += 1
    return count, first, idx


def grey16_clipped(lay: "Layout", output: bytes) -> bytes | None:
    """A 16-bit grey image as Pillow draws it: each sample clipped to 0..255
    (its I;16 to RGBA), where libpng scales it (T10.11: one file, two
    pictures). RGBA bytes, or None if the data doesn't cover the image."""
    if lay.color != 0 or lay.depth != 16 or len(output) < lay.size:
        return None
    grey = [[0] * lay.width for _ in range(lay.height)]
    at = 0
    for _p, x0, y0, dx, dy, w, h in lay.passes():
        n = lay.row_bytes(w)
        prev = bytes(n)
        for r in range(h):
            row = unfilter(output[at], output[at + 1:at + 1 + n], prev, lay.bpp)
            prev = row
            for i in range(w):
                grey[y0 + r * dy][x0 + i * dx] = min(255, int.from_bytes(row[2 * i:2 * i + 2],
                                                                         "big"))
            at += 1 + n
    return b"".join(bytes((c, c, c, 255)) for line in grey for c in line)

# ---- decoding: what a reader would draw ---------------------------------------------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def unfilter(ftype: int, row: bytes, prev: bytes, bpp: int) -> bytes:
    """Undo one scanline's filter. A filter type over 4 is left as is (None):
    there's nothing a reader could do with it but stop."""
    out = bytearray(row)
    n = len(out)
    if ftype == 1:
        for i in range(bpp, n):
            out[i] = (out[i] + out[i - bpp]) & 0xFF
    elif ftype == 2:
        for i in range(n):
            out[i] = (out[i] + prev[i]) & 0xFF
    elif ftype == 3:
        for i in range(n):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (out[i] + ((left + prev[i]) >> 1)) & 0xFF
    elif ftype == 4:
        for i in range(n):
            left = out[i - bpp] if i >= bpp else 0
            up_left = prev[i - bpp] if i >= bpp else 0
            out[i] = (out[i] + _paeth(left, prev[i], up_left)) & 0xFF
    return bytes(out)


def raw_chunks(data: bytes) -> list[dict]:
    """A PNG file's chunks the way a reader walks them, lengths as written:
    name ("the fdAT at byte 41"), type, body, data [start, end)."""
    out, i = [], 8
    while i + 8 <= len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        t = data[i + 4:i + 8]
        out.append({"name": f"the {_name(t)} at byte {i}", "type": t,
                    "body": data[i + 8:i + 8 + n], "data": [i + 8, min(i + 8 + n, len(data))]})
        i += 12 + n
    return out


def png_chunk_data(data: bytes, ctype: bytes) -> bytes | None:
    """The first chunk of this type's data, the way a reader finds it."""
    i = 8
    while i + 8 <= len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        if data[i + 4:i + 8] == ctype:
            return data[i + 8:i + 8 + n]
        i += 12 + n
    return None


@dataclass
class Picture:
    """What a reader would draw: RGBA per pixel, None where the data ran out."""
    width: int
    height: int
    pixels: list[list[tuple[int, int, int, int] | None]]
    bad_rows: set[tuple[int, int]]          # (pass, y) of rows with a filter type over 4
    note: str = ""
    unfiltered: bytes = b""                 # the output with each row unfiltered


MAX_PIXELS = 4096 * 4096


def _samples(lay: Layout, raw: bytes, width: int) -> list[list[int]]:
    """Per pixel, its samples, scaled to 8 bits (palette indexes stay indexes)."""
    d = lay.depth
    ch = lay.channels
    out = []
    if d >= 8:
        step = d // 8
        for x in range(width):
            px = []
            for c in range(ch):
                at = (x * ch + c) * step
                px.append(raw[at] if at < len(raw) else 0)     # high byte of 16-bit
            out.append(px)
        return out
    per = 8 // d
    mask = (1 << d) - 1
    scale = 255 // mask
    for x in range(width):
        byte = raw[x // per] if x // per < len(raw) else 0
        v = (byte >> (8 - d - (x % per) * d)) & mask
        out.append([v if lay.color == 3 else v * scale])
    return out


def decode(lay: Layout, output: bytes, data: bytes) -> Picture:
    """Unfilter and de-interlace the inflated data into RGBA, as far as it goes.
    `data` is the built PNG, for PLTE and tRNS."""
    if lay.width * lay.height > MAX_PIXELS:
        return Picture(0, 0, [], set(), f"{lay.width}x{lay.height} is too big to preview")
    plte = png_chunk_data(data, b"PLTE") or b""
    trns = png_chunk_data(data, b"tRNS") or b""
    # Grey and RGB: tRNS is one sample value (2 bytes a channel) that's
    # transparent, compared at the image's own depth, 16-bit too (T10.22:
    # RGB and 16-bit grey kept their key colour opaque). A tRNS of another
    # size is one libpng ignores ("tRNS: invalid").
    key = None
    if lay.color in (0, 2) and len(trns) == 2 * lay.channels:
        key = tuple(int.from_bytes(trns[2 * c:2 * c + 2], "big") for c in range(lay.channels))
    pixels: list[list] = [[None] * lay.width for _ in range(lay.height)]
    bad: set = set()
    unf = bytearray(output)
    at = 0
    for p, x0, y0, dx, dy, w, h in lay.passes():
        n = lay.row_bytes(w)
        prev = bytes(n)
        for r in range(h):
            if at >= len(output):
                break
            ftype = output[at]
            raw = output[at + 1:at + 1 + n]
            if len(raw) < n:                  # the data runs out mid-row
                raw = raw + bytes(n - len(raw))
                short = len(output) - at - 1
            else:
                short = None
            if ftype > 4:
                bad.add((p, y0 + r * dy))
            row = unfilter(ftype, raw, prev, lay.bpp)
            prev = row
            unf[at + 1:at + 1 + n] = row[:max(0, len(output) - at - 1)]
            y = y0 + r * dy
            clear = _keyed(lay, row, w, key) if key is not None else None
            for i, s in enumerate(_samples(lay, row, w)):
                if short is not None and i * lay.bits_per_pixel // 8 >= short:
                    break
                px = _rgba(lay, s, plte, trns)
                if clear is not None and clear[i]:
                    px = px[:3] + (0,)
                pixels[y][x0 + i * dx] = px
            at += 1 + n
    return Picture(lay.width, lay.height, pixels, bad, unfiltered=bytes(unf))


def _keyed(lay: Layout, row: bytes, width: int, key: tuple) -> list[bool]:
    """Per pixel of an unfiltered row: is it tRNS's key colour? Samples at the
    image's depth (the 16-bit value, the 2-bit value), as libpng compares them."""
    d, ch = lay.depth, lay.channels
    out = []
    if d >= 8:
        step = d // 8
        for x in range(width):
            px = tuple(int.from_bytes(row[(x * ch + c) * step:(x * ch + c + 1) * step], "big")
                       for c in range(ch))
            out.append(px == key)
        return out
    per, mask = 8 // d, (1 << d) - 1
    for x in range(width):
        byte = row[x // per] if x // per < len(row) else 0
        out.append(((byte >> (8 - d - (x % per) * d)) & mask,) == key)
    return out


def _rgba(lay: Layout, s: list[int], plte: bytes, trns: bytes) -> tuple[int, int, int, int]:
    c = lay.color
    if c == 0:
        return (s[0], s[0], s[0], 255)          # tRNS: decode() keys it (_keyed)
    if c == 2:
        return (s[0], s[1], s[2], 255)
    if c == 3:
        i = s[0]
        if 3 * i + 3 > len(plte):
            return (255, 0, 255, 255)        # index past the palette: magenta, like a hole
        r, g, b = plte[3 * i:3 * i + 3]
        return (r, g, b, trns[i] if i < len(trns) else 255)
    if c == 4:
        return (s[0], s[0], s[0], s[1])
    return (s[0], s[1], s[2], s[3])


def raw_rows(lay: Layout, output: bytes) -> tuple[list[bytes], dict[str, int]]:
    """The image's rows of samples (unfiltered, de-interlaced, top to bottom)
    and the filter byte each scanline had, keyed like `filter ROW` lines
    ('y', or 'pass:y'). The data has to cover the whole image."""
    from ..derive.pngfilter import _pack, _pixels
    bits = lay.bits_per_pixel
    filters: dict[str, int] = {}
    at = 0
    if lay.interlace != 1:
        rows, prev = [], b""
        n = lay.row_bytes(lay.width)
        for y in range(lay.height):
            ftype, raw = output[at], output[at + 1:at + 1 + n]
            row = unfilter(ftype, raw, prev or bytes(n), lay.bpp)
            filters[str(y)] = ftype
            rows.append(row)
            prev = row
            at += 1 + n
        return rows, filters
    grid = [[0] * lay.width for _ in range(lay.height)]
    for p, x0, y0, dx, dy, w, h in lay.passes():
        n = lay.row_bytes(w)
        prev = bytes(n)
        for r in range(h):
            ftype, raw = output[at], output[at + 1:at + 1 + n]
            row = unfilter(ftype, raw, prev, lay.bpp)
            filters[f"{p}:{y0 + r * dy}"] = ftype
            for i, v in enumerate(_pixels(row, w, bits)):
                grid[y0 + r * dy][x0 + i * dx] = v
            prev = row
            at += 1 + n
    return [_pack(g, bits) for g in grid], filters
