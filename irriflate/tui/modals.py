"""Overlay screens: prompts, help, the project source, confirmations."""
from __future__ import annotations

import re

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static, TextArea
from textual.widgets.input import Selection
from textual.widgets.option_list import Option

from .footer import WrapFooter


class _PromptInput(Input):
    """ctrl+u clears what's left of the cursor, a selection or not, as a
    shell's does: with a set prompt's value selected (H5.3) Textual's took
    only the value, and a new ADDRESS=VALUE typed after it was appended."""

    def action_delete_left_all(self) -> None:
        at = self.cursor_position
        self.selection = Selection.cursor(at)
        self.delete(0, at)


class PromptModal(ModalScreen[str]):
    """One-line text prompt (ToeKnife's). ↑ / ↓ go through `history`, the
    earlier answers to this kind of prompt (oldest first), as a shell does:
    the same token fifteen times is ctrl+t ↑ enter."""

    BINDINGS = [Binding("escape", "cancel", "cancel"),
                Binding("up", "history(-1)", "earlier answer", show=False),
                Binding("down", "history(1)", "later answer", show=False)]

    def __init__(self, prompt: str, value: str = "", placeholder: str = "",
                 hint: str = "", select: bool = True, error: str = "",
                 history: list[str] | None = None, cursor: int | None = None,
                 select_from: int | None = None):
        super().__init__()
        self.prompt = prompt
        self.value = value
        self.cursor = cursor          # where typing starts (from the end if < 0)
        self.placeholder = placeholder
        self.hint = hint
        self.select = select          # typing replaces the value (else: adds to it)
        # Typing replaces only value[select_from:]: a set prompt's value, not
        # the address before its = (H5.3: a new value typed over the whole
        # "trailer.crc=222957957" took the address away with it).
        self.select_from = select_from
        self.error = error            # why the last answer didn't take
        self.history = history or []
        self._at = len(self.history)  # == len: the line being typed
        self._draft = value

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-box"):
            yield Static(self.prompt, id="prompt-title", markup=False)
            yield _PromptInput(placeholder=self.placeholder, value=self.value,
                               id="prompt-input",
                               select_on_focus=self.select and self.select_from is None)
            if self.error:
                yield Static(Text(self.error, style="bold red"), id="prompt-error")
            hint = self.hint
            if self.history:
                hint += ("   " if hint else "") + "↑ earlier answers"
            if hint:
                yield Static(hint, id="prompt-hint", markup=False)
        # Every screen over the main one has its own footer: the main one's
        # keys don't work up here, so it mustn't list them.
        yield WrapFooter()

    def on_mount(self) -> None:
        inp = self.query_one(Input)
        inp.focus()
        if self.select and self.select_from is not None:
            inp.selection = Selection(min(self.select_from, len(self.value)), len(self.value))
        elif self.cursor is not None:
            # T10.9: a tEXt's text goes inside its quotes, not after them.
            inp.cursor_position = self.cursor if self.cursor >= 0 \
                else max(0, len(self.value) + self.cursor)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def action_history(self, step: int) -> None:
        at = max(0, min(len(self.history), self._at + step))
        if at == self._at:
            return
        inp = self.query_one(Input)
        if self._at == len(self.history):
            self._draft = inp.value               # what was being typed comes back
        self._at = at
        inp.value = self._draft if at == len(self.history) else self.history[at]
        inp.cursor_position = len(inp.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


def _choice_prompt(label: str):
    """"name   what it is": the description wraps under itself, not under
    the name (H2.8: at 80 columns `== output`'s ran back to the edge)."""
    name, sep, desc = label.partition("   ")
    if not sep:
        return label
    from rich.table import Table
    grid = Table.grid(padding=(0, 3))
    grid.add_column(no_wrap=True)
    grid.add_column()
    grid.add_row(Text(name), Text(desc.strip()))
    return grid


class ChoiceModal(ModalScreen[str]):
    """Pick one from a list: ↑↓ and enter, esc to cancel. Returns the value."""

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, title: str, choices: list[tuple[str, str]], hint: str | None = None):
        super().__init__()
        self.title_text = title
        self.choices = choices
        self.hint = hint or "↑↓ and enter · esc cancels"

    def compose(self) -> ComposeResult:
        with Vertical(id="choice-box"):
            # Wraps (T11.4: a long title was cut at the box's edge).
            yield Static(self.title_text, id="prompt-title", markup=False)
            yield OptionList(*(Option(_choice_prompt(label), id=value)
                               for label, value in self.choices), id="choice-list")
            yield Label(self.hint, id="prompt-hint")
        yield WrapFooter()

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("y", "yes", "yes"), Binding("n", "no", "no"),
                Binding("escape", "no", "no")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-box"):
            yield Label(self.question)
            yield Label("y / n", id="prompt-hint")
        yield WrapFooter()

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class SourceScreen(ModalScreen[str]):
    """The project file itself, editable. f9 applies, esc throws it away.

    Everything on the tape is this text; seeing it is how you learn what the
    commands write, and editing it is the escape hatch for anything they
    don't do yet.
    """

    BINDINGS = [Binding("f9", "apply", "apply"), Binding("escape", "cancel", "discard")]

    def __init__(self, text: str, error: str = "", line: int | None = None):
        super().__init__()
        self.text = text
        self.error = error
        self.line = line              # open with the cursor on this line (1-based)

    def compose(self) -> ComposeResult:
        with Vertical(id="source-box"):
            yield Label("project source   (f9 apply · esc discard)", id="source-title")
            yield TextArea(self.text, id="source-text", show_line_numbers=True)
            yield Label(self.error, id="source-error")
        yield WrapFooter()

    def on_mount(self) -> None:
        ta = self.query_one(TextArea)
        ta.focus()
        if self.line:
            # The line that makes the byte under the tape's cursor (T8.7):
            # a real file's tokens are hundreds of lines down.
            ta.cursor_location = (min(self.line, ta.document.line_count) - 1, 0)
            self.call_after_refresh(ta.scroll_cursor_visible, True)

    def action_apply(self) -> None:
        self.dismiss(self.query_one(TextArea).text)

    def action_cancel(self) -> None:
        if self.query_one(TextArea).text == self.app.session.text:
            self.dismiss(None)
            return
        # Typed changes (or ones f9 couldn't apply) go only if you say so.
        self.app.push_screen(ConfirmScreen("Throw away your changes to the source?"),
                             lambda yes: yes and self.dismiss(None))


HELP_TEXT = """\
The tape is the output: the bytes on the bottom row, the tokens that
made them above. Type and the byte under the cursor changes (ctrl+z
undoes it). Commands are on ctrl and function keys, so typing never
runs one.

The tape is what irriflate's own decoder reads back from what you
built: the read-back. It reads on where real decoders stop (a match
from before the start copies zeros, as busybox and old gzip do), so
"read-back: ok" means it got to the end, not that the file is valid.
The problems, the status line's zlib verdict and ctrl+d's decoder
matrix say where real decoders stop, and why.

  ctrl+k            menu: every command, searchable, with its key
  f1                this help
  ctrl+q            quit
  ↑ in a prompt     an earlier answer to that prompt: the same token
                    again is ctrl+t ↑ enter. A wrong answer comes back
                    with what's wrong, to fix
  ctrl+u in a prompt
                    clear it. A set prompt starts with the field's
                    value selected: typing replaces the value and
                    keeps the address

[b]colours[/b]
  green / cyan      a literal / a copy irriflate derived from text
  yellow            a token you wrote by hand
  magenta           the decoder read these bits as something you
                    didn't build (a lie, a patch, a broken table)
  red               copied from before the start of the data
  grey              what's before the start: zeros, or a preset dictionary
                    (ctrl+k "dictionary": bytes a match can reach back into;
                    zlib writes FDICT and their Adler-32). The tape shows
                    only what matches read; the rest is one row
  dimmed            a byte outside printable ASCII. Drawn with its
                    CP437 glyph (the PC/BIOS character set); its value
                    is in the right pane. ▸ marks the end of the output.
                    For terminals that draw these two cells wide, ctrl+k
                    switches to plain glyphs (or IRRIFLATE_GLYPHS=plain)

[b]PNG[/b]
  In a PNG each tape row is a scanline, labelled with its image row
  (y4, or 3:y4 in Adam7 pass 3). The filter-type byte that starts it
  has an amber background (red if it's over 4), every other pixel a
  faint one. The status line and right pane say which pixel and
  channel the cursor is on.
  ctrl+e            pixel preview in place of the tape: the image as a
                    reader would draw it from what you built. Arrows
                    move a pixel cursor (the right pane follows its
                    bytes), enter goes to its bytes on the tape, +/-
                    zoom, 0 fits. Rows the data never reached are dark
                    red; a red mark on the left is a bad filter type.
                    ctrl+k 'image as pixels' turns the image into rows
                    of pixels whose filter bytes are derived; then e
                    sets a pixel, f a row's filter, and a byte typed
                    on the tape is a hand-set filtered byte that wins.

[b]blocks[/b]
  A stream is one or more blocks. On the tape each block starts its
  own row, labelled b1, b2, ... where the offset was, its end-of-block
  █ after its last byte; an empty block is a ╌╌ line between rows (in
  a PNG, whose rows are scanlines, ▲b1 marks where a block starts). The
  left pane lists them, and keys pressed there (f2, f3, f6, f7, f8,
  ctrl+k "merge") act on the block or field highlighted in it. A block
  after a final one is never read: the pane says so, and a problem.

[b]bits[/b]
  A patch flips, inserts or deletes raw bits after everything else
  is built: the classic tamper. ctrl+f, then x on a byte flips one of
  its bits (x again flips it back); ctrl+k "add a raw bit patch" takes
  a field, an offset in bits and the bits (b0.hlit+2 overwrite 0b1,
  b0.tok@6 insert 0b0101, b0.tok@6 delete 3), in stream order, first
  written first. Where a decoder then reads something else, the tape
  is magenta, and a problem says what it reads, where it's back in
  step and how far the output moved. The left pane lists the patches
  (p0, p1, ...): enter goes to one, f3 removes it. A patch moves with
  its field when you edit.
  ctrl+k "read from another bit"
                    to look without a patch: the bits from the token
                    under the cursor read twice with its block's tables,
                    as the block reads them and from N bits later (where
                    a decoder that slipped would start), each reading's
                    tokens over the bits they come from, and where the
                    two are back in step. ← → move the start a bit.
                    Nothing changes
  ctrl+k "align"    put a dynamic block's data on a bit of a byte (a byte
                    boundary, or 1..7) by changing only its header:
                    hclen, two code-length symbols trading lengths, the
                    length ops spelled out. Every code the data uses
                    stays; the status line says what changed

[b]gzip[/b]
  (A new project is raw DEFLATE: ctrl+k "change the format" makes it
  gzip; see files.) A gzip file can hold several members, each with its own header
  and trailer; gzip -d joins what they make. ctrl+k 'a new gzip
  member starts here' splits one at the cursor, 'join this gzip
  member to the one before' joins it back. On the tape a member
  starts its own row (m1, m2, ...) and the status line says which
  one the cursor is in. The left pane lists each member's fields
  (gzip[1].name, trailer[1].crc, ...); a '+ add' row gives a member
  a name, a comment or extra bytes. A program that calls zlib once
  reads only the first member: the matrix's python zlib row does.

[b]moving[/b]
  ← → ↑ ↓           move the cursor
  home / end        start / end of row
  pgup / pgdn       page
  ctrl+n / ctrl+p   next / previous match
  enter             follow the match under the cursor to its source;
                    esc goes back to the match
  tab / shift+tab   next / previous problem; the right pane shows it in full
  ctrl+g            go to an output position
  ctrl+←            the left pane: fields, tables, problems. ↑↓ move, → / ←
                    open / close a row, enter sets a field or goes to a
                    problem. Problems alike are one row ("29 errors:
                    ..."): enter opens it. One click
                    on a field shows what it is in the right pane; a
                    double click sets it. Under 110 columns the pane is
                    folded: ctrl+← opens it, esc folds it again
  escape            back to the tape from a side pane

[b]editing the bytes[/b]
  any character     overwrite the byte under the cursor. It becomes a
                    literal: exactly what you typed (in a match, the
                    match splits around it). Nothing after it changes:
                    a later match that copied across it is re-aimed or
                    split, and the status line says how many (in f9 a
                    literal edited raw changes what copies it)
  ctrl+b            type bytes given in hex (ff 00 1f), for anything
                    that isn't printable ASCII; 00*16 is 16 zeros
  ctrl+l            switch typing between literals and "find matches",
                    where irriflate picks length,distance pairs for
                    what you type. The status line says which.
  ctrl+t            a token at the cursor: 3,4 (length, distance, as
                    legacy irriflate took it; 258,1 sym 284 picks the
                    symbol; sym 286 and 287, dsym 30 and 31 mean
                    nothing, and are read as libdeflate reads them),
                    or match L D [sym S] [dsym S], end, literal "..",
                    code 0b... Written over the bytes it makes, as a
                    typed byte is (over a match that makes the same
                    bytes: two matches, the same output); in insert
                    mode (ctrl+o) inserted
  ctrl+o / insert   toggle insert mode (bytes)
  backspace / del   delete before / at the cursor
  ctrl+x            cut the block here: a new block starts at the cursor.
                    Where a block already starts (or at the start or
                    end): a new empty block of that type
  ctrl+k "end the output here"
                    what's after the cursor goes and the stream ends
                    there: a whole, shorter file. At the end of what a
                    cut-off download decodes, the download made whole

[b]editing fields[/b]
  f2                set a field (starts with the one under the cursor)
  f3                release a field: make it derived again
  f4                freeze: write what's derived as hand-set
  f5                fill mode for a table: its derived lengths take
                    the space the hand-set ones leave, and stay derived
                    (f in the table editor switches fill / keep)
  f6                change the block's type (stored, fixed, dynamic)
  f7                table editor for this block: every length and how
                    often it's used (codes no token uses are counted:
                    where a covert table hides bits), the code space as
                    a bar, the length ops (dynamic).
                    c pins a symbol's exact code and solves the rest of
                    the table around it. Type ? and enter on a row: that
                    symbol gets a code and fill picks its length (a shows
                    the unused symbols too). + adds a range at once:
                    'A'..'Z' 6, or 'A'..'Z' ?. On the length ops tab, s makes
                    every code length its own op: no repeat codes
  ctrl+u            Huffman statistics for the block under the cursor:
                    how often each symbol is used, the bits its share is
                    worth (ideal: -log2 of it) beside the bits its code
                    takes, the code space by length, every code, a map
                    of the 256 byte values, and what the block costs as
                    stored, fixed and dynamic (header apart from data).
                    Type in it: the stream changes at the cursor, as on
                    the tape, and every number follows; a line says what
                    the last key changed ('d' 4→3 bits). tab: the
                    distance and code-length codes; f6 the block type;
                    f7 its lengths (dynamic)
  f8                walk mode: a block's header (BFINAL, BTYPE, HLIT,
                    ..., every code length), field by field in wire
                    order as legacy irriflate asked for them, with what
                    the RFC says each one does. (A gzip, zlib or PNG
                    field: the right pane says what it is when the left
                    pane's on it.) enter or → steps on and changes
                    nothing; a typed value sets the field and moves on to
                    the next (legacy's prompts); e edits and stays; r
                    releases
  f9                the project source, to read or edit directly; it
                    opens at the line that makes the byte under the cursor
  ctrl+d            decoder matrix: the build through every decoder on
                    this machine (zlib, gzip, pigz, busybox, 7-Zip,
                    node, libdeflate; Pillow and ImageMagick for a
                    PNG): who accepts it, and whether each makes what
                    irriflate's read-back makes. Where they disagree is
                    usually the interesting part.
  ctrl+f            the built file's bytes, and byte constraints:
                    rules like "every byte printable" or "the stream
                    equals its output" (a quine). Bytes that break one
                    are red here, and tokens with bits in them are
                    marked × (or red) on the tape. Each byte is taken
                    apart bit by bit, with the field each bit is from;
                    enter goes to it. a adds a rule, d removes one,
                    n jumps to the next bad byte. Rules are reported,
                    never enforced. x flips a bit of the byte (a patch;
                    see bits). t makes the file end after the
                    cursor byte, a cut-off download; T takes the cut
                    away, or where it ends the stream, ends the stream
                    there instead (a whole file of what's left). In a
                    PNG, c adds, moves or deletes
                    chunks, and s splits the IDAT at the cursor byte
                    (the left pane lists the chunks; enter opens one)

[b]files[/b]
  ctrl+k "change the format"
                    a new project is raw DEFLATE; this makes it zlib,
                    gzip or PNG (or back): the same stream, wrapped.
                    The wrapper's header and trailer fields (gzip.os,
                    trailer.crc, ...) are in the left pane, derived:
                    f2 sets one to anything, a wrong CRC included
  ctrl+k "open"     open another file: a project, or any .gz, .zlib, .png or
                    raw stream (disassembled). A PDF, a zip, any file with
                    streams inside: it lists them, and the one you pick
                    opens with the file around it (file.head, file.tail),
                    so ctrl+w writes it all back. ctrl+k "new project"
                    starts over
  ctrl+s            save the project
  ctrl+w            write the built file (.gz, .png, ...)
  ctrl+z / ctrl+r   undo / redo: the cursor goes where that edit was,
                    and the status line says what it was

Everything here is a command the CLI has too: `irriflate set`,
`release`, `freeze`, `fill`, `cut`, `bits`, `constrain`, ... on the same file.
"""


_KEY_ROW = re.compile(r"^  (\S.{0,15}?) {2,}(\S.*)$")


def help_renderable(text: str = HELP_TEXT):
    """The help as two columns, a key and what it does, so a description
    wraps under itself at any width. (Drawn as hard-wrapped text, lines a
    little wider than the box broke, and their last words fell to the left
    margin.) The text keeps its layout: keys at column 2, what they do at 20,
    more of it on lines starting at 20; [b]titles[/b]; anything else is a
    paragraph."""
    from rich.console import Group
    from rich.padding import Padding
    from rich.table import Table

    parts: list = []
    para: list[str] = []
    rows: list[list[str]] = []
    indent = 0

    def flush() -> None:
        if para:
            parts.append(Padding(Text(" ".join(para)), (0, 0, 0, indent)))
            para.clear()
        if rows:
            grid = Table.grid(padding=(0, 2), expand=True)
            grid.add_column(width=16, no_wrap=True)
            grid.add_column(ratio=1)
            for key, what in rows:
                grid.add_row(Text(key), Text(what))
            parts.append(Padding(grid, (0, 0, 0, 2)))
            rows.clear()

    for line in text.splitlines():
        title = re.match(r"^\[b\](.+)\[/b\]$", line)
        key = _KEY_ROW.match(line) if len(line) > 20 and line[18:20] == "  " else None
        if not line.strip():
            flush()
            parts.append(Text(""))
        elif title:
            flush()
            parts.append(Text(title.group(1), style="bold"))
        elif line.startswith(" " * 20) and rows and not para:
            rows[-1][1] += " " + line.strip()
        elif key and line[20] != " ":
            if para:
                flush()
            rows.append([key.group(1).strip(), line[20:].strip()])
        else:
            ind = len(line) - len(line.lstrip())
            if rows or (para and ind != indent):
                flush()
            indent = ind
            para.append(line.strip())
    flush()
    return Group(*parts)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "close"),
                Binding("f1", "close", "close", show=False),
                Binding("q", "close", "close", show=False)]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help-box"):
            yield Static(help_renderable(), id="help-body")
            yield Label("esc to close", id="help-foot")
        yield WrapFooter()

    def on_mount(self) -> None:
        self.query_one("#help-box").focus()

    def action_close(self) -> None:
        self.dismiss(None)
