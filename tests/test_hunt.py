"""What the bug hunt found (trials/HUNT.md), one test or more per finding.

Approach 1 sweeps each rule the user and the trials have set (R1..R12 in
HUNT.md) over every place it applies. Where one test can walk all of those
places, it does: every prompt given a bad answer, every navigation key.
Finding ids are H1.n.
"""
import re
from pathlib import Path

import pytest
from textual.widgets import Input, OptionList

from irriflate.tui.app import IrriflateApp
from irriflate.tui.filebytes import FileBytesScreen
from irriflate.tui.modals import ChoiceModal, PromptModal
from irriflate.tui.session import Session
from irriflate.tui.tables import TableEditor
from irriflate.tui.walk import WalkScreen

DYN = 'irriflate 3\ncontainer gzip\n\nblock dynamic final\n  text "hello hello hello"\n'
PNG = ("irriflate 3\ncontainer png\npng.ihdr.width 3\npng.ihdr.height 2\n"
       "png.ihdr.depth 8\npng.ihdr.color 2\n\n"
       "image\n  row ff0000 00ff00 0000ff\n  row ff0000 00ff00 0000fe\n"
       "\nblock dynamic final\n")
BROKEN = 'irriflate 3\ncontainer raw\nblock fixed final\n  literl "hi"\n  end\n'


async def choose(app, pilot, value: str) -> None:
    """Pick the option `value` in the choice list that's up."""
    assert isinstance(app.screen, ChoiceModal), type(app.screen).__name__
    ol = app.screen.query_one(OptionList)
    ol.highlighted = ol.get_option_index(value)
    await pilot.press("enter")
    await pilot.pause()


async def screen_up(app, pilot, screen) -> None:
    app.push_screen(screen)
    await pilot.pause()


# ---- R1: a prompt whose answer doesn't take comes back with the text and why -------

def _prompts(tmp):
    """(name, project, how to bring the prompt up, a bad answer)."""
    nowhere = str(tmp / "no" / "such" / "folder" / "x")

    def act(name):
        async def up(app, pilot):
            getattr(app, f"action_{name}")()
        return up

    def on(screen_fn, name, *picks):
        async def up(app, pilot):
            await screen_up(app, pilot, screen_fn())
            getattr(app.screen, f"action_{name}")()
            await pilot.pause()
            for p in picks:
                await choose(app, pilot, p)
        return up

    async def row_filter(app, pilot):
        app.action_row_filter()
        await pilot.pause()
        await choose(app, pilot, "number")

    return [
        ("ctrl+t token", DYN, act("insert_token"), "xyz"),
        ("ctrl+b hex", DYN, act("type_hex"), "zz"),
        ("f2 set", DYN, act("set_field"), "b0.nope=1"),
        ("f3 release", DYN, act("release_field"), "b0.nope"),
        ("f4 freeze", DYN, act("freeze"), "b9"),
        ("f5 fill", DYN, act("fill"), "b0.nope"),
        ("f6 block type", DYN, act("kind"), "weird"),
        ("merge", DYN, act("merge"), "b9"),
        ("patch", DYN, act("patch"), "b0.nope overwrite 0b1"),
        ("ctrl+g goto", DYN, act("goto"), "abc"),
        ("dictionary", DYN, act("dictionary"), "hex zz"),
        ("save as", DYN, act("save_as"), nowhere + ".irr"),
        ("ctrl+w write", DYN, act("write"), nowhere + ".gz"),
        ("open", DYN, act("open_file"), str(tmp / "broken.irr")),
        ("open a folder", DYN, act("open_file"), str(tmp)),
        ("open nothing", DYN, act("open_file"), nowhere + ".gz"),
        ("pixel", PNG, act("edit_pixel"), "zz"),
        ("row filter number", PNG, row_filter, "abc"),
        ("f7 op", DYN, on(lambda: TableEditor(0, "ops"), "apply"), "lens 99"),
        ("f7 insert op", DYN, on(lambda: TableEditor(0, "ops"), "insert_op"), "bogus 3"),
        ("f7 pin", DYN, on(lambda: TableEditor(0), "pin_code"), "0b2"),
        ("f7 add symbols", DYN, on(lambda: TableEditor(0), "add_symbols"), "'A'"),
        ("f8 walk edit", DYN, on(lambda: WalkScreen(0), "edit"), "abc"),
        ("ctrl+f byte set", DYN, on(FileBytesScreen, "add", "bytes", "deflate"), "zz"),
        ("ctrl+f typed rule", DYN, on(FileBytesScreen, "add", "typed"), "nonsense"),
        ("ctrl+f chunk type", PNG, on(FileBytesScreen, "chunks", "add", ""), "abc"),
        ("ctrl+f chunk data", PNG, on(FileBytesScreen, "chunks", "add", "tEXt"), "hex zz"),
    ]


_NAMES = [c[0] for c in _prompts(Path("/nowhere"))]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _NAMES)
async def test_r1_every_prompt_comes_back_after_a_bad_answer(name, tmp_path):
    """H1.2-H1.5: open, the byte-set and chunk prompts, and a crash in
    ctrl+t or f9 lost what was typed; this walks every prompt there is."""
    _n, text, up, bad = next(c for c in _prompts(tmp_path) if c[0] == name)
    (tmp_path / "broken.irr").write_text(BROKEN)
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        if name.startswith("open"):
            app.session.edit("set", ["gzip.os=3"])     # unsaved: open mustn't ask yet
        before = app.session.text
        await up(app, pilot)
        await pilot.pause()
        assert isinstance(app.screen, PromptModal), f"{name}: no prompt"
        app.screen.query_one(Input).value = bad
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal), f"{name}: the prompt didn't come back"
        assert app.screen.query_one(Input).value == bad, name
        assert app.screen.error and "internal error" not in app.screen.error, \
            f"{name}: {app.screen.error!r}"
        assert "Errno" not in app.screen.error, app.screen.error
        assert app.session.text == before, name


@pytest.mark.asyncio
async def test_h1_5_a_crash_in_ctrl_t_or_f9_keeps_the_work(monkeypatch, tmp_path):
    """ctrl+t and f9 called the session directly, past _edit's guard: a bug
    there took the TUI down with the unsaved work. Now the prompt (or the
    source) comes back saying so, and the crash log has the details."""
    from irriflate.project import edit as edit_mod
    from irriflate.tui.modals import SourceScreen
    monkeypatch.setenv("HOME", str(tmp_path))

    def boom(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(edit_mod, "insert_token", boom)
    monkeypatch.setattr(Session, "replace_text", boom)
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        before = app.session.text
        app.action_insert_token()
        await pilot.pause()
        app.screen.query_one(Input).value = "3,4"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        assert "internal error (RuntimeError: boom)" in app.screen.error
        await pilot.press("escape")
        await pilot.pause()
        app.action_source()
        await pilot.pause()
        from textual.widgets import TextArea
        app.screen.query_one(TextArea).text = before + "  # changed\n"
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, SourceScreen)
        assert "# changed" in app.screen.query_one(TextArea).text
        assert app.session.text == before
        assert (tmp_path / ".irriflate-crash.log").exists()


@pytest.mark.asyncio
async def test_h1_6_goto_reads_decimal_and_says_where_it_landed():
    """`0100` was "not a position" (Python's base-0 int); past the end or
    before the start went to the edge without a word."""
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        for typed, at, said in (("010", 10, ""), ("0x0a", 10, ""),
                                ("9999", 17, "past the end: the output is 17 bytes"),
                                ("-5", 0, "before the start")):
            app.action_goto()
            await pilot.pause()
            app.screen.query_one(Input).value = typed
            await pilot.press("enter")
            await pilot.pause()
            assert app.tape.cursor == at, typed
            status = str(app.query_one("#status").render())
            assert said in status, (typed, status)


@pytest.mark.asyncio
async def test_h1_7_an_emptied_dictionary_prompt_takes_the_dictionary_away():
    """The prompt comes filled with the dictionary; clearing it and pressing
    enter did nothing at all (an empty answer was taken as esc)."""
    app = IrriflateApp(Session(DYN.replace("container gzip", "container zlib")
                               + "\nfile.dictionary \"hello\"\n", None))
    async with app.run_test(size=(160, 50)) as pilot:
        assert "file.dictionary" in app.session.text
        app.action_dictionary()
        await pilot.pause()
        app.screen.query_one(Input).value = ""
        await pilot.press("enter")
        await pilot.pause()
        assert "file.dictionary" not in app.session.text


# ---- R3: moving around never changes the project -----------------------------------

MOVES = ["left", "right", "up", "down", "home", "end", "pageup", "pagedown"]


async def _keys(pilot, keys):
    await pilot.press(*keys)
    await pilot.pause()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [DYN, PNG], ids=["gzip", "png"])
async def test_r3_no_navigation_key_on_any_screen_changes_the_project(text):
    """H1.12: enter on a left-pane field, then enter in the set prompt it
    opens (the value as it came), hand-set the field (`gzip.id1 31` appeared
    in the project). Walk mode had the same accident once. This presses
    every key that moves, on every screen, enter twice included."""
    from irriflate.tui.modals import HelpScreen
    app = IrriflateApp(Session(text, None))
    async with app.run_test(size=(160, 50)) as pilot:
        before = app.session.text
        steps = [
            ("tape", MOVES + ["tab", "shift+tab", "ctrl+n", "ctrl+p", "enter", "escape"]),
            ("left pane", ["ctrl+left"] + ["down", "enter", "enter"] * 4 + ["up", "escape"]),
            ("f7", ["f7"] + (["tab", "down", "end", "pageup", "a"]) * 4 + ["escape"]),
            ("f8", ["f8", "right", "enter", "space", "left", "home", "end", "e", "enter",
                    "escape"]),
            ("ctrl+f", ["ctrl+f"] + MOVES + ["n", "N", "escape", "ctrl+f", "home", "enter",
                                             "enter", "escape"]),
            ("f1", ["f1", "down", "pagedown", "escape"]),
        ]
        if "png" in text:                  # what's PNG's own: its fields, the preview
            steps = [st for st in steps if st[0] in ("left pane", "ctrl+f")]
            steps.append(("ctrl+e", ["ctrl+e"] + MOVES[:4] + ["plus", "minus", "0", "enter"]))
        for name, keys in steps:
            await _keys(pilot, keys)
            while len(app.screen_stack) > 1:           # whatever a key left open
                await pilot.press("escape")
                await pilot.pause()
            assert app.session.text == before, f"{name} changed the project:\n" \
                                               f"{app.session.text}"
        app.push_screen(HelpScreen())
        await _keys(pilot, ["end", "escape"])
        assert app.session.text == before


# ---- R2 / R4: a key that can't work here says why; the footer lists what works -----

def _footer_keys(app) -> str:
    from textual.widgets import Footer
    from textual.widgets._footer import FooterKey
    # The footer's keys sit in rows since it wraps (H2.3).
    return " ".join(str(k.render()) for k in app.screen.query_one(Footer).query(FooterKey))


def _hint(screen, sel: str) -> str:
    return str(screen.query_one(sel).render())


@pytest.mark.asyncio
async def test_r4_every_screen_over_the_main_one_has_its_own_footer():
    """H1.13: under f7, f8, ctrl+f, ctrl+d, help, f9 and every prompt the
    footer listed the main screen's keys (^q quit, f9 source, ^s save), and
    none of them work up there."""
    from irriflate.tui.matrix import MatrixScreen
    from irriflate.tui.modals import ConfirmScreen, HelpScreen, SourceScreen
    from textual.widgets import Footer
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        for screen in (TableEditor(0), WalkScreen(0), FileBytesScreen(), MatrixScreen(),
                       HelpScreen(), SourceScreen(app.session.text),
                       PromptModal("x"), ChoiceModal("x", [("a", "a")]), ConfirmScreen("x")):
            app.push_screen(screen)
            await pilot.pause()
            assert screen.query(Footer), type(screen).__name__
            assert "quit" not in _footer_keys(app), type(screen).__name__
            await pilot.press("escape")
            await pilot.pause()


@pytest.mark.asyncio
async def test_r2_r4_table_keys_for_the_other_tab_are_hidden_and_say_why():
    """H1.9: on the ops tab c, +, f and a did nothing (and were in the
    hint's place of the footer); i, s and d did nothing on the other tabs."""
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        await screen_up(app, pilot, TableEditor(0))
        ed = app.screen
        assert "pin a code" in _footer_keys(app) and "insert op" not in _footer_keys(app)
        for key, said in (("i", "i inserts an op on the length ops tab"),
                          ("s", "one op per length on the length ops tab"),
                          ("d", "d deletes an op on the length ops tab")):
            before = app.session.text
            await pilot.press(key)
            await pilot.pause()
            assert said in _hint(ed, "#tables-hint"), key
            assert app.session.text == before
        await pilot.press("shift+tab")                  # the ops tab
        await pilot.pause()
        assert ed.tab == "ops"
        assert "insert op" in _footer_keys(app) and "pin a code" not in _footer_keys(app)
        for key in ("c", "plus", "f", "a"):
            before = app.session.text
            await pilot.press(key)
            await pilot.pause()
            assert "on a lengths tab" in _hint(ed, "#tables-hint"), key
            assert app.session.text == before


@pytest.mark.asyncio
async def test_r2_backspace_at_the_start_and_pixels_off_the_image_say_why():
    """H1.8, H1.10: backspace at 0, and setting a pixel (or a row's filter)
    with the cursor past the image, did nothing without a word."""
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        app.tape.goto(0)
        await pilot.press("backspace")
        await pilot.pause()
        assert "nothing before the start" in str(app.query_one("#status").render())
    app = IrriflateApp(Session(PNG, None))
    async with app.run_test(size=(160, 50)) as pilot:
        app.tape.goto(len(app.session.build.readback.output))     # past the rows
        await pilot.pause()
        for action in ("edit_pixel", "row_filter"):
            getattr(app, f"action_{action}")()
            await pilot.pause()
            assert not isinstance(app.screen, (PromptModal, ChoiceModal)), action
            assert "isn't on a pixel" in str(app.query_one("#status").render()), action


# ---- R7: nothing is lost or overwritten without asking ------------------------------

async def _answer(app, pilot, value: str) -> None:
    assert isinstance(app.screen, PromptModal), type(app.screen).__name__
    app.screen.query_one(Input).value = value
    await pilot.press("enter")
    await pilot.pause()


@pytest.mark.asyncio
async def test_h1_1_save_and_write_ask_before_replacing_a_file(tmp_path, monkeypatch):
    """ctrl+s / save-as and ctrl+w wrote over whatever path was typed: a
    slip of the keyboard could turn a .gz into project text."""
    from irriflate.tui.modals import ConfirmScreen
    monkeypatch.setenv("HOME", str(tmp_path))
    gz = tmp_path / "keep.gz"
    gz.write_bytes(b"\x1f\x8b precious")
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        app.action_save_as()
        await pilot.pause()
        await _answer(app, pilot, str(gz))
        assert isinstance(app.screen, ConfirmScreen)
        assert "keep.gz is already there (11 bytes)" in app.screen.question
        await pilot.press("n")                       # no: the path comes back to fix
        await pilot.pause()
        assert app.screen.query_one(Input).value == str(gz)
        await _answer(app, pilot, "~/project.irr")   # ~ is the home folder, as in open
        assert (tmp_path / "project.irr").exists() and gz.read_bytes() == b"\x1f\x8b precious"
        app.session.edit("set", ["gzip.os=3"])
        await pilot.press("ctrl+s")                  # its own file: no question
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen)
        assert "gzip.os 3" in (tmp_path / "project.irr").read_text()
        for answer in ("y", None):                   # asked once; the second time not
            app.action_write()
            await pilot.pause()
            await _answer(app, pilot, str(gz))
            if answer:
                assert isinstance(app.screen, ConfirmScreen)
                assert "Replace it with the built file" in app.screen.question
                await pilot.press(answer)
                await pilot.pause()
            assert not isinstance(app.screen, (ConfirmScreen, PromptModal))
            assert gz.read_bytes() == app.session.build.data


@pytest.mark.asyncio
async def test_h1_1_saving_over_the_file_you_opened_says_so(tmp_path):
    from irriflate.project import build, parse
    from irriflate.tui.modals import ConfirmScreen
    gz = tmp_path / "opened.gz"
    gz.write_bytes(build(parse(DYN)).data)
    app = IrriflateApp(Session.open(str(gz)))
    async with app.run_test(size=(160, 50)) as pilot:
        app.action_save_as()
        await pilot.pause()
        await _answer(app, pilot, str(gz))
        assert isinstance(app.screen, ConfirmScreen)
        assert "is the file you opened" in app.screen.question


@pytest.mark.asyncio
async def test_h1_14_esc_in_the_source_editor_asks_before_dropping_changes():
    """f9's esc threw typed changes away without a word, and after an f9
    that didn't apply, the text that came back was dropped the same way."""
    from textual.widgets import TextArea
    from irriflate.tui.modals import ConfirmScreen, SourceScreen
    app = IrriflateApp(Session(DYN, None))
    async with app.run_test(size=(160, 50)) as pilot:
        app.action_source()
        await pilot.pause()
        await pilot.press("escape")                  # nothing typed: just closes
        await pilot.pause()
        assert not isinstance(app.screen, SourceScreen)
        app.action_source()
        await pilot.pause()
        app.screen.query_one(TextArea).text = app.session.text + "  bogus line\n"
        await pilot.press("f9")                      # doesn't apply: it comes back
        await pilot.pause()
        assert isinstance(app.screen, SourceScreen) and "bogus" in \
            app.screen.query_one(TextArea).text
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, SourceScreen)
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
        assert not isinstance(app.screen, (SourceScreen, ConfirmScreen))


# ---- R8: one is said as one; counts agree in number ---------------------------------


def _literal_text(tok) -> str:
    """The text a string token says. Before Python 3.12 an f-string is one
    STRING token, code and all ({show_byte(s)}); keep its literal parts only,
    as 3.12's FSTRING_MIDDLE tokens do."""
    import re
    import tokenize
    s = tok.string
    if tok.type == tokenize.STRING and "f" in s[:s.index(s[-1])].lower():
        s = s.replace("{{", "").replace("}}", "")
        while (t := re.sub(r"\{[^{}]*\}", "", s)) != s:
            s = t
    return s


def test_r8_no_message_says_thing_s():
    """H1.15: "byte(s)", "row(s)", "field(s)" in 14 messages; this reads every
    string in the package (tokens, so code like append(s) doesn't count)."""
    import io
    import re
    import tokenize
    root = Path(__file__).parent.parent / "irriflate"
    found = []
    for path in sorted(root.rglob("*.py")):
        toks = tokenize.generate_tokens(io.StringIO(path.read_text()).readline)
        for tok in toks:
            if tok.type in (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)) and \
                    re.search(r"[a-z]\(s\)", _literal_text(tok)):
                found.append(f"{path.relative_to(root)}:{tok.start[0]}: {tok.string[:50]}")
    assert not found, "\n".join(found)


def test_r8_a_count_of_one_is_singular():
    """H1.15: "1 bytes out", "1 rows of zeros", "1 byte(s) of what's built
    are left off"."""
    from irriflate.disasm import disassemble
    from irriflate.project import build, parse
    from irriflate.project.edit import apply
    text = disassemble(build(parse('irriflate 3\nblock fixed final\n  literal "a"\n'
                                   '  end\n')).data, None, "one.deflate")
    assert "# read-back: ok; 1 byte out" in text
    one_row = PNG.replace("png.ihdr.height 2", "png.ihdr.height 1").split("image")[0] + \
        "\nblock dynamic final\n"
    _t, changes = apply(one_row, "", "image", ["new"])
    assert "a new image: 1 row of zeros" in changes[0]
    cut = build(parse(DYN.replace("container gzip", "container gzip\nfile.truncate 40")))
    assert any("1 byte of what's built is left off" in p.message for p in cut.problems)


# ---- R9: a message an edit causes survives the cursor move the edit makes -----------

@pytest.mark.asyncio
async def test_r9_messages_outlive_the_moves_their_edits_make():
    """H1.16: the tape's cursor move redraws the status line after the
    edit's handler is done, so "typed 'R': no code for it" (typed in the
    middle), "undone" (when the output got shorter under the cursor) and
    "new project" were wiped as soon as they were written."""
    from tests.test_trials import MADE
    from irriflate.tui.tape import TapeView

    def status(app):
        return str(app.query_one("#status").render())
    app = IrriflateApp(Session(MADE))
    async with app.run_test(size=(160, 50)) as pilot:
        app.query_one(TapeView).goto(1)
        await pilot.pause()
        await pilot.press("ctrl+o")                    # insert mode: the cursor moves on
        await pilot.press("R")
        await pilot.pause()
        assert app.tape.cursor == 2
        assert "typed 'R': no code for it" in status(app), status(app)
    app = IrriflateApp(Session.open(None))
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("a", "b", "c")
        await pilot.pause()
        await pilot.press("ctrl+z")
        await pilot.pause()
        assert app.tape.cursor == 2 and "undone" in status(app), status(app)
        app.action_new_project()
        await pilot.pause()
        await pilot.press("y")                         # leave the edits
        await pilot.pause()
        assert "new project" in status(app), status(app)


# ---- R10: errors read in the user's terms ------------------------------------------

_PYTHON_WORDS = re.compile(r"invalid syntax|invalid literal|base 10|range\(0, 256\)|object|"
                           r"index out of range|NoneType|unpack|Errno|positional argument")


def test_r10_every_edit_command_answers_bad_arguments_in_words():
    """H1.17: 12 commands crashed on missing arguments (bits with just an
    anchor, as the TUI's patch prompt can send: "internal error (TypeError:
    add_patch() missing 2 required positional arguments...)"), `set
    b0.tok@6=` and `type 0 -1` crashed, `b0.tok@hex` was "gzip has no field
    b0.tok@hex (it has: gzip.id1, ...)", a bad string said Python's "invalid
    syntax", and a build error from an edit cited "line 3", which nobody
    typed. Every command gets odd arguments here; each must be refused in
    words (EditError), never crash."""
    from irriflate.project.edit import EditError, apply
    cmds = ("set release freeze fill cut merge bits token type bytes delete kind op literals "
            "matches constrain unconstrain chunk image member container").split()
    odd = ([], [""], ["b0"], ["0"], ["x"], ["b0", "x"], ["0", "x", "y"], ["0", "-1"],
           ["0", ""], ["b0.tok@6="], ["b0.tok@hex=end"], ["file.dictionary='a'.."],
           ["b0.hlit=260"], ["a", "b", "c", "d"], ["add"], ["remove"], ["split"])
    fixed = 'irriflate 3\ncontainer gzip\nblock fixed final\n  literal "abc"\n  end\n'
    for cmd in cmds:
        for args in odd:
            text = PNG if cmd in ("chunk", "image") else fixed if args == ["b0.hlit=260"] \
                else DYN
            try:
                apply(text, "", cmd, args)
            except EditError as e:
                assert not _PYTHON_WORDS.search(str(e)), (cmd, args, str(e))
                assert not re.search(r"\bline \d", str(e)), (cmd, args, str(e))


def test_r10_the_cli_says_file_errors_in_words(tmp_path, capsys):
    """`irriflate check nothing.gz` printed "[Errno 2] No such file or
    directory: 'nothing.gz'"."""
    from irriflate.cli import main
    assert main(["check", str(tmp_path / "nothing.gz")]) == 1
    assert main(["disasm", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "nothing.gz: no such file or folder" in err
    assert "that's a folder" in err and "Errno" not in err


# ---- R11: what matters is in a left-pane row's first 35 columns ----------------------

RICH = ('irriflate 3\ncontainer gzip\ngzip.name "a-rather-long-name.txt"\n\n'
        'block dynamic\n  hlit 270\n  text "hello hello hello world"\n'
        'block fixed final\n  literal "xyz"\n  match 3 300\n  end\n')


def _pane_rows(app):
    from textual.widgets import Tree
    from irriflate.tui.panes import StructurePane
    pane = app.query_one(StructurePane)
    pane.fill_all()                     # E4.7: a closed block's rows wait until it's opened
    tree = pane.query_one(Tree)
    tree.root.expand_all()

    def walk(node):
        for c in node.children:
            yield c
            yield from walk(c)
    return [n for n in walk(tree.root)]


@pytest.mark.asyncio
async def test_r11_left_pane_rows_lead_with_what_matters():
    """H1.18: the pane shows 35 columns of a row. Problem rows began
    "error: bit 234: length run of 37 at" (the gist cut off); the tokens row
    ended "(hand-written)", which was never seen; a bytes field showed as
    hex long enough to push "set" off the row."""
    app = IrriflateApp(Session(RICH, None))
    async with app.run_test(size=(160, 50)) as pilot:
        rows = _pane_rows(app)
        await pilot.pause()
        labels = [n.label.plain for n in rows]
        toks = [x for x in labels if x.startswith("tokens")]
        assert toks[0].startswith("tokens derived:") and \
            toks[1].startswith("tokens hand-written:"), toks
        probs = [x for x in labels if x.startswith(("error:", "odd:", "note:"))]
        assert probs and not any(re.match(r"\w+: (bit \d|b\d)", x) for x in probs), probs
        name = next(x for x in labels if x.startswith("gzip.name"))
        assert name.endswith("…  set") and len(name) <= 35, name


@pytest.mark.asyncio
async def test_h1_19_a_bytes_field_comes_to_the_set_prompt_as_set_takes_it():
    """enter on gzip.name opened `gzip.name=612d72617468...00`: hex, with the
    name's NUL, and set answered "expected a number". The dictionary's row
    spelled out every byte where `hex 00*N` says it."""
    app = IrriflateApp(Session(RICH.replace("\n\nblock", '\nfile.dictionary hex 00*5000'
                                            '\n\nblock', 1).replace("container gzip",
                                                                    "container zlib")
                               .replace('gzip.name "a-rather-long-name.txt"\n', ""), None))
    async with app.run_test(size=(160, 50)) as pilot:
        rows = _pane_rows(app)
        dic = next(n for n in rows if n.label.plain.startswith("dictionary"))
        assert dic.data.value == "hex 00*5000"
    app = IrriflateApp(Session(RICH, None))
    async with app.run_test(size=(160, 50)) as pilot:
        rows = _pane_rows(app)
        node = next(n for n in rows if n.label.plain.startswith("gzip.name"))
        assert node.data.value == '"a-rather-long-name.txt"'
        before = app.session.text
        app._prompt_set(f"{node.data.address}={node.data.value}")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, PromptModal), app.screen.error
        assert app.session.build.problems is not None and app.session.text == before


# ---- R12: hand-set or derived, shown truthfully ------------------------------------

@pytest.mark.asyncio
async def test_r12_walk_mode_shows_the_derived_value_of_a_lie():
    """H1.20: hlit set to 270 where the ops make 266: the left pane said
    "(derived 266)" and the right pane explained the lie; walk mode, made for
    exactly these fields, said only "set"."""
    app = IrriflateApp(Session('irriflate 3\nblock dynamic final\n  hlit 270\n'
                               '  text "hello hello hello"\n', None))
    async with app.run_test(size=(160, 50)) as pilot:
        await screen_up(app, pilot, WalkScreen(0, address="b0.hlit"))
        body = str(app.screen.query_one("#walk-body").render())
        # 265 since E3.7: zlib's parse, "hello h" then 10,6 (length 10: symbol 264)
        assert "derived: 265. Set, it lies" in body, body
