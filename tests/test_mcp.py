"""The MCP server's tools, called directly, and once through a real stdio session."""
import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

from irriflate import mcp_server as M

GOLDEN = Path(__file__).parent / "golden" / "legacy"


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "t.irr"
    p.write_text((GOLDEN / "dynamic.irr").read_text())
    return str(p)


def test_check_build_disasm_fields(project, tmp_path):
    r = M.check(project, with_output=True)
    assert r["zlib"]["ok"] and r["readback"]["output"]["size"] == r["readback"]["output_size"]
    out = tmp_path / "t.deflate"
    b = M.build(project, str(out))
    assert b["zlib_ok"] and out.read_bytes().hex() == b["bytes"]["hex"]
    d = M.disasm(str(out), str(tmp_path / "back.irr"))
    assert (tmp_path / "back.irr").read_text() == d["project_text"]
    f = M.fields(project, prefix="b0.h")
    assert {r["address"] for r in f["fields"]} == {"b0.hlit", "b0.hdist", "b0.hclen"}


def test_edit_in_place_dry_run_and_refusal(project):
    before = Path(project).read_text()
    r = M.edit(project, "set", ["b0.hlit=270"], dry_run=True)
    assert r["ok"] and "hlit 270" in r["text"] and Path(project).read_text() == before
    r = M.edit(project, "set", ["b0.hlit=270"])
    assert r["ok"] and "hlit 270" in Path(project).read_text()
    r = M.edit(project, "set", ["b0.nonsense=1"])
    assert not r["ok"] and "can't set" in r["error"]


def test_evaluate_and_the_quine_measure():
    r = M.evaluate('irriflate 3\nblock fixed final\n  text "hello hello"\n')
    assert r["zlib_ok"] and bytes.fromhex(r["output"]["hex"]) == b"hello hello"
    assert r["stream_vs_output"] == {"equal_prefix": 0, "same": False}


def test_explain_bytes(project):
    r = M.explain_bytes(project, 0, 1)
    assert [x["offset"] for x in r["bytes"]] == [0, 1]
    assert [f["address"] for f in r["bytes"][0]["fields"]][:2] == ["b0.bfinal", "b0.btype"]


def test_hex_is_capped():
    big = M._hex(bytes(M.HEX_CAP + 10))
    assert big["cut"] and len(big["hex"]) == 2 * M.HEX_CAP and big["size"] == M.HEX_CAP + 10


def test_errors_are_results():
    safe = M._safe(M.check)
    r = safe("/nonexistent/file")
    assert r["ok"] is False and "FileNotFoundError" in r["error"]


@pytest.mark.skipif(pytest.importorskip("mcp") is None, reason="no mcp package")
def test_a_real_stdio_session(project):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    exe = shutil.which("irriflate", path=str(Path(sys.executable).parent))

    async def run():
        params = StdioServerParameters(command=exe, args=["mcp"])
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                assert init.server_info.name == "irriflate"
                names = {t.name for t in (await s.list_tools()).tools}
                assert names == {f.__name__ for f in M.TOOLS}
                res = await s.call_tool("edit", {"project": project, "command": "set",
                                                 "args": ["b0.hdist=5"]})
                body = res.structured_content or json.loads(res.content[0].text)
                return body.get("result", body)
    body = asyncio.run(run())
    assert body["ok"] and "hdist 5" in Path(project).read_text()


def test_side_by_side(tmp_path):
    p = tmp_path / "m.irr"
    p.write_text('irriflate 3\ncontainer raw\nblock dynamic final\n'
                 '  literal "\\x05abc"\n  match 6 3\n  end\n')
    r = M.side_by_side(str(p))
    assert r["summary"]["output"] == 10  # HLIT > 257 here, so byte 0 differs
    lines = r["table"].splitlines()[1:]
    assert len(lines) == r["summary"]["stream"] and not r["cut"]
    assert lines[0].split()[2] == "05"
    assert "b0.bfinal=1 [0]" in lines[0] and "tok@0 lit 0x05" in lines[0]
    assert "tok@4+5 match 6,3" in lines[9]
    assert M.side_by_side(str(p), 2, 3)["table"].count("\n") == 2


def test_tokens_at(project):
    r = M.tokens_at(project, 0, 3)
    assert r["count"] >= 1 and r["stopped"] in ("end", "eof", "bad-code", "bad-symbol", "max")
    from irriflate.project import build, load
    b = build(load(project))
    s0 = b.readback.symbols[0]
    r = M.tokens_at(project, s0.bit_start, 2)
    assert r["tokens"].splitlines()[0].split()[0] == f"{s0.bit_start // 8}:{s0.bit_start % 8}..{s0.bit_end // 8}:{s0.bit_end % 8}"
    r = M.tokens_at(project, 0, 5, hex="ffff")
    assert r["stopped"] in ("eof", "bad-code", "bad-symbol", "end", "max")


def test_tokens_at_until_in_step(tmp_path):
    """P1: one call says where a shifted read is back in step with the block's."""
    import zlib
    from irriflate.core.tokenbits import decode_at
    from irriflate.disasm import disassemble
    from irriflate.project import build, load
    text = "".join(f"line {i}: the quick brown fox jumps over the lazy dog, {i * i} times\n"
                   for i in range(40)).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    p = tmp_path / "t.irr"
    p.write_text(disassemble(c.compress(text) + c.flush(), None, "t"))
    b = build(load(str(p)))
    blk, syms = b.readback.blocks[0], b.readback.symbols
    starts = {s.bit_start: s for s in syms}
    dstarts = {f.start: s for s in syms if s.kind == "match" for f in s.fields
               if f.label == "dist code"}
    kinds = {}
    for bit in range(syms[0].bit_start, syms[-1].bit_end):
        if bit in starts:
            continue
        toks, why = decode_at(b.deflate, bit, blk.litlen, blk.dist, None, stop_at=starts,
                              stop_at_dist=dstarts)
        k = "dist" if why == "stop" and toks[-1]["kind"] == "length" else why
        kinds.setdefault(k, (bit, toks))
    bit, toks = kinds["stop"]
    at = toks[-1]["bits"][1]
    r = M.tokens_at(str(p), bit, until_in_step=True)
    n = len(toks)
    assert r["in_step"] == (f"back in step at bit {at} (b0.tok@{starts[at].out_pos}) "
                            f"after {n} token{'' if n == 1 else 's'}")
    assert r["in_step_bit"] == at == r["next_bit"] and r["stopped"] == "stop"
    bit, toks = kinds["dist"]
    at = toks[-1]["bits"][1]
    r = M.tokens_at(str(p), bit, until_in_step=True)
    tok = f"b0.tok@{dstarts[at].out_pos}"
    assert f"back in step at bit {at} ({tok}'s distance code)" in r["in_step"]
    assert r["tokens"].splitlines()[-1].endswith(f"its distance code is {tok}'s, in step")
    assert r["in_step_bit"] == at == r["next_bit"]
    r = M.tokens_at(str(p), kinds["end"][0], until_in_step=True)
    assert r["in_step"].startswith("not back in step: it reads an end-of-block at bit ")
    assert r["in_step_bit"] is None and r["stopped"] == "end"
    r = M.tokens_at(str(p), syms[3].bit_start, until_in_step=True)
    assert r["in_step"] == (f"in step from the start: bit {syms[3].bit_start} is "
                            f"b0.tok@{syms[3].out_pos}'s start") and r["count"] == 0
    r = M.tokens_at(str(p), kinds["stop"][0], count=0, until_in_step=True)
    assert r["in_step"].startswith("not back in step in 0 tokens: call again with bit=")
    assert "in_step" not in M.tokens_at(str(p), bit)
    assert not M.tokens_at(str(p), bit, hex="ff", until_in_step=True)["ok"]


def test_tokens_at_says_what_failed():
    """A symbol that means nothing: which table, which symbol, at which bit."""
    from irriflate.core.huffman import fixed_tables
    L, _ = fixed_tables()
    bits = []
    for sym in (97, 286):
        code, n = L.codes[sym]
        bits += [(code >> (n - 1 - i)) & 1 for i in range(n)]
    data = bytes(sum(v << i for i, v in enumerate(bits[k:k + 8])) for k in range(0, 16, 8))
    r = M.tokens_at(str(GOLDEN / "fixed.irr"), 0, hex=data.hex())
    assert r["stopped"] == "bad-symbol" and r["count"] == 1 and r["next_bit"] == 8
    assert r["tokens"].splitlines()[-1].endswith("literal/length symbol 286, which means nothing")
