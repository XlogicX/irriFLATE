"""The decoder matrix. Which decoders exist depends on the machine; tests that
need one skip without it."""
import io
import json
import re
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from irriflate import decoders
from irriflate.cli import main
from irriflate.project import build, parse

PNGS = Path(__file__).parent / "golden" / "png"


def matrix(text: str) -> dict:
    b = build(parse(text))
    kind = parse(text).container
    img = decoders.image_reference(b.data, b.readback.output) if kind == "png" else None
    return {r.name: r for r in decoders.run(kind, b.data, b.zlib_input, b.readback.output, img)}


GOOD = 'irriflate 3\ncontainer gzip\nblock dynamic final\n  text "hello hello hello world"\n'
TOO_FAR = ('irriflate 3\ncontainer gzip\nblock fixed final\n  literal "ab"\n  match 3 5\n'
           '  end\n')


def test_a_good_stream_everyone_agrees():
    rs = matrix(GOOD)
    assert len(rs) >= 2                                   # python zlib, python gzip at least
    for r in rs.values():
        assert r.ok and r.same, r.name


@pytest.mark.parametrize("container", ["raw", "zlib"])
def test_raw_and_zlib(container):
    rs = matrix(GOOD.replace("gzip", container))
    assert all(r.ok and r.same for r in rs.values())
    assert "python gzip module" not in rs


def test_too_far_back_divides_them():
    rs = matrix(TOO_FAR)
    assert not rs["python zlib 1.3.1" if "python zlib 1.3.1" in rs else
                  next(n for n in rs if n.startswith("python zlib"))].ok
    if "busybox gunzip" in rs:
        b = rs["busybox gunzip"]                          # copies zeros, like old gzip
        assert b.ok and b.same and b.output == b"ab\x00\x00\x00"


def test_trailing_bytes():
    rs = matrix(GOOD.replace("block", 'file.tail "garbage!"\nblock'))
    assert not rs["python gzip module"].ok
    if "gzip" in rs:
        assert rs["gzip"].ok and "trailing garbage" in rs["gzip"].note


def test_a_png_is_decoded_as_an_image_too():
    from irriflate.disasm import disassemble
    rs = matrix(disassemble((PNGS / "rgb8.png").read_bytes()))
    images = [r for r in rs.values() if r.kind == "image"]
    streams = [r for r in rs.values() if r.kind == "stream"]
    assert streams and all(r.ok and r.same for r in streams)
    for r in images:
        assert r.ok and r.same and len(r.output) == 4 * 3 * 4, r.name


def test_differs_at_is_the_first_different_byte():
    r = decoders.Result("x", "stream", True, b"abcdef")
    decoders._compare(r, b"abcXef")
    assert (r.same, r.differs_at) == (False, 3)
    r = decoders.Result("x", "stream", True, b"abc")
    decoders._compare(r, b"abcdef")
    assert (r.same, r.differs_at) == (False, 3)


# ---- running other programs ----------------------------------------------------------

def test_output_is_capped(monkeypatch):
    monkeypatch.setattr(decoders, "CAP", 1000)
    code, out, err, capped = decoders._run(
        [sys.executable, "-c", "import sys\nwhile True: sys.stdout.write('x' * 4096)"], b"")
    assert capped and len(out) == 1000


def test_a_decoder_that_hangs_is_given_up_on(monkeypatch):
    monkeypatch.setattr(decoders, "TIMEOUT", 0.5)
    code, out, err, capped = decoders._run(
        [sys.executable, "-c", "import time; time.sleep(30)"], b"")
    assert code == -1 and "no answer" in err


def test_a_missing_program_is_an_error_not_a_crash():
    code, out, err, _ = decoders._run(["/nonexistent/decoder"], b"x")
    assert code == 127 and err


# ---- CLI and TUI --------------------------------------------------------------------

def test_cli(tmp_path):
    p = tmp_path / "t.irr"
    p.write_text(TOO_FAR)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert main(["matrix", str(p), "--json"]) == 0
    r = json.loads(buf.getvalue())
    assert r["container"] == "gzip"
    rows = {d["decoder"]: d for d in r["decoders"]}
    assert rows["python gzip module"]["ok"] is False
    f = tmp_path / "t.gz"
    f.write_bytes(build(parse(GOOD)).data)
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["matrix", str(f)])
    assert "decoders accept it" in buf.getvalue() and "same as the read-back" in buf.getvalue()


@pytest.mark.asyncio
async def test_tui_matrix_screen():
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.matrix import MatrixScreen
    from irriflate.tui.session import Session

    app = IrriflateApp(Session(TOO_FAR))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+d")
        await pilot.pause()
        assert isinstance(app.screen, MatrixScreen)
        for _ in range(100):
            await pilot.pause(0.05)
            if "accept it" in str(app.screen.query_one("#matrix-head").render()):
                break
        body = str(app.screen.query_one("#matrix-body").render())
        assert "python gzip module" in body and "rejects" in body
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, MatrixScreen)


# ---- P5: every reader here, and how each ended ------------------------------------------

TWO = ('irriflate 3\ncontainer gzip\n\nblock fixed\n  text "A: what everyone sees\\n"\n\n'
       'member\nblock fixed final\n  text "B: what only some see\\n"\n')
A = b"A: what everyone sees\n"


def _rows(text: str) -> dict:
    b = build(parse(text))
    return {r.name: r for r in decoders.run(parse(text).container, b.data, b.zlib_input,
                                            b.readback.output, None, deflate=b.deflate)}


def test_p5_each_row_says_how_it_ended():
    rs = _rows(GOOD)
    py = next(r for n, r in rs.items() if n.startswith("python zlib"))
    assert (py.command, py.exit, py.ended()) == (False, None, "")      # a library call
    if "gzip" in rs:
        assert (rs["gzip"].command, rs["gzip"].exit, rs["gzip"].ended()) == (True, 0, "exit 0")
    rs = _rows(TOO_FAR)
    assert rs["python gzip module"].ended() == "error"                 # it raised
    if "gzip" in rs:
        assert rs["gzip"].exit == 1 and rs["gzip"].ended() == "exit 1"
    d = rs["python gzip module"].as_dict()
    assert "exit" in d and d["exit"] is None


def test_p5_a_warning_exit_is_shown_and_still_accepted():
    if not shutil.which("gzip"):
        pytest.skip("no gzip here")
    r = _rows(GOOD.replace("block", 'file.tail "garbage!"\nblock'))["gzip"]
    assert r.ok and r.exit == 2 and r.ended() == "exit 2"
    assert r.note.startswith("gzip: stdin: decompression OK, trailing garbage ignored")


@pytest.mark.parametrize("reader,exe", [("Perl IO::Uncompress", "perl"), ("Tcl zlib", "tclsh"),
                                        ("funzip", "funzip")])
def test_p5_member_zero_readers_say_they_stopped(reader, exe):
    if not shutil.which(exe):
        pytest.skip(f"no {exe} here")
    rs = _rows(TWO)
    if reader not in rs:
        pytest.skip(f"{reader} doesn't read gzip here")
    r = rs[reader]
    assert r.ok and r.output == A and r.same is False
    assert r.note == ("it stopped after one gzip member: 1 more member, 42 bytes, is never "
                      "read; gzip -d reads them all")
    assert rs["python gzip module"].note == ""                     # it read both


def test_p5_bsdcat_copies_what_it_doesnt_take_for_gzip():
    if "bsdcat (libarchive)" not in _rows(GOOD):
        pytest.skip("no bsdcat here")
    t = TWO + "gzip.flg 0x20\n"                    # a reserved FLG bit in member 0
    b = build(parse(t))
    r = _rows(t)["bsdcat (libarchive)"]
    assert r.ok and r.exit == 0 and r.output == b.data
    assert r.words() == (f"the {len(b.data)} bytes it was given, unchanged: it didn't take "
                         "them for gzip and copied them through")


def test_p5_more_readers_for_zlib_and_raw_and_the_gzip_only_ones_wrapped():
    for container, native in (("zlib", ("Perl IO::Uncompress", "Tcl zlib", "openssl zlib")),
                              ("raw", ("Perl IO::Uncompress", "Tcl zlib"))):
        rs = _rows(GOOD.replace("gzip", container))
        assert all(r.ok and r.same for r in rs.values()), \
            [(n, r.error) for n, r in rs.items() if not (r.ok and r.same)]
        for name, exe in zip(native, ("perl", "tclsh", "openssl")):
            if shutil.which(exe):
                assert name in rs, (container, name)
        for exe, name in (("bsdcat", "bsdcat (libarchive, as .gz)"), ("zstd", "zstd (as .gz)"),
                          ("funzip", "funzip (as .gz)")):
            if shutil.which(exe) and decoders._PROBED.get((exe, "gzip")):
                assert name in rs, (container, name)


def test_p5_a_reader_that_cant_read_here_gets_no_row(monkeypatch):
    # zstd built without zlib, an OpenSSL without zlib: the program is there,
    # the reader isn't. A probe on a plain stream decides.
    monkeypatch.setattr(decoders, "_GZIP_ONLY_MORE",
                        (("true", ["true"], "prints nothing"),
                         ("cat", ["cat"], "copies its input")))
    monkeypatch.setattr(decoders, "_PROBED", {})
    names = [fn(decoders._probe_sample("gzip")).name for fn in decoders._more_stream("gzip")]
    assert "prints nothing" not in names and "copies its input" not in names


def test_p5_killed_decoders_say_so(monkeypatch):
    monkeypatch.setattr(decoders, "TIMEOUT", 0.5)
    r = decoders._cli("sleeper", [sys.executable, "-c", "import time; time.sleep(30)"])(b"")
    assert not r.ok and r.exit is None and r.killed == "timed out" and r.ended() == "timed out"
    assert r.as_dict()["killed"] == "timed out"
    monkeypatch.setattr(decoders, "CAP", 1000)
    r = decoders._cli("bomb", [sys.executable, "-c",
                               "import sys\nwhile True: sys.stdout.write('x' * 4096)"])(b"")
    assert r.ok and r.killed == "cut off" and len(r.output) == 1000
    assert "output cut at" in r.note
    r = decoders._cli("crash", [sys.executable, "-c", "import os; os.abort()"])(b"")
    assert not r.ok and r.killed == "SIGABRT" and r.exit is None


def test_p5_decoders_run_without_the_terminal():
    # funzip opens /dev/tty to ask for a password (a reserved FLG bit reads as
    # "encrypted"); under the TUI that is the user's screen.
    code, out, err, _ = decoders._run([sys.executable, "-c", "open('/dev/tty')"], b"")
    assert code != 0 and "/dev/tty" in err


def test_p5_cli_rows_have_the_exit_column(tmp_path):
    p = tmp_path / "t.irr"
    p.write_text(TOO_FAR)
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["matrix", str(p)])
    rows = {l.split("  ")[1].strip(): l for l in buf.getvalue().splitlines()[1:]}
    assert "rejects  error" in rows["python gzip module"]
    if "gzip" in rows:
        assert "rejects  exit 1" in rows["gzip"]
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["matrix", str(p), "--json"])
    for d in json.loads(buf.getvalue())["decoders"]:
        assert "exit" in d and "killed" in d


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(160, 50), (80, 24)])
async def test_p5_tui_exit_column_and_narrow_rows(size):
    from irriflate.decoders import Result
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.matrix import MatrixScreen
    from irriflate.tui.session import Session

    app = IrriflateApp(Session(TOO_FAR))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        scr = MatrixScreen()
        scr.action_rerun = lambda: None                  # no decoders run
        app.push_screen(scr)
        await pilot.pause()
        rows = [Result("bsdcat (libarchive, as .gz)", "stream", True, b"abc", same=True,
                       command=True, exit=0),
                Result("gzip", "stream", False, b"ab", error="gzip: stdin: unexpected end "
                       "of file", command=True, exit=1),
                Result("Perl IO::Uncompress", "stream", False, None,
                       error="Header Error: Use of Reserved Bits in FLG field.")]
        scr.show("gzip", rows)
        await pilot.pause()
        lines = str(scr.query_one("#matrix-body").render()).split("\n")
        assert lines[0].split()[:3] == ["decoder", "exit", "output"]
        gz = next(i for i, l in enumerate(lines) if l[2:].startswith("gzip"))
        assert "rejects  exit 1" in lines[gz]
        perl = next(l for l in lines if l[2:].startswith("Perl"))
        assert re.search(r"rejects  error +-( |$)", perl), perl       # no bytes: "-"
        if size[0] < 100:       # what happened goes under the row, indented
            assert "stops:" not in lines[gz] and lines[gz + 1].startswith("    stops: gzip")
        else:
            assert "stops: gzip: stdin: unexpected end of file" in lines[gz]
        foot = str(scr.query_one("#matrix-foot").render())
        assert "exit: a command's exit code" in foot
