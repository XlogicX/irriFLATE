"""Parsing and building projects."""
import gzip
import struct
import zlib

import pytest

from irriflate.core.policy import ZLIB
from irriflate.project import BuildError, ParseError, build, parse


def make(body: str, container: str = "raw"):
    return build(parse(f"irriflate 3\ncontainer {container}\n{body}"))


# ---- parsing ----------------------------------------------------------------

def test_header_is_required():
    with pytest.raises(ParseError, match="irriflate 3"):
        parse("container raw\n")


@pytest.mark.parametrize("line,msg", [
    ("  hlit 256", "hlit 256 doesn't fit: it holds 257..288"),
    ("  repeat 7", "repeat count 7 doesn't fit: it holds 3..6"),
    ("  zeros18 10", "zeros18 count 10 doesn't fit"),
    ("  clc 19:3", "code-length symbol 19 doesn't fit"),
    ("  lens 16", "code length 16 doesn't fit"),
    ("  match 2 1", "match length 2 doesn't fit"),
    ("  match 3 32769", "match distance 32769 doesn't fit"),
    ("  frob 1", "unknown statement 'frob'"),
])
def test_values_must_fit_their_field(line, msg):
    with pytest.raises(ParseError, match=msg) as e:
        parse(f"irriflate 3\nblock dynamic\n{line}\n")
    assert e.value.line == 3


def test_errors_point_at_their_line():
    with pytest.raises(ParseError) as e:
        parse("irriflate 3\n\n# comment\nblock fixed\n  literal \"ok\"\n  match 3\n")
    assert e.value.line == 6 and "usage: match" in e.value.message


def test_container_fields_are_checked():
    with pytest.raises(ParseError, match="gzip has no field zlib.cmf"):
        parse("irriflate 3\ncontainer gzip\nzlib.cmf 0x78\n")
    with pytest.raises(ParseError, match="1 byte"):
        parse("irriflate 3\ncontainer gzip\ngzip.os 256\n")


def test_lens_shorthand_is_separate_ops():
    p = parse("irriflate 3\nblock dynamic\n  lens 0*3 7 2*2\n")
    assert [(o.kind, o.n) for o in p.blocks[0].ops] == [
        ("lens", 0), ("lens", 0), ("lens", 0), ("lens", 7), ("lens", 2), ("lens", 2)]


def test_literal_forms():
    # `hex` runs until the next quoted string, so numbers go before it.
    p = parse("irriflate 3\nblock fixed\n  literal \"a\\x00\" 10 'z' hex 4142 0a \"!\"\n")
    assert p.blocks[0].tokens[0].data == b"a\x00\nzAB\n!"


def test_symbol_ranges():
    p = parse("irriflate 3\nblock dynamic\n  litlen ' '..'~' 7\n  dist 0..3 2\n")
    b = p.blocks[0]
    assert sorted(b.litlen) == list(range(32, 127))
    assert sorted(b.dist) == [0, 1, 2, 3]


def test_comments_and_quoted_hashes():
    p = parse("irriflate 3  # header\nblock fixed  # a block\n  literal \"#1\"  # not data\n")
    assert p.blocks[0].tokens[0].data == b"#1"


# ---- building -------------------------------------------------------------------

def test_fixed_block_decodes_in_zlib():
    b = make('block fixed\n  literal "hello h"\n  match 11 6\n  literal "world"\n  end\n')
    assert zlib.decompress(b.data, -15) == b"hello hello hello world"
    assert not b.problems


def test_multiple_blocks_bfinal_derived():
    b = make('block stored\n  data "abc"\nblock fixed\n  literal "def"\n  match 6 6\n  end\n')
    assert zlib.decompress(b.data, -15) == b"abcdefabcdef"
    assert [blk.bfinal for blk in b.readback.blocks] == [0, 1]


def test_bfinal_can_lie():
    b = make('block fixed\n  bfinal 0\n  literal "x"\n  end\n')
    assert b.readback.status == "truncated"
    with pytest.raises(zlib.error):
        zlib.decompress(b.data, -15)


def test_btype_can_lie():
    # Built as fixed, claims to be stored: the decoder reads the tokens' bits
    # as LEN and NLEN.
    b = make('block fixed\n  btype 0\n  literal "x"\n  end\n')
    assert b.readback.blocks[0].btype == 0
    assert not b.readback.ok


def test_stored_nlen_is_derived_from_the_data_not_from_a_lying_len():
    b = make('block stored\n  len 2\n  data "abc"\n')
    blk = b.readback.blocks[0]
    assert blk.stored_len == 2
    # NLEN is ~3, the truth, so the decoder sees a mismatch.
    assert any("NLEN" in p.message for p in b.problems)


def test_stored_pad_bits():
    b = make('block stored\n  pad 0b10101\n  data "a"\n')
    assert b.data[0] == 0b10101001       # BFINAL 1, BTYPE 00, then the pad
    assert any("padding bits are not zero" in p.message for p in b.problems)
    with pytest.raises(BuildError, match="doesn't fit"):
        make('block stored\n  pad 32\n  data "a"\n')


def test_too_far_back_and_the_crc_old_gzip_would_compute():
    # The forged-CRC case: a match reaching before the start. The derived CRC
    # is computed over what the permissive read-back produced, zeros included,
    # which is what old gzip computes too.
    b = make('block fixed\n  literal "A"\n  match 3 4\n  end\n', "gzip")
    assert b.readback.output == b"A\0\0\0"
    crc, isize = struct.unpack("<II", b.data[-8:])
    assert crc == zlib.crc32(b"A\0\0\0") and isize == 4
    with pytest.raises(zlib.error):
        gzip.decompress(b.data)          # modern zlib refuses the distance


def test_unencodable_tokens_write_nothing_and_say_so():
    body = """block dynamic
  hlit 257
  hdist 1
  clc 0:1 1:1
  lens 0*65 1 0*190 1 0
  literal "AB"
  match 3 1
  end
"""
    b = make(body)
    msgs = [p.message for p in b.problems]
    assert any("'B': literal symbol 66 has no code" in m for m in msgs)
    assert any("match 3 1: literal/length symbol 257 has no code" in m for m in msgs)
    assert any("distance symbol 0 has no code" in m for m in msgs)
    assert b.readback.output == b"A"


def test_hlit_or_hdist_derives_the_other():
    body = "block dynamic\n  hdist 1\n  clc 0:1 1:1\n  lens 0*65 1 0*190 1 1\n  literal \"A\"\n  match 3 1\n  end\n"
    b = make(body)
    assert b.readback.blocks[0].hlit == 257
    with pytest.raises(BuildError, match="set hlit or hdist"):
        make("block dynamic\n  clc 0:1 1:1\n  lens 0*258\n")


def test_written_lengths_are_checked_against_the_ops():
    body = "block dynamic\n  hlit 257\n  clc 0:1 1:1\n  lens 0*65 1 0*190 1 0\n  litlen 'A' 2\n  literal \"A\"\n  end\n"
    b = make(body)
    assert any("litlen 65 is set to 2 but the length ops make it 1" in p.message
               for p in b.problems)


def test_clc_entry_cut_off_by_hclen():
    body = "block dynamic\n  hlit 257\n  hclen 4\n  clc 0:1 1:1\n  lens 0*256 1 0\n  end\n"
    b = make(body)
    assert any("hclen 4 stops before it" in p.message for p in b.problems)


def test_zlib_container():
    b = make('block fixed\n  literal "zlib!"\n  end\n', "zlib")
    assert zlib.decompress(b.data) == b"zlib!"
    assert b.data[:2] == b"\x78\x01"


def test_gzip_container_with_name():
    b = make('block fixed\n  literal "gz"\n  end\n'
             'gzip.name "file.txt"\n', "gzip")
    assert gzip.decompress(b.data) == b"gz"
    assert b.data[3] == 0x08 and b"file.txt\0" in b.data


def test_png_container_chunks_are_consistent():
    b = make('png.ihdr.width 1\npng.ihdr.height 1\n'
             'block stored\n  data hex 00 112233\n', "png")
    data = b.data
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    i, chunks = 8, []
    while i < len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        t, body = data[i + 4:i + 8], data[i + 8:i + 8 + n]
        crc, = struct.unpack(">I", data[i + 8 + n:i + 12 + n])
        assert crc == zlib.crc32(t + body), t
        chunks.append((t, body))
        i += 12 + n
    assert [t for t, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    assert zlib.decompress(chunks[1][1]) == b"\x00\x11\x22\x33"
    assert not b.problems


def test_zlib_policy_build_stops_where_zlib_would():
    p = parse('irriflate 3\nblock fixed\n  literal "A"\n  match 3 4\n  end\n')
    assert build(p, ZLIB).readback.status == "bad-distance"
