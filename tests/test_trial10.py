"""Trial 10 (bug hunt approach 3, trials/TRACKER.md): PNG. A real icon opened
and made to frown in the preview, a tEXt chunk, a second IHDR, a split IDAT,
and a 16-bit grey PNG that Pillow draws as "ALIVE" and ImageMagick as "DEAD"
(Pillow clips 16-bit grey samples to 255, libpng scales them). Finding ids
are T10.n.

The trial used this machine's HighContrast face-smile.png; these tests make
their own PNGs with python zlib.
"""
import shutil
import struct
import zlib

import pytest
from textual.widgets import Input, Static, Tree

from irriflate import decoders
from irriflate.disasm import disassemble
from irriflate.project.assemble import build
from irriflate.project.edit import apply
from irriflate.project.image import (Layout, chunk_problems, decode, layout, pixel_hint,
                                     stored_words)
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import ChoiceModal, PromptModal
from irriflate.tui.panes import ImageFilterRef, ProblemRef, StructurePane
from irriflate.tui.preview import PreviewView
from irriflate.tui.session import Session


def chunk(t: bytes, d: bytes) -> bytes:
    return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))


SIG = b"\x89PNG\r\n\x1a\n"


def ihdr(w: int, h: int, depth: int, color: int, lace: int = 0) -> bytes:
    return chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, lace))


def png(w, h, depth, color, rows, *extra, lace=0) -> bytes:
    """A PNG of these rows (filter None), extra chunks before the IDAT."""
    raw = b"".join(b"\x00" + r for r in rows)
    return SIG + ihdr(w, h, depth, color, lace) + b"".join(extra) + \
        chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


# A palette icon like the trial's: 6x4, four colours, the first see-through.
PLTE = chunk(b"PLTE", bytes([0, 0, 0, 255, 255, 255, 0x84, 0x84, 0x84, 0xc7, 0xc7, 0xc7]))
TRNS = chunk(b"tRNS", b"\x00")
ICON_ROWS = [bytes([0, 1, 1, 1, 1, 0]), bytes([1, 3, 2, 2, 3, 1]),
             bytes([1, 2, 3, 3, 2, 1]), bytes([0, 1, 1, 1, 1, 0])]
ICON = png(6, 4, 8, 3, ICON_ROWS, PLTE, TRNS)


def g16(*v: int) -> bytes:
    return b"".join(struct.pack(">H", x) for x in v)


# Schrödinger's PNG, small: background 0x00ff (Pillow white, ImageMagick
# black), 0x0000 seen only on Pillow's white, 0xffff only on ImageMagick's black.
CAT_ROWS = [g16(0x00FF, 0x0000, 0x00FF), g16(0x00FF, 0xFFFF, 0x00FF)]
CAT = png(3, 2, 16, 0, CAT_ROWS)


def ed(text: str, command: str, *args: str) -> str:
    return apply(text, "t.irr", command, list(args))[0]


def said(text: str, command: str, *args: str) -> list[str]:
    return apply(text, "t.irr", command, list(args))[1]


def _b(text: str):
    return build(parse(text))


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


def _right(app) -> str:
    return str(app.query_one("#bits-body", Static).render())


def _status(app) -> str:
    return str(app.query_one("#status").render())


def _line_of(tree: Tree, test) -> int:
    line = 0
    while (node := tree.get_node_at_line(line)) is not None:
        if test(node):
            return line
        line += 1
    raise AssertionError("no such row")


def _image_decoders() -> set:
    p = decoders.plan("png")
    return {fn(ICON).name for fn in p.image}


# ---- T10.1: right chunk lengths and CRCs are derived after disassembly ---------------------

def test_t10_1_disassembly_leaves_right_chunk_lengths_and_crcs_derived():
    text = disassemble(ICON)
    for a in ("png.ihdr.length", "png.ihdr.crc", "png.idat.length", "png.idat.crc",
              "png.iend.length", "png.iend.crc"):
        assert f"\n{a} " not in text
    assert _b(text).data == ICON
    # A byte typed over a pixel: the IDAT's CRC and length follow it.
    b = _b(ed(text, "type", "8", "3"))
    assert not [p for p in b.problems if p.severity == "error"]
    assert b.readback.output[8] == 3


def test_t10_1_a_wrong_crc_stays_set():
    bad = bytearray(ICON)
    at = bad.index(b"IDAT") + 4 + struct.unpack(">I", bad[bad.index(b"IDAT") - 4:
                                                          bad.index(b"IDAT")])[0]
    bad[at] ^= 1
    text = disassemble(bytes(bad))
    assert "\npng.idat.crc " in text and _b(text).data == bytes(bad)


@pytest.mark.asyncio
async def test_t10_1_a_lying_crc_says_f3_releases_it():
    text = ed(disassemble(ICON), "set", "png.idat.crc=1")
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: isinstance(n.data, ProblemRef)
                        and n.data.problem.where == "png.idat.crc")
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "f3 on this row releases png.idat.crc" in _right(app)
        await pilot.press("f3")
        await _settle(pilot)
        assert app.screen.query_one(Input).value == "png.idat.crc"


# ---- T10.2: a PNG opens with the right pane on the cursor -----------------------------------

@pytest.mark.asyncio
async def test_t10_2_a_png_opens_with_the_right_pane_on_out_0():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot, 5)
        assert _right(app).startswith("out 0 ")


# ---- T10.3: a row's 35 columns with the tree's scrollbar showing ----------------------------

@pytest.mark.asyncio
async def test_t10_3_rows_keep_their_35_columns_beside_the_scrollbar():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        assert tree.styles.scrollbar_size_vertical == 1
        # A depth-1 row starts at column 2 of the tree; 35 columns and the bar fit.
        assert tree.size.width >= 2 + 35 + 1


# ---- T10.4, T10.12: image as pixels -----------------------------------------------------------

def test_t10_4_image_as_pixels_says_its_filters_plainly():
    msg = said(disassemble(ICON), "image", "from-output")[0]
    assert "filter auto for every row" in msg and "set apart" not in msg


def test_t10_12_image_as_pixels_keeps_the_split_a_lie_and_flg():
    text = ed(disassemble(ICON), "set", "png.idat.split=2")
    text = ed(text, "set", "png.idat[1].crc=1234")
    text = ed(text, "set", "zlib.flg=0xda")
    after = ed(text, "image", "from-output")
    assert "png.idat.split 2" in after and "png.idat[1].crc 1234" in after
    assert "zlib.flg 0xda" in after
    b = _b(after)
    assert b.readback.output == _b(text).readback.output
    assert any("0x000004d2" in p.message for p in b.problems)


# ---- T10.5, T10.17: what a pixel holds ------------------------------------------------------

def test_t10_5_the_pixel_hint_fits_the_image():
    assert pixel_hint(Layout(4, 4, 8, 3, 0, []), 71) == \
        "a palette index in hex, 00..ff: the PLTE's 71 colours are 00..46"
    assert pixel_hint(Layout(4, 4, 16, 0, 0, [])) == \
        "2 bytes in hex, like 8080 (grey, 2 bytes each)"
    assert pixel_hint(Layout(4, 4, 8, 6, 0, [])) == \
        "4 bytes in hex, like ff8000c0 (red, green, blue, alpha)"
    assert pixel_hint(Layout(4, 4, 2, 0, 0, [])) == "a 2-bit grey value 0..3"


def test_t10_17_a_pixel_says_what_it_holds():
    lay = layout(CAT)
    pic = decode(lay, zlib.decompress(CAT[CAT.index(b"IDAT") + 4:]), CAT)
    assert stored_words(lay, lay.stored(pic.unfiltered, 0, 0)) == "00ff"
    assert stored_words(lay, lay.stored(pic.unfiltered, 1, 0)) == "0000"
    lay = layout(ICON)
    out = zlib.decompress(ICON[ICON.index(b"IDAT") + 4:])
    pic = decode(lay, out, ICON)
    assert stored_words(lay, lay.stored(pic.unfiltered, 1, 1)) == "index 3 (0x03)"


@pytest.mark.asyncio
async def test_t10_5_17_the_preview_and_the_prompt_say_the_index():
    s = Session(ed(disassemble(ICON), "image", "from-output"), None)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+e", "right", "down")
        await _settle(pilot)
        head = app.query_one(PreviewView).render_line(0).text
        assert "pixel 1,1 index 3 (0x03) = #c7c7c7ff" in head
        await pilot.press("e")
        await _settle(pilot)
        scr = app.screen
        assert isinstance(scr, PromptModal)
        assert scr.hint.startswith("a palette index in hex, 00..ff: the PLTE's 4 colours "
                                   "are 00..03; now 03 (index 3): #c7c7c7")


# ---- T10.6, T10.7: the preview's pixel is the tape's cursor ----------------------------------

@pytest.mark.asyncio
async def test_t10_6_moving_in_the_preview_moves_the_cursor_and_an_edit_keeps_it():
    s = Session(ed(disassemble(ICON), "image", "from-output"), None)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+e")
        await _settle(pilot)
        assert app.tape.cursor == 0                     # opening it doesn't move it
        await pilot.press("right", "right", "down")
        await _settle(pilot)
        at = layout(s.build.data).offset_of(2, 1)
        assert app.tape.cursor == at and f"out {at} " in _status(app)
        await pilot.press("e")
        await _settle(pilot)
        await pilot.press("ctrl+u", *"01", "enter")
        await _settle(pilot)
        assert _right(app).startswith(f"out {at} ")
        assert app.query_one(PreviewView).display
        await pilot.press("ctrl+e")                   # back to the tape: on the pixel
        await _settle(pilot)
        assert app.tape.cursor == at


@pytest.mark.asyncio
async def test_t10_7_esc_from_the_left_pane_goes_back_to_the_preview():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+e")
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)
        preview = app.query_one(PreviewView)
        assert preview.display and app.focused is preview
        await pilot.press("escape")                   # and from there, the tape
        await _settle(pilot)
        assert not preview.display


# ---- T10.8, T10.9, T10.18, T10.19: chunks in ctrl+f -----------------------------------------

async def _add_chunk_prompt(pilot, app, kind: str):
    await pilot.press("ctrl+f")
    await _settle(pilot)
    await pilot.press("c")
    await _settle(pilot)
    scr = app.screen
    assert isinstance(scr, ChoiceModal)
    scr.dismiss("add")
    await _settle(pilot)
    app.screen.dismiss(kind)
    await _settle(pilot)
    return app.screen


@pytest.mark.asyncio
async def test_t10_8_9_the_text_prompt_shows_its_nul_and_types_inside_the_quotes():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        scr = await _add_chunk_prompt(pilot, app, "tEXt")
        assert isinstance(scr, PromptModal)
        inp = scr.query_one(Input)
        assert inp.value == r'"Comment\x00"' and "\x00" not in inp.value + scr.hint
        assert inp.cursor_position == len(inp.value) - 1
        await pilot.press(*"hi", "enter")
        await _settle(pilot)
        place = app.screen
        assert isinstance(place, ChoiceModal)
        place.dismiss("before png.iend")
        await _settle(pilot)
        data = app.session.build.data
        assert chunk(b"tEXt", b"Comment\x00hi") in data
        # T10.19: the view is on the new chunk.
        hexv = app.screen.hex
        assert data[hexv.cursor + 4:hexv.cursor + 8] == b"tEXt"


@pytest.mark.asyncio
async def test_t10_9_an_ihdr_starts_as_the_files_and_typed_hex_isnt_lost():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        scr = await _add_chunk_prompt(pilot, app, "IHDR")
        assert scr.query_one(Input).value == "hex 00000006 00000004 08 03 00 00 00"
        assert scr.hint.startswith("13 bytes: width, height (4 each)")
        assert "Comment" not in scr.hint
    msg = None
    try:
        apply(disassemble(ICON), "t.irr", "chunk", ["add", "IHDR", "0000002a", "0000000d"])
    except Exception as e:                      # EditError
        msg = str(e)
    assert "hex needs hex before it, like hex 0000002a" in msg


@pytest.mark.asyncio
async def test_t10_18_a_split_says_file_bytes_and_keeps_the_cursor_on_its_byte():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+f")
        await _settle(pilot)
        scr = app.screen
        data = app.session.build.data
        first = data.index(b"IDAT") + 4 + 2           # the first DEFLATE byte
        scr.hex.goto(first)
        await _settle(pilot)
        await pilot.press("s")
        await _settle(pilot)
        now = app.session.build.data
        assert scr.hex.cursor == first + 12 and now[scr.hex.cursor] == data[first]
        assert f"split the IDAT at file byte {first}: that byte is now {first + 12}" in \
            str(scr.query_one("#file-hint").render())
    assert "zlib stream's byte 2" in said(disassemble(ICON), "chunk", "split", "2")[0]


def test_t10_10_an_ihdr_chunk_is_an_ihdr():
    assert said(disassemble(ICON), "chunk", "add", "IHDR", "hex", "00" * 13)[0].startswith(
        "added an IHDR chunk")


# ---- T10.10: what readers stop at, in the chunks ---------------------------------------------

I21 = ihdr(2, 1, 8, 0)
D21 = chunk(b"IDAT", zlib.compress(b"\x00\x10\x20"))
END = chunk(b"IEND", b"")
TXT = chunk(b"tEXt", b"Comment\x00hi")
P2 = chunk(b"PLTE", bytes([255, 255, 255, 0, 0, 0]))


@pytest.mark.parametrize("data, severity, start", [
    (SIG + TXT + I21 + D21 + END, "error", "tEXt comes before IHDR: libpng stops"),
    (SIG + I21 + ihdr(1, 2, 8, 0) + D21 + END, "error",
     "a second IHDR: libpng stops (\"IHDR: out of place\"); Pillow lays the image out by the "
     "last IHDR before the IDATs (1x2 grey 8-bit)"),
    (SIG + I21 + D21, "error", "no IEND: libpng stops"),
    (SIG + I21 + P2 + D21 + END, "odd", "a PLTE in a grey image"),
    (SIG + ihdr(2, 1, 8, 3) + P2 + P2 + chunk(b"IDAT", zlib.compress(b"\x00\x00\x01")) + END,
     "error", "a second PLTE"),
    (SIG + ihdr(2, 1, 8, 3) + chunk(b"IDAT", zlib.compress(b"\x00\x00\x01")) + END, "error",
     "no PLTE before the IDATs"),
    (SIG + ihdr(2, 1, 8, 3) + P2 + chunk(b"tRNS", b"\xff\x80\x40") +
     chunk(b"IDAT", zlib.compress(b"\x00\x00\x01")) + END, "odd", "tRNS has 3 entries"),
    (SIG + ihdr(2, 1, 8, 3) + chunk(b"PLTE", b"\xff\xff\xff\x00") +
     chunk(b"IDAT", zlib.compress(b"\x00\x00\x00")) + END, "error", "PLTE has 4 bytes"),
    (SIG + I21 + chunk(b"ABCD", b"x") + D21 + END, "error", "ABCD is a critical chunk"),
    (SIG + I21 + chunk(b"abcd", b"x") + D21 + END, "error",
     "abcd: its third letter is lower case"),
    (SIG + I21 + D21 + chunk(b"IEND", b"x"), "odd", "IEND has data"),
    (SIG + ihdr(2, 1, 8, 3) + P2 + chunk(b"IDAT", zlib.compress(b"\x00\x00\x05")) + END,
     "error", "1 pixel with an index past the PLTE's 2 colours (the first at 1,0: 5)"),
])
def test_t10_10_chunk_rules_readers_hold_a_file_to(data, severity, start):
    probs = _b(disassemble(data)).problems
    assert any(p.severity == severity and p.message.startswith(start) for p in probs), \
        [p.message for p in probs]


def test_t10_10_no_chunk_problems_on_real_pngs():
    from pathlib import Path
    for f in sorted(Path(__file__).parent.joinpath("golden", "png").glob("*.png")):
        data = f.read_bytes()
        assert not [p.message for p in _b(disassemble(data)).problems], f.name
    assert chunk_problems([], b"") == []


# ---- T10.11, T10.21: the matrix in pixels, and a decoder's picture ---------------------------

def _matrix(data: bytes) -> dict:
    b = _b(disassemble(data))
    img = decoders.image_reference(b.data, b.readback.output)
    return {r.name: r for r in decoders.run("png", b.data, b.zlib_input, b.readback.output,
                                            img)}


def test_t10_11_imagemagick_says_its_reason_without_paths():
    assert decoders._magick_words(
        "magick: IHDR: out of place `/tmp/magick-W_doiQ' @ error/png.c/MagickPNGError/1305.\n"
        ) == "IHDR: out of place"


@pytest.mark.skipif("Pillow" not in _image_decoders(), reason="Pillow isn't here")
def test_t10_11_pillow_differs_in_pixels_and_says_why():
    r = _matrix(CAT)["Pillow"]
    assert r.ok and r.same is False and r.size == (3, 2)
    # The 0x00ff background differs; 0x0000 is black and 0xffff white in both.
    assert r.words().startswith("differs in 4 of 6 pixels; the first at 0,0: Pillow "
                                "#ffffffff, irriflate #000000ff")
    assert "Pillow clips each 16-bit grey sample to 0..255" in r.words()
    second = SIG + ihdr(3, 1, 8, 0) + ihdr(1, 3, 8, 0) + \
        chunk(b"IDAT", zlib.compress(b"\x00\x01\x00\x02\x00\x03")) + END
    r = _matrix(second)["Pillow"]
    assert r.words() == "draws 1x3, irriflate 3x1 (another IHDR?)"


@pytest.mark.skipif("ImageMagick" not in _image_decoders(), reason="ImageMagick isn't here")
def test_t10_21_imagemagick_rounding_16_bit_is_the_same():
    rgb16 = png(2, 1, 16, 2, [g16(0x8100, 0x00FF, 0x7FFF, 1, 2, 3)])
    r = _matrix(rgb16)["ImageMagick"]
    assert r.same and r.rounded and "within 1" in r.words()
    assert _matrix(CAT)["ImageMagick"].same


@pytest.mark.asyncio
@pytest.mark.skipif("Pillow" not in _image_decoders(), reason="Pillow isn't here")
async def test_t10_11_enter_on_a_decoders_row_shows_its_picture():
    from irriflate.tui.matrix import MatrixScreen, PictureScreen, PictureView
    app = IrriflateApp(Session(disassemble(CAT), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+d")
        for _ in range(60):
            await pilot.pause(0.05)
            scr = app.screen
            if isinstance(scr, MatrixScreen) and scr.results:
                break
        names = [r.name for r in scr.results]
        assert names[scr.pick] == "Pillow"              # the one that differs
        await pilot.press("up")
        await _settle(pilot)
        await pilot.press("enter")                      # a stream decoder: no picture
        await _settle(pilot)
        assert "makes bytes, not a picture" in str(scr.query_one("#matrix-msg").render())
        await pilot.press("down", "enter")
        await _settle(pilot)
        pic = app.screen
        assert isinstance(pic, PictureScreen)
        view = pic.query_one(PictureView)
        assert view.picture.pixels[0][0] == (255, 255, 255, 255)
        assert "as Pillow draws it" in view.render_line(0).text
        assert "irriflate #000000ff" in view.render_line(1).text
        await pilot.press("n")
        await _settle(pilot)
        assert (view.px, view.py) == (2, 0)             # 1,0 is 0x0000: black in both
        await pilot.press("escape")
        await _settle(pilot)
        assert app.screen is scr


# ---- T10.13, T10.14: cut, end and merge in a block filled from the image ----------------------

def _pixels_project() -> str:
    return ed(disassemble(CAT), "image", "from-output")


def test_t10_13_cut_splits_the_image():
    text = _pixels_project()
    out = _b(text).readback.output
    cut = ed(text, "cut", "5")
    b = _b(cut)
    assert [(x.out_start, x.out_end) for x in b.blocks] == [(0, 5), (5, len(out))]
    assert b.readback.output == out
    assert _b(ed(cut, "merge", "b0")).data == _b(text).data


def test_t10_14_end_keeps_the_image_before_it():
    text = _pixels_project()
    out = _b(text).readback.output
    msg = said(text, "end", "5")[0]
    assert msg.endswith(f"the image's last {len(out) - 5} bytes aren't in the stream now")
    assert _b(ed(text, "end", "5")).readback.output == out[:5]


def test_t10_13_14_stored_blocks_take_image_bytes_too():
    text = ed(_pixels_project(), "kind", "b0", "stored")
    out = _b(text).readback.output
    cut = ed(text, "cut", "4")
    assert _b(cut).readback.output == out
    assert _b(ed(cut, "merge", "b0")).data == _b(text).data
    assert _b(ed(text, "end", "4")).readback.output == out[:4]


# ---- T10.15, T10.16, T10.20, T10.23: the left pane and the prompts ----------------------------

@pytest.mark.asyncio
async def test_t10_15_a_set_from_the_left_pane_leaves_its_highlight():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        tree.root.expand_all()
        await _settle(pilot)
        line = _line_of(tree, lambda n: getattr(n.data, "address", "") == "png.ihdr.width")
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot)
        await pilot.press("end", "backspace", "7", "enter")
        await _settle(pilot)
        assert app.session.project.fields["png.ihdr.width"].value == 7
        assert tree.cursor_node.data.address == "png.ihdr.width"
        await pilot.press("down")
        await _settle(pilot)
        assert tree.cursor_node.data.address == "png.ihdr.height"


@pytest.mark.asyncio
async def test_t10_16_20_enter_on_the_images_filter_row_picks_one():
    app = IrriflateApp(Session(ed(disassemble(ICON), "image", "from-output"), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: isinstance(n.data, ImageFilterRef))
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "enter: pick another" in _right(app)
        await pilot.press("enter")
        await _settle(pilot)
        scr = app.screen
        assert isinstance(scr, ChoiceModal)
        assert ("auto   what libpng would pick   (now)", "auto") in scr.choices
        scr.dismiss("paeth")
        await _settle(pilot)
        assert app.session.project.image.default.value == "paeth"


@pytest.mark.asyncio
async def test_t10_23_the_set_prompt_gives_png_examples():
    app = IrriflateApp(Session(disassemble(ICON), None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("f2")
        await _settle(pilot)
        assert app.screen.hint.startswith("png.ihdr.width=21")


# ---- T10.22: tRNS in the preview, as libpng reads it ------------------------------------------

@pytest.mark.parametrize("data, alpha", [
    (png(2, 1, 8, 2, [bytes([1, 2, 3, 4, 5, 6])], chunk(b"tRNS", g16(1, 2, 3))), [0, 255]),
    (png(3, 1, 16, 0, [g16(0x00FF, 0x01FF, 0xFFFF)], chunk(b"tRNS", g16(0x00FF))),
     [0, 255, 255]),
    (png(2, 1, 16, 2, [g16(1, 2, 3, 0x1234, 5, 6)], chunk(b"tRNS", g16(0x1234, 5, 6))),
     [255, 0]),
    (png(4, 1, 2, 0, [bytes([0b00011011])], chunk(b"tRNS", g16(2))), [255, 255, 0, 255]),
    (png(2, 1, 8, 0, [bytes([7, 8])], chunk(b"tRNS", b"\x00\x07\x00")), [255, 255]),
])
def test_t10_22_trns_keys_the_colour_at_the_images_depth(data, alpha):
    raw = zlib.decompress(data[data.index(b"IDAT") + 4:])
    pic = decode(layout(data), raw, data)
    assert [p[3] for row in pic.pixels for p in row] == alpha


@pytest.mark.skipif(not shutil.which("magick") and not shutil.which("convert"),
                    reason="ImageMagick isn't here")
def test_t10_22_trns_agrees_with_imagemagick():
    data = png(2, 1, 8, 2, [bytes([1, 2, 3, 4, 5, 6])], chunk(b"tRNS", g16(1, 2, 3)))
    assert _matrix(data)["ImageMagick"].same
