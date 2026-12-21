"""What the bug hunt's approach 2 found (trials/HUNT.md): the trials' screens
at other terminal sizes. Every trial ran at 160x50; at 80x24 the tape got 4
columns. Finding ids are H2.n. 80x24 is also Textual's default test size.
"""
import pytest
from rich.table import Table
from textual.widgets import Tree
from textual.widgets._footer import FooterKey

from irriflate.tui.app import NARROW, IrriflateApp
from irriflate.tui.filebytes import FileBytesScreen, HexView
from irriflate.tui.footer import WrapFooter, rows_for
from irriflate.tui.modals import ChoiceModal, _choice_prompt
from irriflate.tui.panes import StructurePane, problem_counts
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor
from irriflate.tui.tape import GUTTER, TapeView

# trials/h1-busy.irr: a stored, a dynamic whose hlit lies, a fixed block with
# a match too far back; a dictionary and a constraint. 5 problems.
BUSY = ('irriflate 3\ncontainer gzip\ngzip.name "hello.txt"\nfile.dictionary "hello"\n'
        'constrain deflate printable\n\nblock stored\n  data "abc"\nblock dynamic\n'
        '  hlit 270\n  text "hello hello hello world"\nblock fixed final\n'
        '  literal "xyz"\n  match 3 300\n  end\n')
# A tape taller than an 80x24 screen: 4 KB of text.
TALL = 'irriflate 3\ncontainer raw\n\nblock fixed final\n  text "' + \
    "".join(chr(0x61 + (i * 7) % 26) for i in range(4000)) + '"\n'
# A file of 3 KB: literals that don't repeat, in a fixed block.
BIG = ("irriflate 3\ncontainer raw\n\nblock fixed final\n  literal hex "
       + bytes((i * 167 + i // 251) % 256 for i in range(3000)).hex() + "\n  end\n")


def _status(app) -> list[str]:
    """The status line's rows as shown (it wraps when a message is long)."""
    st = app.query_one("#status")
    return [line.plain for line in st.render().wrap(st.content_size.width)]


async def _settle(pilot, n: int = 3) -> None:
    for _ in range(n):
        await pilot.pause()


# ---- H2.1: under 110 columns the left pane folds away ---------------------------

@pytest.mark.asyncio
async def test_h2_1_a_narrow_window_folds_the_left_pane_and_ctrl_left_opens_it():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        pane, tape = app.query_one(StructurePane), app.query_one(TapeView)
        assert not pane.display or pane.size.width == 0
        assert tape.size.width >= 40                        # it had 4
        assert "left pane is folded" in " ".join(_status(app))
        await pilot.press("ctrl+left")
        await _settle(pilot)
        assert pane.size.width > 0 and pane.query_one(Tree).has_focus
        # A prompt opened from it doesn't fold it: back from esc, still there.
        await pilot.press("enter")
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)
        assert pane.size.width > 0
        await pilot.press("escape")                       # back to the tape
        await _settle(pilot)
        assert tape.has_focus and pane.size.width == 0
        assert not any("left pane" in r for r in _status(app))


@pytest.mark.asyncio
async def test_h2_1_from_110_columns_up_nothing_folds():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(NARROW, 30)) as pilot:
        await _settle(pilot)
        assert app.query_one(StructurePane).outer_size.width == 40
        assert not any("folded" in r for r in _status(app))


# ---- H2.2: the message comes first; nothing is cut mid-word ----------------------

@pytest.mark.asyncio
async def test_h2_2_a_why_shows_at_80_columns_and_items_drop_whole():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        await pilot.press("right")                         # the hello goes
        await _settle(pilot)
        rows = _status(app)
        assert len(rows) == 1 and len(rows[0]) <= 80
        # Modes before problems; whole items or nothing: the line ends with one.
        line = rows[0]
        assert "typing: literals" in line and line.index("typing") < line.index("errors")
        s = app.session
        items = ["typing: literals", problem_counts(s.problems)[0],
                 f"zlib: {s.state.zlib['error']}", f"diverges @bit {s.state.divergence['bit']}",
                 f"{len(s.build.readback.output)}→{len(s.build.data)} B"]
        assert line.rstrip().endswith(tuple(items)), line
        assert len(line.rstrip()) < 80
        await pilot.press("f7")                            # b0 is stored: why not
        await _settle(pilot)
        text = " ".join(r.strip() for r in _status(app))
        assert "b0 is stored: its tables are fixed or it has none (f6 makes it dynamic)" in text
        assert text.index("b0 stored") < text.index("b0 is stored")


@pytest.mark.asyncio
async def test_h2_2_insert_mode_shows_at_80_columns():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        await pilot.press("ctrl+o")
        await pilot.press("right")
        await _settle(pilot)
        assert " INS " in _status(app)[0]


# ---- H2.3: the footer wraps; quit goes last --------------------------------------

def test_h2_3_rows_for_fits_keys_to_the_width():
    assert rows_for([9, 9, 9], 27) == [[0, 1, 2]]
    assert rows_for([9, 9, 9], 26) == [[0, 1, 2]]           # the last trailing blank
    assert rows_for([9, 9, 9], 25) == [[0, 1], [2]]
    assert rows_for([30, 5], 10) == [[0], [1]]               # a long one still shows


@pytest.mark.asyncio
async def test_h2_3_every_footer_key_shows_at_80_columns():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        for screen in (None, TableEditor(1), FileBytesScreen()):
            if screen is not None:
                app.push_screen(screen)
                await _settle(pilot)
            footer = app.screen.query_one(WrapFooter)
            keys = list(footer.query(FooterKey))
            assert len(keys) >= 6
            for k in keys:
                r = k.region
                # All of it on screen but maybe the trailing blank of a row's last key.
                assert r.right - 1 <= 80 and r.width >= len(k.description), k.description
            if screen is None:
                # Two rows. Since f6 joined the footer (2026-12-05) a project
                # with a dynamic block (f7 shows too) needs compact spacing for
                # that, which WrapFooter uses only when it saves a row.
                assert footer.size.height == 2 and keys[-1].description == "quit"
            else:
                await pilot.press("escape")
                await _settle(pilot)


@pytest.mark.asyncio
async def test_h2_3_a_wide_footer_stays_one_row():
    for width in (160, 200):                     # 160: 16 keys, 161 cells with the last blank
        app = IrriflateApp(Session(BUSY, None))
        async with app.run_test(size=(width, 50)) as pilot:
            await _settle(pilot)
            footer = app.query_one(WrapFooter)
            # 160: 17 keys with f6 and f7, one row compact; 200: one row spaced.
            assert footer.size.height == 1 and footer.compact == (width < 200), width


# ---- H2.4, H2.5: f7 at 80x24 -------------------------------------------------------

@pytest.mark.asyncio
async def test_h2_4_h2_5_f7_ops_table_gets_the_bar_rows_and_the_hint_wraps():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        app.push_screen(TableEditor(1))
        await _settle(pilot)
        ed = app.screen
        bar, hint = ed.query_one("#tables-bar"), ed.query_one("#tables-hint")
        assert bar.display and hint.size.height >= 2           # wraps, was cut at 1
        table_rows = ed.query_one("#tables-table").size.height
        await pilot.press("shift+tab")                          # the length ops tab
        await _settle(pilot)
        assert ed.tab == "ops" and not bar.display
        assert ed.query_one("#tables-table").size.height >= 5   # it had 2


# ---- H2.6: ctrl+f at 80x24 -----------------------------------------------------------

@pytest.mark.asyncio
async def test_h2_6_ctrl_f_shows_the_cursor_row_at_80x24():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        app.push_screen(FileBytesScreen(50))
        await _settle(pilot, 4)
        hx = app.screen.query_one(HexView)
        assert hx.cursor == 50
        top = int(hx.scroll_offset.y)
        h = hx.scrollable_content_region.height
        assert h >= 3 and top <= 50 // 16 < top + h
        assert hx.max_scroll_x == 0                    # no scrollbar on its one row


@pytest.mark.asyncio
async def test_h2_6_ctrl_f_opens_on_a_far_byte_at_any_size():
    """The scroll to the cursor ran before the view had a height."""
    s = Session(BIG, None)
    app = IrriflateApp(s)
    async with app.run_test(size=(160, 50)) as pilot:
        await _settle(pilot)
        far = len(s.build.data) - 40
        assert far > 2000
        app.push_screen(FileBytesScreen(far))
        await _settle(pilot, 4)
        hx = app.screen.query_one(HexView)
        top, h = int(hx.scroll_offset.y), hx.scrollable_content_region.height
        assert top <= far // 16 < top + h


# ---- H2.7: the matrix's reasons wrap under themselves ------------------------------

@pytest.mark.asyncio
async def test_h2_7_matrix_reasons_wrap_under_the_reason_column():
    from irriflate.decoders import Result
    from irriflate.tui.matrix import MatrixScreen
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        scr = MatrixScreen()
        scr.action_rerun = lambda: None                  # no decoders run
        app.push_screen(scr)
        await _settle(pilot)
        scr.show("gzip", [Result("pigz", "stream", False, b"abc", error="pigz: skipping: "
                                 "<stdin>: corrupted -- invalid deflate data (invalid bit "
                                 "length repeat)"),
                          Result("gzip", "stream", True, b"abc", same=True)])
        lines = str(scr.query_one("#matrix-body").render()).split("\n")
        assert lines[0].split() == ["decoder", "exit", "output", "result"]       # H5.9
        lines = lines[1:]
        at = lines[0].index("stops:")
        assert len(lines) >= 3 and lines[1][:at].strip() == "" and lines[1][at:].strip()
        # T10.11: rows start with the pick column ("› " on the picked one).
        assert lines[-2][2:].startswith("gzip")


# ---- H2.8: choice descriptions wrap under themselves -------------------------------

def test_h2_8_choice_with_a_description_is_two_columns():
    p = _choice_prompt("== output   each stream byte equals the output byte at the same "
                       "offset: a quine")
    assert isinstance(p, Table) and len(p.columns) == 2
    assert _choice_prompt("the DEFLATE stream only") == "the DEFLATE stream only"


# ---- H2.9: the left pane opens at the top -------------------------------------------

@pytest.mark.asyncio
async def test_h2_9_left_pane_opens_at_the_top_when_the_block_shows_there():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(120, 30)) as pilot:
        await _settle(pilot)
        tree = app.query_one(StructurePane).query_one(Tree)
        assert tree.max_scroll_y > 0                    # it doesn't all fit
        assert tree.scroll_y == 0                       # was 5: file rows off the top


# ---- H2.10: the tape's rows leave room for its scrollbar ----------------------------

@pytest.mark.asyncio
async def test_h2_10_tape_rows_fit_beside_the_scrollbar():
    app = IrriflateApp(Session(TALL, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        assert tape.max_scroll_y > 0                     # a vertical scrollbar
        assert tape.max_scroll_x == 0                    # and no horizontal one
        assert tape.cols == tape.size.width - GUTTER - tape.styles.scrollbar_size_vertical


@pytest.mark.asyncio
async def test_h2_10_a_short_tape_keeps_every_column():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        tape = app.query_one(TapeView)
        assert tape.max_scroll_y == 0 and tape.cols == tape.size.width - GUTTER


# ---- H2.11: a message from one f7 tab doesn't stay on the next ----------------------

@pytest.mark.asyncio
async def test_h2_11_f7_tab_switch_clears_the_last_tabs_message():
    app = IrriflateApp(Session(BUSY, None))
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        app.push_screen(TableEditor(1))
        await _settle(pilot)
        ed = app.screen
        await pilot.press("i")                       # an ops key on the lengths tab
        await _settle(pilot)
        assert "length ops tab" in str(ed.query_one("#tables-hint").render())
        await pilot.press("shift+tab")
        await _settle(pilot)
        hint = str(ed.query_one("#tables-hint").render())
        assert ed.tab == "ops" and "length ops tab" not in hint and "insert after" in hint


# ---- H2.12: at 80 columns the preview keeps the pixel's colour -----------------------

PNG = ("irriflate 3\ncontainer png\npng.ihdr.width 3\npng.ihdr.height 2\n"
       "png.ihdr.depth 8\npng.ihdr.color 2\n\n"
       "image\n  row ff0000 00ff00 0000ff\n  row ff0000 00ff00 0000fe\n"
       "\nblock dynamic final\n")


@pytest.mark.asyncio
async def test_h2_12_narrow_preview_puts_the_pixel_on_its_own_line():
    from irriflate.tui.preview import PreviewView
    for width, line1 in ((80, "pixel 0,0 #ff0000"), (160, "←→↑↓ pixel")):
        app = IrriflateApp(Session(PNG, None))
        async with app.run_test(size=(width, 24)) as pilot:
            await _settle(pilot)
            await pilot.press("ctrl+e")
            await _settle(pilot)
            pv = app.query_one(PreviewView)
            lines = ["".join(s.text for s in pv.render_line(y)) for y in (0, 1)]
            assert line1 in lines[1], (width, lines)
            assert all(len(x.rstrip()) <= pv.size.width for x in lines)
            if width == 160:
                assert "pixel 0,0 #ff0000" in lines[0]
