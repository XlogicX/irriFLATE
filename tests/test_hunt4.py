"""Bug hunt approach 4 (trials/HUNT.md): what the fuzzer (trials/fuzz.py)
found. Finding ids are H4.n.
"""
import random
import zlib

import pytest

from irriflate.cli import check_report
from irriflate.core.inflate import inflate
from irriflate.core.policy import PERMISSIVE, ZLIB
from irriflate.derive import fill as fillmod
from irriflate.derive.lz77 import Matcher, tokenize
from irriflate.disasm import disassemble
from irriflate.project import edit as editmod
from irriflate.project.assemble import build
from irriflate.project.edit import EditError, apply
from irriflate.project.parse import parse


def ed(text: str, command: str, *args: str) -> str:
    return apply(text, "t.irr", command, list(args))[0]


def _check(tmp_path, text: str) -> dict:
    p = tmp_path / "t.irr"
    p.write_text(text)
    return check_report(str(p))


def _agrees(r: dict) -> bool:
    return r["zlib"]["agrees"] and not any("disagree" in p["message"] for p in r["problems"])


# ---- H4.1: the zlib prediction reads the trailer where zlib does ----------------------

FINAL_FIRST = """irriflate 3
container {c}

block fixed
  bfinal 1
  literal "The first block says it is the last. "
  end
block fixed final
  literal "The second block is never read."
  end
"""


@pytest.mark.parametrize("container", ["gzip", "zlib", "png", "raw"])
def test_a_final_block_before_the_last_is_predicted(tmp_path, container):
    # Trial 6's own project: check said "irriflate's zlib preset and real
    # zlib disagree ... A bug in irriflate": zlib reads its CRC and size from
    # the bytes after b0, the prediction read the built trailer.
    r = _check(tmp_path, FINAL_FIRST.format(c=container))
    assert _agrees(r), r["zlib"]


def test_an_end_token_mid_block_and_a_cut_trailer_are_predicted(tmp_path):
    t = 'irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "abcdef"\n  end\n' \
        '  literal "ghijklmnopqrstuvwxyz"\n  end\n'
    assert _agrees(_check(tmp_path, t))
    whole = build(parse('irriflate 3\ncontainer gzip\n\nblock fixed final\n  text "hello"\n'))
    for cut in range(len(whole.data) - 8, len(whole.data)):     # inside the trailer
        r = _check(tmp_path, 'irriflate 3\ncontainer gzip\n\nblock fixed final\n'
                             f'  text "hello"\nfile.truncate {cut}\n')
        assert _agrees(r) and not r["zlib"]["ok"], cut


@pytest.mark.parametrize("lie", ["zlib.cmf 0x09", "zlib.cmf 0x88", "zlib.flg 0x00"])
def test_zlib_header_lies_are_predicted(tmp_path, lie):
    t = f'irriflate 3\ncontainer zlib\n{lie}\n\nblock fixed final\n  text "hello hello"\n'
    r = _check(tmp_path, t)
    assert _agrees(r) and not r["zlib"]["ok"]


@pytest.mark.parametrize("lie", ["gzip.flg 8", "gzip.flg 2", "gzip.flg 0x20", "gzip.cm 7"])
def test_gzip_header_lies_are_predicted(tmp_path, lie):
    # FLG says a name (or a header CRC) that isn't there: zlib reads the
    # stream from somewhere else, and the prediction reads it there too.
    t = f'irriflate 3\ncontainer gzip\n{lie}\n\nblock fixed final\n  text "hello hello"\n'
    assert _agrees(_check(tmp_path, t))


def test_two_members_still_agree(tmp_path):
    t = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  text "one "\n'
         'member\nblock fixed final\n  text "two"\n')
    r = _check(tmp_path, t)
    assert _agrees(r) and r["zlib"]["ok"] and r["zlib"]["output_size"] == 7


# ---- H4.2 / H4.3: chunk move -------------------------------------------------------

def _png_with_texts() -> str:
    t = 'irriflate 3\ncontainer png\npng.ihdr.width 1\npng.ihdr.height 1\n' \
        'png.ihdr.color 0\n\nblock fixed final\n  literal hex 0000\n'
    for k in "TABC":
        t = ed(t, "chunk", "add", "tEXt", f'"{k}\\x00{k.lower()}"', "before", "png.idat")
    return t


def _order(t: str) -> list[str]:
    return [ln.split('"')[1][0] for ln in t.split("\n") if ln.startswith("chunk tEXt")]


def test_move_a_chunk_after_the_one_after_it():
    t = _png_with_texts()
    assert _order(t) == list("TABC")
    assert _order(ed(t, "chunk", "move", "png.chunk[0]", "after", "png.chunk[1]")) == list("ATBC")
    assert _order(ed(t, "chunk", "move", "png.chunk[3]", "before", "png.chunk[1]")) == list("TCAB")
    assert _order(ed(t, "chunk", "move", "png.chunk[1]", "after", "png.chunk[3]")) == list("TBCA")


@pytest.mark.parametrize("anchor", ["png.iend", "png.ihdr", "png.chunk[2]"])
def test_move_a_chunk_next_to_itself_says_so(anchor):
    with pytest.raises(EditError, match="same chunk"):
        ed(_png_with_texts(), "chunk", "move", anchor, "after", anchor)


# ---- H4.4: past the preset dictionary, zlib stops -----------------------------------

def test_a_distance_past_the_dictionary_stops_the_zlib_preset(tmp_path):
    t = open("tests/fixtures/5-dict.irr").read()
    short = ed(t, "set", "file.dictionary=hex 00*40")
    r = _check(tmp_path, short)
    assert _agrees(r) and "too far back" in r["zlib"]["error"]
    assert _agrees(_check(tmp_path, t))                     # the whole one: both ok
    deflate = build(parse(short)).deflate
    assert inflate(deflate, ZLIB.with_(too_far="dictionary", dictionary=bytes(40))).status \
        == "bad-distance"
    lenient = inflate(deflate, PERMISSIVE.with_(too_far="dictionary", dictionary=bytes(40)))
    assert lenient.ok                                       # the read-back copies zeros


# ---- H4.5: a PNG whose chunk length lies opens again --------------------------------

@pytest.mark.parametrize("png", ["tests/golden/png/adam7_pal1.png", "tests/golden/png/rgb8.png",
                                 "tests/fixtures/10-schrodinger.png"])
@pytest.mark.parametrize("address", ["png.idat.length", "png.ihdr.length", "png.iend.length",
                                     "png.chunk[0].length", "png.idat[1].length"])
@pytest.mark.parametrize("value", [0, 1, 40, 2**31])
def test_a_lying_chunk_length_disassembles(png, address, value):
    t = disassemble(open(png, "rb").read(), None, png)
    t = ed(t, "chunk", "add", "tEXt", '"k\\x00v"', "before", "png.idat")
    t = ed(t, "chunk", "split", "10")
    data = build(parse(ed(t, "set", f"{address}={value}"))).data
    assert build(parse(disassemble(data, None, "x"))).data == data


def test_the_lie_is_written_as_the_length():
    t = disassemble(open("tests/golden/png/adam7_pal1.png", "rb").read(), None, "x")
    data = build(parse(ed(t, "set", "png.idat.length=1"))).data
    again = disassemble(data, None, "x")
    assert "png.idat.length 1" in again and "chunk \"" not in again


# ---- H4.6: big edits in reasonable time --------------------------------------------

def _counting_builds(monkeypatch) -> list:
    calls = []
    real = editmod.build

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(editmod, "build", counted)
    editmod._BUILDS.clear()
    return calls


def test_bytes_builds_once_a_token_not_once_a_byte(monkeypatch):
    t = "irriflate 3\ncontainer gzip\n\nblock fixed final\n  end\n"
    calls = _counting_builds(monkeypatch)
    t = ed(t, "bytes", "0", "41*1600")
    assert len(calls) < 20                    # was 1,601
    calls.clear()
    t = ed(t, "bytes", "100", "42*400")       # over one literal
    assert len(calls) < 20
    assert build(parse(t)).intended == b"A" * 100 + b"B" * 400 + b"A" * 1100


@pytest.mark.parametrize("pos,flags", [(30, []), (30, ["insert"]), (200, ["text"]),
                                       (5, ["insert", "text"]), (340, [])])
def test_bytes_makes_what_typing_each_byte_makes(pos, flags):
    # Over matches, literals and block edges of a real man page.
    t = disassemble(open("tests/fixtures/8-false.1.gz", "rb").read(), None, "x")
    data = bytes(range(0x41, 0x41 + 23))
    one = build(parse(ed(t, "bytes", str(pos), data.hex(), *flags)))
    each = t
    for i, c in enumerate(data):
        each = ed(each, "type", str(pos + i), str(c), *flags)
    each = build(parse(each))
    # (A letter the file's table has no code for is built anyway, with an
    # error, and reads back as something else: the same either way.)
    assert one.intended == each.intended and one.readback.output == each.readback.output


def test_bytes_into_an_image_still_hand_sets_each():
    t = 'irriflate 3\ncontainer png\npng.ihdr.width 4\npng.ihdr.height 2\npng.ihdr.color 0\n' \
        '\nblock fixed final\n  literal hex 00*10\n'
    t = ed(t, "image", "from-output")
    t2 = ed(t, "bytes", "1", "41", "42")
    assert build(parse(t2)).image_data[1:3] == b"AB"


def test_a_matcher_through_runs_tokenizes_as_tokenize_does():
    rng = random.Random(4)
    words = [b"abc", b"hello ", b"xyz", b"\x00", b"the ", b"q", b"hello the"]
    for _ in range(60):
        history = b"".join(rng.choice(words) for _ in range(rng.randint(0, 9000)))
        mode = rng.choice(["lazy", "greedy", "none"])
        m = Matcher(history, mode)
        before = bytearray(history)
        for _ in range(rng.randint(1, 8)):
            run = b"".join(rng.choice(words) for _ in range(rng.randint(0, 60)))
            if rng.random() < 0.3:
                m.feed(run)                   # a hand-written token's bytes
            else:
                assert m.tokenize(run) == tokenize(run, bytes(before), mode)
            before += run


def test_a_block_of_text_runs_gets_one_matcher(monkeypatch):
    from irriflate.derive import lz77
    made = []
    real = lz77.Matcher.__init__

    def counted(self, *a, **k):
        made.append(1)
        real(self, *a, **k)
    monkeypatch.setattr(lz77.Matcher, "__init__", counted)
    t = disassemble(open("tests/fixtures/8-false.1.gz", "rb").read(), None, "x")
    t = ed(t, "release", "b0")
    made.clear()
    b = build(parse(t))
    assert len(made) == 1 and t.count("\n  text ") > 20
    assert b.readback.output == b.intended


def _fill_reference(freqs, space, L):
    """The fill DP as it was (every k tried): the lengths must not change."""
    syms = sorted(freqs, key=lambda s: (-freqs[s], s))
    n = len(syms)
    f = [max(freqs[s], 0) for s in syms]
    suffix = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix[i] = suffix[i + 1] + f[i]
    layer, history, best = {(0, space >> (L - 1)): (0, None)}, [], None
    for d in range(1, L + 1):
        history.append(layer)
        nxt = {}
        rest_empty = space % (1 << (L - d)) == 0
        for (i, a), (cost, _) in layer.items():
            cost += suffix[i]
            for k in range(0, min(a, n - i) + 1):
                j, left = i + k, a - k
                if j == n:
                    if left == 0 and rest_empty and (best is None or cost < best[0]):
                        best = (cost, d, i, a, k)
                    continue
                if d == L:
                    continue
                na = 2 * left + ((space >> (L - d - 1)) & 1)
                if na > n - j:
                    continue
                if (j, na) not in nxt or cost < nxt[(j, na)][0]:
                    nxt[(j, na)] = (cost, (i, a, k))
        layer = nxt
        if not layer:
            break
    if best is None:
        return None
    _, d, i, a, k = best
    counts = {d: k}
    while d > 1:
        i, a, k = history[d - 1][(i, a)][1]
        d -= 1
        counts[d] = k
    out, pos = {}, 0
    for depth in sorted(counts):
        for _ in range(counts[depth]):
            out[syms[pos]] = depth
            pos += 1
    return out


def test_the_faster_fill_gives_the_same_lengths():
    rng = random.Random(11)
    for _ in range(150):
        L = rng.choice([15, 9, 7, 5, 3])
        n = rng.randint(1, min(40, 1 << L))
        freqs = {s: rng.choice([0, 1, 2, 7, rng.randint(0, 500)])
                 for s in rng.sample(range(300), n)}
        space = rng.choice([1 << L, (1 << L) // 2, rng.randint(1, 1 << L), 3 << (L - 2)])
        try:
            got = fillmod._fill_lengths(freqs, space, L)
        except fillmod.FillError:
            got = None
        if n >= bin(space).count("1") and n <= space:
            assert got == _fill_reference(freqs, space, L)


# ---- H4.7: freeze where a patch took a field's bits ----------------------------------

def test_freeze_a_block_whose_header_bits_a_patch_deleted():
    t = 'irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "n\\x1f~abc"\n  end\n'
    t = ed(t, "bits", "b0.bfinal", "delete", "8")
    before = build(parse(t)).data
    after = ed(t, "freeze", "b0")              # crashed: StopIteration
    assert build(parse(after)).data == before
    assert "  btype 1" in after                # (bfinal: `final` on the block line)


# ---- H4.8: a block that takes the image's bytes keeps taking them ----------------------

FROWN = open("tests/fixtures/10-frown.irr").read()


@pytest.mark.parametrize("steps,same_file", [
    ([("kind", "b0", "stored")], False), ([("kind", "b0", "stored"), ("kind", "b0", "dynamic")], True),
    ([("kind", "b1", "stored"), ("kind", "b1", "fixed")], True), ([("literals", "b0")], False),
    ([("literals", "b0"), ("matches", "b0")], True), ([("freeze", "b0")], True),
    ([("release", "b1")], True),
])
def test_image_blocks_keep_the_output(steps, same_file):
    # kind b0 stored made 600 bytes 1078: b0's bytes were written out as
    # data, and b1's `image` took the image again from its start.
    want = build(parse(FROWN))
    t = FROWN
    for step in steps:
        try:
            t = ed(t, *step)
        except EditError:
            pass
    got = build(parse(t))
    assert got.intended == want.intended
    assert (got.data == want.data) == same_file


def test_image_blocks_say_what_they_wont_do():
    with pytest.raises(EditError, match="image's pixels"):
        ed(FROWN, "freeze", "b0.tokens")
    with pytest.raises(EditError, match="derived already"):
        ed(FROWN, "release", "b0.tokens")
    with pytest.raises(EditError, match="already"):
        ed(FROWN, "matches", "b0")
    assert "  image 478" in ed(FROWN, "kind", "b0", "stored")


# ---- H4.9: freezing a header whose HLIT lies keeps the bytes ----------------------------

def test_freeze_with_a_lying_hlit_keeps_the_bytes():
    # trials/h1-busy.irr: b1 has `hlit 270` over lengths for 266. Frozen,
    # the ops were split where hlit says: distance code 4 lost its length,
    # the derived match was spelled out, and the file grew 70 -> 74 bytes.
    t = open("tests/fixtures/h1-busy.irr").read()
    want = build(parse(t)).data
    for what in ("b1", "b1.header"):
        frozen = ed(t, "freeze", what)
        assert build(parse(frozen)).data == want, what
        assert "\n  litlen " in frozen and "\n  zeros " not in frozen   # lengths, not ops
    with pytest.raises(EditError, match="would change the bytes"):
        ed(t, "freeze", "b1.ops")
    # Without the lie, the ops are frozen as before.
    honest = ed(t, "release", "b1.hlit")
    assert "\n  zeros " in ed(honest, "freeze", "b1.header")


# ---- H4.10 / H4.13: a PNG that stops in a chunk after its IDATs ----------------------

def test_a_cut_stream_in_whole_idats_with_a_lying_iend_disassembles():
    # It got "internal error ... please report it" (H4.10), then the reason
    # in words; since H4.13 the rest of the stream goes after the cut chunk.
    t = disassemble(open("tests/golden/png/rgb8.png", "rb").read(), None, "x")
    t = ed(t, "cut", "4")
    t = ed(t, "bits", "b1.btype", "delete", "2")
    data = build(parse(ed(t, "set", "png.iend.length=65535"))).data
    assert build(parse(disassemble(data, None, "x"))).data == data


def test_an_idat_cut_short_by_its_length_then_a_garbage_chunk_disassembles():
    # 10 bytes duplicated inside the frown PNG's IDAT: a reader takes 229
    # bytes, then a garbage chunk the file ends in. One `idat` line put the
    # rest of the stream right after the first piece: it didn't rebuild.
    d = bytearray(open("tests/fixtures/10-frown.png", "rb").read())
    d[294:294] = d[294:304]
    data = bytes(d)
    text = disassemble(data, None, "x")
    assert build(parse(text)).data == data
    lines = [ln for ln in text.split("\n") if ln.startswith(("idat", "chunk"))]
    assert lines[-2:] == ["idat", lines[-2]] or lines[-1] == "idat"


def test_a_png_shorter_than_its_signature_is_refused_in_words():
    from irriflate.fileformat import FormatError
    with pytest.raises(FormatError, match="8-byte signature"):
        disassemble(b"\x89PN", "png", "x")


# ---- H4.11: joining members keeps the output -----------------------------------------

def test_joining_a_member_whose_matches_reached_back_keeps_the_output():
    # A match in member 1 reaching back before its start reads zeros (each
    # member starts afresh); joined, it copied member 0's bytes instead.
    t = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "abcdef"\n'
         'member\nblock fixed final\n  literal "xy"\n  match 4 5\n  literal "z"\n')
    before = build(parse(t)).intended
    assert before == b"abcdefxy\x00\x00\x00xz"     # 3..5 before member 1: zeros
    joined = ed(t, "member", "remove", "1")
    assert build(parse(joined)).intended == before
    assert "match 4 5" not in joined


# ---- H4.14: a decoder reading on past the stream is said ------------------------------

def test_reading_on_into_file_tail_is_said():
    # A fixed block whose end-of-block isn't in the stream's bytes; the zero
    # bytes after it (file.tail) are the rest of a decoder's reading.
    t = ('irriflate 3\ncontainer raw\n\nblock fixed final\n  literal "ABC"\n'
         '  bits 0b00\n\nfile.tail hex 00*4\n')
    b = build(parse(t))
    notes = [p for p in b.problems if p.message.startswith("decoders read file.tail too")]
    assert notes and notes[0].where == "file.tail" and "ends there" in notes[0].message
    out = zlib.decompressobj(-15).decompress(b.data)
    assert out == b"ABC" and len(b.readback.output) == 3 and not b.readback.ok


# ---- H4.15: typing into a reserved block keeps the rest -------------------------------

def test_typing_into_a_reserved_block_keeps_the_rest():
    t = 'irriflate 3\ncontainer raw\n\nblock reserved final\n  match 258 1\n'
    t = ed(t, "type", "0", "73", "insert")
    assert build(parse(t)).intended == b"I" + bytes(258)


# ---- H4.16: a gzip magic or method, or a zlib CMF, no reader takes is a problem ----------

@pytest.mark.parametrize("container,lie,where,words", [
    ("gzip", "gzip.id1 0", "gzip.id1", "starts 1f 8b"),
    ("gzip", "gzip.id2 0x8c", "gzip.id2", "starts 1f 8b"),
    ("gzip", "gzip.cm 7", "gzip.cm", "only method"),
    ("zlib", "zlib.cmf 0x09", "zlib.cmf", "unknown compression method"),
    ("zlib", "zlib.cmf 0x88", "zlib.cmf", "invalid window size"),
    ("png", "zlib.cmf 0x0f", "zlib.cmf", "unknown compression method"),
])
def test_a_header_no_reader_takes_is_an_error(container, lie, where, words):
    t = f'irriflate 3\ncontainer {container}\n{lie}\n\nblock fixed final\n  text "hello"\n'
    errors = [p for p in build(parse(t)).problems if p.severity == "error" and p.where == where]
    assert errors and words in errors[0].message


@pytest.mark.parametrize("lie,words", [("gzip[1].id2 255", "trailing garbage"),
                                       ("gzip[1].cm 7", "unknown method")])
def test_a_later_member_no_reader_takes_says_what_gzip_does(tmp_path, lie, words):
    t = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  text "hello"\nmember\n'
         f'{lie}\nblock fixed final\n  text "world"\n')
    b = build(parse(t))
    msgs = [p.message for p in b.problems if p.where == lie.split()[0]]
    assert msgs and words in msgs[0] and "after member 0" in msgs[0]
    assert _agrees(_check(tmp_path, t))


# ---- H4.17: freeze bN freezes the parse first --------------------------------------------

def test_freeze_keeps_a_parse_the_frozen_table_would_change():
    # trials/12-yes-n.irr with a byte typed into b1 and its matches found
    # again: frozen header-first, the text was matched again in the table's
    # codes and a `match 4 47` became literals with no code (672 -> 673).
    t = open("tests/fixtures/12-yes-n.irr").read()
    t = ed(t, "type", "398", "187")
    t = ed(t, "matches", "b1")
    want = build(parse(t)).data
    assert build(parse(ed(t, "freeze", "b1"))).data == want
    msg = apply(t, "t.irr", "freeze", ["b1.header"])[1][0]
    assert "the bytes changed" in msg and "freeze b1.tokens first" in msg


# ---- H4.18: a cut at an edge makes an empty block, not one that takes the image -----------

def test_a_new_empty_stored_block_doesnt_take_the_image():
    t = ed(open("tests/golden/legacy/png.irr").read(), "image", "new")
    before = build(parse(t)).intended
    after = ed(t, "cut", "0")
    assert build(parse(after)).intended == before and '  data ""' in after


# ---- H4.19: a container switch joins members as member remove does ---------------------

def test_switching_a_two_member_gzip_to_raw_keeps_the_output():
    t = ('irriflate 3\ncontainer gzip\n\nblock fixed final\n  literal "abcdef"\n  end\n'
         'member\nblock fixed final\n  literal "xy"\n  match 4 5\n  literal "z"\n  end\n')
    before = build(parse(t)).intended
    for kind in ("raw", "zlib", "png"):
        new, changes = apply(t, "t.irr", "container", [kind])
        b = build(parse(new))
        assert b.intended == before and b.readback.output == before, kind
        assert "1 member line and its fields" in changes[0]


# ---- H4.20: an IHDR claiming billions of pixels doesn't hang -----------------------------

def test_a_huge_png_width_doesnt_hang():
    import time
    t = disassemble(open("tests/fixtures/10-frown.png", "rb").read(), None, "x")   # a palette PNG
    t0 = time.time()
    t = ed(t, "set", "png.ihdr.width=4294967295")          # hung: 4 GB a row
    assert time.time() - t0 < 5
    for action in ("new", "from-output"):
        with pytest.raises(EditError, match="too big to write as pixel rows"):
            ed(t, "image", action)
    with pytest.raises(EditError, match="too big to make its data"):
        ed(open("tests/fixtures/10-frown.irr").read(), "set", "png.ihdr.width=4294967295")


# ---- H4.21: freezing a table keeps its count -------------------------------------------

def test_freezing_dist_keeps_an_hdist_an_anchored_op_made():
    t = open("examples/clc-oversubscribed.irr").read()
    t = ed(t, "type", "0", "222")
    t = ed(t, "op", "b0", "set", "5", "zeros", "3")         # @257 zeros 3: into the dists
    want = build(parse(t)).data
    frozen, said_ = apply(t, "t.irr", "freeze", ["b0.dist"])
    assert build(parse(frozen)).data == want and "HDIST 2, as built" in said_[0]


def test_freezing_dist_keeps_hand_set_entries_past_the_table():
    # trials/4-valid.irr: `dist 0..1 0`, a block with no distance codes at
    # all; frozen, dist[1] went and came back derived as 1.
    t = ed(open("examples/printable-valid.irr").read(), "release", "b0.ops")
    assert "dist 0..1 0" in t
    with pytest.raises(EditError, match="already frozen"):   # it is: nothing rewritten
        ed(t, "freeze", "b0.dist")


# ---- H4.22: a patch stays on its block when blocks start at the same place ----------------

def test_a_patch_on_one_of_two_empty_blocks_stays_put():
    t = ('irriflate 3\ncontainer raw\n\nblock dynamic\n  end\nblock dynamic\n  end\n'
         'block fixed final\n  literal "abc"\n  end\n')
    t = ed(t, "bits", "b1.hlit", "overwrite", "0b1")
    want = build(parse(t)).data
    new, changes = apply(t, "t.irr", "set", ["b2.bfinal=1"])     # changes nothing
    assert "patch b1.hlit" in new and not any("follows" in c for c in changes)
    assert build(parse(new)).data == want


def test_freezing_an_image_blocks_header_says_when_the_bytes_change():
    t = ed(FROWN, "cut", "171")
    want = build(parse(t)).data
    new, changes = apply(t, "t.irr", "freeze", ["b0"])
    if build(parse(new)).data != want:
        assert "the bytes changed" in changes[0]
