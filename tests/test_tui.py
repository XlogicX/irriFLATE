"""The terminal UI: it opens things, edits through the same commands, saves."""
from pathlib import Path

import pytest
from textual.widgets import Input, TextArea

from irriflate.project import build, parse
from irriflate.tui.app import IrriflateApp, _split_args
from irriflate.tui.modals import ConfirmScreen, PromptModal, SourceScreen
from irriflate.tui.session import Session
from irriflate.tui.tape import TapeView

GOLDEN = Path(__file__).parent / "golden" / "legacy"
DYN = 'irriflate 3\ncontainer gzip\n\nblock dynamic final\n  text "hello hello hello"\n'


def app_for(text: str, path: str | None = None) -> IrriflateApp:
    return IrriflateApp(Session(text, path))


def output(app) -> bytes:
    return app.session.build.readback.output


async def type_text(pilot, text: str) -> None:
    for ch in text:
        await pilot.press("space" if ch == " " else ch)


async def answer_prompt(app, pilot, value: str) -> None:
    assert isinstance(app.screen, PromptModal)
    app.screen.query_one(Input).value = value
    await pilot.press("enter")
    await pilot.pause()


@pytest.mark.asyncio
async def test_new_project_and_typing():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(140, 30)) as pilot:
        await type_text(pilot, "hello hello")
        assert output(app) == b"hello hello"
        assert app.query_one(TapeView).cursor == 11
        # Typing makes literals by default: exactly what was typed, no pairs.
        assert 'literal "hello hello"' in app.session.text
        assert app.session.build.readback.blocks[0].n_matches == 0
        assert app.session.state.zlib["ok"]
        assert "typing: literals" in str(app.query_one("#status").render())


@pytest.mark.asyncio
async def test_ctrl_l_lets_irriflate_find_matches():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("ctrl+l")
        assert "typing: finds matches" in str(app.query_one("#status").render())
        await type_text(pilot, "test test")
        assert output(app) == b"test test"
        assert app.session.build.readback.blocks[0].n_matches == 1      # the 4,5


@pytest.mark.asyncio
async def test_literals_typed_into_text_stay_literals():
    app = app_for('irriflate 3\nblock fixed\n  text "test test"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        app.query_one(TapeView).goto(9)
        await pilot.press("ctrl+o")                 # insert
        await type_text(pilot, " test")
        assert output(app) == b"test test test"
        # The typed copy of "test" is literals; the text before still has its match.
        assert app.session.build.readback.blocks[0].n_matches == 1


@pytest.mark.asyncio
async def test_block_commands_switch_between_literals_and_matches():
    app = app_for('irriflate 3\nblock fixed\n  text "test test test"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        app.action_block_literals()
        await pilot.pause()
        assert app.session.build.readback.blocks[0].n_matches == 0
        assert output(app) == b"test test test"
        app.action_block_matches()
        await pilot.pause()
        assert app.session.build.readback.blocks[0].n_matches >= 1
        assert output(app) == b"test test test"


@pytest.mark.asyncio
async def test_insert_mode_backspace_and_delete():
    app = app_for('irriflate 3\nblock fixed\n  text "abcd"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        tape = app.query_one(TapeView)
        tape.goto(1)
        await pilot.press("X")
        assert output(app) == b"aXcd"
        await pilot.press("insert")
        await pilot.press("Y")
        assert output(app) == b"aXYcd"
        await pilot.press("backspace")
        assert output(app) == b"aXcd" and tape.cursor == 2
        await pilot.press("delete")
        assert output(app) == b"aXd"


@pytest.mark.asyncio
async def test_typing_over_a_hand_written_match_splits_it():
    app = app_for('irriflate 3\nblock fixed\n  literal "abcd"\n  match 8 4\n  end\n')
    async with app.run_test(size=(140, 30)) as pilot:
        app.query_one(TapeView).goto(6)
        await pilot.press("Z")
        assert output(app) == b"abcdabZdabcd"


@pytest.mark.asyncio
async def test_undo_and_redo():
    app = app_for('irriflate 3\nblock fixed\n  text "abc"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        app.query_one(TapeView).goto(0)
        await pilot.press("Q")
        assert output(app) == b"Qbc"
        await pilot.press("ctrl+z")
        assert output(app) == b"abc"
        await pilot.press("ctrl+r")
        assert output(app) == b"Qbc"


@pytest.mark.asyncio
async def test_set_a_field_through_the_prompt():
    app = app_for(DYN)
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("f2")
        await pilot.pause()
        await answer_prompt(app, pilot, "b0.hlit=270 gzip.os=3")
        assert "  hlit 270" in app.session.text and "gzip.os 3" in app.session.text
        assert app.session.build.readback.blocks[0].hlit == 270


@pytest.mark.asyncio
async def test_a_bad_edit_reports_and_changes_nothing():
    app = app_for(DYN)
    async with app.run_test(size=(140, 30)) as pilot:
        before = app.session.text
        await pilot.press("f2")
        await pilot.pause()
        await answer_prompt(app, pilot, "b0.hlit=999")
        assert app.session.text == before
        assert "doesn't fit" in str(app.query_one("#status").render())


@pytest.mark.asyncio
async def test_cut_and_change_block_type():
    app = app_for(DYN)
    async with app.run_test(size=(140, 30)) as pilot:
        app.query_one(TapeView).goto(6)
        await pilot.press("ctrl+x")
        assert len(app.session.project.blocks) == 2
        assert output(app) == b"hello hello hello"
        await pilot.press("f6")
        await pilot.pause()
        await answer_prompt(app, pilot, "stored")
        assert app.session.project.blocks[1].kind == "stored"
        assert output(app) == b"hello hello hello"


@pytest.mark.asyncio
async def test_source_editor_applies_and_refuses_broken_text():
    app = app_for(DYN)
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, SourceScreen)
        area = app.screen.query_one(TextArea)
        area.text = area.text.replace("hello hello hello", "goodbye")
        await pilot.press("f9")
        await pilot.pause()
        assert output(app) == b"goodbye"
        await pilot.press("f9")
        await pilot.pause()
        app.screen.query_one(TextArea).text = "not a project"
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, SourceScreen)         # reopened with the error
        assert "irriflate 3" in str(app.screen.query_one("#source-error").render())
        await pilot.press("escape")
        await pilot.pause()
        assert output(app) == b"goodbye"


@pytest.mark.asyncio
async def test_open_a_file_save_it_as_a_project_and_write_it(tmp_path):
    src = tmp_path / "fixed.bin"
    src.write_bytes((GOLDEN / "fixed.bin").read_bytes())
    app = IrriflateApp(Session.open(str(src)))
    async with app.run_test(size=(140, 30)) as pilot:
        assert app.session.source == str(src) and app.session.path is None
        await pilot.press("ctrl+s")
        await pilot.pause()
        await answer_prompt(app, pilot, str(tmp_path / "fixed.irr"))
        saved = (tmp_path / "fixed.irr").read_text()
        assert build(parse(saved)).data == src.read_bytes()
        assert not app.session.modified
        await pilot.press("ctrl+w")
        await pilot.pause()
        await answer_prompt(app, pilot, str(tmp_path / "out.deflate"))
        assert (tmp_path / "out.deflate").read_bytes() == src.read_bytes()


@pytest.mark.asyncio
async def test_quitting_with_unsaved_changes_asks():
    app = app_for('irriflate 3\nblock fixed\n  text "a"\n', path=None)
    async with app.run_test(size=(140, 30)) as pilot:
        await type_text(pilot, "b")
        await pilot.press("ctrl+q")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("n")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen)


@pytest.mark.asyncio
async def test_opening_a_file_changes_nothing_so_quitting_doesnt_ask(tmp_path):
    # trials T1.1: just opening a file showed "modified" and asked on quit
    src = tmp_path / "fixed.bin"
    src.write_bytes((GOLDEN / "fixed.bin").read_bytes())
    for session in (Session.open(str(src)), Session.open(None)):
        app = IrriflateApp(session)
        async with app.run_test(size=(140, 30)) as pilot:
            assert not app.session.modified
            assert "modified" not in app.sub_title and "not saved" in app.sub_title
            await pilot.press("ctrl+q")
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)


@pytest.mark.asyncio
async def test_tab_walks_the_problems():
    app = app_for('irriflate 3\nblock fixed\n  literal "AB"\n  match 3 9\n'
                  '  literal "CD"\n  match 3 20\n  end\n')
    async with app.run_test(size=(140, 30)) as pilot:
        tape = app.query_one(TapeView)
        tape.goto(0)
        await pilot.press("tab")
        assert tape.cursor == 2
        await pilot.press("tab")
        assert tape.cursor == 7
        assert "reaches" in str(app.query_one("#status").render())


@pytest.mark.asyncio
async def test_follow_a_match_and_step_between_matches():
    app = app_for('irriflate 3\nblock fixed\n  literal "abcdef"\n  match 3 6\n  end\n')
    async with app.run_test(size=(140, 30)) as pilot:
        tape = app.query_one(TapeView)
        tape.goto(0)
        await pilot.press("ctrl+n")
        assert tape.cursor == 6
        await pilot.press("enter")
        assert tape.cursor == 0


def test_split_args_keeps_spaces_in_values():
    assert _split_args("b0.hlit=260 b0.tok@6=match 3 4 gzip.os=3") == \
        ["b0.hlit=260", "b0.tok@6=match 3 4", "gzip.os=3"]


@pytest.mark.asyncio
async def test_insert_a_length_distance_pair():
    app = app_for('irriflate 3\nblock fixed\n  text "abcXYZ"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        tape = app.query_one(TapeView)
        tape.goto(3)
        await pilot.press("ctrl+o")                 # insert mode: it's inserted
        await pilot.press("ctrl+t")
        await pilot.pause()
        await answer_prompt(app, pilot, "3,3")
        assert output(app) == b"abcabcXYZ"
        assert tape.cursor == 6                     # after what the match made
        assert '  match 3 3' in app.session.text


@pytest.mark.asyncio
async def test_a_token_writes_over_with_insert_mode_off():
    # T11.8 (the user's call): as a typed byte replaces one.
    app = app_for('irriflate 3\nblock fixed\n  text "abcXYZ"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        tape = app.query_one(TapeView)
        tape.goto(3)
        await pilot.press("ctrl+t")
        await pilot.pause()
        await answer_prompt(app, pilot, "3,3")
        assert output(app) == b"abcabc"
        assert tape.cursor == 6


@pytest.mark.asyncio
async def test_ctrl_o_toggles_insert_mode():
    app = app_for('irriflate 3\nblock fixed\n  text "ab"\n')
    async with app.run_test(size=(140, 30)) as pilot:
        app.query_one(TapeView).goto(1)
        await pilot.press("ctrl+o")
        await pilot.press("X")
        assert output(app) == b"aXb"


@pytest.mark.asyncio
async def test_ctrl_b_types_hex_bytes():
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(140, 30)) as pilot:
        await type_text(pilot, "ab")
        await pilot.press("ctrl+b")
        await pilot.pause()
        await answer_prompt(app, pilot, "00 ff 1f")
        assert output(app) == b"ab\x00\xff\x1f"
        assert app.query_one(TapeView).cursor == 5
        await pilot.press("ctrl+z")                     # one undo step for all three
        assert output(app) == b"ab"


def test_cp437_glyphs_are_one_per_byte_and_visible():
    from irriflate.tui.render import CP437, GLYPHS, glyph, set_glyphs
    assert len(set(CP437)) == 256                       # every byte its own glyph
    assert CP437[0x00] == "␀" and CP437[0xFF] == "¤"    # CP437 draws these blank
    assert CP437[0x01] == "☺" and CP437[0xB0] == "░" and CP437[0xDB] == "█"
    assert CP437[0x41] == "A" and CP437[0x20] == " "
    old = GLYPHS["mode"]
    try:
        set_glyphs("plain")
        assert glyph(0x00) == "␀" and glyph(0xB0) == "·" and glyph(0x7F) == "␡"
    finally:
        set_glyphs(old)


@pytest.mark.asyncio
async def test_glyph_toggle_from_the_menu():
    from irriflate.tui.render import GLYPHS
    app = app_for('irriflate 3\nblock fixed\n  literal hex b0 ff\n  end\n')
    async with app.run_test(size=(140, 30)) as pilot:
        old = GLYPHS["mode"]
        app.action_toggle_glyphs()
        assert GLYPHS["mode"] != old
        app.action_toggle_glyphs()
        assert GLYPHS["mode"] == old
