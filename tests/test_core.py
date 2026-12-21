"""The parts of the core that irriflate changed from ToeKnife's: the writer,
tables that build whatever the lengths, and decoder policies."""
import random
import zlib

import pytest

from irriflate.core.bitreader import BitReader
from irriflate.core.bitwriter import BitWriter
from irriflate.core.huffman import HuffmanTable, fixed_tables
from irriflate.core.inflate import Decoder
from irriflate.core.policy import PERMISSIVE, ZLIB
from irriflate.core.tables import CODE_LENGTH_ORDER


# ---- writer --------------------------------------------------------------

def test_writer_and_reader_agree():
    rng = random.Random(3)
    items = []
    w = BitWriter()
    for _ in range(2000):
        n = rng.randrange(0, 17)
        v = rng.randrange(1 << n) if n else 0
        if rng.random() < 0.5:
            w.int(v, n)
            items.append(("int", v, n))
        else:
            w.code(v, n)
            items.append(("code", v, n))
    br = BitReader(w.to_bytes())
    for kind, v, n in items:
        if kind == "int":
            assert br.read(n) == v
        else:
            got = 0
            for _ in range(n):
                got = (got << 1) | br.bit()
            assert got == v


def test_writer_refuses_values_that_do_not_fit():
    w = BitWriter()
    with pytest.raises(ValueError):
        w.int(8, 3)
    with pytest.raises(ValueError):
        w.code(-1, 3)


def test_writer_spans_label_what_was_written():
    w = BitWriter()
    w.int(1, 1, "BFINAL")
    w.int(1, 2, "BTYPE")
    with w.span("token"):
        w.code(0b0110001, 7)
        w.int(0, 0)
    assert [(s.label, s.start, s.end) for s in w.spans] == [
        ("BFINAL", 0, 1), ("BTYPE", 1, 3), ("token", 3, 10)]


# ---- tables ---------------------------------------------------------------

def test_rfc_example_codes():
    # RFC 1951 3.2.2: ABCDEFGH with lengths (3, 3, 3, 3, 3, 2, 4, 4)
    t = HuffmanTable((3, 3, 3, 3, 3, 2, 4, 4))
    assert [t.code_str(s) for s in range(8)] == [
        "010", "011", "100", "101", "110", "00", "1110", "1111"]
    assert t.complete and not t.wrapped


def test_incomplete_table_builds_and_says_so():
    t = HuffmanTable((1, 2))
    assert t.incomplete and t.kraft() == (3, 4)
    assert t.code_str(0) == "0" and t.code_str(1) == "10"


def test_oversubscribed_table_builds_anyway():
    t = HuffmanTable((1, 1, 1))
    assert t.oversubscribed and t.kraft() == (3, 2)
    # The third 1-bit code would be 2, which doesn't fit in 1 bit: it wraps
    # to 0 and collides with the first.
    assert t.wrapped == (2,)
    assert t.code_str(2) == "0"


# ---- hand-built streams for the policy tests ------------------------------

def fixed_block(tokens) -> bytes:
    """One final fixed block. tokens: ints (literals), (length, distance), 'end'."""
    from irriflate.core.tables import DISTANCE_BASE, DISTANCE_EXTRA, LENGTH_BASE, LENGTH_EXTRA
    litlen, dist = fixed_tables()
    w = BitWriter()
    w.int(1, 1)
    w.int(1, 2)
    for t in tokens:
        if t == "end":
            w.code(*litlen.codes[256])
        elif isinstance(t, int):
            w.code(*litlen.codes[t])
        else:
            length, distance = t
            li = max(i for i, b in enumerate(LENGTH_BASE) if b <= length)
            w.code(*litlen.codes[257 + li])
            w.int(length - LENGTH_BASE[li], LENGTH_EXTRA[li])
            di = max(i for i, b in enumerate(DISTANCE_BASE) if b <= distance)
            w.code(*dist.codes[di])
            w.int(distance - DISTANCE_BASE[di], DISTANCE_EXTRA[di])
    return w.to_bytes()


def dynamic_block(litlen_lengths: dict, dist_lengths: dict, tokens) -> bytes:
    """One final dynamic block, header sent with plain 4-bit `lens` ops only.

    Every code length 0..15 gets a 4-bit code-length code, so any lengths can be
    written; the tables themselves can be anything.
    """
    hlit = max(257, max(litlen_lengths) + 1)
    hdist = max(1, max(dist_lengths, default=0) + 1)
    cl = [4] * 16 + [0, 0, 0]                      # sixteen 4-bit codes: complete
    clt = HuffmanTable(tuple(cl))
    ll = [litlen_lengths.get(i, 0) for i in range(hlit)]
    dl = [dist_lengths.get(i, 0) for i in range(hdist)]
    lt, dt = HuffmanTable(tuple(ll)), HuffmanTable(tuple(dl))
    w = BitWriter()
    w.int(1, 1)
    w.int(2, 2)
    w.int(hlit - 257, 5)
    w.int(hdist - 1, 5)
    w.int(19 - 4, 4)
    for s in CODE_LENGTH_ORDER:
        w.int(cl[s], 3)
    for v in ll + dl:
        w.code(*clt.codes[v])
    for t in tokens:
        if t == "end":
            w.code(*lt.codes[256])
        else:
            w.code(*lt.codes[t])
    return w.to_bytes()


# ---- policies -------------------------------------------------------------

def test_too_far_back_is_an_error_for_zlib():
    data = fixed_block([ord("A"), (3, 4), "end"])
    with pytest.raises(zlib.error):
        zlib.decompress(data, -15)
    trace = Decoder(data, ZLIB).stream()
    assert trace.status == "bad-distance"


def test_too_far_back_copies_zeros_like_old_gzip():
    data = fixed_block([ord("A"), (3, 4), "end"])
    trace = Decoder(data, PERMISSIVE).stream()
    assert trace.ok
    # 'A' at position 0, then 3 bytes copied from 4 back: positions -3..-1,
    # all before the start, so all zeros.
    assert trace.output == b"A\0\0\0"
    assert any("before the start" in p.message for p in trace.problems)


def test_too_far_back_reads_a_preset_dictionary():
    data = fixed_block([(3, 3), "end"])
    trace = Decoder(data, PERMISSIVE.with_(too_far="dictionary",
                                           dictionary=b"xyz")).stream()
    assert trace.output == b"xyz"
    assert all(p.severity == "note" for p in trace.problems)


def test_incomplete_litlen_table():
    # 'a' 1 bit and end-of-block 2 bits: three quarters of the code space.
    data = dynamic_block({97: 1, 256: 2}, {0: 1}, [97, "end"])
    with pytest.raises(zlib.error, match="invalid literal/lengths set"):
        zlib.decompress(data, -15)
    assert Decoder(data, ZLIB).stream().status == "bad-table"
    trace = Decoder(data, PERMISSIVE).stream()
    assert trace.ok and trace.output == b"a"
    assert any("incomplete (3/4" in p.message for p in trace.problems)


def test_lone_one_bit_code_is_fine():
    data = dynamic_block({97: 1, 256: 1}, {0: 1}, [97, "end"])
    assert zlib.decompress(data, -15) == b"a"
    trace = Decoder(data, ZLIB).stream()
    assert trace.ok and not trace.problems


def test_lone_seven_bit_distance_code_is_rejected_by_zlib():
    # printablehuff_1's distance table, the one zlib refuses.
    data = dynamic_block({97: 1, 256: 1}, {0: 7}, [97, "end"])
    with pytest.raises(zlib.error, match="invalid distances set"):
        zlib.decompress(data, -15)
    assert Decoder(data, ZLIB).stream().status == "bad-table"
    assert Decoder(data, PERMISSIVE).stream().output == b"a"


def test_oversubscribed_litlen_table():
    # 'a', 'b' and end-of-block all 1 bit long. 'b' wraps onto 'a''s code.
    data = dynamic_block({97: 1, 98: 1, 256: 1}, {0: 1}, [97, "end"])
    with pytest.raises(zlib.error):
        zlib.decompress(data, -15)
    assert Decoder(data, ZLIB).stream().status == "bad-table"
    trace = Decoder(data, PERMISSIVE).stream()
    assert any("oversubscribed (3/2" in p.message for p in trace.problems)


def test_stored_nlen_mismatch():
    w = BitWriter()
    w.int(1, 1)
    w.int(0, 2)
    w.int(0, 5)                       # pad to the byte boundary
    w.int(3, 16)
    w.int(0x1234, 16)                 # not ~3
    w.raw(b"abc")
    data = w.to_bytes()
    with pytest.raises(zlib.error):
        zlib.decompress(data, -15)
    assert Decoder(data, ZLIB).stream().status == "bad-stored-len"
    trace = Decoder(data, PERMISSIVE).stream()
    assert trace.output == b"abc"
