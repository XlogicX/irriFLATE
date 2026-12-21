"""PNG image layout: scanlines, Adam7, what each output byte is; the tape by scanline."""
import zlib
from pathlib import Path

import pytest

from irriflate.disasm import disassemble
from irriflate.fileformat import unwrap
from irriflate.project import build, parse
from irriflate.project.image import ADAM7, check, layout

PNGS = Path(__file__).parent / "golden" / "png"
HEAD = ("irriflate 3\ncontainer png\npng.ihdr.width 3\npng.ihdr.height 2\n"
        "png.ihdr.depth 8\npng.ihdr.color 2\n")


def inflated(path):
    data = path.read_bytes()
    return data, zlib.decompress(unwrap(data).zlib_input)


@pytest.mark.parametrize("name", sorted(p.name for p in PNGS.glob("*.png")))
def test_layout_matches_real_files(name):
    data, out = inflated(PNGS / name)
    lay = layout(data)
    assert lay.size == len(out)
    rows = lay.rows(len(out))
    assert rows[-1].end == len(out)
    assert all(a.end == b.start for a, b in zip(rows, rows[1:]))
    assert all(out[r.start] <= 4 for r in rows)
    assert check(lay, out) == []


def test_adam7_rows_cover_every_pixel_once():
    data, out = inflated(PNGS / "adam7_rgb16.png")
    lay = layout(data)
    seen = set()
    for r in lay.rows(len(out)):
        assert r.pass_ in range(1, 8)
        for i in range(r.width):
            x = lay.where(r, r.start + 1 + i * lay.bits_per_pixel // 8)["x"]
            assert (x, r.y) not in seen
            x0, y0, dx, dy = ADAM7[r.pass_ - 1]
            assert (x - x0) % dx == 0 and (r.y - y0) % dy == 0
            seen.add((x, r.y))
    assert seen == {(x, y) for x in range(5) for y in range(5)}


def test_where():
    lay = layout(build(parse(HEAD + "block stored final\n  data hex 00\n")).data)
    r = lay.rows(1000)[1]
    assert (r.y, r.start, r.nbytes) == (1, 10, 9)
    assert lay.where(r, 10) == {"what": "filter"}
    w = lay.where(r, 11 + 3 + 2)
    assert (w["x"], w["channel"]) == (1, "B")
    data, out = inflated(PNGS / "grey4.png")
    g = layout(data)
    w = g.where(g.rows(len(out))[0], 2)                  # second data byte: pixels 2..3
    assert (w["what"], w["x"], w["x_last"]) == ("pixels", 2, 3)


def problems(text):
    return [(p.severity, p.message) for p in build(parse(text)).problems if p.where == "png.image"]


def test_image_problems():
    good = HEAD + "block stored final\n  data hex 00 000000 000000 000000 00 000000 000000 000000\n"
    assert problems(good) == []
    short = problems(HEAD + "block stored final\n  data hex 00 000000\n")
    assert short[0][0] == "error" and "needs 20 bytes" in short[0][1]
    long_ = problems(good.replace("000000\n", "000000 ffff\n"))
    assert long_[0][0] == "odd" and "2 bytes past the end" in long_[0][1]
    bad = problems(good.replace("data hex 00", "data hex 07"))
    assert bad == [("error", "row 0: filter type 7 (0-4 exist)")]
    combo = problems(HEAD.replace("depth 8", "depth 4") + "block stored final\n  data hex 00\n")
    assert "bit depth 4 isn't allowed for RGB" in combo[0][1]


def test_a_problem_points_at_the_bits_that_made_the_byte():
    t = HEAD + ("block fixed final\n  literal hex 00 000000 000000 000000 05 000000 000000 000000\n"
                "  end\n")
    (p,) = [p for p in build(parse(t)).problems if p.where == "png.image"]
    b = build(parse(t))
    sym = next(s for s in b.readback.symbols if s.out_pos == 10)
    assert p.bit == sym.bit_start


def test_zlib_flevel_is_not_a_lie():
    for level in (1, 6, 9):
        data = zlib.compress(b"hello hello hello", level)
        assert build(parse(disassemble(data))).problems == []
    t = "irriflate 3\ncontainer zlib\nzlib.flg 0x9d\nblock fixed final\n  end\n"
    assert [p.where for p in build(parse(t)).problems] == ["zlib.flg"]


@pytest.mark.asyncio
async def test_tape_rows_are_scanlines():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session

    s = Session.open(str(PNGS / "adam7_rgb16.png"))
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        tape = app.tape
        assert [st for st in tape.starts if st >= 0] == [r.start for r in s.state.scanlines]
        r = s.state.scanlines[3]
        tape.goto(r.start)
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert f"{r.pass_}:y{r.y} filter" in status
        await pilot.press("right")
        await pilot.press("down")                  # same column, next scanline
        await pilot.pause()
        nxt = s.state.scanlines[4]
        assert tape.cursor == min(nxt.start + 1, nxt.end - 1)


# ---- decoding and the preview -------------------------------------------------------

import json
import random

from irriflate.project.image import decode, unfilter


def _filter(ftype, row, prev, bpp):
    """An encoder's filter, to check unfilter undoes it."""
    from irriflate.project.image import _paeth
    out = bytearray()
    for i, v in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        pred = [0, a, b, (a + b) >> 1, _paeth(a, b, c)][ftype]
        out.append((v - pred) & 0xFF)
    return bytes(out)


def test_unfilter_undoes_every_filter():
    rng = random.Random(3)
    for _ in range(200):
        bpp = rng.choice([1, 2, 3, 4, 6, 8])
        n = bpp * rng.randint(1, 9)
        row = bytes(rng.randrange(256) for _ in range(n))
        prev = bytes(rng.randrange(256) for _ in range(n))
        for ftype in range(5):
            assert unfilter(ftype, _filter(ftype, row, prev, bpp), prev, bpp) == row


@pytest.mark.parametrize("name", sorted(p.name for p in PNGS.glob("*.png")))
def test_decode_matches_pillow(name):
    want = json.loads((PNGS / "pillow_rgba.json").read_text())[name]
    data, out = inflated(PNGS / name)
    pic = decode(layout(data), out, data)
    assert [list(p) for row in pic.pixels for p in row] == want


def test_decode_what_a_reader_would_get_from_a_short_stream():
    data, out = inflated(PNGS / "rgb8.png")
    lay = layout(data)
    pic = decode(lay, out[:20], data)                   # row 0 whole, row 1 cut short
    assert all(p is not None for p in pic.pixels[0])
    assert pic.pixels[1][1] is not None and pic.pixels[1][2] is None
    assert all(p is None for p in pic.pixels[2])


@pytest.mark.asyncio
async def test_preview_toggle_and_go_to_a_pixels_bytes():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.preview import PreviewView
    from irriflate.tui.session import Session

    s = Session.open(str(PNGS / "rgb8.png"))
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 40)) as pilot:
        lay = s.state.image
        app.tape.goto(lay.offset_of(2, 1))
        await pilot.press("ctrl+e")
        await pilot.pause()
        pv = app.query_one(PreviewView)
        assert pv.display and not app.tape.display
        assert (pv.px, pv.py) == (2, 1)
        await pilot.press("right", "down", "enter")
        await pilot.pause()
        assert app.tape.display and app.tape.cursor == lay.offset_of(3, 2)
        await pilot.press("ctrl+e", "escape")
        await pilot.pause()
        assert app.tape.display and not pv.display


@pytest.mark.asyncio
async def test_preview_is_refused_for_what_isnt_a_png():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.preview import PreviewView
    from irriflate.tui.session import Session

    app = IrriflateApp(Session("irriflate 3\nblock fixed final\n  end\n"))
    async with app.run_test(size=(120, 30)) as pilot:
        # Not in the footer for anything but a PNG, and the key does nothing...
        assert "image preview" not in _footer(app)
        await pilot.press("ctrl+e")
        await pilot.pause()
        assert not app.query_one(PreviewView).display
        # ...and from the ctrl+k menu it says why.
        app.action_toggle_preview()
        await pilot.pause()
        assert "for PNG" in str(app.query_one("#status").render())


def _footer(app) -> str:
    return " ".join(b.description for _k, b, enabled, _t in
                    app.screen.active_bindings.values() if enabled and b.show)


@pytest.mark.asyncio
async def test_a_png_advertises_its_preview():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session

    app = IrriflateApp(Session.open(str(PNGS / "rgb8.png")))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert "image preview" in _footer(app)
        assert "^e shows the image" in str(app.query_one("#status").render())
