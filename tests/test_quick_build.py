"""quick_build: the lean build for search loops makes exactly what build makes."""
import gzip
import zlib
from pathlib import Path

import pytest

from irriflate.disasm import disassemble
from irriflate.project import build, parse, quick_build
from irriflate.verdict import _WBITS, zlib_verdict

GOLDEN = Path(__file__).parent / "golden"


def corpus():
    for p in sorted((GOLDEN / "legacy").glob("*.irr")):
        yield p.name, p.read_text()
    for p in sorted((GOLDEN / "png").glob("*.png")):
        yield p.name, disassemble(p.read_bytes())
    text = b"hello hello hello, a stream to build quickly. " * 9
    yield "zlib -9", disassemble(zlib.compress(text, 9))
    yield "gzip, two members", disassemble(gzip.compress(text[:100]) + gzip.compress(text[100:]))
    yield "gzip, cut", disassemble(gzip.compress(text)[:40])
    yield "anchored ops", ('irriflate 3\nblock dynamic final\n  @0 zeros 3\n  @101 lens 0\n'
                          '  text "hello world, here be dragons"\n')
    yield "image", ('irriflate 3\ncontainer png\npng.ihdr.width 2\npng.ihdr.height 2\n'
                    'image\n  row ff0000 00ff00\n  row 0000ff ffffff\n  filter 1 paeth\n'
                    'block dynamic final\n')
    yield "patch", ('irriflate 3\nblock fixed final\n  text "abcabcabc"\n'
                    'patch b0.btype overwrite 0b11\n')
    yield "too far", 'irriflate 3\nblock fixed final\n  literal "ab"\n  match 3 5\n  end\n'
    yield "stored + fixed + text", ('irriflate 3\ncontainer zlib\nblock stored\n  data "raw "\n'
                                    'block fixed final\n  text "raw raw raw"\n')


@pytest.mark.parametrize("name, text", list(corpus()), ids=[n for n, _ in corpus()])
def test_quick_build_is_build(name, text):
    p = parse(text)
    b = build(p)
    q = quick_build(p)
    assert q.data == b.data
    assert q.deflate == b.deflate
    assert q.output == b.intended
    z = zlib_verdict(_WBITS[p.container], b.zlib_input)
    assert (q.zlib_ok, q.zlib_error, q.zlib_output) == (z["ok"], z["error"], z["output"])
    if q.zlib_ok:
        assert q.zlib_output == b.readback.output


def test_quick_build_is_several_times_faster():
    import time
    text = disassemble(zlib.compress(b"the quick brown fox jumps over the lazy dog. " * 50, 9))
    p = parse(text)

    def best(f):
        t = []
        for _ in range(15):
            a = time.perf_counter()
            f(p)
            t.append(time.perf_counter() - a)
        return min(t)
    assert best(quick_build) * 2 < best(build)
