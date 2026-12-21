"""Experiment 2 (experiments/TRACKER.md): findings E2.n, one test or more each."""
import gzip as gz
import zlib

import pytest

from irriflate.decoders import _unread_words, _zlib_one_call
from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply

A = b"A: what everyone sees\n"
B = b"B: what only some see\n"
TWO = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  text "A: what everyone sees\\n"\n\n'
       'member\nblock fixed final\n  text "B: what only some see\\n"\n')


def ed(text, command, *args):
    new, _ = apply(text, "t.irr", command, list(args))
    return new


def members(data: bytes) -> list[bytes]:
    """Each gzip member's output, read the way gzip -d reads them."""
    outs = []
    while data:
        d = zlib.decompressobj(31)
        outs.append(d.decompress(data) + d.flush())
        assert d.eof
        data = d.unused_data
    return outs


# ---- E2.1: an empty gzip member --------------------------------------------------------

def test_empty_member_between_two():
    # "a member starts at 22 already", and no command made an empty member.
    t = ed(TWO, "member", "add", "22")
    data = build(parse(t)).data
    assert members(data) == [A, b"", B]
    assert data[52:54] == b"\x03\x00"        # gzip's empty member: a fixed block, its end


def test_empty_member_moves_the_fields_of_the_one_it_goes_before():
    t = ed(TWO + "gzip[1].os 3\n", "member", "add", "22")
    assert "gzip[2].os 3" in t and "gzip[1]" not in t
    data = build(parse(t)).data
    assert data[9] == 255 and data[42 + 9] == 255 and data[62 + 9] == 3


def test_empty_member_first_and_last():
    t = ed(TWO + "gzip.os 3\n", "member", "add", "0")
    assert "gzip[1].os 3" in t
    data = build(parse(t)).data
    assert members(data) == [b"", A, B]
    assert data[9] == 255 and data[20 + 9] == 3
    t = ed(TWO, "member", "add", str(len(A + B)))
    assert members(build(parse(t)).data) == [A, B, b""]


def test_cut_then_member_add_makes_an_empty_member_too():
    t = ed(ed(TWO, "cut", "22"), "member", "add", "22")
    assert members(build(parse(t)).data) == [A, b"", B]


def test_member_add_at_a_block_edge_still_splits_there():
    t = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  text "A: what everyone sees\\n"\n\n'
         'block fixed final\n  text "B: what only some see\\n"\n')
    assert members(build(parse(ed(t, "member", "add", "22"))).data) == [A, B]


@pytest.mark.parametrize("pos", ["-1", "45"])
def test_member_add_outside_the_output(pos):
    with pytest.raises(EditError, match="outside the output"):
        ed(TWO, "member", "add", pos)


# ---- E2.2: what one inflate leaves unread -----------------------------------------------

def test_unread_words_counts_only_members_zlib_reads():
    one = gz.compress(B, mtime=0)
    assert _unread_words(one) == ("zlib reads one gzip member and stops: 1 more member, "
                                  f"{len(one)} bytes, is never read; gzip -d reads them all")
    assert _unread_words(b"junk") == "4 bytes after the stream"
    # 1f 8b and text: not a member, and gzip -d stops there.
    w = _unread_words(b"\x1f\x8b" + B)
    assert "more member" not in w and "gzip -d reads them all" not in w
    assert "start like a gzip member (1f 8b), one zlib can't read (unknown compression method)" \
        in w
    flagged = bytearray(one)
    flagged[3] = 0x20                            # a reserved FLG bit: gzip -d refuses it
    assert "(unknown header flags set)" in _unread_words(bytes(flagged))
    assert "(it's cut short)" in _unread_words(one[:-5])
    assert _unread_words(one + b"junk").endswith(
        "never read: 1 more member, then 4 bytes that aren't a gzip member")


def test_zlib_row_note_on_garbage_that_starts_like_a_member():
    r = _zlib_one_call(gz.compress(A, mtime=0) + b"\x1f\x8b" + B)
    assert r.ok and r.output == A
    assert "1 more member" not in r.note and "unknown compression method" in r.note


# ---- E2.3: what a hand-set FLG gets wrong -----------------------------------------------

def _flg_problems(text: str) -> list[str]:
    return [p.message for p in build(parse(text)).problems if "flg" in (p.where or "")]


def test_reserved_flg_bit_says_reserved():
    (m,) = _flg_problems(TWO.replace("container gzip\n", "container gzip\ngzip.flg 0x20\n"))
    assert m.startswith("set to 0x20: bit 5 is reserved")
    assert "refuse the file" in m and "encrypted -- not supported" in m
    assert "optional fields" not in m
    (m,) = _flg_problems(TWO + "gzip[1].flg 0xc0\n")
    assert "bits 6 and 7 are reserved" in m and "refuse member 1, after member 0's output" in m
    assert "has flags 0xc0 -- not supported" in m


def test_ftext_is_honest_and_optional_bits_still_lie():
    assert _flg_problems(TWO.replace("container gzip\n", "container gzip\ngzip.flg 0x01\n")) \
        == []
    (m,) = _flg_problems(TWO.replace("container gzip\n", "container gzip\ngzip.flg 0x09\n"))
    assert m == ("set to 0x09, but the data says 0x01; it doesn't match the optional fields "
                 "present")
    (m,) = _flg_problems(TWO.replace("container gzip\n", "container gzip\ngzip.flg 0x28\n"))
    assert "optional fields present; bit 5 is reserved" in m


# ---- E2.4: a multi-member file's DEFLATE is in pieces -----------------------------------

def test_check_says_the_deflate_is_in_pieces(tmp_path):
    from irriflate.verdict import render_text
    from irriflate.cli import _project_report
    p = tmp_path / "two.irr"
    p.write_text(TWO)
    r, _b = _project_report(str(p), None)
    assert r["deflate"]["pieces"] == 2
    assert "(deflate 48 bytes at offset 10, in 2 pieces, one per member)" in render_text(r)
    p.write_text(TWO.split("\nmember")[0])
    r, _b = _project_report(str(p), None)
    assert r["deflate"]["pieces"] == 1 and "pieces" not in render_text(r).splitlines()[0]


# ---- 2b: the staircase (experiments/2b-stairs.irr) ----------------------------------------
# Member 0, member 1, member 2 with a reserved FLG bit, then file.tail: 8 zero
# bytes and member 3 (python's gzip module reads it; busybox stops at the zeros).

C = b"C: only python's gzip module\n"
D = b"D: after the zeros\n"
STAIRS = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  text "A: what everyone sees\\n"\n\n'
          'member\nblock fixed\n  text "B: what only some see\\n"\n\n'
          'member\ngzip[2].flg 0x20\nblock fixed final\n  text "C: only python\'s gzip module\\n"\n'
          f'\nfile.tail hex 00*8 {gz.compress(D, mtime=0).hex()}\n')


def _menu_title(action: str) -> str:
    from irriflate.tui.app import IrriflateApp
    for group, title, act, key in IrriflateApp.COMMANDS_MENU:
        if act == action:
            shown = f"  ({key.replace('ctrl+', '^').replace('left', '←')})" if key else ""
            return f"{group}: {title}{shown}"
    raise KeyError(action)


# ---- E2.5: typing a newline ------------------------------------------------------------------

def test_e2_5_the_menu_finds_a_newline():
    # 2b's lines each end in \n: enter said "the cursor isn't on a match", and
    # ctrl+k "newline" found nothing; ctrl+b 0a was the way.
    from textual.fuzzy import Matcher
    title = _menu_title("type_hex")
    for query in ("newline", "tab", "type bytes in hex"):
        assert Matcher(query).match(title) > 0, query


@pytest.mark.asyncio
async def test_e2_5_enter_off_a_match_says_how_to_type_a_newline():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    app = IrriflateApp(Session('irriflate 3\nblock fixed final\n  literal "one line"\n  end\n',
                               None))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("enter")
        await pilot.pause()
        said = str(app.query_one("#status").render())
        assert "isn't on a match" in said and "a newline is ctrl+b 0a" in said, said
        assert app.session.build.readback.output == b"one line"     # enter typed nothing


# ---- E2.6: bytes after (or before) the stream, from the menu -----------------------------

def test_e2_6_the_menu_finds_file_tail_and_head():
    from textual.fuzzy import Matcher
    tail, head = _menu_title("file_tail"), _menu_title("file_head")
    for query in ("tail", "trailing garbage", "zero padding", "after the stream", "file.tail"):
        assert Matcher(query).match(tail) > 0, query
    for query in ("head", "before the stream", "file.head"):
        assert Matcher(query).match(head) > 0, query


@pytest.mark.asyncio
async def test_e2_6_the_tail_entry_opens_set_with_its_value():
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.modals import PromptModal
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(TWO, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await app.run_action("file_tail")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        box = app.screen.query_one(Input)
        assert box.value == "file.tail="
        box.value = "file.tail=hex 00*8"
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.build.data.endswith(b"\0" * 8)
        await app.run_action("file_tail")
        await pilot.pause()
        assert app.screen.query_one(Input).value == "file.tail=hex 00*8"


# ---- E2.7: a reader that stops after member 1 ----------------------------------------------

def test_e2_7_a_stop_after_two_members_is_said():
    # pigz and bsdcat on 2b-stairs.gz: members 0 and 1, then nothing, exit 0;
    # their rows said only "differs from the read-back at byte 146".
    from irriflate.decoders import Result, _member_chain, _member_stop
    data = build(parse(STAIRS)).data
    chain = _member_chain(data)
    # read as python's gzip module reads them (P7): member 2's reserved bit
    # doesn't stop it, and the zeros in file.tail are skipped
    assert [out for out, _ in chain] == [A, A + B, A + B + C]
    r = Result("pigz", "stream", True, A + B)
    _member_stop(r, chain, A + B + C)
    assert r.note.startswith("it stopped after 2 gzip members; after them, never read: ")
    assert "(unknown header flags set)" in r.note
    r = Result("funzip", "stream", True, A)
    _member_stop(r, chain, A + B + C)
    assert r.note.startswith("it stopped after one gzip member; after it, never read: ")
    r = Result("busybox", "stream", True, A + B + C)
    _member_stop(r, chain, A + B + C)
    assert r.note == ""


# ---- E2.8: a reader that reads on into file.tail --------------------------------------------

def test_e2_8_what_the_tail_holds():
    from irriflate.decoders import tail_words
    member = gz.compress(D, mtime=0)
    assert tail_words(b"\0" * 8 + member) == (
        f"8 zero bytes, then 1 gzip member ({len(D)} bytes out)", D)
    assert tail_words(member + b"junk")[0] == (
        f"1 gzip member ({len(D)} bytes out), then 4 bytes that aren't a gzip member")
    assert tail_words(b"\x1f\x8b junk")[0] == (
        "7 bytes that start like a gzip member (1f 8b), one zlib can't read")


def test_e2_8_the_matrix_says_a_reader_read_into_the_tail():
    # python's gzip module on 2b-stairs.gz: 224 bytes, the read-back 179, and
    # its row said only "differs from the read-back at byte 179".
    from irriflate.decoders import Result, _read_into_tail, tail_at
    b = build(parse(STAIRS))
    at = tail_at(b)
    assert b.data[at:at + 8] == b"\0" * 8
    r = Result("python gzip module", "stream", True, A + B + C + D)
    _read_into_tail(r, b.data[at:], A + B + C)
    assert r.note == ("it read on into file.tail (" + str(len(b.data) - at) + " bytes, which "
                      f"the read-back doesn't read): 8 zero bytes, then 1 gzip member "
                      f"({len(D)} bytes out)")
    r = Result("busybox", "stream", True, A + B + C)
    _read_into_tail(r, b.data[at:], A + B + C)
    assert r.note == ""
    assert gz.decompress(b.data) == A + B + C + D      # what python's gzip module reads


def test_e2_8_check_says_what_the_tail_holds(tmp_path):
    from irriflate.verdict import render_text
    from irriflate.cli import _project_report, check_report
    p = tmp_path / "stairs.irr"
    p.write_text(STAIRS)
    r, b = _project_report(str(p), None)
    assert r["tail"]["words"].startswith("8 zero bytes, then 1 gzip member")
    line = next(x for x in render_text(r).splitlines() if x.startswith("tail"))
    assert line == (f"tail       {r['tail']['size']} bytes after the stream (file.tail): "
                    f"8 zero bytes, then 1 gzip member ({len(D)} bytes out)")
    f = tmp_path / "stairs.gz"
    f.write_bytes(b.data)
    # From the file (P7): the zeros and the member after them are member 3,
    # gzip[3].before and its blocks, and the read-back reads it.
    fr = check_report(str(f))
    assert fr["tail"] is None and fr["deflate"]["pieces"] == 4
    assert fr["readback"]["output_size"] == len(A + B + C + D)
    assert [x["severity"] for x in fr["problems"] if x["where"] == "gzip[3].before"] == ["odd"]
    p.write_text(TWO)
    assert _project_report(str(p), None)[0]["tail"] is None


@pytest.mark.asyncio
async def test_e2_8_the_left_pane_says_what_the_tail_holds():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    from test_hunt import _pane_rows
    app = IrriflateApp(Session(STAIRS, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        labels = [n.label.plain for n in _pane_rows(app)]
        row = next(x for x in labels if x.startswith("file.tail "))
        assert row.endswith(": 8 zeros, a member") and len(row) <= 35, row


# ---- P7: bytes between gzip members, gzip[N].before ---------------------------------------
# 2b's member 3 came after 8 zero bytes, and irriflate wrote bytes only before
# everything (file.head) and after it (file.tail): it was pasted in as hex.

GAP = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  text "A: what everyone sees\\n"\n\n'
       'member\ngzip[1].before hex 00*8\nblock fixed final\n  text "B: what only some see\\n"\n')


def test_p7_before_goes_between_the_members():
    b = build(parse(GAP))
    part = next(p for p in b.parts if p.label == "gzip[1].before")
    assert b.data[part.start:part.end] == bytes(8)
    assert b.data[part.end:part.end + 2] == b"\x1f\x8b"        # member 1's header after it
    assert b.readback.output == A + B                          # the read-back reads on,
    assert gz.decompress(b.data) == A + B                      # as python's gzip module does
    d = zlib.decompressobj(31)
    assert d.decompress(b.data) == A and d.unused_data[:8] == bytes(8)   # zlib stops there
    (p,) = [p for p in b.problems if p.where == "gzip[1].before"]
    assert p.severity == "odd"
    assert "python's gzip module skips zeros after a member and reads member 1" in p.message
    assert "no other reader here reads past them" in p.message
    junk = build(parse(GAP.replace("hex 00*8", '"junk"')))
    (p,) = [p for p in junk.problems if p.where == "gzip[1].before"]
    assert "not all zeros" in p.message and "refuse the file" in p.message
    assert junk.data[part.start:part.start + 4] == b"junk"


def test_p7_before_member_0_is_file_head():
    with pytest.raises(Exception, match="bytes before member 0 are file.head"):
        build(parse(TWO.replace("container gzip\n", "container gzip\ngzip.before hex 00\n")))
    for address in ("gzip.before", "gzip[0].before"):
        with pytest.raises(EditError, match="bytes before member 0 are file.head"):
            ed(TWO, "set", f"{address}=hex 00")
    with pytest.raises(EditError, match="there's no member 2"):
        ed(TWO, "set", "gzip[2].before=hex 00")


def test_p7_set_release_and_renumbering():
    t = ed(TWO, "set", "gzip[1].before=hex 00*8")
    assert "gzip[1].before hex 00*8" in t
    assert build(parse(t)).data == build(parse(GAP)).data
    # a member added before it moves it up a number, its before with it
    t2 = ed(t, "member", "add", "5")
    assert "gzip[2].before hex 00*8" in t2 and "gzip[1].before" not in t2
    assert build(parse(t2)).readback.output == A + B
    assert "before" not in ed(t2, "member", "remove", "2")     # gone with its member
    assert build(parse(ed(t, "release", "gzip[1].before"))).data == build(parse(TWO)).data


def test_p7_disasm_and_check_read_zeros_then_a_member_as_a_member(tmp_path):
    from irriflate.cli import check_report
    from irriflate.disasm import disassemble
    data = build(parse(GAP)).data
    text = disassemble(data, None, "gap.gz")
    assert "gzip[1].before hex 00*8" in text and "file.tail" not in text
    assert build(parse(text)).data == data
    f = tmp_path / "gap.gz"
    f.write_bytes(data)
    r = check_report(str(f))
    assert r["deflate"]["pieces"] == 2 and r["readback"]["output_size"] == len(A + B)
    # zeros with nothing after them stay a tail
    assert "file.tail hex" in disassemble(build(parse(TWO.split("\nmember")[0])).data
                                          + bytes(8), None, "z.gz")


def test_p7_the_matrix_says_a_reader_stopped_at_the_zeros():
    from irriflate.decoders import Result, _member_chain, _member_stop, _unread_words
    data = build(parse(GAP)).data
    chain = _member_chain(data)
    assert [out for out, _ in chain] == [A]
    r = Result("busybox", "stream", True, A)
    _member_stop(r, chain, A + B)
    assert r.note == ("it stopped after one gzip member; after it, never read: 8 zero bytes, "
                      f"then 1 gzip member ({len(B)} bytes out)")
    d = zlib.decompressobj(31)
    d.decompress(data)
    assert _unread_words(d.unused_data) == (
        "zlib reads one gzip member and stops; after it, never read: 8 zero bytes, then 1 "
        f"gzip member ({len(B)} bytes out)")


@pytest.mark.asyncio
async def test_p7_the_menu_the_tape_and_the_left_pane():
    from textual.fuzzy import Matcher
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.modals import ChoiceModal, PromptModal
    from irriflate.tui.panes import StructurePane
    from irriflate.tui.session import Session
    from test_hunt import _pane_rows
    title = _menu_title("member_before")
    for query in ("zero padding", "bytes before this member", "between members"):
        assert Matcher(query).match(title) > 0, query
    app = IrriflateApp(Session(TWO, None))
    async with app.run_test(size=(80, 24)) as pilot:
        labels = [n.label.plain for n in _pane_rows(app)]
        assert "+ add: name, comment, extra" in labels                    # member 0: no
        assert "+ add to member 1: name, comment, extra, before" in labels
        await app.run_action("member_before")                             # cursor in member 0
        await pilot.pause()
        assert not isinstance(app.screen, PromptModal)
        assert "file.head" in str(app.query_one("#status").render())
        app.tape.cursor = len(A) + 3                                      # in member 1
        await app.run_action("member_before")
        await pilot.pause()
        assert app.screen.query_one(Input).value == "gzip[1].before=hex 00*8"
        await pilot.press("enter")
        await pilot.pause()
        assert "gzip[1].before hex 00*8" in app.session.text
        assert app.session.build.readback.output == A + B
        tape = app.tape
        assert tape._member_gaps == [(len(A), "8 zero bytes before m1")]
        i = next(i for i, s in enumerate(tape.starts) if s == len(A)) - 1
        segs = tape._spacer_segments(i, tape.starts[i], len(A) - tape.starts[i])
        assert "╌╌ 8 zero bytes before m1 ╌╌" in "".join(s.text for s in segs)
        labels = [n.label.plain for n in _pane_rows(app)]
        assert any(x.startswith("gzip[1].before ") for x in labels)
        assert "+ add to member 1: name, comment, extra" in labels
        # and from the left pane's add row: hex, like extra
        await app.run_action("undo")
        await pilot.pause()
        app.post_message(StructurePane.AddFieldChosen(1, ["gzip[1].before"]))
        await pilot.pause()
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("enter")
        await pilot.pause()
        app.screen.query_one(Input).value = "00*4"
        await pilot.press("enter")
        await pilot.pause()
        assert "gzip[1].before hex 00*4" in app.session.text


# ---- 2c: the PNG version (findings E2.9 to E2.13) ------------------------------------

def _png(head: str = "", chunks: str = "", w: int = 96, h: int = 12, rows: str = "") -> str:
    """A 96x12 RGB picture (an orange band on grey) as the 2c variants make it."""
    if not rows:
        rows = "\n".join("  row " + " ".join("e07020" if abs(x - 8 * y - 2) < 10 else "d8d8d8"
                                             for x in range(w)) for y in range(h))
    return (f"irriflate 3\ncontainer png\npng.ihdr.width {w}\npng.ihdr.height {h}\n"
            f"png.ihdr.depth 8\npng.ihdr.color 2\n{head}\n{chunks}\n"
            f"image\n{rows}\n\nblock dynamic final\n  image\n")


def _probs(text: str):
    return [(p.severity, p.where, p.message) for p in build(parse(text)).problems]


def _fctl(seq, w=96, h=12, x=0, y=0):
    import struct
    return struct.pack(">IIIIIHHBB", seq, w, h, x, y, 1, 10, 0, 0).hex()


def test_e2_9_a_window_smaller_than_a_match_libpng_stops():
    # CINFO 0: a 256-byte window; rows are 289 bytes, so a match into the row
    # above reaches back past it. libpng (ImageMagick, netpbm) stops there.
    text = _png("zlib.cmf 0x08")
    (sev, where, msg), = [p for p in _probs(text) if p[1] == "zlib.cmf"]
    assert sev == "error" and "window of 256 bytes (CINFO 0)" in msg
    assert "reaches back 289" in msg and "invalid distance too far back" in msg
    assert "Pillow opens zlib with a 32 KB window" in msg
    # 512 bytes is enough for these rows: nothing said; nor for the default 32 KB.
    assert not [p for p in _probs(_png("zlib.cmf 0x18")) if p[1] == "zlib.cmf"]
    assert not [p for p in _probs(_png()) if p[1] == "zlib.cmf"]


def test_e2_9_the_window_check_is_zlibs_own_reading():
    from irriflate.project.image import layout, libpng_window
    b = build(parse(_png("zlib.cmf 0x08")))
    r, start, window = libpng_window(layout(b.data), [b.zlib_input])
    assert window == 256 and start % 289 == 0 and r == start // 289


def test_e2_10_an_adler_after_the_image_in_its_own_idat():
    text = _png()
    n = len(build(parse(text)).zlib_input)
    apart = _png(f"png.idat.split {n - 4}\ntrailer.adler 0")
    (sev, where, msg), = [p for p in _probs(apart) if p[1] == "trailer.adler"]
    assert sev == "error" and "after the image's last byte" in msg
    assert "Pillow stops when the image is whole and never reads it" in msg
    assert "only warns" in msg and "zlib on the IDATs joined" in msg
    # In the same IDAT as the image's end: every reader checks it.
    (sev, where, msg), = [p for p in _probs(_png("trailer.adler 0")) if p[1] == "trailer.adler"]
    assert msg.endswith("; zlib checks it")


def test_e2_11_an_fdat_before_the_idats_is_pillows_image():
    seq0 = f"chunk fcTL hex {_fctl(0)}"
    first = _png("", f"ihdr\n{seq0}\nchunk fdAT hex 00000001 789c030000000001\nidat\niend")
    (sev, where, msg), = [p for p in _probs(first) if "fdAT" in p[2]]
    assert where == "png.chunk[1]" and "Pillow takes its data" in msg
    assert "never reads the IDATs" in msg and "Rust's png crate" in msg
    # No fcTL before it: Pillow can't identify the file.
    lone = _png("", "ihdr\nchunk fdAT hex 00000001 789c030000000001\nidat\niend")
    (sev, where, msg), = [p for p in _probs(lone) if "fdAT" in p[2]]
    assert "no fcTL before it" in msg and "can't identify" in msg
    # A full-size fcTL alone says nothing; a narrower one does.
    assert not _probs(_png("", f"ihdr\n{seq0}\nidat\niend"))
    narrow = _png("", f"ihdr\nchunk fcTL hex {_fctl(0, w=48)}\nidat\niend")
    (sev, where, msg), = _probs(narrow)
    assert "48x12 at 0,0" in msg and "scanlines 48 pixels wide" in msg
    late = _png("", f"ihdr\nchunk fcTL hex {_fctl(3)}\nidat\niend")
    assert "sequence number is 3, and Pillow wants 0" in _probs(late)[0][2]


def test_e2_11_the_matrix_says_pillow_drew_the_fdat():
    from irriflate.decoders import Result, _compare_image, image_reference
    a = build(parse(_png(rows="\n".join("  row " + "2050c0f8f8f8" * 48 for _ in range(12)))))
    two = build(parse(_png("", f"ihdr\nchunk fcTL hex {_fctl(0)}\n"
                               f"chunk fdAT hex 00000001 {a.zlib_input.hex()}\nidat\niend")))
    r = Result("Pillow", "image", True, image_reference(a.data, a.readback.output),
               size=(96, 12))
    _compare_image(r, image_reference(two.data, two.readback.output), two.data,
                   two.readback.output)
    assert r.same is False and "it's the picture in the fdAT at byte" in r.diff
    assert "libpng skips" in r.diff


def test_e2_12_a_chunk_after_the_whole_stream_is_odd_not_an_error():
    text = _png()
    n = len(build(parse(text)).zlib_input)
    gap = 'ihdr\nidat\nchunk tEXt "Note\\x00between"\nidat\niend'
    done = _png(f'png.idat.tail "JUNKJUNK"\npng.idat.split {n}', gap)
    (sev, where, msg), = _probs(done)
    assert sev == "odd" and "hold the whole zlib stream" in msg and "Too many IDATs" in msg
    adler = _png(f"png.idat.split {n - 4}", gap)
    (sev, where, msg), = _probs(adler)
    assert sev == "error" and "after the image's last byte but before the zlib stream's end" in msg
    middle = _png(f"png.idat.split {n // 2}", gap)
    (sev, where, msg), = _probs(middle)
    assert sev == "error" and "take the image from the IDATs before it" in msg
    # An IDAT after IEND, the stream whole before it: only the note about IEND.
    after = _png("", "ihdr\nidat\niend\nchunk IDAT hex 00")
    assert [p[0] for p in _probs(after)] == ["note"]


def test_e2_13_a_bad_crc_on_an_ancillary_chunk():
    before = _png("png.chunk[0].crc 0", 'ihdr\nchunk tEXt "a\\x00b"\nidat\niend')
    (sev, where, msg), = _probs(before)
    assert "libpng warns and skips the chunk" in msg and "Pillow checks it before" in msg
    after = _png("png.chunk[0].crc 0", 'ihdr\nidat\nchunk tEXt "a\\x00b"\niend')
    assert "Pillow doesn't check it after the image data" in _probs(after)[0][2]


def test_e2_14_the_add_chunk_list_knows_apngs_chunks():
    from types import SimpleNamespace
    import inspect
    from irriflate.tui import filebytes
    session = SimpleNamespace(build=build(parse(_png())))
    start, hint = filebytes._chunk_start("fcTL", session)
    assert start == "hex 00000000 00000060 0000000c 00000000 00000000 0001 000a 00 00"
    assert "26 bytes: sequence" in hint
    start, hint = filebytes._chunk_start("fdAT", session)
    assert start.startswith("hex 00000001") and "Pillow draws it" in hint
    src = inspect.getsource(filebytes)
    assert all(f'"{t}"),' in src for t in ("fcTL", "fdAT", "acTL"))


# ---- P8: a chunk whose data goes on with another project's zlib stream ----------------

def _mk(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


_SRC_PNG = ("irriflate 3\ncontainer png\npng.ihdr.width 2\npng.ihdr.height 1\n"
            "png.ihdr.depth 8\npng.ihdr.color 2\n\nimage\n  row ff0000 00ff00\n\n"
            "block fixed final\n  image\n")


def test_p8_stream_appends_another_projects_zlib_stream(tmp_path):
    from irriflate.project.containers import _STREAM_CACHE
    _STREAM_CACHE.clear()
    src = _mk(tmp_path, "src.irr", _SRC_PNG)
    stream = build(parse(_SRC_PNG)).zlib_input
    # a PNG with an fdAT: 4 bytes then src's stream, via `stream`
    viastream = _mk(tmp_path, "main.irr", _png(
        "", f"ihdr\nchunk fcTL hex {_fctl(0)}\nchunk fdAT hex 00000001\n  stream src.irr\n"
        "idat\niend"))
    b = build(parse(open(viastream).read(), viastream))
    # the same with the stream pasted as hex
    viahex = _png("", f"ihdr\nchunk fcTL hex {_fctl(0)}\n"
                  f"chunk fdAT hex 00000001 {stream.hex()}\nidat\niend")
    assert b.data == build(parse(viahex)).data


def test_p8_a_png_source_is_its_idats_a_zlib_source_its_whole_stream(tmp_path):
    from irriflate.project.containers import _STREAM_CACHE
    _STREAM_CACHE.clear()
    png_src = _mk(tmp_path, "p.irr", _SRC_PNG)
    zlib_src = _mk(tmp_path, "z.irr", "irriflate 3\ncontainer zlib\n\nblock fixed final\n"
                   '  text "hi there"\n')
    for src, name, want in ((png_src, "p.irr", build(parse(_SRC_PNG)).zlib_input),
                            (zlib_src, "z.irr", build(parse(open(zlib_src).read())).data)):
        main = _mk(tmp_path, f"m_{name}", _png("", f'ihdr\nidat\nchunk tEXt "k\\x00"\n'
                                               f"  stream {name}\niend"))
        b = build(parse(open(main).read(), main))
        import struct
        i, held = 8, None
        while i < len(b.data):
            n, = struct.unpack(">I", b.data[i:i + 4])
            if b.data[i + 4:i + 8] == b"tEXt":
                held = b.data[i + 8 + 2:i + 8 + n]   # after "k\0"
            i += 12 + n
        assert held == want


def test_p8_missing_error_note_and_cycle(tmp_path):
    from irriflate.project.containers import _STREAM_CACHE
    _STREAM_CACHE.clear()

    def probs(text, name="m.irr"):
        path = _mk(tmp_path, name, text)
        return [(p.severity, p.message) for p in build(parse(text, path)).problems
                if "stream" in p.message or p.where == "png.chunk[0]"]

    miss = probs(_png("", 'ihdr\nidat\nchunk tEXt "k\\x00"\n  stream nope.irr\niend'))
    assert any(s == "error" and "no such file" in m for s, m in miss)
    # a sub-project with an error of its own: a note, the stream still built
    _mk(tmp_path, "bad.irr", _SRC_PNG.replace("container png\n", "container png\ntrailer.adler 0\n"))
    note = probs(_png("", 'ihdr\nidat\nchunk tEXt "k\\x00"\n  stream bad.irr\niend'), "refbad.irr")
    assert any(s == "note" and "error in it" in m for s, m in note)
    # a chunk that streams its own project: a cycle
    cyc = probs(_png("", 'ihdr\nidat\nchunk tEXt "k\\x00"\n  stream self.irr\niend'), "self.irr")
    assert any(s == "error" and "builds itself" in m for s, m in cyc)


def test_p8_round_trips_through_the_edit_layer():
    text = _png("", 'ihdr\nchunk fdAT hex 00000001\n  stream a.irr\nidat\niend')
    # a move keeps the stream line
    new, _ = apply(text, "m.irr", "chunk", ["move", "png.chunk[0]", "after", "png.ihdr"])
    assert "  stream a.irr" in new
    # chunk add with a trailing `stream FILE`
    added, msg = apply(_png(), "m.irr", "chunk",
                       ["add", "fdAT", "hex", "00000001", "stream", "a.irr", "before", "png.idat"])
    assert "stream a.irr" in added and "fdAT" in msg[0]


def test_p8_left_pane_stream_length(tmp_path):
    from irriflate.project.containers import _STREAM_CACHE, chunk_stream_len, png_layout
    _STREAM_CACHE.clear()
    src = _mk(tmp_path, "src.irr", _SRC_PNG)
    n = len(build(parse(_SRC_PNG)).zlib_input)
    main = _mk(tmp_path, "main.irr", _png("", 'ihdr\nchunk tEXt hex 00\n  stream src.irr\n'
                                          "idat\niend"))
    p = parse(open(main).read(), main)
    build(p)                                    # fills the cache
    raw = next(c for c in png_layout(p.chunks) if c.kind == "raw")
    assert chunk_stream_len(raw, p.path) == n
