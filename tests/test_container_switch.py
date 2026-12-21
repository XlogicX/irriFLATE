"""Changing the format a project is written in: container raw|zlib|gzip|png."""
import gzip
import zlib

import pytest

from irriflate.project import build, parse
from irriflate.project.edit import EditError, apply

RAW = 'irriflate 3\ncontainer raw\nblock fixed final\n  text "hello hello hello"\n'


def test_every_format_builds_and_decodes():
    t = RAW
    for kind in ("gzip", "zlib", "png", "raw", "gzip"):
        t, changes = apply(t, "t.irr", "container", [kind])
        assert f"container {kind}" in t and "now" in changes[0]
        b = build(parse(t))
        errors = [p for p in b.problems if p.severity == "error"]
        if kind == "png":                        # text isn't scanlines: reported, not refused
            assert all(p.where == "png.image" for p in errors)
        else:
            assert not errors
    assert gzip.decompress(build(parse(t)).data) == b"hello hello hello"


def test_raw_to_zlib_decodes():
    t, _ = apply(RAW, "t.irr", "container", ["zlib"])
    assert zlib.decompress(build(parse(t)).data) == b"hello hello hello"


def test_fields_of_the_old_format_are_dropped_and_listed():
    t, _ = apply(RAW, "t.irr", "container", ["gzip"])
    t, _ = apply(t, "t.irr", "set", ['gzip.name="a.txt"', "gzip.os=3"])
    t, _ = apply(t, "t.irr", "member", ["add", "6"])
    t, changes = apply(t, "t.irr", "container", ["zlib"])
    assert "gzip.name" not in t and "member" not in t
    assert "gzip.name" in changes[0] and "member" in changes[0]
    assert zlib.decompress(build(parse(t)).data) == b"hello hello hello"


def test_same_format_and_unknown_format_say_why():
    with pytest.raises(EditError, match="already raw"):
        apply(RAW, "t.irr", "container", ["raw"])
    with pytest.raises(EditError, match="one of raw, zlib, gzip, png"):
        apply(RAW, "t.irr", "container", ["zip"])


def test_no_container_line_means_raw_and_gets_one():
    t, _ = apply('irriflate 3\nblock fixed final\n  text "x"\n', "t.irr", "container", ["gzip"])
    assert t.splitlines()[1] == "container gzip"
    assert gzip.decompress(build(parse(t)).data) == b"x"


@pytest.mark.asyncio
async def test_tui_menu_changes_the_format_and_ctrl_w_suggests_gz(tmp_path):
    from irriflate.tui.app import IrriflateApp
    from irriflate.tui.session import Session
    p = tmp_path / "mydata.irr"
    p.write_text(RAW)
    app = IrriflateApp(Session.open(str(p)))
    async with app.run_test(size=(140, 36)) as pilot:
        app.action_container()
        await pilot.pause()
        for _ in range(2):                       # raw, zlib, gzip: two downs
            await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.project.container == "gzip"
        app.action_write()
        await pilot.pause()
        await pilot.press("enter")               # accept the suggested path
        await pilot.pause()
    out = tmp_path / "mydata.gz"
    assert gzip.decompress(out.read_bytes()) == b"hello hello hello"
