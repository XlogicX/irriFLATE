"""Trial 11 (bug hunt approach 3, trials/TRACKER.md): DeflateDefector's crafted
streams. Covert tables (an empty dynamic block whose codes spell a message,
the HOPE PoC's two tables), a boot sector whose key is in its match
distances, streams inside a PDF and a zip; the HOPE idea re-made from a new
project and by editing the original. Finding ids are T11.n.

The trial used DeflateDefector's testdata; these tests make their own
streams with irriflate, python zlib and zipfile.
"""
import io
import struct
import subprocess
import sys
import zipfile
import zlib

import pytest
from textual.widgets import Input, Static, Tree

from irriflate.disasm import disassemble
from irriflate.fileformat import find_streams, raw_reads_whole
from irriflate.project.assemble import build
from irriflate.project.containers import stream_bytes
from irriflate.project.edit import EditError, apply
from irriflate.project.parse import parse
from irriflate.tui.app import IrriflateApp
from irriflate.tui.modals import ChoiceModal
from irriflate.tui.panes import ProblemRef, StructurePane, table_about, table_use
from irriflate.tui.session import Session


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


# The trial's re-make, small: "This page ... blank." with a dynamic block
# whose table gives codes to literals its three bytes never use.
MESSAGE = b"Except for this part, obviously."
PRESENT = [s for s in range(256) if MESSAGE[s // 8] >> (7 - s % 8) & 1]


def _ranges(syms: list[int]) -> str:
    return ",".join(str(s) for s in syms)


COVER = ("irriflate 3\ncontainer raw\n\nblock fixed\n  literal \"This page intentionally "
         "left \"\n  end\nblock dynamic\n" + "".join(f"  litlen {s} ?\n" for s in PRESENT)
         + "  literal \"bla\"\n  end\nblock fixed final\n  literal \"nk.\\n\"\n  end\n")
COVERT = _b(COVER).data
DISASM = disassemble(COVERT)


def presence(lengths: list[int]) -> bytes:
    bits = "".join("1" if s < len(lengths) and lengths[s] else "0" for s in range(256))
    return bytes(int(bits[i:i + 8], 2) for i in range(0, 256, 8))


def test_the_remake_carries_the_message():
    assert zlib.decompress(COVERT, -15) == b"This page intentionally left blank.\n"
    assert presence(_b(COVER).blocks[1].litlen) == MESSAGE


# ---- T11.1: codes no token uses are counted ---------------------------------------------------

def test_t11_1_table_use_counts_the_unused_codes():
    bb = _b(DISASM).blocks[1]
    used, unused = table_use(bb, "litlen")
    assert used == [97, 98, 108, 256]
    assert len(unused) == len(PRESENT) - 3
    about = table_about(1, "litlen", "litlen: 121 codes, 117 unused", 121, 121, used, unused)
    assert "b1's tokens use 4 of them" in about and "The other 117" in about


@pytest.mark.asyncio
async def test_t11_1_the_row_and_f7_say_how_many_are_unused():
    app = IrriflateApp(Session(DISASM, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        # b1's rows are under its block row: open it
        line = _line_of(tree, lambda n: str(n.label).startswith("b1  dynamic"))
        tree.move_cursor_to_line(line)
        await pilot.press("right")
        await _settle(pilot)
        line = _line_of(tree, lambda n: str(n.label).startswith("litlen: "))
        assert str(tree.get_node_at_line(line).label) == "litlen: 121 codes, 117 unused"
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "codes no token here uses" in _right(app)
        await pilot.press("f7")
        await _settle(pilot)
        assert "117 codes no token in b1 uses" in str(app.screen.query_one(
            "#tables-budget", Static).render())


# ---- T11.2: an empty dynamic block isn't explained as a sync flush -----------------------------

@pytest.mark.asyncio
async def test_t11_2_an_empty_dynamic_block_says_what_it_is():
    text = ("irriflate 3\ncontainer raw\nblock dynamic final\n"
            + "".join(f"  litlen {s} ?\n" for s in PRESENT) + "  end\n")
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        tree.move_cursor_to_line(_line_of(tree, lambda n: str(n.label).startswith("b0  ")))
        await _settle(pilot)
        right = _right(app)
        assert "an empty dynamic block" in right and "sync flush" not in right
        assert "covert" in right


# ---- T11.3: right stored LEN / NLEN are left derived -----------------------------------------

STORED = b"\x00\x05\x00\xfa\xffFixed" + zlib.compress(b"HACKING", 9)[2:-4]


def test_t11_3_a_disassembled_stored_block_keeps_len_derived():
    text = disassemble(STORED)
    assert "  len " not in text and "  nlen " not in text
    grown = ed(text, "type", "0", "88", "insert")
    assert zlib.decompress(_b(grown).data, -15) == b"XFixedHACKING"
    assert not _b(grown).problems


def test_t11_3_a_lying_nlen_stays_set():
    lie = bytearray(STORED)
    lie[3:5] = b"\x34\x12"                            # NLEN 0x1234, not ~5
    text = disassemble(bytes(lie))
    assert "  nlen 4660" in text and "  len " not in text


# ---- T11.4: streams inside other files ---------------------------------------------------------

PAGE = b"<html><body><p>Nothing unusual here</p></body></html>"
ZSTREAM = zlib.compress(PAGE, 9)
PDF = (b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(ZSTREAM)).encode()
       + b" /Filter /FlateDecode >>\nstream\n" + ZSTREAM
       + b"\nendstream\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n")
AT = PDF.index(b"stream\n") + 7


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("readme.txt", b"read me " * 40)
        z.writestr("notes.txt", b"notes, notes " * 30)
    return buf.getvalue()


def test_t11_4_streams_are_found_inside_a_pdf_and_a_zip():
    assert not raw_reads_whole(PDF)
    [s] = find_streams(PDF)
    assert (s.offset, s.container, s.size, s.out) == (AT, "zlib", len(ZSTREAM), len(PAGE))
    assert s.label == "PDF object 1 0"
    zs = find_streams(_zip())
    assert [x.label for x in zs] == ["zip entry readme.txt", "zip entry notes.txt"]
    assert all(x.container == "raw" for x in zs)
    assert raw_reads_whole(zlib.compress(PAGE)[2:-4]) and not find_streams(b"plain text")


def test_t11_4_disassembly_at_an_offset_keeps_the_file_around_it():
    text = disassemble(PDF, at=AT)
    assert 'file.head "%PDF-1.4\\n1 0 obj' in text and "file.tail \"\\nendstream" in text
    b = _b(text)
    assert b.data == PDF and not b.problems
    assert stream_bytes(b.data, b.parts) == ZSTREAM    # what decoders get
    assert b.zlib_input == ZSTREAM


def test_t11_4_a_longer_stream_says_the_pdf_length_is_wrong_now():
    text = ed(disassemble(PDF, at=AT), "bytes", "6", "41*30", "insert")
    notes = [p.message for p in _b(text).problems]
    assert any(f"/Length {len(ZSTREAM)} (in file.head) isn't the stream's" in n
               for n in notes)


def test_t11_4_an_edited_zip_entry_says_its_crc_is_wrong_now():
    data = _zip()
    s = find_streams(data)[0]
    text = disassemble(data, at=s.offset)
    assert _b(text).data == data and not _b(text).problems
    b = _b(ed(text, "type", "0", "82"))
    assert any("the zip's local header (in file.head) says CRC-32" in p.message
               for p in b.problems)
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(io.BytesIO(b.data)).read("readme.txt")


def test_t11_4_the_cli_lists_the_streams(tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(PDF)
    r = subprocess.run([sys.executable, "-m", "irriflate", "disasm", str(f)],
                       capture_output=True, text=True)
    assert r.returncode == 1 and f"--at {AT}  PDF object 1 0: zlib" in r.stderr
    r = subprocess.run([sys.executable, "-m", "irriflate", "disasm", str(f), "--at", str(AT)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "file.head" in r.stdout


@pytest.mark.asyncio
async def test_t11_4_opening_a_pdf_asks_which_stream(tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(PDF)
    what, streams = Session.streams_in(str(f))
    assert what == "a PDF" and len(streams) == 1
    app = IrriflateApp(Session.open(str(f)))
    app._streams_at_start = (str(f), what, streams)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("enter")
        await _settle(pilot, 5)
        assert app.session.project.container == "zlib"
        assert app.session.build.data == PDF
        assert f"the zlib stream at byte {AT}" in _status(app)


# ---- T11.5: adding a list of symbols says it in words -----------------------------------------

def test_t11_5_a_symbol_list_is_said_in_words():
    text = ed(DISASM, "release", "b1.ops")
    msg = said(text, "set", f"b1.litlen[{_ranges(PRESENT)}]=?")
    assert msg == [f"b1: {len(PRESENT)} literal/length symbols ({min(PRESENT)}..{max(PRESENT)}) "
                   "set to ?: fill gave them 2-, 9- and 10-bit codes"]


# ---- T11.6: releasing hand-set ops takes what described them along ----------------------------

def test_t11_6_releasing_a_disassembled_blocks_ops_leaves_it_clean():
    text, msgs = apply(DISASM, "t.irr", "release", ["b1.ops"])
    assert msgs[0] == "released b1.ops"
    assert any(m.startswith("released b1.clc too:") for m in msgs)
    b = _b(text)
    assert not b.problems
    assert zlib.decompress(b.data, -15) == b"This page intentionally left blank.\n"


def test_t11_6_an_hlit_that_lied_about_the_old_ops_stays():
    lied = ed(DISASM, "set", "b1.hlit=260")
    text = ed(lied, "release", "b1.ops")
    assert "  hlit 260" in text


def test_t11_6_a_missing_clc_code_says_the_way_out():
    text = ed(ed(DISASM, "release", "b1.ops"), "set", "b1.clc[2]=0")
    msgs = [p.message for p in _b(text).problems if "needs code-length symbol" in p.message]
    assert msgs and "R derives it from the ops" in msgs[0]


# ---- T11.7: f3 on a problem at a block field acts on that field -------------------------------

def test_t11_7_a_clc_hclen_cuts_off_is_filed_under_hclen():
    text = ed(DISASM, "set", "b1.hclen=4")
    probs = [p for p in _b(text).problems if "isn't sent: hclen" in p.message]
    assert probs and all(p.where == "b1.hclen" for p in probs)


@pytest.mark.asyncio
async def test_t11_7_f3_on_a_block_field_problem_offers_that_field():
    text = ed(COVER, "set", "b1.hdist=1")       # the derived ops send 2
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+left")
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        line = _line_of(tree, lambda n: isinstance(n.data, ProblemRef)
                        and n.data.problem.where == "b1.hdist")
        tree.move_cursor_to_line(line)
        await _settle(pilot)
        assert "f3 on this row releases b1.hdist" in _right(app)
        await pilot.press("f3")
        await _settle(pilot)
        assert app.screen.query_one(Input).value == "b1.hdist"


# ---- T11.8: a token written over the bytes it makes --------------------------------------------

RUN = "irriflate 3\ncontainer raw\nblock fixed final\n  literal \"x\"\n  match 20 1\n  end\n"


def test_t11_8_a_match_over_a_match_splits_it():
    text, msgs = apply(RUN, "t.irr", "token", ["13", "8,1", "overwrite"])
    assert msgs == ["wrote 8,1 over 13..20: the same bytes, so the output didn't change"]
    assert "  match 12 1\n  match 8 1" in text
    assert _b(text).readback.output == b"x" * 21


def test_t11_8_overwrite_changes_what_it_makes_and_adds_past_the_end():
    text = ed(RUN, "token", "18", "literal \"abcde\"", "overwrite")
    assert _b(text).readback.output == b"x" * 18 + b"abcde"
    assert "2 bytes more at the end" in said(RUN, "token", "18", "literal \"abcde\"",
                                             "overwrite")[0]
    # without the word it still inserts, as the CLI always did
    assert _b(ed(RUN, "token", "13", "8,1")).readback.output == b"x" * 29


def test_t11_8_overwrite_runs_on_into_the_next_block():
    two = ("irriflate 3\ncontainer raw\nblock fixed\n  literal \"abcdef\"\n  end\n"
           "block fixed final\n  literal \"ghijkl\"\n  end\n")
    text = ed(two, "token", "4", "literal \"WXYZ\"", "overwrite")
    b = _b(text)
    assert b.readback.output == b"abcdWXYZijkl"
    assert [bb.out_end - bb.out_start for bb in b.blocks] == [8, 4]


@pytest.mark.asyncio
async def test_t11_8_ctrl_t_writes_over_with_ins_off():
    app = IrriflateApp(Session(RUN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        app.tape.goto(13)
        await _settle(pilot)
        await pilot.press("ctrl+t")
        await _settle(pilot)
        assert "write over the bytes from 13" in str(
            app.screen.query_one("#prompt-title", Static).render())
        app.screen.query_one(Input).value = "8,1"
        await pilot.press("enter")
        await _settle(pilot)
        assert app.session.build.readback.output == b"x" * 21
        assert "the output didn't change" in _status(app)
        assert app.tape.cursor == 21


# ---- T11.9: the rest of a match keeps to the file's table ---------------------------------------

def test_t11_9_the_rest_of_a_match_after_an_insert_has_codes():
    # A dynamic block whose table codes one length range (227..257) and a
    # zero: a rest of 128 has no code of its own, so it goes in zeros.
    made = _b("irriflate 3\ncontainer raw\nblock dynamic final\n  literal \"go\\x00\"\n"
              "  match 227 1\n  literal \"stop\"\n  end\n").data
    text = disassemble(made)
    assert "match 227 1" in text and "  lens " in text     # the file's own table
    b = _b(ed(text, "token", "102", 'literal "\\x00"'))    # inside the run
    assert not [p for p in b.problems if "has no code" in p.message]
    assert b.readback.output == b"go" + bytes(229) + b"stop"
