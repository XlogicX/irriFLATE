"""decode_at and token_bits against the read-back decoder."""
from pathlib import Path

from irriflate.core.tokenbits import decode_at, token_bits
from irriflate.project import build, load

GOLDEN = Path(__file__).parent / "golden" / "legacy"


def _stream_bits(data, a, b):
    return [(data[p >> 3] >> (p & 7)) & 1 for p in range(a, b)]


def test_decode_at_the_first_token_is_the_read_back():
    b = build(load(str(GOLDEN / "dynamic.irr")))
    blk, syms = b.readback.blocks[0], b.readback.symbols
    toks, why = decode_at(b.deflate, syms[0].bit_start, blk.litlen, blk.dist, 1000)
    assert why == "end" and len(toks) == len(syms)
    for t, s in zip(toks, syms):
        assert t["bits"] == [s.bit_start, s.bit_end]
        assert t["kind"] == {"eob": "end"}.get(s.kind, s.kind)
        if s.kind == "match":
            assert (t["length"], t["distance"]) == (s.length, s.distance)


def test_token_bits_are_the_written_bits(tmp_path):
    p = tmp_path / "m.irr"
    p.write_text('irriflate 3\ncontainer raw\nblock dynamic final\n'
                 '  literal "abcabc"\n  match 10 3\n  match 40 6\n  literal "z"\n  end\n')
    b = build(load(str(p)))
    blk = b.readback.blocks[0]
    for s in b.readback.symbols:
        tok = {"literal": ("literal", s.literal), "eob": ("end",),
               "match": ("match", s.length, s.distance)}[s.kind]
        assert token_bits(tok, blk.litlen, blk.dist) == _stream_bits(b.deflate, s.bit_start,
                                                                       s.bit_end)


def test_decode_at_any_offset_stops_cleanly():
    b = build(load(str(GOLDEN / "dynamic.irr")))
    blk = b.readback.blocks[0]
    for bit in range(0, 8 * len(b.deflate)):
        toks, why = decode_at(b.deflate, bit, blk.litlen, blk.dist, 50)
        assert why in ("end", "eof", "bad-code", "bad-symbol", "max")


# P1 (experiments 1a/1b): stop where the read is in step, a match's parts,
# what failed, end_bit to the bit.

def _text_block():
    """A zlib -9 dynamic block of text, as irriflate reads it back: shifted
    reads of it meet the block's own at a token, at a distance code, read a
    false end or run off the end."""
    import zlib
    from irriflate.disasm import disassemble
    from irriflate.project import parse
    text = "".join(f"line {i}: the quick brown fox jumps over the lazy dog, {i * i} times\n"
                   for i in range(40)).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    b = build(parse(disassemble(c.compress(text) + c.flush(), None, "t")))
    syms = [s for s in b.readback.symbols if s.block == 0]
    starts = {s.bit_start for s in syms}
    dstarts = {f.start for s in syms if s.kind == "match" for f in s.fields
               if f.label == "dist code"}
    return b, b.readback.blocks[0], syms, starts, dstarts


def _pack(bits):
    out = bytearray((len(bits) + 7) // 8)
    for i, v in enumerate(bits):
        out[i >> 3] |= v << (i & 7)
    return bytes(out)


def _codebits(table, sym):
    code, n = table.codes[sym]
    return [(code >> (n - 1 - i)) & 1 for i in range(n)]


def test_stop_at_stops_where_the_read_is_in_step():
    from collections import Counter
    b, blk, syms, starts, dstarts = _text_block()
    data, seen = b.deflate, Counter()
    by_start = {s.bit_start: i for i, s in enumerate(syms)}
    by_dist = {f.start: i for i, s in enumerate(syms) if s.kind == "match" for f in s.fields
               if f.label == "dist code"}
    for p in range(syms[0].bit_start, syms[-1].bit_end):
        toks, why = decode_at(data, p, blk.litlen, blk.dist, None, stop_at=starts,
                              stop_at_dist=dstarts)
        plain, pwhy = decode_at(data, p, blk.litlen, blk.dist, 100_000)
        if p in starts:
            assert (toks, why) == ([], "stop")
            continue
        if why != "stop":
            assert (toks, why) == (plain, pwhy)     # never in step: the plain read
            seen[why] += 1
            continue
        last = toks[-1]
        body = toks[:-1] if last["kind"] == "length" else toks
        assert plain[:len(body)] == body
        assert all(t["bits"][0] not in starts for t in body)
        assert all(t["parts"]["distance"][0] not in dstarts for t in body
                   if t["kind"] == "match")
        rest = plain[len(body):]
        if last["kind"] == "length":
            # the length half of a match whose distance code is the block's
            m = rest[0]
            assert last["bits"][1] in dstarts and m["kind"] == "match"
            assert m["parts"]["length"] == last["bits"] and m["length"] == last["length"]
            i, rest = by_dist[last["bits"][1]] + 1, rest[1:]
            seen["stop at a distance code"] += 1
        else:
            i = by_start[last["bits"][1]]
            seen["stop"] += 1
        # from there it reads what the block says, to its end
        assert [t["bits"] for t in rest] == [[s.bit_start, s.bit_end] for s in syms[i:]]
    assert seen["stop"] > 500 and seen["stop at a distance code"] > 50
    assert seen["end"] and seen["eof"]


def test_a_matchs_parts_and_no_token_limit():
    b, blk, syms, _, _ = _text_block()
    toks, why = decode_at(b.deflate, syms[0].bit_start, blk.litlen, blk.dist, None)
    assert why == "end" and len(toks) == len(syms)
    n = 0
    for t, s in zip(toks, syms):
        if s.kind == "match":
            d = next(f.start for f in s.fields if f.label == "dist code")
            assert t["parts"] == {"length": [s.bit_start, d], "distance": [d, s.bit_end]}
            n += 1
    assert n > 20


def test_error_tokens_say_which_table_symbol_and_bit():
    from irriflate.core.huffman import HuffmanTable, fixed_tables
    L, D = fixed_tables()
    # literal/length 286: a fixed table has a code for it, meaning nothing
    toks, why = decode_at(_pack(_codebits(L, 97) + _codebits(L, 286)), 0, L, D)
    assert why == "bad-symbol" and toks[0]["literal"] == 97
    assert toks[1] == {"kind": "error", "bits": [8, 16], "table": "litlen", "symbol": 286,
                       "at": 8}
    # distance 30 after length 3: the error is at the distance code
    toks, why = decode_at(_pack(_codebits(L, 257) + _codebits(D, 30)), 0, L, D)
    assert why == "bad-symbol" and toks == [
        {"kind": "error", "bits": [0, 12], "table": "dist", "symbol": 30, "at": 7,
         "length": 3, "sym": 257}]
    # bits that are no code: an incomplete table, then a table with no codes
    lens = [0] * 288
    lens[97] = 1                                   # '0' is 'a', '1' is nothing
    toks, why = decode_at(_pack([0, 1]), 0, HuffmanTable(lens), D)
    assert why == "bad-code" and toks[1] == {"kind": "error", "bits": [1, 1],
                                             "table": "litlen", "symbol": None, "at": 1}
    lens[257] = 1                                  # '1' is length 3
    toks, why = decode_at(_pack([1, 0]), 0, HuffmanTable(lens), HuffmanTable([0] * 30))
    assert why == "bad-code" and toks == [
        {"kind": "error", "bits": [0, 1], "table": "dist", "symbol": None, "at": 1,
         "length": 3, "sym": 257}]


def test_end_bit_is_a_bit_not_a_byte():
    from irriflate.core.huffman import fixed_tables
    L, D = fixed_tables()
    data = _pack(_codebits(L, 97) + _codebits(L, 98) + [0] * 8)   # 'a' 'b', 8 bits each
    for end, want in ((7, []), (8, [97]), (15, [97]), (16, [97, 98])):
        toks, why = decode_at(data, 0, L, D, end_bit=end)
        assert why == "eof" and [t["literal"] for t in toks] == want, end
