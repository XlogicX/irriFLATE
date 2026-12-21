"""Experiment 5 (experiments/TRACKER.md): findings E5.n, one test or more each.

The projects are 5a's (experiments/5a-build.sh), raw instead of gzip: b0 a
fixed block "ok: ", b1 a dynamic block, each case made from it by the same
edits."""
import io
import zlib

import pytest

from irriflate.core.policy import ZLIB
from irriflate.derive.budget import analyze
from irriflate.project import build, parse
from irriflate.project.edit import apply
from irriflate import verdict

HEAD = 'irriflate 3\ncontainer raw\n\nblock fixed\n  text "ok: "\n'
BASE = HEAD + 'block dynamic final\n  text "hello hello"\n'      # 5 literals, a match
EMPTY = HEAD + "block dynamic final\n  end\n"


def edited(text: str, *steps) -> str:
    for command, *args in steps:
        text, _ = apply(text, "t.irr", command, list(args))
    return text


LONE_LITERAL = (("set", "b1.litlen[0]=0", "b1.litlen[256]=0", "b1.litlen['h']=1"),
                ("token", "4", 'literal "hhh"'))


# ---- E5.1: a literal/length table with no end-of-block: zlib stops at the header ---------

def test_no_end_of_block_code_stops_the_zlib_preset_at_the_header():
    """zlib checks for an end-of-block code before it builds the tables; the
    preset read on and made "ok: hhhh" where zlib made "ok: "."""
    text = edited(EMPTY, *LONE_LITERAL)
    b = build(parse(text), ZLIB)
    assert b.readback.status == "bad-table" and b.readback.output == b"ok: "
    assert "missing end-of-block" in b.readback.error
    with pytest.raises(zlib.error, match="missing end-of-block"):
        zlib.decompress(b.data, -15)
    lenient = build(parse(text))                 # 7-Zip's reading: 'h' from every 0 bit
    assert lenient.readback.output.startswith(b"ok: hhh")
    said = [p for p in lenient.problems if "end-of-block (256) has no code" in p.message]
    assert len(said) == 1 and said[0].severity == "error" and said[0].where == "b1.litlen[256]"


def test_an_empty_literal_length_table_is_said_once():
    b = build(parse(edited(EMPTY, ("set", "b1.litlen[0]=0", "b1.litlen[256]=0"))))
    said = [p.message for p in b.problems
            if "end-of-block" in p.message and "nothing written" not in p.message]
    assert said == ["literal/length table has no codes, not even end-of-block: zlib stops "
                    "here (missing end-of-block)"]


# ---- E5.2: no code-length codes: zlib reads every length as 0 from one bit -------------

def test_an_empty_code_length_code_reads_each_length_from_one_bit_as_zlib_does():
    """irriflate stopped at entry 0 ("decode from a table with no codes"); zlib
    reads all 266 lengths, then stops at the missing end-of-block, 266 bits on."""
    text = edited(BASE, ("set", "b1.clc[0..18]=0"), ("token", "4", "bits 0b" + "0" * 266))
    for policy in (None, ZLIB):
        t = build(parse(text), *([policy] if policy else [])).readback
        ops = t.blocks[1].clen_ops
        assert len(ops) == 266 and {(op.op, op.value) for op in ops} == {("lens", 0)}
        assert ops[-1].bit_end == 71 + 266
    b = build(parse(text), ZLIB)
    v = verdict.zlib_verdict(-15, b.data)
    assert v["error"] == "invalid code -- missing end-of-block"
    assert b.readback.status == "bad-table" and "missing end-of-block" in b.readback.error
    assert v["stopped_at_byte"] == (b.readback.bit_end - 1) // 8      # the same byte
    odd = [p for p in b.problems if p.where == "b1.clc"]
    assert odd and odd[0].severity == "odd" and "each of the 266 lengths as 0" in odd[0].message


# ---- E5.3: zlib's output before an error, the call that failed included ---------------------

LONE_DIST_HOLE = (("set", "b1.dist[0]=0"), ("token", "9", "code 0b1111"))


def test_zlibs_output_before_an_error_includes_the_call_that_failed():
    """A match into a lone distance code's hole: zlib makes "ok: hello" and
    stops (pigz prints it); python's binding drops the last call's bytes and
    the count said "ok: hell"."""
    data = build(parse(edited(BASE, *LONE_DIST_HOLE))).data
    v = verdict.zlib_verdict(-15, data)
    assert v["error"] == "invalid distance code" and v["output"] == b"ok: hello"


def test_without_zlibs_c_library_the_count_is_pythons(monkeypatch):
    monkeypatch.setattr(verdict, "_LIBZ", [None])
    data = build(parse(edited(BASE, *LONE_DIST_HOLE))).data
    assert verdict.zlib_verdict(-15, data)["output"] == b"ok: hell"


def test_zlibs_c_library_is_the_one_python_runs_or_none():
    lib = verdict._libz()
    if lib is not None:
        assert lib.zlibVersion().decode() == zlib.ZLIB_RUNTIME_VERSION


def test_the_c_count_with_a_preset_dictionary():
    zd = b"the quick brown fox jumps over the lazy dog "
    msg = b"the lazy dog jumps over the quick brown fox; " * 3
    for wbits in (15, -15):
        c = zlib.compressobj(9, zlib.DEFLATED, wbits, zdict=zd)
        data = c.compress(msg) + c.flush()
        got = verdict._c_inflate(wbits, data, zd)
        assert got is None or got == msg


# ---- E5.4: "zlib accepts it" only where zlib does --------------------------------------------

def test_a_lone_code_is_worded_by_its_alphabet():
    def second(lengths, alphabet, bits=15):
        return analyze(lengths, bits, alphabet).lines()[1]
    assert "zlib rejects it here" in second([0] * 9 + [1] + [0] * 9, "clc", 7)
    lit = second([0] * 104 + [1] + [0] * 152, "litlen")
    assert "for literal 'h', not end-of-block" in lit and "zlib stops at the header" in lit
    assert "zlib accepts it" in second([0] * 256 + [1], "litlen")
    assert "zlib accepts it" in second([0, 0, 0, 0, 1], "dist")
    assert "zlib accepts it" in second([1, 0], "")


def _plain(screen) -> str:
    from rich.console import Console
    w = screen.query_one("#stats-scroll").size.width - 2
    body = screen._body(screen.stats, w)
    if hasattr(body, "plain"):
        body = body.plain
    else:
        c = Console(width=w, color_system=None, record=True, file=io.StringIO())
        c.print(body)
        body = c.export_text()
    return "\n".join([screen._head(screen.stats, w + 2).plain,
                      screen._strip(screen.stats, w).plain, body])


CLC_LONE = (("set", "b1.litlen[0..260]=9", "b1.dist[0..4]=9"), ("op", "b1", "spell"),
            ("set", "b1.clc[0..18]=0"), ("set", "b1.clc[9]=1"))


@pytest.mark.asyncio
async def test_ctrl_u_says_zlib_rejects_a_lone_code_length_code():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(edited(BASE, *CLC_LONE)))
    async with app.run_test(size=(160, 50)) as pilot:
        app.tape.goto(6)
        await pilot.press("ctrl+u")
        await pilot.pause()
        while app.screen.tab != "clc":
            await pilot.press("tab")
            await pilot.pause()
        text = _plain(app.screen)
        assert "a single 1-bit code: incomplete, and zlib rejects it here" in text
        assert "zlib accepts it" not in text


@pytest.mark.asyncio
async def test_the_left_pane_says_a_lone_literal_has_no_end_of_block():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.panes import StructurePane
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(edited(EMPTY, *LONE_LITERAL)))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        b1 = app.query_one(StructurePane)._block_nodes[1]
        b1.expand()                                   # a closed block's rows come on opening
        await pilot.pause()
        labels = [str(n.label) for n in b1.children]
        assert "tables: litlen has no end-of-block" in labels, labels
        assert not any("(ok)" in label for label in labels)


# ---- P14: a table's problems and a hole's say who does what, at the table ----------------

def _errors(text: str, policy=None) -> list[tuple[str, str]]:
    b = build(parse(text), *([policy] if policy else []))
    return [(p.where, p.message) for p in b.problems if p.severity == "error"]


def test_a_tables_problem_says_who_reads_it_and_names_the_table():
    assert ("b1.dist", "distance table is incomplete (3/4 of the code space): zlib, gzip, "
            "busybox, libdeflate stop here; 7-Zip and funzip read it") in \
        _errors(edited(BASE, ("set", "b1.dist[0]=2")))
    assert ("b1.litlen", "literal/length table is incomplete (7/8 of the code space): zlib, "
            "gzip, busybox, libdeflate, funzip stop here; 7-Zip reads it") in \
        _errors(edited(BASE, ("set", "b1.litlen['l']=3")))
    over = _errors(edited(BASE, ("set", "b1.litlen['h']=2")))
    assert any(w == "b1.litlen" and "oversubscribed (9/8 of the code space): every reader "
               "stops here" in m and "first code win" in m for w, m in over)
    assert any(w == "b1.clc" and m.endswith("zlib stops here (a code-length code has to be "
                                            "complete); 7-Zip reads it")
               for w, m in _errors(edited(BASE, *CLC_LONE)))


def test_a_code_in_the_free_space_says_who_stops_there():
    assert ("b1.dist", "1 is the free half of b1's lone 1-bit distance code: zlib, gzip, "
            "busybox, 7-Zip, funzip stop here; libdeflate reads it as distance symbol 4 (a "
            "lone 1-bit code gets both halves)") in _errors(edited(BASE, *LONE_DIST_HOLE))
    end = _errors(edited(EMPTY, ("set", "b1.litlen[0]=0"), ("token", "4", "code 0b1")))
    assert any(w == "b1.litlen" and "libdeflate reads it as end-of-block" in m for w, m in end)
    assert ("b1.litlen", "111 is in the free space of b1's incomplete literal/length table: "
            "7-Zip stops here (the other readers refused the table)") in \
        _errors(edited(BASE, ("set", "b1.litlen['l']=3"), ("token", "9", "code 0b111")))
    none = _errors(edited(BASE, ("set", "b1.dist[0]=0", "b1.dist[4]=0"),
                          ("token", "9", "code 0b1110")))
    assert any(w == "b1.dist" and m.startswith("a match, and b1 has no distance codes") and
               "libdeflate reads any bit as distance symbol 0 (distance 1)" in m for w, m in none)
    clc = _errors(edited(BASE, ("set", "b1.clc[17]=3"), ("bits", "b1.ops[0]", "overwrite", "0b111")))
    assert any(w == "b1.clc" and m.endswith("111 is in the free space of b1's incomplete "
                                            "code-length code: 7-Zip stops here (the other "
                                            "readers refused the table)") for w, m in clc)


def test_a_refused_table_is_one_problem_under_the_zlib_policy():
    """Found building P14: the table check said it, then the stop said it again
    ("and 1 more like it, up to bit 183")."""
    said = _errors(edited(BASE, ("set", "b1.litlen['l']=3")), ZLIB)
    assert sum("literal/length table is incomplete" in m for _, m in said) == 1
    said = _errors(edited(EMPTY, *LONE_LITERAL), ZLIB)
    assert sum("end-of-block (256) has no code" in m for _, m in said) == 1


def test_the_readers_do_what_the_words_say():
    """The words are 5a's measurements, measured again here (a reader this
    machine lacks is left out), so a reader that changes shows up."""
    from irriflate import decoders
    gz = BASE.replace("container raw", "container gzip")

    def took(text: str) -> dict[str, bool]:
        project = parse(text)
        b = build(project)
        rs = decoders.run(project.container, b.data, b.zlib_input, b.readback.output,
                          deflate=b.deflate, stream_end=decoders.stream_end(b.readback))
        return {r.name.split(" (")[0]: r.ok for r in rs}

    incomplete = took(edited(gz, ("set", "b1.dist[0]=2")))
    for name, ok in incomplete.items():
        if name in ("7-Zip", "funzip"):
            assert ok, name
        elif name.startswith(("python zlib", "gzip", "busybox", "libdeflate")):
            assert not ok, name
    # experiments/5a-lone.gz: length 260, then 1 for the distance, then its extra bit 1
    crc = zlib.crc32(b"ok: hello hello hello")
    lone = took(edited(gz, ("set", "b1.dist[0]=0"), ("token", "9", "code 0b11111"),
                       ("set", f"trailer.crc={crc:#x}", "trailer.isize=21")))
    for name, ok in lone.items():
        if name == "libdeflate":
            assert ok
        elif name.startswith(("python zlib", "gzip", "busybox", "7-Zip", "funzip")):
            assert not ok, name


def _nodes(node):
    for c in node.children:
        yield c
        yield from _nodes(c)


@pytest.mark.asyncio
async def test_f3_on_a_tables_problem_offers_that_table():
    """It offered the tape's block's tokens (b0.tokens on a problem about b1)."""
    from textual.widgets import Input, Tree
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.panes import ProblemRef, StructurePane
    from irriflate.tui.session import Session
    app = IrriflateApp(Session(edited(BASE, ("set", "b1.litlen['l']=3"))))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        tree = app.query_one(StructurePane).query_one(Tree)
        await pilot.press("ctrl+left")
        await pilot.pause()
        row = next(n for n in _nodes(tree.root) if isinstance(n.data, ProblemRef)
                   and n.data.problem.where == "b1.litlen")
        tree.move_cursor(row)
        await pilot.pause()
        await pilot.press("f3")
        await pilot.pause()
        assert app.screen.query_one(Input).value == "b1.litlen"
