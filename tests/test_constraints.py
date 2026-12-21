"""Byte constraints: the `constrain` statement, its edit commands, the check, the TUI view."""
import io
import json
import zlib
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from irriflate.cli import main
from irriflate.disasm import disassemble
from irriflate.project import ParseError, build, parse
from irriflate.project.constraints import (check, fields_in_file_byte, fields_in_output_byte,
                                           parse_set)
from irriflate.project.edit import EditError, apply

GOLDEN = Path(__file__).parent / "golden" / "legacy"
PRINTABLE = (GOLDEN / "printablehuff_1.irr").read_text()
GZIP = (GOLDEN / "gzip.irr").read_text()


def ed(text, *args):
    return apply(text, "t.irr", args[0], list(args[1:]))[0]


def results(text):
    p = parse(text)
    return check(p, build(p))


# ---- the statement ---------------------------------------------------------------------

def test_parse_forms():
    p = parse("irriflate 3\nconstrain deflate printable\nconstrain file 0..3 alnum\n"
              "constrain deflate bytes 20-7e,0a\nconstrain deflate == output\n"
              "block fixed final\n  end\n")
    c = p.constraints
    assert [x.text() for x in c] == ["constrain deflate printable", "constrain file 0..3 alnum",
                                    "constrain deflate bytes 20-7e,0a",
                                    "constrain deflate == output"]
    assert (c[1].lo, c[1].hi) == (0, 3)
    assert c[2].allowed == frozenset(range(0x20, 0x7F)) | {0x0A}
    assert c[3].other == "output" and c[3].allowed is None


@pytest.mark.parametrize("line, why", [
    ("constrain bogus printable", "usage"),
    ("constrain deflate", "usage"),
    ("constrain deflate wobbly", "usage"),
    ("constrain deflate bytes zz", "hex byte"),
    ("constrain deflate 5..2 printable", "backwards"),
    ("constrain deflate == deflate", "always true"),
])
def test_parse_refuses_what_it_cant_read(line, why):
    with pytest.raises(ParseError, match=why):
        parse(f"irriflate 3\n{line}\nblock fixed final\n  end\n")


def test_parse_set():
    assert parse_set("00,ff") == {0, 255}
    assert parse_set("41-43, 61") == {0x41, 0x42, 0x43, 0x61}
    with pytest.raises(ValueError):
        parse_set("43-41")


def test_a_constraint_changes_no_bytes():
    plain = build(parse(PRINTABLE)).data
    with_rules = ed(PRINTABLE, "constrain", "deflate", "alnum")
    with_rules = ed(with_rules, "constrain", "deflate", "==", "output")
    assert build(parse(with_rules)).data == plain


# ---- edit commands ---------------------------------------------------------------------

def test_add_and_remove_leave_the_file_as_it_was():
    t = ed(PRINTABLE, "constrain", "deflate", "printable")
    t = ed(t, "constrain", "output", "alnum")
    lines = t.splitlines()
    # Above the block and its comment, after the container line.
    assert lines.index("constrain deflate printable") < lines.index(
        "# Every byte of the output is printable ASCII.")
    assert lines.index("constrain output alnum") == lines.index("constrain deflate printable") + 1
    assert ed(t, "unconstrain", "all") == PRINTABLE
    assert ed(ed(t, "unconstrain", "c0"), "release", "c0") == PRINTABLE
    assert ed(ed(t, "unconstrain", "output", "alnum"), "unconstrain", "0") == PRINTABLE


def test_adding_twice_is_a_no_op_and_unknowns_are_refused():
    t = ed(PRINTABLE, "constrain", "deflate", "printable")
    new, changes = apply(t, "", "constrain", ["deflate", "printable"])
    assert new == t and "already there" in changes[0]
    with pytest.raises(EditError, match="no c5"):
        apply(t, "", "unconstrain", ["c5"])
    with pytest.raises(EditError, match="no constraint"):
        apply(t, "", "unconstrain", ["deflate", "alnum"])
    with pytest.raises(EditError, match="usage"):
        apply(t, "", "constrain", ["deflate", "wobbly"])


# ---- checking ------------------------------------------------------------------------

def test_printablehuff_is_printable_and_the_bad_bytes_are_the_real_ones():
    t = ed(PRINTABLE, "constrain", "deflate", "printable")
    t = ed(t, "constrain", "deflate", "alnum")
    pr, al = results(t)
    assert pr["bad"] == [] and pr["checked"] == len(build(parse(t)).deflate)
    data = build(parse(t)).deflate
    want = [i for i, v in enumerate(data) if not chr(v).isalnum()]
    assert [b["offset"] for b in al["bad"]] == want
    assert all(b["byte"] == data[b["offset"]] for b in al["bad"])


def test_range_and_scope():
    t = ed(GZIP, "constrain", "file", "0..3", "printable")
    t = ed(t, "constrain", "deflate", "printable")
    t = ed(t, "constrain", "output", "nonul")
    f, d, o = results(t)
    b = build(parse(t))
    assert [x["offset"] for x in f["bad"]] == [0, 1, 2, 3] and f["checked"] == 4
    assert f["bad"][0]["fields"] == [{"address": "gzip.id1", "bytes": [0, 1]}]
    assert all(x["file_offset"] == x["offset"] + b.deflate_offset for x in d["bad"])
    assert o["checked"] == len(b.readback.output) and o["bad"] == []


def test_every_deflate_bit_is_accounted_for():
    """For each byte, the fields reported cover its 8 bits exactly once, and
    each one's bits really are that field's (checked against `fields`)."""
    raw = zlib.compress(b"hello hello hello world, the quick brown fox " * 5, 9)
    for text in (PRINTABLE, GZIP, disassemble(raw)):
        b = build(parse(text))
        spans = {(it.label, it.start, it.end) for it in b.items}
        for k in range(len(b.deflate)):
            fields = fields_in_file_byte(b, b.deflate_offset + k)
            bits = [n for f in fields for n in range(f["bits"][0], f["bits"][1] + 1)]
            last = k == len(b.deflate) - 1
            assert sorted(bits) == list(range(8)) or (last and len(set(bits)) == len(bits))
            for f in fields:
                if f["field_bits"] is None:
                    assert f["address"] == "(padding)" and last
                    continue
                a, z = f["field_bits"]
                assert (f["address"], a, z) in spans
                assert a <= 8 * k + f["bits"][0] and 8 * k + f["bits"][1] < z


def test_output_bytes_point_at_their_token():
    t = 'irriflate 3\nblock fixed final\n  literal "ab"\n  match 4 2\n  end\n'
    b = build(parse(t))
    assert fields_in_output_byte(b, 0)[0]["address"] == "b0.tok@0"
    assert fields_in_output_byte(b, 1)[0]["address"] == "b0.tok@1"
    assert all(fields_in_output_byte(b, i)[0]["address"] == "b0.tok@2" for i in range(2, 6))
    assert fields_in_output_byte(b, 6) == []


def test_equality_compares_byte_for_byte():
    # A raw container's file is its DEFLATE stream: always equal.
    t = ed(PRINTABLE, "constrain", "deflate", "==", "file")
    (r,) = results(t)
    assert r["bad"] == [] and r["sizes"] == {"deflate": 141, "file": 141}
    # The quine rule on a stream that isn't one: every byte reported, with
    # what it should have been, and nothing past the end of the output.
    t = ed(PRINTABLE, "constrain", "deflate", "==", "output")
    (r,) = results(t)
    out = build(parse(t)).readback.output
    assert len(r["bad"]) == 141 and r["sizes"] == {"deflate": 141, "output": 3}
    assert [x["want"] for x in r["bad"][:4]] == [out[0], out[1], out[2], None]


def test_a_stream_whose_first_bytes_match_its_output():
    """Not a quine, a check of the rule: a stored block whose data repeats the
    stream's own first bytes meets `== output` over that range."""
    t = "irriflate 3\nblock stored final\n  data hex 00\n"
    head = build(parse(t)).deflate[:5]            # BFINAL/BTYPE/pad, LEN, NLEN
    # Same length data, so the header stays the same: data = the header itself.
    t = f"irriflate 3\nblock stored final\n  data hex {head.hex()}\n"
    b = build(parse(t))
    assert b.deflate[:5] != head                  # LEN changed with the data
    head = b.deflate[:5]
    t = f"irriflate 3\nconstrain deflate 0..4 == output\nblock stored final\n  data hex {head.hex()}\n"
    (r,) = results(t)
    assert r["checked"] == 5 and r["bad"] == []


# ---- CLI -------------------------------------------------------------------------

def test_cli(tmp_path):
    p = tmp_path / "p.irr"
    p.write_text(PRINTABLE)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert main(["constrain", str(p), "deflate", "alnum"]) == 0
        assert main(["check", str(p), "--json"]) == 0
    r = json.loads(buf.getvalue().split("\n", 1)[1])
    (c,) = r["constraints"]
    assert c["id"] == "c0" and len(c["bad"]) == 3
    assert c["bad"][0]["fields"][0]["address"] == "b0.hdist"
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["check", str(p)])
    assert "c0 constrain deflate alnum: 3 bad of 141" in buf.getvalue()
    assert "deflate 1 (file 1): 0x20  <- b0.hdist (bits 0-4), b0.hclen (bits 5-7)" in buf.getvalue()
    with redirect_stdout(io.StringIO()):
        assert main(["unconstrain", str(p), "all"]) == 0
    assert p.read_text() == PRINTABLE


# ---- TUI -------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tui_add_a_rule_find_the_bad_byte_and_go_to_its_field():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.filebytes import FileBytesScreen
    from irriflate.tui.modals import ChoiceModal
    from irriflate.tui.session import Session
    from irriflate.tui.walk import WalkScreen

    s = Session(PRINTABLE)
    app = IrriflateApp(s)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+f")
        await pilot.pause()
        assert isinstance(app.screen, FileBytesScreen)
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ChoiceModal)
        await pilot.press("down", "down", "enter")          # alnum
        await pilot.pause()
        assert "constrain deflate alnum" in s.text
        assert "alnum: 3 bad" in str(app.query_one("#status").render())
        await pilot.press("n")
        await pilot.pause()
        screen = app.screen
        assert screen.hex.cursor == 1
        detail = str(screen.query_one("#file-detail").render())
        assert "b0.hdist" in detail and "breaks deflate alnum" in detail
        await pilot.press("1")                               # hdist: a header field
        await pilot.pause()
        assert isinstance(app.screen, WalkScreen)
        assert "hdist" in str(app.screen.query_one("#walk-body").render())
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("ctrl+f")
        await pilot.pause()
        await pilot.press("end")                             # last byte: a literal's bits
        await pilot.pause()
        await pilot.press("1")
        await pilot.pause()
        assert not isinstance(app.screen, (FileBytesScreen, WalkScreen))
        await pilot.press("ctrl+f")
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert s.state.constraints == [] and "constrain" not in s.text
