"""Experiment 6 (experiments/TRACKER.md): findings E6.n, one test or more each.

The projects are 6a's (experiments/6a-build.sh), raw instead of gzip: b0 a
fixed block "ok: ", b1 a dynamic block "hello hello" (lit/len e:3 h:3 l:2 o:2
256:3 260:3, HLIT 261; distance 0:1 4:1, HDIST 5), each case made from it by
the same edits."""
import zlib

import pytest

from irriflate.project import build, parse
from irriflate.project.edit import apply

HEAD = 'irriflate 3\ncontainer raw\n\nblock fixed\n  text "ok: "\n'
BASE = HEAD + 'block dynamic final\n  text "hello hello"\n'


def edited(text: str, *steps) -> tuple[str, list[str]]:
    said: list[str] = []
    for command, *args in steps:
        text, changes = apply(text, "t.irr", command, list(args))
        said += changes
    return text, said


def problems(text: str) -> list[str]:
    return [p.message for p in build(parse(text)).problems]


# ---- E6.1: HLIT's own fix wrote over the distance lengths; the counts were the table's ----

def test_hlit_suggestion_names_the_op_and_following_it_sends_what_hlit_says():
    """`set b1.hlit=287` says to insert `lens 0*26` after the op that writes
    litlen 260. With derived ops the insert was anchored at entry 261, the
    first distance length in the derived ops' numbering: it wrote zeros over
    the distance lengths, and the match had no distance code."""
    text, _ = edited(BASE, ("set", "b1.hlit=287"))
    said = [m for m in problems(text) if "really send" in m]
    assert len(said) == 1 and "insert `lens 0*26` after op 14, the op that writes it" in said[0]
    text, changes = edited(text, ("op", "b1", "insert", "14", "lens", "0*26"))
    assert "as literal/length lengths 261..286 (hlit says 287)" in changes[-1]
    b = build(parse(text))
    assert len(b.readback.blocks[1].litlen.lengths) == 287
    assert b.readback.output == b"ok: hello hello"
    ps = problems(text)
    assert not [m for m in ps if "code lengths" in m or "no code" in m]
    assert any("HLIT 287 is over the 286" in m for m in ps)
    # the stream is what it says: libdeflate-style readers get "hello hello";
    # zlib refuses the count, as it should
    raw = b.data
    try:
        zlib.decompressobj(-15).decompress(raw)
        assert False, "zlib took HLIT 287"
    except zlib.error as e:
        assert "too many length or distance symbols" in str(e)


def test_hdist_suggestion_and_the_counts_said_after_following_it():
    """HDIST 31: the anchored insert at the end was right, but two problems
    said the ops sent 266 against an hlit + hdist of 266, where the header
    said 292 and the ops sent 292."""
    text, _ = edited(BASE, ("set", "b1.hdist=31"))
    said = [m for m in problems(text) if "really send" in m]
    assert len(said) == 1 and "insert `lens 0*26` after op 17, the op that writes it" in said[0]
    text, _ = edited(text, ("op", "b1", "insert", "17", "lens", "0*26"))
    ps = problems(text)
    assert not [m for m in ps if "code lengths" in m or "hlit + hdist is" in m]
    assert build(parse(text)).readback.output == b"ok: hello hello"


def test_an_anchored_overwrite_under_a_set_hlit_says_what_the_ops_send():
    """The old result, written as text: the zeros anchored at entry 261 are
    in place of the distance lengths. The ops send 287 entries, all read as
    literal/length lengths, and a decoder reads 5 distance lengths from the
    bits after them."""
    text = HEAD + 'block dynamic final\n  hlit 287\n  @261 lens 0*26\n  text "hello hello"\n'
    ps = problems(text)
    assert any("the length ops send 287: a decoder reads 5 more from the bits after them"
               in m for m in ps)
    assert not [m for m in ps if "hlit + hdist is 266" in m or "261 + 5 = 266" in m]
    assert any("makes 1 length differ from the derived ones" in m for m in ps)


# ---- E6.2: a repeat with nothing before it was said twice, and not who reads it ---------

def test_a_first_repeat_is_said_once_with_the_readers():
    """6a: zlib's family, libdeflate and 7-Zip stop at it; gzip, busybox and
    funzip repeat a 0 (and with base's table that is "hello hello")."""
    from irriflate.core.policy import ZLIB
    text, _ = edited(BASE, ("op", "b1", "set", "0", "repeat", "6"))
    ps = [p for p in build(parse(text)).problems if "repeat" in p.message]
    assert len(ps) == 1, [p.message for p in ps]
    assert ps[0].message.endswith("zlib, libdeflate, 7-Zip stop here; gzip, busybox, "
                                  "funzip repeat a 0")
    assert ps[0].where == "b1.ops[0]"
    assert build(parse(text)).readback.output == b"ok: hello hello"   # read as a 0
    strict = build(parse(text), ZLIB)
    assert strict.readback.output == b"ok: "
    assert len([p for p in strict.problems if "repeat" in p.message]) == 1


# ---- E6.3: a run past the last entry: "reads the left over as the block's data" ---------

def test_a_run_past_the_end_says_every_reader_stops_at_it():
    """HDIST 8 sent as 5 lengths and zeros 3, then a repeat that goes 1 past:
    every reader 6a ran stops at the run ("invalid bit length repeat"); the
    count problem said a decoder stops after 269 and reads the 1 left over as
    the block's data."""
    text, _ = edited(BASE, ("set", "b1.hdist=8"), ("op", "b1", "insert", "17", "zeros", "3"),
                     ("op", "b1", "set", "18", "lens", "0"),
                     ("op", "b1", "insert", "18", "repeat", "3"))
    ps = problems(text)
    assert not [m for m in ps if "left over" in m or "code lengths" in m]
    said = [m for m in ps if "runs past" in m]
    assert said == ["length run of 3 at entry 267 runs past the 269 entries: every reader "
                    "here stops at it"]


def test_whole_ops_past_the_end_are_still_read_as_data():
    # HDIST 4 where the ops send 5 distance lengths, the last its own op:
    # a decoder takes 265 and reads that op's bits as the block's data.
    text, _ = edited(BASE, ("set", "b1.hdist=4"))
    assert any("a decoder stops after 265 and reads the 1 left over as the block's data"
               in m for m in problems(text))


# ---- E6.4: no end-of-block in a complete table: more readers read on than 7-Zip ---------

def test_no_end_of_block_in_a_complete_table_names_who_reads_on():
    """5a's tables were incomplete (gzip, busybox, libdeflate and funzip stop
    at those); complete, they read on until the bits run out (6a: gzip and
    7-Zip print the trailer decoded as text first; funzip flushes 64 KB of a
    100 KB block, then stops)."""
    text, _ = edited(BASE, ("set", "b1.litlen[256]=0", "b1.litlen[260]=2"))
    said = [m for m in problems(text) if "can't end" in m]
    assert said == ["end-of-block (256) has no code, so b1 can't end: zlib stops here "
                    "(missing end-of-block); gzip, busybox, 7-Zip, libdeflate and funzip "
                    "read on until the bits run out"]
    # incomplete (5a's lone literal): 7-Zip alone
    text, _ = edited(BASE, ("set", "b1.litlen[256]=0"))
    said = [m for m in problems(text) if "can't end" in m]
    assert said and said[0].endswith("zlib stops here (missing end-of-block); 7-Zip reads on "
                                     "until the bits run out")


@pytest.mark.asyncio
async def test_f7_ops_tab_says_a_first_repeat_and_a_run_past_the_end():
    """E6.2, E6.3: the ops tab said "0 ×6" for a repeat with nothing before it
    and nothing about who refuses it; it shows the op's problem now."""
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    from irriflate.tui.tables import TableEditor
    first, _ = edited(BASE, ("op", "b1", "set", "0", "repeat", "6"))
    past, _ = edited(BASE, ("set", "b1.hdist=8"), ("op", "b1", "insert", "17", "zeros", "3"),
                     ("op", "b1", "set", "18", "zeros", "5"))
    for text, want in ((first, "op 0: repeat (16) with no length before it to repeat: zlib"),
                       (past, "op 18: length run of 5 at entry 266 runs past the 269 entries: "
                              "every reader here stops at it")):
        app = IrriflateApp(Session(text))
        async with app.run_test(size=(120, 40)) as pilot:
            for key in ("right",) * 5 + ("f7", "tab", "tab", "tab"):
                await pilot.press(key)
                await pilot.pause()
            ed = app.screen
            assert isinstance(ed, TableEditor) and ed.tab == "ops" and ed.bi == 1
            said = " ".join(str(ed.query_one("#tables-budget").render()).split())
            assert want in said, said


# ---- E6.5: f2's prompt kept the cursor's address in front of a whole ADDRESS=VALUE -------

@pytest.mark.asyncio
async def test_f2_takes_a_whole_assignment_typed_over_the_value():
    """f2 fills in the field under the cursor and selects its value (H5.3);
    typing `b1.hlit=287` over it, as the hint's examples are written, made
    `b0.tok@0=b1.hlit=287`: "'b1.hlit=287' isn't a token"."""
    from textual.widgets import Input
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.modals import PromptModal
    from irriflate.tui.session import Session
    text = HEAD.replace("raw", "gzip") + 'block dynamic final\n  text "hello hello"\n'
    app = IrriflateApp(Session(text))
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        box = app.screen.query_one(Input)
        assert box.value.startswith("b0.tok@0=")
        box.value = "b0.tok@0=b1.hlit=287"            # what typing over the value makes
        await pilot.press("enter")
        await pilot.pause()
        assert "  hlit 287" in app.session.text
        assert 'text "ok: "' in app.session.text      # b0's token untouched
        # a value with = in it is still a value
        await pilot.press("f2")
        await pilot.pause()
        app.screen.query_one(Input).value = 'gzip.name="a=b"'
        await pilot.press("enter")
        await pilot.pause()
        assert 'gzip.name "a=b"' in app.session.text


# ==== 6b, the data half: b0 fixed "ok: ", b1 fixed final "hello!" (6b-build.sh's base) ====

BASE6B = HEAD + 'block fixed final\n  text "hello!"\n'


def readback(text: str, policy=None):
    from irriflate.core.policy import PERMISSIVE
    return build(parse(text), policy or PERMISSIVE).readback


# ---- E6.6: fill mode kept zlib's dummy code over a complete hand-set table ----------------

def test_fill_mode_drops_zlibs_dummy_code_when_the_hand_set_lengths_fill_the_table():
    """6b's dynamic distance-30 probe: b1 sends only raw codes and an end,
    its lit/len lengths hand-set 256:1 266:1 and distance 0:1 30:2 31:2,
    both complete. Keep mode adds zlib's dummy code (a tree with fewer than
    two used symbols gets symbol 0, or 0 and 1), which oversubscribed both;
    the problem's hint (H5.10) points at fill mode, whose command said "fill
    has nothing to choose", and a `fill` line kept the keep lengths."""
    from irriflate.project.edit import EditError
    text = HEAD + ('block dynamic final\n  litlen 256 1\n  litlen 266 1\n  dist 0 1\n'
                   '  dist 30 2\n  dist 31 2\n  code 0b1\n  bits 0b1\n  bits 0b10'
                   + '0' * 13 + '\n  end\n')
    assert any("literal/length table is oversubscribed" in m for m in problems(text))
    filled, said = edited(text, ("fill", "b1.litlen"), ("fill", "b1.dist"))
    assert len(said) == 2 and all("every derived length is 0 now" in s for s in said), said
    assert "(b1.litlen[0] had a code: zlib gives a tree with fewer than two used symbols a " \
           "dummy code)" in said[0] and "(b1.dist[1] had a code" in said[1]
    b = build(parse(filled))
    assert not [m for m in b.problems if "oversubscribed" in m.message
                or "can't fill" in m.message]
    assert b.blocks[1].litlen[0] == 0 and b.blocks[1].dist[1] == 0
    # the same written as a fill line, without the command
    lined = text.replace("  litlen 256 1\n", "  fill litlen dist\n  litlen 256 1\n")
    assert not [m for m in problems(lined) if "oversubscribed" in m or "can't fill" in m]
    # hand-set lengths that leave space: fill still has nothing to give it
    with pytest.raises(EditError, match="fill has nothing to choose"):
        edited(HEAD + 'block dynamic final\n  litlen 256 1\n  code 0b1\n  end\n',
               ("fill", "b1.litlen"))


# ---- E6.7: what readers make of 6b's forbidden data, said where it's found -----------------

def test_symbols_with_no_meaning_say_what_each_reader_makes_of_them():
    """7-Zip reads literal/length 286 and 287 as length 3, libdeflate as 258;
    libdeflate reads distance 30 and 31 as 29 (24577 + 13 extra bits); every
    other reader stops (6b-atlas.png). The read-back said "has no meaning".
    The zlib preset stops there; the permissive read reads on since P15."""
    from irriflate.core.policy import ZLIB
    lit, _ = edited(BASE6B, ("token", "9", "code 0b11000110"), ("token", "9", "bits 0b00000"))
    rb = readback(lit, ZLIB)
    assert rb.status == "bad-litlen" and rb.output == b"ok: hello"
    assert rb.error == ("literal/length symbol 286 has no meaning: zlib, gzip, busybox, funzip "
                        "stop here; 7-Zip reads it as length 3, libdeflate as 258")
    dist, _ = edited(BASE6B, ("token", "9", "code 0b0000001"),
                     ("token", "9", "bits 0b11110" + "0" * 13))
    rb = readback(dist, ZLIB)
    assert rb.status == "bad-dist"
    assert rb.error == ("distance symbol 30 has no meaning: zlib, gzip, busybox, 7-Zip, funzip "
                        "stop here; libdeflate reads it as 29 (24577 + 13 extra bits)")


def test_stored_block_lies_and_length_258_as_284_say_what_every_reader_does():
    """NLEN not ~LEN: every reader stops (the permissive read's trust-len is
    irriflate's own); padding before LEN set: every reader ignores it; LEN
    past the input: libdeflate refuses before copying, the rest copy what's
    there; 258 as 284 + 31: every reader takes it."""
    from irriflate.core.policy import ZLIB
    stored, _ = edited(BASE6B, ("kind", "b1", "stored"))
    nlen, _ = edited(stored, ("set", "b1.nlen=0"))
    said = [m for m in problems(nlen) if "NLEN" in m]
    assert said == ["stored block NLEN 0 is not the complement of LEN 6 (that's 65529): every "
                    "reader here stops at it; irriflate's permissive read copies LEN bytes "
                    "anyway"]
    rb = readback(nlen, ZLIB)
    assert rb.status == "bad-stored-len" and rb.error.endswith("every reader here stops at it")
    pad, _ = edited(stored, ("set", "b1.pad=7"))
    assert "stored block padding bits are not zero (111): every reader here ignores them, as " \
           "RFC 1951 says to" in problems(pad)
    past, _ = edited(stored, ("set", "b1.len=1000", "b1.nlen=64535"))
    rb = readback(past)
    assert rb.status == "truncated" and rb.error.endswith(
        "the stream ends (zlib, gzip, busybox, 7-Zip, funzip copy what's there first; "
        "libdeflate doesn't)")
    m284, _ = edited(BASE6B, ("token", "9", "match 258 1 sym 284"))
    assert "length 258 written as symbol 284 + 31, not 285: every reader here reads it as " \
           "258" in problems(m284)


# ---- E6.8, E6.9: a patch over the final block's padding -----------------------------------

def test_a_patch_over_the_final_padding_says_what_those_bits_were():
    """ctrl+f x on a padding bit after the final block said "sets bit 100 to
    1 (it was 0b)": bits past the stream's end belong to no field, so the
    overwritten bits were an empty string. And "raw bits is never read"."""
    text, said = edited(BASE6B, ("bits", "b1.tok@10+7", "overwrite", "0b1111"))
    assert said[-1].startswith("added p0: b1.tok@10+7 overwrite 0b1111: sets bits 100..103 to "
                               "0b1111 (they were padding after the stream's end, 0b0000)")
    assert ("raw bits are never read: a decoder stops at bit 100, the end of b1 (final); all "
            "of it is in the padding of its last byte, which every reader here ignores"
            in problems(text))
    _, said = edited(BASE6B, ("bits", "b1.tok@10+7", "overwrite", "0b" + "1" * 12))
    assert ("(4 were padding after the stream's end, 0b0000; 8 are new: the stream gets 1 "
            "byte longer)") in said[-1]
    _, said = edited(BASE6B, ("bits", "b1.tok@10+7", "overwrite", "0b1"))
    assert "sets bit 100 to 1 (it was padding after the stream's end, 0)" in said[-1]
    # bits written after an end by hand say the same of the padding
    hand = BASE6B + "  end\n  bits 0b1111\n"
    assert any(m.startswith("the rest of b1 is never read") and m.endswith(
        "all of it is in the padding of its last byte, which every reader here ignores")
        for m in problems(hand))


# ---- E6.10: raw bits typed at a final block's end go before its end-of-block --------------

def test_raw_bits_typed_at_a_final_blocks_end_say_where_they_went():
    """6b's build: `token 10 end` then `token 10 'bits 0b1111'` meant padding
    after the final block and built the bits before its end-of-block (read as
    the start of a 9-bit literal); the change said "inserted bits 0b1111 at
    10" and nothing about where, or how to put bits after it."""
    _, said = edited(BASE6B, ("token", "10", "bits 0b1111"))
    assert said[-1] == ("inserted bits 0b1111 at 10, before b1's end-of-block (bits after it "
                        "are the padding of its last byte: ctrl+f x on one, or irriflate bits "
                        "b1.tok@10+7 overwrite 0b...)")
    text, _ = edited(BASE6B, ("bits", "b1.tok@10+7", "overwrite", "0b1111"))
    b = build(parse(text))
    assert b.readback.output == b"ok: hello!" and b.data[-1] == 0xf0 | (b.data[-1] & 0x0f)
    # in the middle of the data nothing is said: there the bits are data
    _, said = edited(BASE6B, ("token", "9", "bits 0b1"))
    assert said[-1] == "inserted bits 0b1 at 9"


@pytest.mark.asyncio
async def test_f7_says_keep_gives_a_dummy_code_and_fill_takes_it_away():
    """E6.6 on screen: f7's mode line said "nothing here is derived ... keep
    and fill have nothing to choose" over a derived code (zlib's dummy for a
    tree with one used symbol) that oversubscribed the table; f, fill mode,
    takes it away, and the mode line then said nothing of fill."""
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    from irriflate.tui.tables import TableEditor
    text = HEAD + "block dynamic final\n  litlen 'a' 1\n  litlen 256 1\n  end\n"
    app = IrriflateApp(Session(text))
    async with app.run_test(size=(120, 40)) as pilot:
        for key in ("right",) * 4 + ("f7",):
            await pilot.press(key)
            await pilot.pause()
        ed = app.screen
        assert isinstance(ed, TableEditor) and ed.bi == 1 and ed.tab == "litlen"
        said = " ".join(str(ed.query_one("#tables-budget").render()).split())
        assert ("mode: keep: every length a token uses is hand-set, but keep gives "
                "b1.litlen[0] a code anyway, zlib's dummy") in said, said
        await pilot.press("f")
        await pilot.pause()
        said = " ".join(str(app.screen.query_one("#tables-budget").render()).split())
        assert "complete" in said and ("mode: fill: every length a token uses is hand-set, "
                                       "so every derived length is 0") in said, said


# ---- P15: a symbol with no meaning sent by its number, read as libdeflate reads it -------

EXAMPLES = __import__("pathlib").Path(__file__).resolve().parent.parent / "examples"
FIXTURES = __import__("pathlib").Path(__file__).resolve().parent / "fixtures"


def test_p15_match_sym_286_is_read_as_libdeflate_reads_it():
    """`match 258 1 sym 286` writes symbol 286's code from the block's own
    table (a fixed block's: 11000110) and no extra bits; the permissive
    read reads it as 258, as libdeflate does, and says who reads what; the
    derived gzip trailer is that reading. 6b hand-set the trailer for it:
    experiments/6b-286.gz, which libdeflate-gunzip reads with exit 0."""
    from irriflate.core.policy import ZLIB
    text = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  text "ok: "\n'
            'block fixed final\n  text "hello"\n  match 258 1 sym 286\n  text "!"\n')
    b = build(parse(text))
    assert b.readback.status == "end" and b.readback.output == b"ok: hell" + b"o" * 259 + b"!"
    assert [p.message for p in b.problems] == [
        "literal/length symbol 286 has no meaning: libdeflate reads it as length 258 (285's), "
        "as irriflate's permissive read does; 7-Zip as length 3; zlib, gzip, busybox, funzip "
        "stop here"]
    assert b.problems[0].where == "b1.tok@9"
    reading = b"ok: hello" + b"o" * 258 + b"!"
    raw = text.replace("  match 258 1 sym 286\n", "  code 0b11000110\n  bits 0b00000\n") + (
        f"\ntrailer.crc {zlib.crc32(reading):#x}\ntrailer.isize {len(reading)}\n")
    assert b.data == build(parse(raw)).data == (EXAMPLES / "sym286.gz").read_bytes()
    assert b.data[-8:] == zlib.crc32(reading).to_bytes(4, "little") + (268).to_bytes(4, "little")
    rb = build(parse(text), ZLIB).readback
    assert rb.status == "bad-litlen" and rb.output == b"ok: hello"


def test_p15_match_dsym_30_remakes_6bs_distance_demo():
    """`match 16 24577 dsym 30` writes distance symbol 30 and 13 extra bits;
    the permissive read takes it as 29, 24577 back (64 KB of landmarks
    before it say which bytes it copied), and the derived trailer is that
    reading: the bytes 6b built by hand (raw code and bits, the trailer set
    to libdeflate's reading), experiments/6b-dist30.gz."""
    from irriflate.core.policy import ZLIB
    base = (FIXTURES / "base-far.irr").read_text()
    assert base.endswith('block fixed final\n  text "!"\n')
    text = base.replace('  text "!"\n', '  match 16 24577 dsym 30\n  text "!"\n')
    land = b"".join(b"#%06d\n" % k for k in range(8192))
    reading = land + land[65536 - 24577:][:16] + b"!"
    raw = base.replace('  text "!"\n', '  code 0b0001011\n  bits 0b1111100000000000000\n'
                       '  text "!"\n') + (f"\ntrailer.crc {zlib.crc32(reading):#x}\n"
                                          f"trailer.isize {len(reading)}\n")
    b = build(parse(text))
    assert b.readback.status == "end" and b.readback.output == reading
    assert reading.endswith(b"\n#005120\n#005121!")
    assert [p.message for p in b.problems] == [
        "distance symbol 30 has no meaning: libdeflate reads it as 29 (24577 + 13 extra bits), "
        "as irriflate's permissive read does; zlib, gzip, busybox, 7-Zip, funzip stop here"]
    assert b.data == build(parse(raw)).data == (EXAMPLES / "dist30.gz").read_bytes()
    assert build(parse(text), ZLIB).readback.status == "bad-dist"


def test_p15_a_dynamic_block_gives_the_symbols_codes_and_disasm_writes_them_back():
    """In a dynamic block the derived table codes 287 and distance 31 when a
    token sends them (HLIT 288, HDIST 32, said as 6a says them); disasm
    writes `sym 287` and `dsym 31` where it wrote raw bits, and the
    project it writes builds the same bytes. A stream without them derives
    what it did before (zlib's 286 and 30 symbols)."""
    from irriflate.disasm import disassemble
    text = ('irriflate 3\ncontainer raw\n\nblock dynamic final\n  text "hello"\n'
            '  match 258 1 sym 287\n  match 3 24600 dsym 31\n  text "!"\n')
    b = build(parse(text))
    bb = b.blocks[0]
    assert (bb.hlit, bb.hdist) == (288, 32) and bb.litlen[287] and bb.dist[31]
    said = " | ".join(p.message for p in b.problems)
    assert "HLIT 288 is over the 286" in said and "HDIST 32 is over zlib's 30" in said
    assert "literal/length symbol 287 has no meaning" in said
    assert "distance symbol 31 has no meaning" in said
    assert b.readback.status == "end" and len(b.readback.output) == 5 + 258 + 3 + 1
    back = disassemble(b.data, "raw", "x")
    assert "  match 258 1 sym 287\n  match 3 24600 dsym 31\n" in back
    assert build(parse(back)).data == b.data
    plain = build(parse(text.replace(" sym 287", "").replace(" dsym 31", "")))
    assert plain.blocks[0].hlit <= 286 and plain.blocks[0].hdist <= 30
    assert len(plain.blocks[0].litlen_counts) == 286 and len(plain.blocks[0].dist_counts) == 30


def test_p15_what_a_match_line_takes_and_what_it_refuses():
    """sym 257..287, dsym 0..31, each once, in either order; a length or a
    distance the symbol can't carry doesn't build, and says what can."""
    from irriflate.project.parse import ParseError
    from irriflate.project.assemble import BuildError
    head = 'irriflate 3\ncontainer raw\n\nblock fixed final\n  text "ab"\n'
    p = parse(head + "  match 258 1 dsym 0 sym 286\n")
    t = p.blocks[0].tokens[-1]
    assert (t.sym, t.dsym) == (286, 0)
    for line, words in (("match 258 1 sym 288", "length symbol 288 doesn't fit: it holds "
                         "257..287"),
                        ("match 3 1 dsym 32", "distance symbol 32 doesn't fit: it holds 0..31"),
                        ("match 3 1 dsym", "usage: match LENGTH DISTANCE [sym SYMBOL] "
                         "[dsym SYMBOL]"),
                        ("match 3 1 dsym 0 dsym 0", "usage: match LENGTH DISTANCE")):
        with pytest.raises(ParseError, match=words.replace("[", r"\[").replace(".", r"\.")):
            parse(head + f"  {line}\n")
    with pytest.raises(BuildError) as e:
        build(parse(head + "  match 3 1 sym 286\n"))
    assert "length 3 can't be written as symbol 286 (it has no meaning: libdeflate reads it " \
        "as 258" in str(e.value) and "write match 258 1 sym 286" in str(e.value)
    with pytest.raises(BuildError) as e:
        build(parse(head + "  match 16 4 dsym 30\n"))
    assert "distances 24577..32768 in 13 extra bits" in str(e.value)


def test_p15_ctrl_t_takes_the_shorthand_and_an_edit_keeps_the_distance_symbol():
    """ctrl+t's `258,1 sym 286` and `16,24577 dsym 30` (the token command);
    a byte typed inside a `dsym 30` match leaves both pieces sending 30
    (they lost it: `match 6 24577`); freezing tokens keeps it too."""
    t, said = edited(BASE6B, ("token", "9", "258,1 sym 286"))
    assert "  match 258 1 sym 286\n" in t and said == ["inserted 258,1 sym 286 at 9"]
    t, _ = edited(BASE6B, ("token", "9", "16,24577 dsym 30"))
    assert "  match 16 24577 dsym 30\n" in t
    long = HEAD + 'block fixed final\n  text "hello"\n  match 20 24577 dsym 30\n  text "!"\n'
    t, _ = edited(long, ("type", "15", "0x41"))
    assert '  match 6 24577 dsym 30\n  literal "A"\n  match 13 24577 dsym 30\n' in t
    t, _ = edited(long, ("freeze", "b1.tokens"))
    assert "  match 20 24577 dsym 30\n" in t


def test_p15_names_and_costs_follow_the_reading():
    """f7 and ctrl+u name the symbols by what the read-back makes of them;
    ctrl+u counts a dsym 30's 13 extra bits (it counted none, and counted the
    token as distance 29)."""
    from irriflate.project.huffstats import block_stats, extra_bits, litlen_name, dist_name
    from irriflate.tui.tables import dist_name as f7_dist, litlen_name as f7_litlen
    assert (f7_litlen(286), f7_dist(30)) == ("286 read as 285", "30 read as 29")
    assert (litlen_name(287), dist_name(31)) == ("287: length 258", "31: 24577-32768")
    assert (extra_bits("dist", 30), extra_bits("litlen", 286)) == (13, 0)
    text = ('irriflate 3\ncontainer raw\n\nblock dynamic final\n  text "hello"\n'
            '  match 258 1 sym 286\n  match 16 24577 dsym 30\n  text "!"\n')
    b = build(parse(text))
    st = block_stats(b, 0)
    dist = st.alphabet("dist")
    assert [r.sym for r in dist.rows if r.count] == [0, 30]   # distance 1, and 30
    assert st.cost.dynamic == st.cost.actual       # zlib's tables for these counts: the build's


def test_ctrl_u_fits_a_13_extra_bit_distance_at_80_columns():
    """E6.11 (found building P15): at 80 columns ctrl+u's distance tab
    wrapped its header, and a row with +13, whenever a distance name was 18
    wide ("distance 1025-1536" and up): the name column now gives way."""
    from rich.text import Text
    from irriflate.project.huffstats import block_stats
    from irriflate.tui.stats import rows_section
    text = ('irriflate 3\ncontainer raw\n\nblock dynamic final\n  text "hello"\n'
            '  match 16 24577\n  match 16 1\n  text "!"\n')
    st = block_stats(build(parse(text)), 0)
    for width in (74, 80, 96):
        t = Text()
        rows_section(t, st, st.alphabet("dist"), width, set(), {})
        lines = t.plain.split("\n")
        assert max(len(x) for x in lines) <= width, (width, lines)
        assert any(x.rstrip().endswith("+13") for x in lines)
