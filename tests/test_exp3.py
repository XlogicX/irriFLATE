"""Experiment 3 (experiments/TRACKER.md): findings E3.n, one test or more each."""
import re
import zlib

from irriflate.decoders import _ended
from irriflate.project import build, parse
from irriflate.project.assemble import quick_build
from irriflate.project.edit import apply
from irriflate.verdict import zlib_verdict

DICT = b"the quick brown fox jumps over the lazy dog"
HEAD = 'irriflate 3\ncontainer zlib\nfile.dictionary "the quick brown fox jumps over the lazy dog"\n\n'
# zlib -6 given DICT: "lazy fox, quick dog" is these tokens
ZLIB_PARSE = [("match", 5, 8), ("match", 3, 32), ("literal", b","), ("match", 7, 49),
              ("match", 3, 19)]
HAND = HEAD + ('block fixed final\n  match 5 8\n  match 3 32\n  literal ","\n'
               '  match 7 49\n  match 3 19\n  text "lazy fox"\n')


def ed(text, command, *args):
    new, _ = apply(text, "t.irr", command, list(args))
    return new


def tokens(b, block=0):
    out = []
    for t in b.blocks[block].tokens:
        if t.kind == "match":
            out.append(("match", t.length, t.distance))
        elif t.kind == "literal":
            out.append(("literal", t.data))
    return out


def inflate_with(data: bytes, d: bytes = DICT) -> bytes:
    o = zlib.decompressobj(15, zdict=d)
    out = o.decompress(data) + o.flush()
    assert o.eof
    return out


# ---- E3.1: the assembler's output had zeros where the dictionary's bytes go -------------

def test_text_matches_into_the_dictionary_as_zlib_does():
    b = build(parse(HEAD + 'block fixed final\n  text "lazy fox, quick dog"\n'))
    assert tokens(b) == ZLIB_PARSE
    c = zlib.compressobj(6, zlib.DEFLATED, 15, zdict=DICT)
    zlib_bytes = c.compress(b"lazy fox, quick dog") + c.flush()
    assert b.deflate == zlib_bytes[6:-4]              # byte for byte zlib's block
    assert inflate_with(b.data) == b"lazy fox, quick dog"


def test_text_after_a_dictionary_match_makes_the_text():
    # was `match 5 1`: five copies of the space the dictionary match ends on
    b = build(parse(HEAD + 'block fixed final\n  match 5 8\n  text "\\x00\\x00\\x00\\x00\\x00"\n'))
    assert b.readback.output == b"lazy " + b"\0" * 5
    assert inflate_with(b.data) == b"lazy " + b"\0" * 5


def test_text_after_dictionary_matches_finds_them():
    b = build(parse(HAND))
    assert tokens(b)[-1] == ("match", 8, 19)            # "lazy fox" again, not 8 literals


def test_release_keeps_the_dictionary_bytes():
    t = ed(HAND, "release", "b0.tokens")
    assert "\\x00" not in t
    b = build(parse(t))
    assert b.readback.output == b"lazy fox, quick doglazy fox"
    assert inflate_with(b.data) == b"lazy fox, quick doglazy fox"


def test_quick_build_makes_builds_file():
    q = quick_build(parse(HAND))
    assert q.data == build(parse(HAND)).data
    assert q.zlib_ok and q.output == b"lazy fox, quick doglazy fox"


def test_gzip_text_does_not_match_into_the_dictionary():
    # zlib's deflate takes no dictionary for gzip (no reader could be given it)
    t = HEAD.replace("container zlib", "container gzip") + \
        'block fixed final\n  text "lazy fox, quick dog"\n'
    b = build(parse(t))
    assert all(k == "literal" for k, *_ in tokens(b))
    assert zlib.decompress(b.data, 31) == b"lazy fox, quick dog"


# ---- E3.2: openssl zlib -d exits 0 after an error -------------------------------------

def test_exit_0_with_an_error_said_is_a_rejection():
    err = ("40476CB51E7C0000:error:14800064:lib(41):bio_zlib_read:zlib inflate error:"
           "../crypto/comp/c_zlib.c:477:zlib error: need dictionary")
    r = _ended("openssl zlib", 0, b"", err, False, failed_said=re.compile(r"zlib error: [^\n]*"))
    assert not r.ok and r.exit == 0
    assert r.error == "zlib error: need dictionary (it exits 0 all the same)"
    r = _ended("openssl zlib", 0, b"hello", "", False, failed_said=re.compile(r"zlib error: [^\n]*"))
    assert r.ok


# ---- E3.3: a hand-set FLG without FDICT ------------------------------------------------

def test_flg_without_fdict_writes_no_dictid():
    t = ed(HAND, "set", "zlib.flg=0x01")
    b = build(parse(t))
    assert b.data[:2] == b"\x78\x01"
    assert b.deflate_offset == 2                         # no DICTID after FLG
    words = [p.message for p in b.problems]
    assert not any("FCHECK" in w for w in words)
    assert any("FDICT (0x20) clear" in w for w in words)
    # zlib, handed the dictionary, doesn't use it: "invalid distance too far back"
    z = zlib_verdict(15, b.data, DICT)
    assert not z["ok"] and "too far back" in z["error"]


def test_flg_without_fdict_agrees_with_zlib():
    from irriflate.verdict import report
    t = ed(HAND, "set", "zlib.flg=0x01")
    b = build(parse(t))
    r = report(source="t", kind="project", container="zlib", data=b.data, deflate=b.deflate,
               deflate_offset=b.deflate_offset, trace=b.readback, zlib_input=b.zlib_input,
               problems=b.problems, zdict=DICT)
    assert r["zlib"]["agrees"]


def test_hand_set_dictid_after_flg_without_fdict_is_an_error():
    t = ed(HAND, "set", "zlib.flg=0x01", "zlib.dictid=0x12345678")
    b = build(parse(t))
    assert b.data[2:6] == bytes.fromhex("12345678")
    errors = [p.message for p in b.problems if p.severity == "error"]
    assert any("FDICT bit (0x20) is clear" in e for e in errors)
    assert not any("refuses that dictionary" in p.message for p in b.problems)


def test_derived_flg_still_says_fdict():
    b = build(parse(HAND))
    assert b.data[1] & 0x20 and b.data[2:6] == zlib.adler32(DICT).to_bytes(4, "big")
    assert inflate_with(b.data) == b"lazy fox, quick doglazy fox"


# ---- E3.4: zlib's dictionary refusals, said ------------------------------------------------

def test_need_dictionary_said():
    data = build(parse(HAND)).data
    z = zlib_verdict(15, data)                           # no dictionary given
    assert z["error"].startswith("need dictionary: FDICT is set")


def test_wrong_dictionary_said():
    data = build(parse(HAND)).data
    z = zlib_verdict(15, data, b"another dictionary")
    assert z["error"].startswith("incorrect dictionary:")


# ---- E3.5: a window (CINFO) smaller than a reach into the dictionary ------------------------

def test_cinfo_window_smaller_than_the_reach():
    t = ed(HAND, "set", "zlib.cmf=0x08")                  # CINFO 0: a 256-byte window
    b = build(parse(t))
    assert not any("-byte window" in p.message for p in b.problems)   # 49 back at most
    pad = "x" * 300
    far = ed(t, "set", f'file.dictionary="{pad}the quick brown fox jumps over the lazy dog"')
    far = ed(far, "token", "0", "3,343")                 # the dictionary's first 3 bytes
    b = build(parse(far))
    odd = [p for p in b.problems if "256-byte window" in p.message]
    assert len(odd) == 1 and odd[0].where == "b0.tok@0" and "match 3 343" in odd[0].message
    d = (pad + "the quick brown fox jumps over the lazy dog").encode()
    # what it says: zlib with the header's window (wbits 0) stops, with 32 KB reads
    o = zlib.decompressobj(0, zdict=d)
    try:
        o.decompress(b.data)
        raise AssertionError("wbits 0 read past its window")
    except zlib.error as e:
        assert "too far back" in str(e)
    assert inflate_with(b.data, d)[:3] == b"xxx"


def test_full_window_says_nothing():
    b = build(parse(HAND))
    assert not any("-byte window" in p.message for p in b.problems)


# ---- E3.7: zlib never copies from the window's first byte ------------------------------------

def test_no_match_copies_from_the_first_byte():
    # zlib's hash chains end at position 0: "hello h", then 10 from 6 back
    b = build(parse('irriflate 3\ncontainer raw\n\nblock fixed final\n  text "hello hello hello"\n'))
    assert tokens(b) == [("literal", b"hello h"), ("match", 10, 6)]
    c = zlib.compressobj(6, zlib.DEFLATED, -15, 8, zlib.Z_FIXED)
    assert c.compress(b"hello hello hello") + c.flush() == b.deflate


def test_the_hunt_parity_case_is_zlibs():
    # trials/HUNT.md: irriflate's first match was 65,32 where zlib's is 64,32
    from irriflate.project.edit import bytes_text
    data = bytes(range(32)) * 3 + b"\0" * 600 + b"lulwut?\n" * 4
    b = build(parse(f"irriflate 3\ncontainer raw\n\nblock fixed final\n  text {bytes_text(data)}\n"))
    assert ("match", 64, 32) in tokens(b)
    for level in (4, 5, 6, 9):
        c = zlib.compressobj(level, zlib.DEFLATED, -15, 8, zlib.Z_FIXED)
        assert c.compress(data) + c.flush() == b.deflate, level


def test_nor_from_the_dictionarys_first_byte():
    b = build(parse(HEAD + 'block fixed final\n  text "the quick brown fox"\n'))
    assert tokens(b)[0] == ("literal", b"t")
    c = zlib.compressobj(6, zlib.DEFLATED, 15, zdict=DICT)
    assert b.deflate == (c.compress(b"the quick brown fox") + c.flush())[6:-4]


# ---- E3.6: an empty dictionary is a dictionary -------------------------------------------------

def test_an_empty_dictionary_is_handed_to_zlib():
    from irriflate.project.containers import zdict_of
    t = 'irriflate 3\ncontainer zlib\nfile.dictionary ""\n\nblock fixed final\n  text "hi hi hi"\n'
    p = parse(t)
    assert zdict_of(p) == b"" and zdict_of(parse(HAND.replace(HEAD.splitlines()[2] + "\n", ""))) is None
    b = build(p)
    assert b.data[1] & 0x20 and b.data[2:6] == b"\0\0\0\1"      # FDICT, the empty one's Adler-32
    assert zlib_verdict(15, b.data, b"")["ok"]                     # handed b"": reads it
    assert zlib_verdict(15, b.data)["error"].startswith("need dictionary")


# ---- P9: a preset dictionary from a file ----------------------------------------------------------

def _dict_project(tmp_path, line='file.dictionary file "dict.bin"'):
    (tmp_path / "dict.bin").write_bytes(DICT)
    path = tmp_path / "p.irr"
    text = HAND.replace(HEAD.splitlines()[2], line)
    path.write_text(text)
    return parse(text, str(path)), str(path), text


def test_a_dictionary_from_a_file_next_to_the_project(tmp_path):
    p, path, _ = _dict_project(tmp_path)
    v = p.fields["file.dictionary"]
    assert v.value == DICT and v.source == "dict.bin" and not v.error
    b = build(p)
    assert b.data == build(parse(HAND)).data                      # the same as the bytes inline
    assert inflate_with(b.data) == b"lazy fox, quick doglazy fox"


def test_a_dictionary_file_that_isnt_there_is_an_error_not_a_crash(tmp_path):
    p, _, _ = _dict_project(tmp_path, 'file.dictionary file "nope.bin"')
    assert p.fields["file.dictionary"].value == b""
    errors = [x.message for x in build(p).problems if x.severity == "error"]
    assert any("can't read nope.bin: no such file or directory" in e for e in errors)


def test_set_writes_the_file_form(tmp_path):
    _, path, text = _dict_project(tmp_path)
    t = apply(text, path, "set", ['file.dictionary=file "other.bin"'])[0]
    assert 'file.dictionary file "other.bin"' in t
    (tmp_path / "other.bin").write_bytes(b"x" * 10)
    assert parse(t, path).fields["file.dictionary"].value == b"x" * 10


def test_check_matrix_and_disasm_take_a_dictionary_file(tmp_path):
    import pytest
    from irriflate.cli import check_report, read_dictionary
    from irriflate.disasm import disassemble
    from irriflate.fileformat import FormatError
    _, path, text = _dict_project(tmp_path)
    zz = tmp_path / "p.zz"
    zz.write_bytes(build(parse(text, path)).data)
    d = read_dictionary(str(tmp_path / "dict.bin"))
    r = check_report(str(zz), dictionary=d)
    assert r["readback"]["ok"] and r["zlib"]["ok"] and r["readback"]["output_size"] == 27
    assert not check_report(str(zz))["zlib"]["ok"]               # need dictionary
    dis = disassemble(zz.read_bytes(), None, str(zz), dictionary=d)
    assert f'file.dictionary file "{d[0]}"' in dis and "trailer.adler" not in dis
    assert build(parse(dis)).data == zz.read_bytes()
    with pytest.raises(FormatError, match="a project names its own"):
        check_report(path, dictionary=d)


# ---- P10: Perl and Tcl handed the dictionary in the matrix --------------------------------------

def test_perl_and_tcl_take_the_dictionary():
    import shutil
    import pytest
    from irriflate import decoders
    if not (shutil.which("perl") and shutil.which("tclsh")):
        pytest.skip("needs perl and tclsh")
    b = build(parse(HAND))
    rows = {r.name: r for r in decoders.run("zlib", b.data, b.zlib_input, b.readback.output,
                                            deflate=b.deflate, dictionary=DICT)}
    for name in ("Perl Compress::Raw::Zlib + dictionary", "Tcl zlib stream + dictionary"):
        assert rows[name].ok and rows[name].same, name
    rows = {r.name: r for r in decoders.run("zlib", b.data, b.zlib_input, b.readback.output,
                                            deflate=b.deflate)}
    assert not rows["Tcl zlib"].ok and "need dictionary" in rows["Tcl zlib"].error


def test_node_reads_a_dictionary_too_big_for_an_argument():
    import shutil
    import pytest
    from irriflate import decoders
    if not shutil.which("node"):
        pytest.skip("needs node")
    big = bytes(range(256)) * 400 + DICT                          # 102,443 bytes: 200 KB of hex
    t = ("irriflate 3\ncontainer raw\n\nblock fixed final\n  match 5 8\n  end\n")
    b = build(parse(t + f"file.dictionary hex {big.hex()}\n"))
    [node] = [r for r in decoders.run("raw", b.data, b.zlib_input, b.readback.output,
                                      deflate=b.deflate, dictionary=big)
              if r.name.startswith("node")]
    assert node.ok and node.output == b"lazy "


# ---- E3.8: a message fragment ends after a non-final block, no phantom block ---------------------

def test_non_final_message_fragment_has_no_phantom_block():
    # A permessage-deflate message: a non-final fixed block then a sync flush
    # (empty stored block, BFINAL=0) that ends exactly on a byte boundary.
    # The read-back must not invent a zero-width "?" block for the next header.
    t = ('irriflate 3\ncontainer raw\n\n'
         'block fixed\n  bfinal 0\n  text "hello"\n  end\n\n'
         'block stored\n  bfinal 0\n  data ""\n')
    tr = build(parse(t)).readback
    assert tr.data[-4:] == b"\x00\x00\xff\xff"              # the sync-flush marker
    assert tr.status == "truncated"
    assert len(tr.blocks) == 2                              # fixed + sync flush, no phantom
    assert all(blk.bit_end > blk.bit_start for blk in tr.blocks)  # no backwards range
    assert all(blk.btype_name != "?" for blk in tr.blocks)
    assert "ends after a block with BFINAL=0" in (tr.error or "")
    assert zlib.decompressobj(wbits=-15).decompress(tr.data) == b"hello"


def test_mid_block_truncation_still_reports_a_partial_block():
    # A non-final fixed block with padding bits: the next read consumes the
    # padding and starts a (partial) block, so that block is kept and the old
    # wording stays -- the phantom guard must not fire here.
    t = 'irriflate 3\ncontainer raw\n\nblock fixed\n  bfinal 0\n  literal "x"\n  end\n'
    tr = build(parse(t)).readback
    assert tr.status == "truncated"
    assert "ran out of bits before the last block ended" in (tr.error or "")
    assert len(tr.blocks) == 2 and tr.blocks[1].fields       # the partial next block, kept


# ---- P11: a session -- one LZ77 window kept across messages ------------------------------------

SESSION = ('irriflate 3\ncontainer session\n\n'
           'message\n  text "hello "\n'
           'message\n  text "hello world"\n')


def test_session_keeps_the_window_across_messages():
    import pytest
    p = parse(SESSION)
    assert p.container == "session" and len(p.messages) == 2
    # two content blocks + two derived sync-flush blocks
    assert len(p.blocks) == 4
    b = build(p)
    # message 2 copied "hello " from message 1 (context takeover): a match in
    # message 2's content block copies from before that block's own output.
    idx = p.messages[1].value
    m2_start = b.readback.blocks[idx].out_start
    assert any(s.kind == "match" and s.block == idx and s.out_pos - s.distance < m2_start
               for s in b.readback.symbols)
    assert b.readback.output == b"hello hello world"
    assert b.readback.status == "end"                 # last block final: a complete stream
    # one plain decoder reads the whole conversation
    assert zlib.decompress(b.data, -15) == b"hello hello world"
    # every message is byte-aligned by a sync flush ending 00 00 ff ff
    assert b.data.endswith(b"\x00\x00\xff\xff")
    with pytest.raises(Exception):
        zlib.decompress(b"nonsense", -15)


def test_session_message_three_copies_message_one():
    # the 3b-session demo: message 3 is identical to message 1 and, with the
    # window kept, is one match reaching back past message 2 into message 1.
    t = ('irriflate 3\ncontainer session\n\n'
         'message\n  text "abcdefghij"\n'
         'message\n  text "0123456789"\n'
         'message\n  text "abcdefghij"\n')
    p = parse(t)
    b = build(p)
    assert b.readback.output == b"abcdefghij0123456789abcdefghij"
    assert zlib.decompress(b.data, -15) == b"abcdefghij0123456789abcdefghij"
    # message 3 repeats message 1, 20 bytes back in the kept window: a literal
    # 'a' (zlib never copies from the window's first byte, E3.7) then match 9,20.
    idx = p.messages[2].value
    m3syms = [s for s in b.readback.symbols if s.kind == "match" and s.block == idx]
    assert any(s.distance == 20 and s.length == 9 for s in m3syms)


def test_session_errors():
    import pytest
    with pytest.raises(Exception, match="messages are a session's"):
        parse('irriflate 3\ncontainer raw\n\nmessage\n  text "x"\n')
    with pytest.raises(Exception, match="written with .message., not .block"):
        parse('irriflate 3\ncontainer session\n\nblock fixed\n  text "x"\n')
    with pytest.raises(Exception, match="at least one .message"):
        parse('irriflate 3\ncontainer session\n')
    with pytest.raises(Exception, match="members are gzip's"):
        parse('irriflate 3\ncontainer session\n\nmessage\n  text "x"\nmember\n')
    # switching a project into or out of a session isn't supported
    with pytest.raises(Exception, match="written by hand with .message"):
        apply('irriflate 3\ncontainer raw\n\nblock fixed final\n  text "x"\n',
              "t.irr", "container", ["session"])


def test_session_in_the_matrix_reads_as_one_raw_stream():
    from irriflate import decoders
    b = build(parse(SESSION))
    rows = decoders.run("session", b.data, b.zlib_input, b.readback.output, deflate=b.deflate)
    [py] = [r for r in rows if r.name.startswith("python zlib")]
    assert py.ok and py.output == b"hello hello world"
