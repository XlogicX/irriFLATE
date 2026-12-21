"""Derivation: tokens from text, and dynamic headers from tokens."""
import gzip
import random
import re
import zlib

import pytest

from irriflate.derive.lz77 import expand, tokenize
from irriflate.derive.zlibtrees import build_lengths
from irriflate.disasm import disassemble
from irriflate.project import build, parse

HEADER_LINE = re.compile(r"^  (hlit|hdist|hclen|clc|ops|lens|zeros|repeat)\b")


def strip_headers(project_text: str) -> str:
    """Remove every derivable header field from the dynamic blocks."""
    return "\n".join(l for l in project_text.splitlines() if not HEADER_LINE.match(l)) + "\n"


def make(body: str, container: str = "raw"):
    return build(parse(f"irriflate 3\ncontainer {container}\n{body}"))


def raw_deflate(data, level=6, strategy=0, flush=None, pieces=1):
    co = zlib.compressobj(level, zlib.DEFLATED, -15, 9, strategy)
    out, step = b"", max(1, len(data) // pieces)
    for i in range(0, len(data), step):
        out += co.compress(data[i:i + step])
        if flush is not None:
            out += co.flush(flush)
    return out + co.flush()


# ---- derived headers are zlib's headers ------------------------------------------------

@pytest.mark.parametrize("level,strategy", [
    (1, 0), (6, 0), (9, 0), (6, zlib.Z_FILTERED), (6, zlib.Z_HUFFMAN_ONLY), (6, zlib.Z_RLE)])
def test_derived_dynamic_headers_match_zlib(level, strategy):
    """Disassemble zlib's output, delete every dynamic header field, rebuild:
    the derived headers must be the ones zlib wrote, byte for byte."""
    rng = random.Random(level * 100 + strategy)
    words = [b"alpha ", b"beta ", b"gamma ", b"\x00\x01\xff", b"the quick brown fox ", b"zz"]
    seen_dynamic = 0
    for size in (3, 40, 400, 4000) + ((12000,) if strategy in (0, zlib.Z_FILTERED) else ()):
        data = b"".join(rng.choice(words) for _ in range(size))
        comp = raw_deflate(data, level, strategy)
        text = disassemble(comp, "raw")
        seen_dynamic += text.count("block dynamic")
        assert build(parse(strip_headers(text))).data == comp, size
    assert seen_dynamic


def test_derived_headers_match_zlib_across_blocks_and_containers():
    rng = random.Random(8)
    data = b"".join(rng.choice([b"one ", b"two ", b"three ", b"\n"]) for _ in range(20000))
    for comp in (raw_deflate(data, 9, flush=zlib.Z_FULL_FLUSH, pieces=4),
                 gzip.compress(data, 9), zlib.compress(data, 9)):
        text = disassemble(comp)
        assert build(parse(strip_headers(text))).data == comp


def test_lengths_past_15_bits_are_cut_back_like_zlib():
    # Fibonacci frequencies make the natural Huffman code deeper than 15 bits,
    # so zlib's overflow fix-up runs. The derived header must still match.
    fib = [1, 1]
    while len(fib) < 20:            # 20 symbols: a natural depth of 19 bits
        fib.append(fib[-1] + fib[-2])
    data = b"".join(bytes([65 + i]) * n for i, n in enumerate(fib))
    data = bytes(random.Random(1).sample(data, len(data)))
    comp = raw_deflate(data, 9, zlib.Z_HUFFMAN_ONLY)
    text = disassemble(comp, "raw")
    assert "block dynamic" in text
    lengths, _ = build_lengths([0] * 65 + fib + [0] * (286 - 65 - len(fib)), 15)
    assert max(lengths) == 15                          # the limit really was hit
    assert build(parse(strip_headers(text))).data == comp


def test_no_matches_still_gets_two_distance_codes_like_zlib():
    b = make('block dynamic\n  literal "abcabc"\n  end\n')
    blk = b.readback.blocks[0]
    assert blk.hdist == 2 and blk.dist.lengths == (1, 1)
    assert zlib.decompress(b.data, -15) == b"abcabc"


def test_empty_dynamic_block():
    b = make("block dynamic\n  end\n")
    assert zlib.decompress(b.data, -15) == b""
    assert not b.problems


# ---- text ------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["fixed", "dynamic", "stored"])
def test_text_builds_what_it_says(kind):
    text = "hello hello hello world, it's a hello world"
    b = make(f'block {kind}\n  text "{text}"\n')
    assert zlib.decompress(b.data, -15) == text.encode()
    assert not b.problems


def test_text_matches_reach_into_earlier_blocks():
    b = make('block fixed\n  text "a distinctive phrase. "\n'
             'block dynamic\n  text "and again: a distinctive phrase."\n')
    assert zlib.decompress(b.data, -15) == b"a distinctive phrase. and again: a distinctive phrase."
    second = [s for s in b.readback.symbols if s.block == 1 and s.kind == "match"]
    assert any(s.out_pos - s.distance < b.readback.blocks[1].out_start for s in second)


def test_hand_written_tokens_stay_between_text():
    b = make('block fixed\n  text "abc"\n  match 3 3\n  text "xyz"\n')
    assert zlib.decompress(b.data, -15) == b"abcabcxyz"
    kinds = [s.kind for s in b.readback.symbols]
    assert kinds == ["literal"] * 3 + ["match"] + ["literal"] * 3 + ["eob"]


def test_text_with_a_hand_written_end_gets_no_second_end():
    b = make('block fixed\n  text "abc"\n  end\n  bits 0b1\n')
    assert [s.kind for s in b.readback.symbols].count("eob") == 1


@pytest.mark.parametrize("mode", ["none", "greedy", "lazy"])
def test_lz77_modes(mode):
    b = make(f'block dynamic\n  lz77 {mode}\n  text "abcabcabcabc abcabc"\n')
    assert zlib.decompress(b.data, -15) == b"abcabcabcabc abcabc"
    matches = b.readback.blocks[0].n_matches
    assert (matches == 0) == (mode == "none")


def test_lz77_roundtrips_random_input():
    rng = random.Random(3)
    words = [b"alpha ", b"beta ", b"\x00\x01", b"fox "]
    for _ in range(300):
        hist = b"".join(rng.choice(words) for _ in range(rng.randrange(0, 20)))
        data = b"".join(rng.choice(words) for _ in range(rng.randrange(0, 40)))
        for mode in ("greedy", "lazy"):
            assert expand(tokenize(data, hist, mode), hist) == data


# ---- hand-set beside derived -------------------------------------------------------------------

def _lengths(b):
    return b.readback.blocks[0].litlen.lengths


def test_keep_a_hand_set_length_changes_only_that_length():
    base = make('block dynamic\n  text "abracadabra, abracadabra!"\n')
    tweaked = make("block dynamic\n  litlen 'a' 9\n  text \"abracadabra, abracadabra!\"\n")
    before, after = _lengths(base), _lengths(tweaked)
    assert after[ord("a")] == 9
    assert [l for i, l in enumerate(after) if i != ord("a")] == \
           [l for i, l in enumerate(before) if i != ord("a")]
    assert any("incomplete" in p.message for p in tweaked.problems)


def test_a_hlit_lie_on_a_derived_header_changes_only_its_own_bits():
    body = 'block dynamic\n{}  text "derive me a header, derive me a header"\n'
    honest = make(body.format(""))
    liar = make(body.format("  hlit 270\n"))
    assert honest.readback.blocks[0].hlit != 270
    a, b = honest.deflate, liar.deflate
    assert len(a) == len(b)
    diff = [i for i in range(len(a) * 8) if (a[i >> 3] ^ b[i >> 3]) >> (i & 7) & 1]
    hlit_bits = range(3, 8)                       # right after BFINAL and BTYPE
    assert diff and all(i in hlit_bits for i in diff)


def test_hand_set_clc_entry_keeps_the_rest_derived():
    base = make('block dynamic\n  text "clc clc clc clc"\n')
    blk = base.readback.blocks[0]
    sym = next(s for s, l in enumerate(blk.codelen.lengths) if l)
    tweaked = make(f'block dynamic\n  clc {sym}:7\n  text "clc clc clc clc"\n')
    cl2 = tweaked.readback.blocks[0].codelen.lengths
    assert cl2[sym] == 7
    assert [l for s, l in enumerate(cl2) if s != sym] == \
           [l for s, l in enumerate(blk.codelen.lengths) if s != sym]


def test_hand_set_ops_without_clc_derive_the_clc():
    # The dynamic golden's ops, with its clc line left out: the derived
    # code-length code is zlib's for those ops, and the stream still decodes.
    b = make("block dynamic\n  hlit 257\n  hdist 1\n  zeros 65\n  lens 2 2 2\n"
             "  zeros 138\n  zeros 50\n  lens 2 0\n  literal \"ABCABC\"\n  end\n")
    assert zlib.decompress(b.data, -15) == b"ABCABC"


def test_bare_ops_means_hand_set_and_empty():
    # Nothing is written for the ops; the decoder then reads the end-of-block
    # code's bits as length ops, which is the point of writing it this way.
    b = make("block dynamic\n  hlit 257\n  hdist 1\n  clc 0:1 2:1\n  ops\n  end\n")
    assert not [it for it in b.items if it.key[0] == "op"]
    assert b.readback.blocks[0].clen_ops
