"""The editing commands: set, release, freeze, fill, cut, merge, bits, fields."""
import io
import json
import zlib
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from irriflate.cli import main
from irriflate.disasm import disassemble
from irriflate.core.huffman import HuffmanTable
from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply

GOLDEN = Path(__file__).parent / "golden" / "legacy"

TEXT = """irriflate 3
container gzip
gzip.os 3   # unix

block dynamic   # the only block
  text "hello hello hello world, hello world"
"""


def ed(text, command, *args):
    new, changes = apply(text, "t.irr", command, list(args))
    assert changes
    return new


def data(text):
    return build(parse(text)).data


def out(text):
    return build(parse(text)).readback.output


# ---- set / release ---------------------------------------------------------------------------

def test_set_keeps_comments_and_layout():
    t = ed(TEXT, "set", "gzip.os=11", "b0.hlit=270")
    assert "gzip.os 11  # unix" in t
    assert "block dynamic   # the only block" in t
    assert "  hlit 270" in t


def test_set_inserts_missing_container_fields_in_the_right_place():
    t = ed(TEXT, "set", "gzip.mtime=7", "trailer.crc=0x1234")
    lines = t.splitlines()
    assert lines.index("gzip.mtime 7") < lines.index("block dynamic   # the only block")
    assert lines[-1] == "trailer.crc 0x1234" and lines[-2] == ""


def test_set_a_length_in_the_middle_of_a_range_splits_it():
    t = "irriflate 3\nblock dynamic\n  litlen 32..40 7\n  text \"   \"\n"
    t = ed(t, "set", "b0.litlen[35]=5")
    assert "  litlen 32..34 7\n  litlen 35 5\n  litlen 36..40 7" in t


def test_set_and_release_bfinal_handles_the_final_keyword():
    t = "irriflate 3\nblock fixed final  # note\n  text \"x\"\n"
    t2 = ed(t, "set", "b0.bfinal=0")
    assert "block fixed  # note" in t2 and "  bfinal 0" in t2
    t3 = ed(t, "release", "b0.bfinal")
    assert "final" not in t3.split("\n")[1].split("#")[0]
    assert build(parse(t3)).readback.blocks[0].bfinal == 1    # derived: it's the last


def test_set_values_are_checked():
    with pytest.raises(EditError, match="hlit 999 doesn't fit"):
        ed(TEXT, "set", "b0.hlit=999")
    with pytest.raises(EditError, match="no block 3"):
        ed(TEXT, "set", "b3.hlit=260")
    with pytest.raises(EditError, match="gzip has no field zlib.cmf"):
        ed(TEXT, "set", "zlib.cmf=1")


def test_set_a_token_splits_a_literal_run():
    t = "irriflate 3\nblock fixed\n  literal \"abcdef\"\n  end\n"
    t = ed(t, "set", 'b0.tok@2=match 3 2')       # replaces the 'c'
    assert out(t) == b"ab" + b"aba" + b"def"
    assert 'literal "ab"' in t and "match 3 2" in t and 'literal "def"' in t


def test_tokens_inside_text_must_be_frozen_first():
    with pytest.raises(EditError, match="freeze b0.tokens"):
        ed(TEXT, "set", 'b0.tok@3=literal "X"')


def test_setting_one_derived_op_anchors_only_that_one():
    # Was refused ("freeze b0.ops first") before anchored ops.
    t = ed(TEXT, "set", "b0.ops[0]=zeros 3")
    ops = parse(t).blocks[0].ops
    assert len(ops) == 1 and ops[0].at == 0 and not parse(t).blocks[0].ops_set
    t = ed(TEXT, "freeze", "b0.ops")
    t = ed(t, "set", "b0.ops[0]=lens 1")
    assert parse(t).blocks[0].ops[0].kind == "lens"


def test_release_returns_fields_to_derived():
    t = ed(TEXT, "set", "b0.hlit=270", "b0.clc[18]=7")
    t = ed(t, "release", "b0.hlit", "b0.clc[18]")
    assert data(t) == data(TEXT)


def test_release_tokens_turns_them_back_into_text():
    t = "irriflate 3\nblock fixed\n  literal \"abc\"\n  match 3 3\n  literal \"xyz\"\n  end\n"
    t2 = ed(t, "release", "b0.tokens")
    assert 'text "abcabcxyz"' in t2 and out(t2) == b"abcabcxyz"


# ---- freeze: never changes the bytes ------------------------------------------------------------

PROJECTS = [
    TEXT,
    "irriflate 3\nblock dynamic\n  litlen 'e' 9\n  text \"here be dragons, here be dragons\"\n",
    "irriflate 3\nblock fixed\n  text \"abcabcabc\"\nblock dynamic\n  text \"abcabc, again\"\n",
    "irriflate 3\nblock stored\n  data \"raw\"\nblock dynamic\n  text \"raw raw raw\"\n",
]


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("target", ["tokens", "header", "ops", "clc", "litlen", "dist", "block"])
def test_freezing_never_changes_the_bytes(project, target):
    before = data(project)
    for bi, b in enumerate(parse(project).blocks):
        addr = f"b{bi}" if target == "block" else f"b{bi}.{target}"
        try:
            project = ed(project, "freeze", addr)
        except EditError as e:
            assert any(w in str(e) for w in ("already", "is stored", "is fixed", "hand-set"))
            continue
        assert data(project) == before, (addr, project)


def test_freeze_then_release_round_trips():
    t = ed(TEXT, "freeze", "b0.ops")
    t = ed(t, "release", "b0.ops")          # takes the HLIT/HDIST the freeze set with it
    assert "hlit" not in t and "hdist" not in t
    assert data(t) == data(TEXT)


# ---- fill -----------------------------------------------------------------------------------------

def test_fill_completes_the_table_around_a_hand_set_length():
    t = "irriflate 3\nblock dynamic\n  litlen 'e' 9\n  text \"here be dragons, here be dragons\"\n"
    b = build(parse(t))
    with pytest.raises(zlib.error):
        zlib.decompress(b.data, -15)
    t = ed(t, "fill", "b0.litlen")
    b = build(parse(t))
    assert b.readback.blocks[0].litlen.complete
    assert b.readback.blocks[0].litlen.lengths[ord("e")] == 9
    assert zlib.decompress(b.data, -15) == b"here be dragons, here be dragons"


def test_fill_matches_the_design_doc_example():
    # 'a' hand-set to 3 bits; b c e d end fill the other 7/8.
    t = ('irriflate 3\nblock dynamic\n  litlen 97 3\n  text "' +
         "a" * 40 + "b" * 20 + "c" * 15 + "e" * 10 + "d" * 10 + '"\n')
    t = ed(t, "set", "b0.lz77=none")
    t = ed(t, "fill", "b0.litlen")
    lengths = build(parse(t)).readback.blocks[0].litlen.lengths
    assert (lengths[97], lengths[98], lengths[99]) == (3, 2, 2)
    assert sorted((lengths[100], lengths[101], lengths[256])) == [3, 3, 3]


def test_fill_refuses_when_there_is_no_room():
    t = "irriflate 3\nblock dynamic\n  litlen 'a' 1\n  litlen 'b' 1\n  text \"abc\"\n"
    with pytest.raises(EditError, match="no code space left"):
        ed(t, "fill", "b0.litlen")


def test_fill_the_code_length_code():
    t = ed(TEXT, "set", "b0.clc[18]=1")
    t = ed(t, "fill", "b0.clc")
    cl = build(parse(t)).readback.blocks[0].codelen
    assert cl.complete and cl.lengths[18] == 1


# ---- cut / merge ------------------------------------------------------------------------------------

def test_cut_splits_a_block_and_keeps_the_output():
    t = ed(TEXT, "cut", "10")
    b = build(parse(t))
    assert len(b.readback.blocks) == 2 and b.readback.blocks[1].out_start == 10
    assert b.readback.output == out(TEXT)
    assert zlib.decompress(b.data, 31) == out(TEXT)


def test_cut_through_a_match_splits_the_match():
    t = "irriflate 3\nblock fixed\n  literal \"abcd\"\n  match 8 4\n  end\n"
    for pos in (5, 6, 7, 8):
        t2 = ed(t, "cut", str(pos))
        assert out(t2) == b"abcdabcdabcd", pos


def test_cut_a_stored_block():
    t = "irriflate 3\nblock stored\n  data \"0123456789\"\n"
    t2 = ed(t, "cut", "4")
    assert zlib.decompress(data(t2), -15) == b"0123456789"
    assert [blk.stored_len for blk in build(parse(t2)).readback.blocks] == [4, 6]


def test_cut_moves_a_hand_set_bfinal_to_the_new_last_block():
    t = "irriflate 3\nblock fixed final\n  text \"abcdefgh\"\n"
    t2 = ed(t, "cut", "4")
    assert [blk.bfinal for blk in build(parse(t2)).readback.blocks] == [0, 1]


def test_cut_at_an_existing_boundary_makes_an_empty_block():
    # T6.12: a cut where a block already starts is a new empty block there
    # (it used to be refused: "there's already a cut at 10").
    t = ed(TEXT, "cut", "10")
    t2 = ed(t, "cut", "10")
    blocks = build(parse(t2)).blocks
    assert [(bb.out_start, bb.out_end) for bb in blocks][1] == (10, 10)
    assert out(t2) == out(TEXT)
    with pytest.raises(EditError, match="outside the output"):
        ed(t, "cut", "9999")


def test_merge_undoes_a_cut():
    t = ed(ed(TEXT, "cut", "10"), "merge", "b0")
    assert len(build(parse(t)).readback.blocks) == 1
    assert out(t) == out(TEXT)


# ---- bits -----------------------------------------------------------------------------------------

def test_bits_overwrite_flips_exactly_those_bits():
    base = data(TEXT)
    t = ed(TEXT, "bits", "b0.hlit+1", "overwrite", "0b1")
    patched = build(parse(t))
    assert "patch b0.hlit+1 overwrite 0b1" in t
    head = 10 * 8                                         # gzip header
    a, b = base, patched.data
    diff = [i - head for i in range(head, head + 40) if (a[i >> 3] ^ b[i >> 3]) >> (i & 7) & 1]
    assert diff in ([], [4])                              # bit 3+1, if it wasn't 1 already


def test_bits_insert_and_delete():
    t = "irriflate 3\nblock fixed\n  literal \"ab\"\n  end\n"
    plain = build(parse(t))
    ins = build(parse(ed(t, "bits", "b0.tok@1", "insert", "0b10010011")))   # fixed 'c'
    assert ins.readback.output == b"acb"
    dele = build(parse(ed(t, "bits", "b0.tok@1", "delete", "8")))
    assert dele.readback.output == b"a"
    assert plain.readback.output == b"ab"


def test_patch_on_a_missing_field_is_reported_not_dropped():
    # Anchored to the token at output 5; the block only produces 2 bytes now.
    t = "irriflate 3\nblock fixed\n  literal \"ab\"\n  end\npatch b0.tok@5 overwrite 0b1\n"
    b = build(parse(t))
    assert any("isn't in the stream" in p.message for p in b.problems)
    with pytest.raises(EditError, match="isn't a field in the stream"):
        ed("irriflate 3\nblock fixed\n  end\n", "bits", "b0.tok@9", "overwrite", "0b1")


def test_release_patches():
    t = ed(TEXT, "bits", "b0.hlit", "overwrite", "0b1")
    t = ed(t, "release", "patches")
    assert "patch" not in t and data(t) == data(TEXT)


# ---- fields and the CLI ---------------------------------------------------------------------------

def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(list(argv))
    return rc, buf.getvalue()


def test_fields_say_what_is_hand_set(tmp_path):
    p = tmp_path / "p.irr"
    p.write_text(ed(TEXT, "set", "b0.hlit=270", "b0.litlen['e']=9"))
    rc, text = run("fields", "--json", str(p))
    rows = {r["address"]: r for r in json.loads(text)["fields"]}
    assert rows["b0.hlit"]["state"] == "set" and rows["b0.hlit"]["value"] == 270
    assert rows["b0.hdist"]["state"] == "derived"
    assert rows["b0.litlen[101]"] == {"address": "b0.litlen[101]", "value": 9, "state": "set"}
    assert rows["gzip.os"]["state"] == "set" and rows["gzip.mtime"]["state"] == "derived"
    assert rows["b0.tok@0"]["state"] == "derived"


def test_fields_of_a_file_are_all_hand_set():
    rc, text = run("fields", "--json", str(GOLDEN / "dynamic.bin"))
    # BTYPE is a descriptor of the block kind (`block dynamic`), so it's
    # derived even here; everything else is hand-set.
    states = {r["state"] for r in json.loads(text)["fields"] if r["address"] != "b0.btype"}
    assert states == {"set"}


def test_cli_edits_in_place_and_reports(tmp_path):
    p = tmp_path / "p.irr"
    p.write_text(TEXT)
    rc, text = run("set", "--json", str(p), "b0.hlit=270")
    r = json.loads(text)
    assert rc == 0 and r["ok"] and r["changes"] == ["set b0.hlit 270"]
    assert "  hlit 270" in p.read_text()


def test_cli_dry_run_writes_nothing(tmp_path):
    p = tmp_path / "p.irr"
    p.write_text(TEXT)
    rc, text = run("cut", "--dry-run", str(p), "10")
    assert rc == 0 and p.read_text() == TEXT and "(dry run" in text


def test_cli_refuses_a_bad_edit_and_leaves_the_file(tmp_path):
    p = tmp_path / "p.irr"
    p.write_text(TEXT)
    rc, text = run("set", "--json", str(p), "b0.hlit=999")
    assert rc == 1 and not json.loads(text)["ok"]
    assert p.read_text() == TEXT


def test_cli_output_to_another_file(tmp_path):
    p, q = tmp_path / "p.irr", tmp_path / "q.irr"
    p.write_text(TEXT)
    rc, _ = run("freeze", str(p), "b0", "-o", str(q))
    assert p.read_text() == TEXT and data(q.read_text()) == data(TEXT)


def test_insert_tokens_anywhere():
    t = "irriflate 3\nblock fixed\n  text \"abcXYZ\"\n"
    assert out(ed(t, "token", "3", "3,3")) == b"abcabcXYZ"            # legacy l,d
    assert out(ed(t, "token", "6", "match 6 6")) == b"abcXYZabcXYZ"
    m = "irriflate 3\nblock fixed\n  literal \"abcd\"\n  match 8 4\n  end\n"
    assert out(ed(m, "token", "6", "3,1")) == b"abcdabbbbcdabcd"[:6] + b"bbb" + b"cdabcd"
    with pytest.raises(EditError, match="holds 3..258"):
        ed(t, "token", "0", "2,1")
    with pytest.raises(EditError, match="stored"):
        ed("irriflate 3\nblock stored\n  data \"ab\"\n", "token", "1", "3,1")


def test_typing_modes():
    t = "irriflate 3\nblock fixed\n  end\n"
    for i, ch in enumerate("test test"):
        t = ed(t, "type", str(i), str(ord(ch)))
    assert 'literal "test test"' in t and build(parse(t)).readback.blocks[0].n_matches == 0
    t = "irriflate 3\nblock fixed\n  end\n"
    for i, ch in enumerate("test test"):
        t = ed(t, "type", str(i), str(ord(ch)), "text")
    assert 'text "test test"' in t and build(parse(t)).readback.blocks[0].n_matches == 1


def test_literals_and_matches_commands():
    t = "irriflate 3\nblock fixed\n  lz77 greedy\n  text \"test test test\"\n"
    lit = ed(t, "literals", "b0")
    assert build(parse(lit)).readback.blocks[0].n_matches == 0 and out(lit) == out(t)
    back = ed(lit, "matches", "b0")
    assert "lz77" not in back and build(parse(back)).readback.blocks[0].n_matches
    assert out(back) == out(t)


def test_hex_bytes():
    t = "irriflate 3\nblock fixed\n  literal \"ab\"\n  end\n"
    assert out(ed(t, "bytes", "1", "ff", "00")) == b"a\xff\x00"[:1] + b"\xff\x00"
    assert out(ed(t, "bytes", "1", "ff00", "insert")) == b"a\xff\x00b"
    assert out(ed(t, "bytes", "2", "0x80", "0x81")) == b"ab\x80\x81"
    with pytest.raises(EditError, match="not hex bytes"):
        ed(t, "bytes", "0", "zz")


def test_release_header_and_block():
    txt = " ".join((GOLDEN.parent.parent.parent / "LICENSE").read_text()
                   .split())[:3000].encode()
    t = disassemble(zlib.compress(txt, 9)[2:-4])
    assert "  hlit " in t
    t2 = ed(t, "release", "b0.header")
    assert not any(l.strip().split()[0] in ("hlit", "hdist", "hclen", "clc", "lens", "zeros",
                                            "repeat") for l in t2.splitlines() if l.strip())
    assert data(t2) == data(t)                      # zlib's header is the derived one
    t3 = ed(t, "release", "b0")
    assert "  text " in t3 and out(t3) == txt
    with pytest.raises(EditError, match="nothing in b0.header"):
        apply(t2, "", "release", ["b0.header"])
