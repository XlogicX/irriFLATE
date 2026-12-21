"""The disassembler: any file in, a project out that rebuilds it byte for byte."""
import gzip
import io
import random
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from irriflate.core.inflate import inflate
from irriflate.disasm import disassemble
from irriflate.fileformat import FormatError
from irriflate.project import build, parse

GOLDEN = Path(__file__).parent / "golden" / "legacy"


def roundtrip(data: bytes, container: str | None = None) -> str:
    """disassemble() already refuses to return a project that doesn't rebuild
    the input; check it again here so a test failure says so plainly."""
    text = disassemble(data, container)
    assert build(parse(text)).data == data
    return text


def raw_deflate(data: bytes, level=6, strategy=zlib.Z_DEFAULT_STRATEGY, flush=None,
                pieces=1, wbits=-15, zdict=None) -> bytes:
    kw = {"zdict": zdict} if zdict else {}
    co = zlib.compressobj(level, zlib.DEFLATED, wbits, 9, strategy, **kw)
    out, step = b"", max(1, len(data) // pieces)
    for i in range(0, len(data), step):
        out += co.compress(data[i:i + step])
        if flush is not None:
            out += co.flush(flush)
    return out + co.flush()


def samples(rng):
    words = [b"alpha ", b"beta ", b"gamma ", b"\x00\x01\xff", b"the quick brown fox "]
    return [
        b"",
        b"a",
        b"a" * 1000,
        bytes(range(256)) * 3,
        bytes(rng.randrange(256) for _ in range(3000)),
        b"".join(rng.choice(words) for _ in range(3000)),
    ]


# ---- real encoders ---------------------------------------------------------------------

@pytest.mark.parametrize("level,strategy", [
    (0, zlib.Z_DEFAULT_STRATEGY), (1, zlib.Z_DEFAULT_STRATEGY), (6, zlib.Z_DEFAULT_STRATEGY),
    (9, zlib.Z_DEFAULT_STRATEGY), (6, zlib.Z_FIXED), (6, zlib.Z_HUFFMAN_ONLY),
    (6, zlib.Z_RLE), (6, zlib.Z_FILTERED),
])
def test_raw_streams_roundtrip(level, strategy):
    rng = random.Random(level * 10 + strategy)
    for s in samples(rng):
        roundtrip(raw_deflate(s, level, strategy), "raw")


@pytest.mark.parametrize("flush", [zlib.Z_SYNC_FLUSH, zlib.Z_FULL_FLUSH])
def test_multi_block_streams_roundtrip(flush):
    rng = random.Random(9)
    data = b"".join(rng.choice([b"one ", b"two ", b"three "]) for _ in range(5000))
    comp = raw_deflate(data, 9, flush=flush, pieces=5)
    text = roundtrip(comp, "raw")
    assert text.count("\nblock ") > 5      # the flushes add empty stored blocks


def test_zlib_container_roundtrips():
    roundtrip(zlib.compress(b"zlib " * 100, 9))
    roundtrip(zlib.compress(b"", 0))


def test_zlib_preset_dictionary_roundtrips():
    zd = b"hello world, this is the dictionary"
    comp = raw_deflate(b"hello world, hello dictionary", 9, wbits=15, zdict=zd)
    text = roundtrip(comp)
    assert "zlib.dictid" in text
    assert f"0x{zlib.adler32(zd):08x}" in text


def test_gzip_with_name_and_mtime_roundtrips():
    buf = io.BytesIO()
    with gzip.GzipFile("notes.txt", "wb", 9, buf, mtime=1234567890) as f:
        f.write(b"some notes\n" * 40)
    text = roundtrip(buf.getvalue())
    assert 'gzip.name "notes.txt"' in text and "gzip.mtime 1234567890" in text


def test_gzip_with_every_optional_field_roundtrips():
    body = raw_deflate(b"payload payload payload", 9)
    head = bytearray(b"\x1f\x8b\x08\x1e") + struct.pack("<I", 7) + b"\x02\x03"
    head += struct.pack("<H", 4) + b"AB\x00\x00"           # FEXTRA
    head += b"name\x00comment\x00"                          # FNAME, FCOMMENT
    head += struct.pack("<H", zlib.crc32(bytes(head)) & 0xFFFF)   # FHCRC
    data = bytes(head) + body + struct.pack("<II", zlib.crc32(b"payload payload payload"), 23)
    assert gzip.decompress(data) == b"payload payload payload"
    text = roundtrip(data)
    for field in ("gzip.extra", "gzip.xlen 4", 'gzip.name "name"', "gzip.hcrc"):
        assert field in text


def test_bytes_after_the_stream_roundtrip():
    roundtrip(raw_deflate(b"abc" * 30) + b"TRAILING", "raw")
    roundtrip(gzip.compress(b"one") + gzip.compress(b"two"))        # 2nd member as tail
    roundtrip(zlib.compress(b"z") + b"\x00\x01")


def test_nonzero_padding_bits_roundtrip():
    comp = bytearray(raw_deflate(b"pad me", 6, zlib.Z_FIXED))
    tr = inflate(bytes(comp))
    spare = 8 - tr.bit_end % 8
    if spare == 8:
        pytest.skip("stream happens to end on a byte boundary")
    comp[-1] |= 0x80                                   # top spare bit
    text = roundtrip(bytes(comp), "raw")
    assert "bits 0b" in text


@pytest.mark.parametrize("name", ["stored", "fixed", "dynamic", "gzip", "png",
                                  "printablehuff_1", "bloatedhuff"])
def test_legacy_goldens_roundtrip(name):
    roundtrip((GOLDEN / f"{name}.bin").read_bytes())


# ---- what the project says ----------------------------------------------------------------

def test_every_header_field_is_written_out():
    rng = random.Random(2)
    data = bytes(rng.choice(b"abcdefgh \n") for _ in range(4000))
    text = roundtrip(raw_deflate(data, 9), "raw")
    for word in ("block dynamic final", "\n  hlit ", "\n  hdist ", "\n  hclen ", "\n  clc "):
        assert word in text


def test_length_258_as_284_keeps_its_symbol():
    b = build(parse('irriflate 3\nblock fixed\n  literal "a"\n  match 258 1 sym 284\n  end\n'))
    text = roundtrip(b.data, "raw")
    assert "match 258 1 sym 284" in text


def test_a_disassembled_project_reads_back_as_built():
    rng = random.Random(4)
    data = b"".join(rng.choice([b"red ", b"green ", b"blue "]) for _ in range(800))
    from irriflate.verdict import first_divergence
    b = build(parse(roundtrip(gzip.compress(data, 9))))
    assert first_divergence(b.items, b.readback.items, b.readback) is None


# ---- broken streams come back exactly too ---------------------------------------------------

def test_corrupted_streams_roundtrip():
    rng = random.Random(77)
    bases = [raw_deflate(s, lvl, st) for s in (b"hello hello hello world " * 20,
                                                bytes(rng.randrange(256) for _ in range(400)))
             for lvl, st in ((9, 0), (6, zlib.Z_FIXED), (0, 0), (1, zlib.Z_HUFFMAN_ONLY))]
    done = 0
    for base in bases:
        for _ in range(250):
            d = bytearray(base)
            for _ in range(rng.choice((1, 2, 3))):
                i = rng.randrange(len(d) * 8)
                d[i >> 3] ^= 1 << (i & 7)
            disassemble(bytes(d), "raw")   # raises unless it rebuilds exactly
            done += 1
    assert done == 2000


def test_truncated_streams_roundtrip():
    comp = raw_deflate(b"truncate me, truncate me, truncate me please" * 10, 9)
    for n in range(1, len(comp)):
        roundtrip(comp[:n], "raw")


def test_a_header_that_breaks_off_becomes_a_reserved_block():
    # dynamic.bin's header runs to bit 65; three bytes stop it inside the
    # code-length code.
    text = roundtrip((GOLDEN / "dynamic.bin").read_bytes()[:3], "raw")
    assert "block reserved final" in text and "btype 2" in text


def test_gzip_cut_inside_its_trailer_rebuilds():
    # Was refused ("no room for the 8-byte gzip trailer") before file.truncate.
    data = gzip.compress(b"x" * 100)
    text = disassemble(data[:-3])
    assert "file.truncate " + str(len(data) - 3) in text
    assert "trailer.crc" in text and "trailer.isize" in text      # 5 of its 8 bytes


# ---- infgen agrees about what's in the stream -----------------------------------------------

INFGEN = shutil.which("infgen")


def _infgen_tokens(data: bytes, tmp_path) -> list:
    p = tmp_path / "x.raw"
    p.write_bytes(data)
    out = subprocess.run([INFGEN, "-r", "-d", str(p)], capture_output=True).stdout
    toks = []
    for raw in out.split(b"\n"):
        if not raw or raw.startswith(b"!"):
            continue
        word, _, rest = raw.partition(b" ")
        w = word.decode()
        if w in ("last", "fixed", "dynamic", "stored", "end"):
            toks.append((w,))
        elif w == "count":
            toks.append(("count",) + tuple(map(int, rest.split())))
        elif w == "code":
            a, b = rest.split()
            toks.append(("code", int(a), int(b)))
        elif w == "lens":
            toks.extend(("lens", int(x)) for x in rest.split())
        elif w in ("zeros", "repeat"):
            toks.append((w, int(rest)))
        elif w == "match":
            a, b = rest.split()
            toks.append(("match", int(a), int(b)))
        elif w in ("literal", "data"):
            # Numbers, then optionally ' and text to the end of the line.
            while rest:
                if rest.startswith(b"'"):
                    toks.extend(("lit", c) for c in rest[1:])
                    break
                num, _, rest = rest.partition(b" ")
                toks.append(("lit", int(num)))
    return toks


def _our_tokens(data: bytes) -> list:
    tr = inflate(data)
    toks, kind = [], None
    for it in tr.items:
        k = it.key
        if k[0] == "bfinal":
            if kind == 0:
                toks.append(("end",))
            if k[1]:
                toks.append(("last",))
        elif k[0] == "btype":
            kind = k[1]
            toks.append(({0: "stored", 1: "fixed", 2: "dynamic"}[k[1]],))
        elif k[0] == "hclen":
            toks.append(("count", hlit, hdist, k[1]))
        elif k[0] == "hlit":
            hlit = k[1]
        elif k[0] == "hdist":
            hdist = k[1]
        elif k[0] == "clc":
            if k[2]:
                toks.append(("code", k[1], k[2]))
        elif k[0] == "op":
            toks.append(("lens", k[2]) if k[1] < 16 else
                        ("repeat", k[2]) if k[1] == 16 else ("zeros", k[2]))
        elif k[0] == "literal":
            toks.append(("lit", k[1]))
        elif k[0] == "match":
            toks.append(("match", k[1], k[2]))
        elif k[0] == "eob":
            toks.append(("end",))
    if kind == 0:
        toks.append(("end",))
    return toks


@pytest.mark.skipif(INFGEN is None, reason="infgen not installed")
@pytest.mark.parametrize("level,strategy,flush", [
    (0, 0, None), (6, zlib.Z_FIXED, None), (9, 0, None), (6, zlib.Z_RLE, None),
    (9, 0, zlib.Z_FULL_FLUSH),
])
def test_stream_contents_match_infgen(level, strategy, flush, tmp_path):
    """Everything infgen prints, header ops included, must match what the
    read-back decoder (and so the disassembly) sees."""
    rng = random.Random(level + strategy)
    chunks = [b"alpha ", b"beta ", b"gamma delta ", b"\x00\x01\xff", b"it's ", b"\n"]
    for size in (40, 900, 12000):
        data = b"".join(rng.choice(chunks) for _ in range(size))
        comp = raw_deflate(data, level, strategy, flush=flush, pieces=3 if flush else 1)
        assert _our_tokens(comp) == _infgen_tokens(comp, tmp_path), (level, strategy, size)


@pytest.mark.skipif(INFGEN is None, reason="infgen not installed")
@pytest.mark.parametrize("name", ["dynamic", "printablehuff_1", "bloatedhuff"])
def test_legacy_goldens_match_infgen(name, tmp_path):
    data = (GOLDEN / f"{name}.bin").read_bytes()
    assert _our_tokens(data) == _infgen_tokens(data, tmp_path)
