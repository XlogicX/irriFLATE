"""PNG chunks: chunk statements, split IDAT, disassembling any PNG, the chunk commands."""
import struct
import zlib
from pathlib import Path

import pytest

from irriflate.disasm import disassemble
from irriflate.fileformat import unwrap
from irriflate.project import ParseError, build, parse
from irriflate.project.constraints import fields_in_file_byte
from irriflate.project.containers import png_chunks, zlib_offset
from irriflate.project.edit import EditError, apply, fields

GOLDEN = Path(__file__).parent / "golden" / "legacy"
PNG = (GOLDEN / "png.irr").read_text()
HEAD = ("irriflate 3\ncontainer png\npng.ihdr.width 3\npng.ihdr.height 1\n"
        "png.ihdr.depth 8\npng.ihdr.color 2\n")
BODY = "\nblock stored final\n  data hex 00 ff0000 00ff00 0000ff\n"
PIXELS = bytes.fromhex("00ff000000ff000000ff")


def ed(text, *args):
    return apply(text, "t.irr", args[0], list(args[1:]))[0]


def read_png(data: bytes) -> list[tuple[bytes, bytes]]:
    """An independent reader: (type, data) per chunk, checking every CRC."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    i, out = 8, []
    while i < len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        t, body = data[i + 4:i + 8], data[i + 8:i + 8 + n]
        crc, = struct.unpack(">I", data[i + 8 + n:i + 12 + n])
        assert crc == zlib.crc32(t + body), t
        out.append((t, body))
        i += 12 + n
    assert i == len(data)
    return out


def idat_data(chunks) -> bytes:
    return b"".join(body for t, body in chunks if t == b"IDAT")


# ---- building ------------------------------------------------------------------------

def test_default_layout_is_unchanged():
    chunks = read_png(build(parse(PNG)).data)
    assert [t for t, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]


def test_chunks_go_where_written_and_the_rest_by_default():
    t = HEAD + 'chunk tEXt "a\\x00b"\nchunk gAMA hex 0000b18f\n' + BODY
    chunks = read_png(build(parse(t)).data)
    assert [c for c, _ in chunks] == [b"IHDR", b"tEXt", b"gAMA", b"IDAT", b"IEND"]
    assert chunks[1][1] == b"a\x00b"
    t = HEAD + 'idat\nchunk tEXt "after"\niend\nchunk zzZz\nihdr\n' + BODY
    assert [c for c, _ in read_png(build(parse(t)).data)] == \
        [b"IDAT", b"tEXt", b"IEND", b"zzZz", b"IHDR"]


def test_omit_and_any_type():
    t = HEAD + "ihdr omit\nchunk IHDR hex 00\niend omit\nchunk \"\\x00\\x01ab\"\n" + BODY
    chunks = read_png(build(parse(t)).data)
    assert [c for c, _ in chunks] == [b"IHDR", b"IDAT", b"\x00\x01ab"]
    assert chunks[0][1] == b"\x00"


def test_long_chunk_data_continues_on_indented_lines():
    t = HEAD + 'chunk tEXt "a"\n  data "b" hex 00\n  data "c"\n' + BODY
    assert read_png(build(parse(t)).data)[1] == (b"tEXt", b"ab\x00c")


@pytest.mark.parametrize("line, why", [
    ("chunk tEX", "4 bytes"),
    ("chunk", "usage"),
    ("ihdr\nihdr", "already placed"),
    ("iend please", "usage"),
    ("png.idat.split 5 2", "in order"),
])
def test_chunk_statements_refuse_what_they_cant_read(line, why):
    with pytest.raises(ParseError, match=why):
        parse(HEAD + line + "\n" + BODY)


def test_chunk_statements_are_png_only():
    with pytest.raises(ParseError, match="PNG chunk"):
        parse("irriflate 3\ncontainer gzip\nchunk tEXt\nblock fixed final\n  end\n")


@pytest.mark.parametrize("split, sizes", [
    ("png.idat.split 1 7 7", [1, 6, 0, 14]),
    ("png.idat.size 8", [8, 8, 5]),
    ("png.idat.split 0", [0, 21]),
    ("png.idat.split 999", [21, 0]),
])
def test_split_idat(split, sizes):
    b = build(parse(HEAD + split + "\n" + BODY))
    chunks = read_png(b.data)
    assert [len(body) for t, body in chunks if t == b"IDAT"] == sizes
    assert zlib.decompress(idat_data(chunks)) == PIXELS
    assert b.zlib_input == idat_data(chunks)
    # The stream maps to the right file bytes, whatever the chunk headers in it.
    assert bytes(b.data[b.file_offset(k)] for k in range(len(b.deflate))) == b.deflate
    assert all(b.stream_index(b.file_offset(k)) == k for k in range(len(b.deflate)))


def test_idat_lines_place_pieces_and_the_last_takes_the_rest():
    t = HEAD + "png.idat.size 5\nidat\nchunk tEXt \"x\"\nidat\n" + BODY
    names = [c["name"] for c in png_chunks(build(parse(t)).parts, build(parse(t)).data)]
    assert names == ["png.ihdr", "png.idat", "png.chunk[0]", "png.idat[1]", "png.idat[2]",
                     "png.idat[3]", "png.idat[4]", "png.iend"]
    assert zlib.decompress(idat_data(read_png(build(parse(t)).data))) == PIXELS


def test_a_field_cut_by_a_chunk_boundary_reads_whole():
    b = build(parse(HEAD + "png.idat.split 1\n" + BODY))       # between CMF and FLG
    rows = {r["address"]: r for r in fields(parse(HEAD + "png.idat.split 1\n" + BODY), b)}
    assert rows["trailer.adler"]["value"] == zlib.adler32(PIXELS)
    b = build(parse(HEAD + "png.idat.split 19\n" + BODY))      # inside the Adler-32
    rows = {r["address"]: r for r in fields(parse(HEAD + "png.idat.split 19\n" + BODY), b)}
    assert rows["trailer.adler"]["value"] == zlib.adler32(PIXELS)
    assert len(rows["trailer.adler"]["pieces"]) == 2


def test_hand_set_piece_fields_lie_and_say_so():
    t = HEAD + "png.idat.split 4\npng.idat[1].crc 0xdeadbeef\n" + BODY
    b = build(parse(t))
    assert [p.where for p in b.problems] == ["png.idat[1].crc"]
    assert "PNG readers check it" in b.problems[0].message
    # png.idat[0].x is png.idat.x
    assert "png.idat.crc" in parse(HEAD + "png.idat[0].crc 5\n" + BODY).fields


def test_every_stream_bit_of_a_split_png_has_its_field():
    b = build(parse(HEAD + "png.idat.split 1 3 3 9\n" + BODY))
    for k in range(len(b.deflate)):
        f = fields_in_file_byte(b, b.file_offset(k))
        assert f and all("bits" in x for x in f)
    hdr = fields_in_file_byte(b, b.file_offset(0) - 5)       # inside a chunk header
    assert hdr and all(x["address"].startswith("png.") for x in hdr)


def test_zlib_offset():
    b = build(parse(HEAD + "png.idat.split 1 7 7\n" + BODY))
    got = [zlib_offset(b.parts, b.data, i) for i in range(len(b.data))]
    assert [g for g in got if g is not None] == list(range(21))


# ---- disassembling ------------------------------------------------------------------

def make_png(chunks, tail=b""):
    out = b"\x89PNG\r\n\x1a\n"
    for t, body, *bad in chunks:
        crc = zlib.crc32(t + body) ^ (1 if bad else 0)
        out += struct.pack(">I", len(body)) + t + body + struct.pack(">I", crc)
    return out + tail


IHDR = (b"IHDR", struct.pack(">IIBBBBB", 3, 1, 8, 2, 0, 0, 0))
Z = zlib.compress(PIXELS)


@pytest.mark.parametrize("name, data", [
    ("plain", make_png([IHDR, (b"IDAT", Z), (b"IEND", b"")])),
    ("text before and after", make_png([IHDR, (b"tEXt", b"a\x00b"), (b"IDAT", Z),
                                        (b"tEXt", b"c\x00d"), (b"IEND", b"")])),
    ("many IDATs", make_png([IHDR] + [(b"IDAT", Z[i:i + 3]) for i in range(0, len(Z), 3)]
                            + [(b"IEND", b"")])),
    ("uneven IDATs", make_png([IHDR, (b"IDAT", Z[:1]), (b"IDAT", b""), (b"IDAT", Z[1:9]),
                               (b"IDAT", Z[9:]), (b"IEND", b"")])),
    ("IDATs apart", make_png([IHDR, (b"IDAT", Z[:4]), (b"tEXt", b"x"), (b"IDAT", Z[4:10]),
                              (b"IDAT", Z[10:]), (b"IEND", b"")])),
    ("bad crcs", make_png([(*IHDR, 1), (b"tEXt", b"x", 1), (b"IDAT", Z[:5]),
                           (b"IDAT", Z[5:], 1), (b"IEND", b"", 1)])),
    ("no IEND", make_png([IHDR, (b"IDAT", Z)])),
    ("no IHDR", make_png([(b"IDAT", Z), (b"IEND", b"")])),
    ("two IHDRs", make_png([IHDR, IHDR, (b"IDAT", Z), (b"IEND", b"")])),
    ("short IHDR", make_png([(b"IHDR", b"\x00\x01"), (b"IDAT", Z), (b"IEND", b"")])),
    ("after IEND", make_png([IHDR, (b"IDAT", Z), (b"IEND", b"")], b"trailing junk")),
    ("tail inside IDAT", make_png([IHDR, (b"IDAT", Z + b"xyz"), (b"IEND", b"")])),
    ("cut chunk", make_png([IHDR, (b"IDAT", Z), (b"IEND", b"")])[:-6]),
])
def test_disasm_rebuilds_any_png(name, data):
    text = disassemble(data)                # raises if it doesn't rebuild exactly
    assert build(parse(text)).data == data


def test_disasm_writes_little_for_an_ordinary_png():
    data = make_png([IHDR, (b"tEXt", b"Title\x00x"), (b"IDAT", Z[:6]), (b"IDAT", Z[6:12]),
                     (b"IDAT", Z[12:]), (b"IEND", b"")])
    assert len(Z) > 12
    text = disassemble(data)
    assert 'chunk tEXt "Title\\x00x"' in text
    assert "png.idat.size 6" in text
    assert not any(l.split()[0] in ("ihdr", "idat", "iend") for l in text.splitlines() if l.split())


def test_disasm_of_a_png_places_what_it_must():
    data = make_png([IHDR, (b"IDAT", Z[:4]), (b"tEXt", b"x"), (b"IDAT", Z[4:]),
                     (b"IEND", b"")])
    lines = disassemble(data).splitlines()
    i = lines.index("ihdr")
    assert lines[i:i + 5] == ["ihdr", "idat", 'chunk tEXt "x"', "idat", "iend"]


def test_unwrap_finds_the_stream_in_a_split_idat():
    data = make_png([IHDR, (b"IDAT", Z[:1]), (b"IDAT", Z[1:]), (b"IEND", b"")])
    u = unwrap(data)
    assert data[u.deflate_offset] == Z[2]


# ---- the chunk command ----------------------------------------------------------------

def test_chunk_commands_and_back_again():
    t = ed(PNG, "chunk", "add", "tEXt", '"Comment\\x00hi"')
    t = ed(t, "chunk", "add", "gAMA", "hex", "0000b18f", "before", "png.chunk[0]")
    assert [c for c, _ in read_png(build(parse(t)).data)] == \
        [b"IHDR", b"gAMA", b"tEXt", b"IDAT", b"IEND"]
    t = ed(t, "chunk", "move", "png.chunk[1]", "after", "png.idat")
    t = ed(t, "chunk", "delete", "png.iend")
    t = ed(t, "chunk", "split", "3")
    t = ed(t, "set", "png.chunk[0].data=hex 00010203", "png.chunk[1].type=zTXt")
    chunks = read_png(build(parse(t)).data)
    assert [c for c, _ in chunks] == [b"IHDR", b"gAMA", b"IDAT", b"IDAT", b"zTXt"]
    assert chunks[1][1] == bytes([0, 1, 2, 3])
    assert zlib.decompress(idat_data(chunks)) == PIXELS
    t = ed(t, "chunk", "restore", "png.iend")
    t = ed(t, "chunk", "move", "png.chunk[1]", "before", "png.idat")
    t = ed(t, "chunk", "delete", "png.chunk[0]")
    t = ed(t, "chunk", "delete", "png.chunk[0]")
    t = ed(t, "release", "png.idat.split")
    assert t == PNG


def test_split_adds_to_the_cuts_already_there():
    t = ed(HEAD + "png.idat.size 8\n" + BODY, "chunk", "split", "3")
    assert "png.idat.split 3 8 16" in t and "png.idat.size" not in t


def test_chunk_command_refusals():
    with pytest.raises(EditError, match="no png.chunk"):
        apply(PNG, "", "chunk", ["delete", "png.chunk[0]"])
    with pytest.raises(EditError, match="hold the stream"):
        apply(PNG, "", "chunk", ["delete", "png.idat"])
    with pytest.raises(EditError, match="isn't a chunk"):
        apply(PNG, "", "chunk", ["add", "tEXt", "before", "b0"])
    with pytest.raises(EditError, match="PNG's"):
        apply("irriflate 3\nblock fixed final\n  end\n", "", "chunk", ["add", "tEXt"])


# ---- TUI ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tui_add_a_chunk_and_split_the_idat():
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.filebytes import FileBytesScreen
    from irriflate.tui.modals import ChoiceModal, PromptModal
    from irriflate.tui.session import Session

    s = Session(PNG)
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.press("ctrl+f")
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("enter")                  # add
        await pilot.pause()
        await pilot.press("enter")                  # tEXt
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.screen.query_one(Input).value = '"Comment\\x00hello"'
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("down", "down", "enter")  # before IEND
        await pilot.pause()
        assert 'chunk tEXt "Comment\\x00hello"' in s.text
        screen = app.screen
        assert isinstance(screen, FileBytesScreen)
        idat = next(c for c in png_chunks(s.build.parts, s.build.data) if c["name"] == "png.idat")
        screen.hex.goto(idat["data"][0] + 5)
        await pilot.pause()
        await pilot.press("s")
        await pilot.pause()
        assert "png.idat.split 5" in s.text and s.state.zlib["ok"]
        await pilot.press("escape")
        await pilot.pause()
        from textual.widgets import Tree
        labels = [str(n.label) for n in app.query_one(Tree).root.children]
        assert any(l.startswith("chunks (5)") for l in labels)
