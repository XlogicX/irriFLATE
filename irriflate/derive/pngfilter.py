"""PNG filtering: an image's rows of pixels into the data the stream carries.

Each scanline is written as a filter-type byte and the row filtered by it
(RFC 2083 / the PNG spec, chapter 9). Interlaced images are split into the
seven Adam7 passes first, each pass its own little image.

How a row's filter is picked when nothing says:
- `auto` (the default) does what libpng does: None for a palette image or
  a bit depth under 8, otherwise the filter whose output has the smallest
  sum of absolute values (bytes read as signed), the lowest type on a tie.
- `best` is that heuristic for every row, whatever the image.
- none / sub / up / average / paeth: that one. A number over 4 is written as
  the filter byte and the row goes in unfiltered: a lie a reader stops at.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..project.image import ADAM7, COLOR, Layout, _paeth
from ..core.words import nof

NAMES = ("none", "sub", "up", "average", "paeth")


def filter_row(ftype: int, row: bytes, prev: bytes, bpp: int) -> bytes:
    out = bytearray(len(row))
    for i, v in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i] if i < len(prev) else 0
        c = prev[i - bpp] if i >= bpp and i - bpp < len(prev) else 0
        if ftype == 1:
            pred = a
        elif ftype == 2:
            pred = b
        elif ftype == 3:
            pred = (a + b) >> 1
        elif ftype == 4:
            pred = _paeth(a, b, c)
        else:
            pred = 0
        out[i] = (v - pred) & 0xFF
    return bytes(out)


def _cost(data: bytes) -> int:
    return sum(v if v < 128 else 256 - v for v in data)


def best_filter(row: bytes, prev: bytes, bpp: int) -> int:
    return min(range(5), key=lambda f: (_cost(filter_row(f, row, prev, bpp)), f))


@dataclass
class RowOut:
    pass_: int          # 0, or the Adam7 pass
    y: int
    key: str            # "y" or "pass:y": what a `filter ROW ...` line names
    start: int          # offset of the filter byte in the image data
    ftype: int          # the filter byte written
    how: str            # 'auto', 'best', 'set' (a filter line for this row), 'all' (filter NAME)


def layout_from_fields(fields: dict) -> Layout:
    """The IHDR the project writes (hand-set fields or the defaults)."""
    from ..project.containers import IHDR_FIELDS
    v = {name: fields[f"png.ihdr.{name}"].value if f"png.ihdr.{name}" in fields else default
         for name, _w, default in IHDR_FIELDS}
    return Layout(v["width"], v["height"], v["depth"], v["color"], v["interlace"], [])


def _pixels(row: bytes, width: int, bits: int) -> list[int]:
    """A row's pixels, each as a `bits`-wide number."""
    n = int.from_bytes(row, "big") if row else 0
    total = len(row) * 8
    return [(n >> (total - bits * (i + 1))) & ((1 << bits) - 1) for i in range(width)]


def _pack(pixels: list[int], bits: int) -> bytes:
    if not pixels:
        return b""
    n = 0
    for p in pixels:
        n = (n << bits) | p
    total = len(pixels) * bits
    pad = (-total) % 8
    return (n << pad).to_bytes((total + pad) // 8, "big")


def image_data(spec, lay: Layout) -> tuple[bytes, list[RowOut], list[str]]:
    """(the filtered data, what each scanline got, notes about the input)."""
    notes = []
    if lay.color in COLOR:
        bits = lay.bits_per_pixel
    else:
        bits = max(1, lay.depth)
        notes.append(f"colour type {lay.color} isn't PNG's; filtering as {bits} bits a pixel")
    bpp = max(1, bits // 8)
    rows = [v.value for v in spec.rows]
    default = spec.default.value if spec.default is not None else "auto"
    plain = lay.color == 3 or lay.depth < 8

    passes: list[tuple[int, int, int, int, int, list[bytes]]] = []
    if lay.interlace == 1:
        need = (lay.width * bits + 7) // 8
        if any(len(r) != need for r in rows) or len(rows) != lay.height:
            notes.append(f"an interlaced image's rows have to be whole: {nof(lay.height, 'row')} of "
                         f"{nof(need, 'byte')}; short ones are padded with zeros, long ones cut")
        full = [(r + bytes(need))[:need] for r in rows[:lay.height]]
        full += [bytes(need)] * (lay.height - len(full))
        grid = [_pixels(r, lay.width, bits) for r in full]
        for p, (x0, y0, dx, dy) in enumerate(ADAM7, 1):
            ys = range(y0, lay.height, dy)
            xs = range(x0, lay.width, dx)
            if not len(ys) or not len(xs):
                continue
            prows = [_pack([grid[y][x] for x in xs], bits) for y in ys]
            passes.append((p, y0, dy, len(xs), len(ys), prows))
    else:
        passes.append((0, 0, 1, lay.width, len(rows), rows))

    out = bytearray()
    info: list[RowOut] = []
    for p, y0, dy, _w, _h, prows in passes:
        prev = b""
        for r, row in enumerate(prows):
            y = y0 + r * dy
            key = f"{p}:{y}" if p else str(y)
            if key in spec.filters:
                choice, how = spec.filters[key].value, "set"
            else:
                choice, how = default, "all" if spec.default is not None else "auto"
            if choice == "auto":
                choice = "none" if plain else "best"
            if choice == "best":
                ftype = best_filter(row, prev + bytes(max(0, len(row) - len(prev))), bpp)
                how = how if how != "all" else "best"
            elif isinstance(choice, str):
                ftype = NAMES.index(choice)
            else:
                ftype = choice
            info.append(RowOut(p, y, key, len(out), ftype, how))
            out.append(ftype)
            out += filter_row(ftype if ftype <= 4 else 0, row, prev, bpp)
            prev = row
    for off, v in sorted(spec.bytes.items()):
        if off < len(out):
            out[off] = v.value
        else:
            notes.append(f"byte {off} is past the end of the image data ({len(out)} bytes)")
    return bytes(out), info, notes
