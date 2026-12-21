"""Verdicts: zlib's, ours, the divergence walk, and `irriflate check`."""
import gzip
import io
import json
import random
import struct
import zlib
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from irriflate.cli import main
from irriflate.core.inflate import inflate
from irriflate.core.policy import ZLIB
from irriflate.fileformat import detect
from irriflate.project import build, parse
from irriflate.verdict import first_divergence, zlib_verdict

GOLDEN = Path(__file__).parent / "golden" / "legacy"


def run(*argv) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(list(argv))
    return rc, buf.getvalue()


def check_json(*argv) -> dict:
    rc, out = run("check", "--json", *argv)
    assert rc == 0
    return json.loads(out)


def project(tmp_path, body: str, container: str = "raw") -> str:
    p = tmp_path / "p.irr"
    p.write_text(f"irriflate 3\ncontainer {container}\n{body}")
    return str(p)


# ---- the zlib preset predicts real zlib -----------------------------------------

def test_zlib_preset_agrees_with_zlib_on_corrupted_streams():
    """Flip bits in real streams; irriflate's zlib preset must reach the same
    verdict as zlib itself, and the same output when both accept."""
    rng = random.Random(5)
    texts = [b"hello hello hello world, " * 20,
             bytes(rng.randrange(256) for _ in range(300)), b"abcabcabd" * 50]
    for level, strategy in [(9, 0), (6, zlib.Z_FIXED), (0, 0), (1, zlib.Z_HUFFMAN_ONLY)]:
        for t in texts:
            co = zlib.compressobj(level, 8, -15, 9, strategy)
            base = co.compress(t) + co.flush()
            for _ in range(300):
                d = bytearray(base)
                for _ in range(rng.choice((1, 1, 2, 3))):
                    i = rng.randrange(len(d) * 8)
                    d[i >> 3] ^= 1 << (i & 7)
                d = bytes(d)
                z = zlib_verdict(-15, d)
                ours = inflate(d, ZLIB)
                assert ours.ok == z["ok"], (level, strategy, d.hex(), ours.status, z)
                if z["ok"]:
                    assert ours.output == z["output"]


def test_zlib_verdict_reports_how_far_it_got():
    data = (GOLDEN / "printablehuff_1.bin").read_bytes()
    z = zlib_verdict(-15, data)
    assert not z["ok"] and z["error"] == "invalid distances set"
    assert 0 < z["stopped_at_byte"] < len(data)


# ---- divergence ----------------------------------------------------------------------

@pytest.mark.parametrize("name", ["stored", "fixed", "dynamic", "gzip", "png",
                                  "printablehuff_1", "bloatedhuff"])
def test_goldens_read_back_as_built(name):
    r = check_json(str(GOLDEN / f"{name}.irr"))
    assert r["divergence"] is None


def test_btype_lie_diverges_at_the_first_token(tmp_path):
    # The header says stored, and that's what was written and what's read: no
    # disagreement there. The first token is where the builder meant a literal
    # and the decoder sees stored-block padding.
    r = check_json(project(tmp_path, 'block fixed\n  btype 0\n  literal "x"\n  end\n'))
    d = r["divergence"]
    assert d["built"]["label"] == "b0.tok@0" and d["built"]["meaning"] == "literal 'x'"
    assert d["read"]["label"] == "b0.pad"


def test_bfinal_lie_reads_past_what_was_built(tmp_path):
    r = check_json(project(tmp_path, 'block fixed\n  bfinal 0\n  literal "x"\n  end\n'))
    assert r["divergence"]["why"] in ("the read-back kept going past what was built",
                                      "different bits") or \
        r["divergence"]["why"].startswith("the read-back stopped")
    assert not r["readback"]["ok"]


def test_raw_bits_are_skipped_then_compared_again(tmp_path):
    # 'a' in fixed code is 10010001; writing it as raw bits means the same
    # thing, so nothing diverges.
    r = check_json(project(tmp_path, 'block fixed\n  bits 0b10010001\n  literal "b"\n  end\n'))
    assert r["divergence"] is None
    assert r["readback"]["output_preview"] == "ab"


def test_raw_bits_that_shift_everything_diverge(tmp_path):
    r = check_json(project(tmp_path, 'block fixed\n  bits 0b1\n  literal "b"\n  end\n'))
    assert r["divergence"] is not None


def test_unencodable_token_shows_as_divergence(tmp_path):
    body = ("block dynamic\n  hlit 257\n  hdist 1\n  clc 0:1 1:1\n"
            "  lens 0*65 1 0*190 1 0\n  literal \"A\"\n  end\n")
    r = check_json(project(tmp_path, body))
    assert r["divergence"] is None           # nothing unencodable here
    body2 = body.replace('literal "A"', 'literal "AB"')
    r = check_json(project(tmp_path, body2))
    assert any("'B'" in p["message"] for p in r["problems"])


def test_divergence_walk_directly():
    from irriflate.core.events import Item
    built = [Item(0, 1, ("bfinal", 1)), Item(1, 3, ("btype", 1)), Item(3, 11, ("literal", 97))]
    tr = inflate(b"")
    assert first_divergence(built, built, tr) is None
    read = built[:2] + [Item(3, 11, ("literal", 98))]
    d = first_divergence(built, read, tr)
    assert d["bit"] == 3 and d["why"] == "same bits, different meaning"


# ---- checking files -------------------------------------------------------------------

def test_detect():
    assert detect(gzip.compress(b"x")) == "gzip"
    assert detect(zlib.compress(b"x")) == "zlib"
    assert detect((GOLDEN / "png.bin").read_bytes()) == "png"
    assert detect((GOLDEN / "fixed.bin").read_bytes()) == "raw"


def test_check_a_gzip_file_with_a_bad_crc():
    r = check_json(str(GOLDEN / "gzip.bin"))
    assert r["kind"] == "file" and r["container"] == "gzip"
    assert [p["where"] for p in r["problems"]] == ["trailer.crc"]
    assert r["zlib"]["error"] == "incorrect data check"
    assert r["zlib"]["agrees"]
    assert "divergence" not in r


def test_check_a_good_gzip_file(tmp_path):
    f = tmp_path / "x.gz"
    f.write_bytes(gzip.compress(b"hello hello hello\n" * 50, 9))
    r = check_json(str(f))
    assert r["readback"]["ok"] and r["zlib"]["ok"] and not r["problems"]
    assert r["readback"]["output_size"] == 900


def test_second_gzip_member_is_read_too(tmp_path):
    # Was a note ("another gzip member") when only the first was read.
    f = tmp_path / "two.gz"
    f.write_bytes(gzip.compress(b"one") + gzip.compress(b"two"))
    r = check_json(str(f))
    assert r["readback"]["output_size"] == 6 and r["zlib"]["members"] == 2
    assert r["problems"] == []


def test_check_a_png_with_a_bad_chunk_crc(tmp_path):
    data = bytearray((GOLDEN / "png.bin").read_bytes())
    data[29] ^= 1                                   # inside IHDR's CRC
    f = tmp_path / "bad.png"
    f.write_bytes(bytes(data))
    r = check_json(str(f))
    assert [p["where"] for p in r["problems"]] == ["png.ihdr.crc"]
    assert r["zlib"]["ok"]                          # the zlib stream itself is fine


def test_too_far_gzip_with_a_crc_forged_for_zeros(tmp_path):
    # Built with a derived CRC (over the zero-filled output), saved, checked
    # as a file: the CRC agrees with the read-back, zlib rejects the distance.
    b = build(parse('irriflate 3\ncontainer gzip\nblock fixed\n'
                    '  literal "test"\n  match 4 8\n  end\n'))
    f = tmp_path / "far.gz"
    f.write_bytes(b.data)
    r = check_json(str(f))
    assert r["readback"]["output_preview"] == "test\\x00\\x00\\x00\\x00"
    assert not any(p["where"] == "trailer.crc" for p in r["problems"])
    assert r["zlib"]["error"] == "invalid distance too far back"
    assert r["zlib"]["agrees"]


def test_policy_zlib_stops_the_readback(tmp_path):
    p = project(tmp_path, 'block fixed\n  literal "A"\n  match 3 4\n  end\n')
    r = check_json("--policy", "zlib", p)
    assert r["readback"]["status"] == "bad-distance"


# ---- build --json -----------------------------------------------------------------------

def test_build_json_has_the_bytes(tmp_path):
    out = tmp_path / "o.bin"
    rc, text = run("build", "--json", "-o", str(out), str(GOLDEN / "fixed.irr"))
    r = json.loads(text)
    assert rc == 0
    assert bytes.fromhex(r["hex"]) == (GOLDEN / "fixed.bin").read_bytes() == out.read_bytes()
    assert r["written_to"] == str(out)


def test_with_output_includes_the_readback_bytes():
    r = check_json("--with-output", str(GOLDEN / "png.irr"))
    assert bytes.fromhex(r["readback"]["output_hex"]) == b"\x00\xff\x00\x00\x00\xff\x00\x00\x00\xff"


def test_text_report_groups_repeats(tmp_path):
    # 'A', then three 3-byte copies from 9 back: all three reach before the
    # start (at output 1, 4 and 7).
    body = 'block fixed\n  literal "A"\n' + "  match 3 9\n" * 3 + "  end\n"
    rc, out = run("check", project(tmp_path, body))
    assert out.count("reaches") == 1 and "(and 2 more like it" in out


def test_errors_go_to_stderr_with_a_line(tmp_path, capsys):
    p = project(tmp_path, "block fixed\n  match 3\n")
    assert main(["check", p]) == 1
    assert "p.irr:4: usage: match" in capsys.readouterr().err
