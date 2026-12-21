"""PNG images as pixels: filter derivation, the image group, its edits."""
import zlib
from pathlib import Path

import pytest

from irriflate.derive.pngfilter import best_filter, filter_row, image_data, layout_from_fields
from irriflate.disasm import disassemble
from irriflate.fileformat import unwrap
from irriflate.project import ParseError, build, parse
from irriflate.project.edit import EditError, apply
from irriflate.project.image import decode, layout, raw_rows
from irriflate.project.model import ImageSpec, Value

PNGS = Path(__file__).parent / "golden" / "png"
HEAD = ("irriflate 3\ncontainer png\npng.ihdr.width 3\npng.ihdr.height 2\n"
        "png.ihdr.depth 8\npng.ihdr.color 2\n\n")
IMAGE = "image\n  row ff0000 00ff00 0000ff\n  row ff0000 00ff00 0000fe\n"
RGB = HEAD + IMAGE + "\nblock dynamic final\n"


def ed(text, *args):
    return apply(text, "t.irr", args[0], list(args[1:]))[0]


def out(text):
    return build(parse(text)).readback.output


def pixels(text):
    b = build(parse(text))
    return [p for row in decode(layout(b.data), b.readback.output, b.data).pixels for p in row]


# ---- deriving ----------------------------------------------------------------------

def test_rows_become_filtered_scanlines():
    o = out(RGB)
    assert len(o) == 20 and o[0] <= 4 and o[10] <= 4
    assert pixels(RGB) == [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255),
                           (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 254, 255)]
    assert zlib.decompress(build(parse(RGB)).zlib_input) == o


@pytest.mark.parametrize("name, ftype", [("none", 0), ("sub", 1), ("up", 2), ("average", 3),
                                         ("paeth", 4)])
def test_a_named_filter_is_what_gets_written(name, ftype):
    t = RGB.replace("  row ff0000 00ff00 0000fe\n", f"  row ff0000 00ff00 0000fe\n  filter {name}\n")
    o = out(t)
    assert (o[0], o[10]) == (ftype, ftype)
    assert pixels(t) == pixels(RGB)


def test_auto_is_libpngs_rule():
    rows = [bytes([10, 20, 30, 40, 50, 60]), bytes([11, 21, 31, 41, 51, 61])]
    lay = layout_from_fields(parse(RGB.replace("width 3", "width 2")).fields)
    _d, info, _n = image_data(ImageSpec(0, 0, [Value(r, 0) for r in rows]), lay)
    assert [r.ftype for r in info] == [best_filter(rows[0], b"", 3),
                                       best_filter(rows[1], rows[0], 3)]
    assert all(r.how == "auto" for r in info)
    pal = parse(HEAD.replace("color 2", "color 3") + "image\n  row 000102\n"
                "block dynamic final\n")
    assert build(pal).image_rows[0].ftype == 0              # palette: always none


def test_best_is_the_smallest_sum():
    row, prev = bytes(range(0, 60, 5)), bytes(range(1, 61, 5))
    cost = lambda d: sum(v if v < 128 else 256 - v for v in d)
    f = best_filter(row, prev, 3)
    assert all(cost(filter_row(f, row, prev, 3)) <= cost(filter_row(g, row, prev, 3))
               for g in range(5))


def test_a_filter_number_over_4_is_written_as_a_lie():
    t = RGB.replace("  row ff0000 00ff00 0000fe\n", "  row ff0000 00ff00 0000fe\n  filter 1 9\n")
    o = out(t)
    assert o[10] == 9 and o[11:20] == bytes.fromhex("ff000000ff000000fe")
    assert any("filter type 9" in p.message for p in build(parse(t)).problems)


def test_a_hand_set_byte_wins():
    t = RGB.replace("  row ff0000 00ff00 0000fe\n", "  row ff0000 00ff00 0000fe\n  byte 1 0x41\n")
    assert out(t)[1] == 0x41 and out(t)[2:] == out(RGB)[2:]


@pytest.mark.parametrize("name", sorted(p.name for p in PNGS.glob("*.png")))
def test_real_files_refilter_to_the_same_bytes(name):
    data = (PNGS / name).read_bytes()
    lay = layout(data)
    o = zlib.decompress(unwrap(data).zlib_input)
    rows, found = raw_rows(lay, o)
    spec = ImageSpec(0, 0, [Value(r, 0) for r in rows], None,
                     {k: Value(v, 0) for k, v in found.items()})
    assert image_data(spec, lay)[0] == o


# ---- where the data goes ---------------------------------------------------------------

def test_image_in_several_blocks_and_stored():
    t = HEAD + IMAGE + "\nblock stored\n  image 7\nblock fixed\n  image 5\nblock dynamic final\n" \
        "  image\n"
    b = build(parse(t))
    assert b.readback.output == out(RGB)
    assert [(bb.out_start, bb.out_end) for bb in b.blocks] == [(0, 7), (7, 12), (12, 20)]
    assert [bb.image for bb in b.blocks] == [[(0, 7, 0)], [(7, 5, 7)], [(12, 8, 12)]]


def test_image_beside_hand_written_tokens():
    t = HEAD + IMAGE + '\nblock fixed final\n  image 10\n  literal "\\x00"\n  image\n'
    o = out(t)
    assert o[:10] == out(RGB)[:10] and o[10] == 0 and o[11:] == out(RGB)[10:]


def test_notes_when_the_image_doesnt_all_go_in():
    t = HEAD + IMAGE + '\nblock fixed final\n  image 4\n'
    assert any("take 4 of the image's 20" in p.message for p in build(parse(t)).problems)
    t = HEAD + IMAGE + '\nblock fixed final\n  literal "x"\n'
    assert any("isn't in any block" in p.message for p in build(parse(t)).problems)


@pytest.mark.parametrize("text, why", [
    (HEAD + "image\n  rows ff\nblock fixed final\n", "row BYTES"),
    (HEAD + "image\n  filter sideways\nblock fixed final\n", "filter type"),
    (HEAD + "image\n  filter a:b none\nblock fixed final\n", "PASS:ROW"),
    (HEAD + "image\nimage\nblock fixed final\n", "image already"),
    ("irriflate 3\nimage\nblock fixed final\n", "PNG's"),
    (HEAD + IMAGE + "block stored final\n  image\n  data hex 00\n", "image already"),
])
def test_parse_refusals(text, why):
    with pytest.raises(ParseError, match=why):
        parse(text)


# ---- edits ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(p.name for p in PNGS.glob("*.png")))
def test_from_output_keeps_the_image_and_derives_the_rest(name):
    data = (PNGS / name).read_bytes()
    t = disassemble(data)
    t2 = ed(t, "image", "from-output")
    b = build(parse(t2))
    assert b.readback.output == build(parse(t)).readback.output
    assert [p for p in b.problems if p.severity == "error"] == []
    # and a pixel edit shows up as that pixel and only that one
    lay = layout(b.data)
    v = "1" if lay.bits_per_pixel < 8 else "ab" * (lay.bits_per_pixel // 8)
    t3 = ed(t2, "set", f"image.pixel[1,1]={v}")
    before, after = pixels(t2), pixels(t3)
    changed = [i for i, (a, c) in enumerate(zip(before, after)) if a != c]
    assert changed in ([lay.width + 1], [])           # [] if it was that value already
    assert [p for p in build(parse(t3)).problems if p.severity == "error"] == []


def test_new_and_off():
    t = HEAD + "\nblock dynamic final\n  text \"anything\"\n"
    t = ed(t, "image", "new")
    assert out(t) == bytes(20) and "  image" in t
    t = ed(t, "set", "image.pixel[2,1]=010203")
    o = out(t)
    t_off = ed(t, "image", "off")
    assert "image" not in t_off.split("block")[1] and out(t_off) == o
    assert "\nimage\n" not in t_off


def test_filter_and_byte_edits_and_releases():
    t = ed(RGB, "set", "image.filter=up", "image.filter[1]=paeth", "image.byte[3]=0x99")
    assert "  filter up" in t and "  filter 1 paeth" in t and "  byte 3 0x99" in t
    o = out(t)
    assert (o[0], o[10], o[3]) == (2, 4, 0x99)
    t = ed(t, "release", "image.filter[1]", "image.byte[3]", "image.filter")
    assert t == RGB
    with pytest.raises(EditError, match="isn't set"):
        apply(RGB, "", "release", ["image.filter[1]"])


def test_typing_over_an_image_byte_hand_sets_it():
    t = ed(RGB, "type", "4", "0x41")
    assert "  byte 4 0x41" in t and out(t)[4] == 0x41
    t2 = ed(t, "type", "4", str(out(RGB)[4]))             # its derived value: no override
    assert t2 == RGB
    with pytest.raises(EditError, match="come from its rows"):
        apply(RGB, "", "delete", ["4"])
    with pytest.raises(EditError, match="come from its rows"):
        apply(RGB, "", "type", ["4", "65", "insert"])


def test_image_edits_need_an_image():
    with pytest.raises(EditError, match="no image yet"):
        apply(HEAD + "block fixed final\n  end\n", "", "set", ["image.filter=up"])
    with pytest.raises(EditError, match="make them agree"):
        apply(HEAD + "block fixed final\n  literal hex 00\n", "", "image", ["from-output"])


# ---- TUI ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tui_set_a_pixel_and_a_row_filter_from_the_preview():
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.modals import ChoiceModal, PromptModal
    from irriflate.tui.preview import PreviewView
    from irriflate.tui.session import Session

    s = Session(RGB)
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+e")
        await pilot.pause()
        await pilot.press("right", "down", "e")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = "123456"
        await pilot.press("enter")
        await pilot.pause()
        assert "row ff0000 123456 0000fe" in s.text
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("down", "down", "down", "down", "enter")    # paeth
        await pilot.pause()
        assert "  filter 1 paeth" in s.text
        assert app.query_one(PreviewView).display
