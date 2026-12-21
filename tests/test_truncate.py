"""Files cut short: file.truncate, and disassembling truncated gzip / zlib / PNG."""
import gzip
import zlib
from pathlib import Path

import pytest

from irriflate.disasm import disassemble
from irriflate.fileformat import FormatError
from irriflate.project import build, parse
from irriflate.project.constraints import fields_in_file_byte
from irriflate.project.image import decode, layout
from irriflate.project.edit import apply
from irriflate.verdict import zlib_verdict

PNGS = Path(__file__).parent / "golden" / "png"
TEXT = b"hello hello hello, a stream to cut into pieces at every byte. " * 3
GZ = ('irriflate 3\ncontainer gzip\nblock dynamic final\n'
      '  text "hello hello hello hello world, a longer text to have some bytes"\n')


# ---- file.truncate ----------------------------------------------------------------

def test_truncate_cuts_the_built_file_and_the_read_back_sees_the_cut():
    whole = build(parse(GZ))
    b = build(parse(GZ.replace("block", "file.truncate 30\nblock")))
    assert b.data == whole.data[:30]
    assert b.deflate == whole.deflate[:20]                      # 10 header bytes, then stream
    assert b.readback.status != "end" and b.readback.output == b""
    assert not zlib_verdict(31, b.zlib_input)["ok"]
    assert any(p.where == "file.truncate" and "cut at 30" in p.message for p in b.problems)
    for off in range(len(b.data)):
        assert fields_in_file_byte(b, off)


def test_truncate_past_the_end_cuts_nothing():
    b = build(parse(GZ.replace("block", "file.truncate 9999\nblock")))
    assert b.data == build(parse(GZ)).data
    assert any("nothing is cut" in p.message for p in b.problems)


def test_a_cut_png_reads_back_what_survives():
    data = (PNGS / "rgb8.png").read_bytes()
    t = disassemble(data).replace("zlib.cmf", "file.truncate 50\nzlib.cmf")
    b = build(parse(t))
    assert b.data == data[:50]
    pic = decode(layout(b.data), b.readback.output, b.data)
    flat = [p for row in pic.pixels for p in row]
    assert flat[0] is not None and flat[-1] is None             # the top survives, not the bottom


def test_set_and_release():
    t = apply(GZ, "", "set", ["file.truncate=25"])[0]
    assert "file.truncate 25" in t and len(build(parse(t)).data) == 25
    assert apply(t, "", "release", ["file.truncate"])[0].strip() == GZ.strip()


# ---- disassembling cut files ---------------------------------------------------------

def _cut_files():
    g = gzip.compress(TEXT)
    yield "gzip", g
    yield "gzip, every header field", build(parse(
        'irriflate 3\ncontainer gzip\ngzip.extra "xx"\ngzip.name "n"\ngzip.comment "c"\n'
        'gzip.hcrc 0\nblock fixed final\n  text "abc abc abc"\n')).data
    yield "zlib", zlib.compress(TEXT)
    yield "two members", gzip.compress(TEXT[:60]) + gzip.compress(TEXT[60:])
    for p in ("rgb8.png", "adam7_pal1.png"):
        yield p, (PNGS / p).read_bytes()
    rgb = disassemble((PNGS / "rgb8.png").read_bytes())
    yield "png, split IDATs", build(parse(rgb.replace("zlib.cmf",
                                                      "png.idat.size 7\nzlib.cmf"))).data


@pytest.mark.parametrize("name, data", list(_cut_files()), ids=[n for n, _ in _cut_files()])
def test_every_cut_rebuilds_exactly(name, data):
    cuts = 0
    for n in range(1, len(data)):
        text = disassemble(data[:n])            # raises unless it rebuilds data[:n] exactly
        cuts += f"file.truncate {n}" in text
    # Nearly every cut is a cut (not one that happens to end a whole member,
    # or leaves too little to be a PNG at all).
    assert cuts >= len(data) - 12, (name, cuts)


def test_a_partial_trailer_keeps_the_bytes_it_has():
    data = gzip.compress(TEXT)
    text = disassemble(data[:-2])                               # crc whole, isize 2 of 4
    crc = int.from_bytes(data[-8:-4], "little")
    assert f"trailer.crc 0x{crc:08x}" in text
    assert f"trailer.isize {int.from_bytes(data[-4:-2], 'little')}" in text


def test_what_isnt_a_cut_stays_as_it_was():
    # A whole PNG crafted without IEND: no cut, `iend omit`.
    t = disassemble((PNGS / "rgb8.png").read_bytes())
    no_iend = build(parse(t.replace("zlib.cmf", "iend omit\nzlib.cmf"))).data
    text = disassemble(no_iend)
    assert "iend omit" in text and "file.truncate" not in text
    # Junk after a gzip member that gzip wouldn't read as one: trailing bytes.
    data = gzip.compress(b"x") + b"\x1f\x8bnot a member"
    text = disassemble(data)
    assert "file.tail" in text and "\nmember" not in text


def test_a_zlib_stream_cut_inside_whole_idats_is_refused_with_why():
    t = disassemble((PNGS / "rgb8.png").read_bytes())
    b = build(parse(t))
    z = b.zlib_input[:-6]                                       # the stream, no Adler-32
    import struct
    chunk = lambda ty, body: struct.pack(">I", len(body)) + ty + body + \
        struct.pack(">I", zlib.crc32(ty + body))
    data = b.data[:33] + chunk(b"IDAT", z) + chunk(b"IEND", b"")
    with pytest.raises(FormatError, match="inside IDATs that are whole"):
        disassemble(data)


# ---- TUI ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tui_cut_the_file_at_a_byte_and_put_it_back():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.filebytes import FileBytesScreen
    from irriflate.tui.session import Session

    s = Session(GZ)
    full = len(s.build.data)
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+f")
        await pilot.pause()
        assert isinstance(app.screen, FileBytesScreen)
        app.screen.hex.goto(19)
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause()
        assert "file.truncate 20" in s.text and len(s.build.data) == 20
        assert "cut here" in str(app.screen.query_one("#file-head").render())
        await pilot.press("T")
        await pilot.pause()
        # The cut ends the stream: T asks, no cut or end it there (T9.1).
        from irriflate.tui.modals import ChoiceModal
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("enter")                       # the first: no cut
        await pilot.pause()
        assert "file.truncate" not in s.text and len(s.build.data) == full
