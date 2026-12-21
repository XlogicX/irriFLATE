"""The irriflate terminal application.

Laid out like ToeKnife: structure on the left, the tape in the middle, bits on
the right, a status line and a footer. Printable keys edit the byte under the
cursor; commands live on ctrl and function keys, and ctrl+k lists them all.

Every edit is a command from irriflate.project.edit run on the project's
text, so the TUI can't do anything the CLI can't, and what it saves is a
normal project file.
"""
from __future__ import annotations

import re
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Header, Static

from ..project.edit import EditError, flush_words, parse_address
from ..fileformat import FormatError
from ..project.assemble import BuildError
from ..project.parse import ParseError
from .footer import WrapFooter
from .modals import ChoiceModal, ConfirmScreen, HelpScreen, PromptModal, SourceScreen
from .panes import (BitsPane, FieldRef, PatchRef, ProblemGroupRef, ProblemRef, StructurePane,
                    problem_counts)
from .render import show_byte
from .session import Session
from .preview import PreviewView
from .tape import TapeView
from ..core.words import nof, os_reason

_EXT = {"raw": ".deflate", "zlib": ".zlib", "gzip": ".gz", "png": ".png"}


# Below this width the left pane folds (CSS above, -narrow on the screen).
NARROW = 110
_FOLDED = f"under {NARROW} columns the left pane is folded: ^← opens it, esc folds it"


def _names_go() -> str:
    """Where a file name without a folder goes: irriflate's working folder
    (H5.8: "untitled.gz" didn't say relative to what)."""
    here, home = str(Path.cwd()), str(Path.home())
    if here == home or here.startswith(home + "/"):
        here = "~" + here[len(home):]
    return f" (a name alone goes in {here})"


class IrriflateApp(App):
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (NARROW, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (32, "-tall")]
    CSS = """
    #main { height: 1fr; }
    #structure {
        width: 40; min-width: 24;
        border-right: solid $panel-lighten-2;
        padding: 0 0 0 1;
    }
    /* A row has 35 columns; a tree taller than the pane took 2 of them for
       its scrollbar ("png.signature 89504e470d0a1a0a  s", T10.3). */
    #structure Tree { scrollbar-size-vertical: 1; }
    /* Under 110 columns the left pane folds away and the tape gets its room
       (H2.1, the user's call): ctrl+← opens it (-open), focus back anywhere
       else on this screen folds it. At 80 columns the tape had 4. */
    Screen.-narrow #structure { display: none; }
    Screen.-narrow #structure.-open { display: block; }
    #tape { width: 1fr; padding: 0 0 0 1; }
    #preview { width: 1fr; height: 1fr; padding: 0 0 0 1; display: none; }
    #bits {
        width: 36; min-width: 24;
        border-left: solid $panel-lighten-2;
        padding: 0 1;
    }
    #status { height: auto; max-height: 3; background: $panel; color: $text;
              padding: 0 1; }
    #prompt-box {
        width: 72; height: auto;
        background: $surface; border: thick $primary;
        padding: 1 2; margin: 4 8;
    }
    #prompt-title { width: 100%; }
    #prompt-hint { width: 100%; color: $text-muted; margin-top: 1; }
    #prompt-error { width: 100%; margin-top: 1; }
    #help-box {
        width: 76; max-width: 96%; height: auto; max-height: 90%;
        background: $surface; border: thick $primary;
        padding: 1 2;
    }
    #help-foot { color: $text-muted; margin-top: 1; }
    #source-box {
        width: 92%; height: 90%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #source-text { height: 1fr; }
    #source-error { color: $error; }
    #tables-box {
        width: 96%; height: 92%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #tables-tabs { height: 1; margin-bottom: 1; }
    #tables-budget { height: auto; }
    #tables-bar { height: 2; margin-bottom: 1; }
    #tables-table { height: 1fr; }
    #tables-hint { height: auto; }     /* wraps: cut at 80 columns (H2.5) */
    #stats-box {
        width: 96%; height: 92%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #stats-head { height: auto; margin-bottom: 1; }
    #stats-strip { height: auto; margin-bottom: 1; }
    #stats-scroll { height: 1fr; }
    #stats-hint { height: auto; }
    #shift-box {
        width: 96%; height: 92%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #shift-head { height: auto; margin-bottom: 1; }
    #shift-scroll { height: 1fr; }
    #shift-hint { height: auto; }
    #walk-box {
        width: 84; max-width: 96%; height: auto; max-height: 90%;
        background: $surface; border: thick $primary;
        padding: 1 2;
    }
    #walk-foot { margin-top: 1; }
    #matrix-box {
        width: 96%; height: auto; max-height: 90%;
        background: $surface; border: thick $primary;
        padding: 1 2;
    }
    #matrix-scroll { height: auto; max-height: 30; margin: 1 0; }
    #matrix-msg { height: auto; }
    #matrix-foot { height: auto; }
    #picture-box {
        width: 96%; height: 92%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #picture { width: 1fr; height: 1fr; }
    #choice-box {
        width: 84; max-width: 96%; height: auto; max-height: 80%;
        background: $surface; border: thick $primary;
        padding: 1 2; margin: 2 4;
    }
    #choice-list { height: auto; max-height: 16; }
    #file-box {
        width: 96%; height: 92%;
        background: $surface; border: thick $primary;
        padding: 0 1;
    }
    #file-head { height: auto; margin-bottom: 1; }
    #file-hex { height: 1fr; min-height: 3; overflow-x: hidden; }
    #file-detail { height: auto; min-height: 6; border-top: solid $panel-lighten-2; }
    #file-hint { height: auto; }
    /* A small window (80x24): the big screens take all of it. At 96% of
       80 columns ctrl+f's rows (74 cells) got a scrollbar that took the hex
       view's only row (H2.6). */
    Screen.-narrow #tables-box, Screen.-narrow #file-box,
    Screen.-narrow #matrix-box, Screen.-narrow #picture-box,
    Screen.-narrow #stats-box, Screen.-narrow #shift-box { width: 100%; }
    Screen.-narrow #file-box { padding: 0; }
    Screen.-short #tables-box, Screen.-short #file-box,
    Screen.-short #picture-box, Screen.-short #stats-box,
    Screen.-short #shift-box { height: 100%; }
    Screen.-short #stats-head, Screen.-short #stats-strip { margin-bottom: 0; }
    /* ctrl+d: the list scrolls and the note under it stays (it fell off). */
    Screen.-short #matrix-box { height: 100%; max-height: 100%; }
    Screen.-short #matrix-scroll { height: 1fr; max-height: 100%; }
    """

    BINDINGS = [
        Binding("f1", "help", "help"),
        Binding("ctrl+k", "command_palette", "menu"),
        # Shown only for a PNG (check_action); everywhere else it's noise.
        Binding("ctrl+e", "toggle_preview", "image preview"),
        Binding("f2", "set_field", "set"),
        Binding("f3", "release_field", "release"),
        Binding("ctrl+left", "focus_fields", "fields", key_display="^←"),
        # The user, 2026-12-05: switching a block to dynamic is an early step
        # (well before compression needs it), so f6 is in the footer, always.
        # "btype", the RFC's and the left pane's word: "block type" made the
        # footer three rows at 80 columns once a block is dynamic (and f7 shows).
        Binding("f6", "kind", "btype"),
        Binding("f7", "tables", "tables"),
        Binding("ctrl+u", "stats", "stats"),
        Binding("f8", "walk", "walk"),
        Binding("f9", "source", "source"),
        Binding("ctrl+f", "file_bytes", "bytes"),
        Binding("ctrl+d", "decoders", "matrix"),

        Binding("ctrl+z", "undo", "undo"),
        Binding("ctrl+s", "save", "save"),
        Binding("ctrl+w", "write", "write"),
        Binding("ctrl+q", "quit_app", "quit"),
        Binding("f4", "freeze", "freeze", show=False),
        Binding("f5", "fill", "fill", show=False),
        Binding("ctrl+r", "redo", "redo", show=False),
        Binding("ctrl+x", "cut", "cut block here", show=False),
        Binding("ctrl+g", "goto", "goto", show=False),
        Binding("ctrl+n", "next_match", "next match", show=False),
        Binding("ctrl+p", "prev_match", "prev match", show=False),
        Binding("enter", "follow", "follow match", show=False),
        Binding("ctrl+t", "insert_token", "token"),
        Binding("ctrl+l", "toggle_matching", "typing"),
        Binding("ctrl+b", "type_hex", "hex bytes", show=False),
        Binding("insert", "toggle_insert", "insert mode", show=False),
        Binding("ctrl+o", "toggle_insert", "insert mode", show=False),
        Binding("backspace", "backspace", "delete before", show=False),
        Binding("delete", "delete", "delete", show=False),
        Binding("escape", "focus_tape", "back to tape", show=False),
    ]

    COMMANDS_MENU = [
        ("Edit", "set a field", "set_field", "f2"),
        ("Edit", "release a field (back to derived)", "release_field", "f3"),
        ("Edit", "freeze: write what's derived as hand-set", "freeze", "f4"),
        ("Edit", "fill mode: derived lengths take the space left (or back to keep)", "fill",
         "f5"),
        # H5.12: "dynamic", "huffman" found nothing; the words a goal has.
        ("Edit", "change this block's type: stored, fixed or dynamic (its own Huffman "
                 "tables)", "kind", "f6"),
        ("Edit", "cut the block at the cursor (at a block edge: a new empty block)", "cut",
         "ctrl+x"),
        ("Edit", "end the output here: what's after the cursor goes, the stream ends (a "
                 "cut-off download made whole)", "end_here", ""),
        ("Edit", "merge a block with the next one", "merge", ""),
        # E1.1: "delete bits", "shift", "skip" found nothing; the words a goal has.
        ("Edit", "add a raw bit patch: overwrite, insert or delete bits (skip bits: what "
                 "follows is read shifted, from another bit offset)", "patch", ""),
        ("Edit", "remove all patches", "release_patches", ""),
        # P4 (experiments 1b, 1c): lining two members' bytes up took a script.
        ("Edit", "align this block's data: start it on a byte boundary or bit 1..7 of a byte "
                 "(line it up; only its header changes, every code stays)", "align", ""),
        # P3 (experiment 1c): looking at a shifted read took a bit patch,
        # which edits the stream. The words a goal has: skip, shift, offset.
        ("View", "read from another bit offset: skip or shift N bits, see what a decoder "
                 "reads, beside the block's own reading (no edit)", "shifted", ""),
        ("Edit", "table editor: a dynamic block's Huffman code lengths (its trees), code "
                 "space, length ops", "tables", "f7"),
        ("Edit", "length ops: every code length its own op (no repeat codes)", "spell_ops",
         ""),
        ("View", "Huffman statistics: what each code costs and why, live as you type (and "
                 "the block as stored, fixed, dynamic)", "stats", "ctrl+u"),
        ("Edit", "walk a block's header, field by field, in wire order (what the RFC says "
                 "of each)", "walk", "f8"),
        ("Edit", "edit the project source", "source", "f9"),
        ("Check", "the built file's bytes; bad ones red, each byte's fields", "file_bytes",
         "ctrl+f"),
        ("Check", "decoder matrix: what every decoder on this machine makes of it",
         "decoders", "ctrl+d"),
        ("Check", "add a byte rule: printable, alnum, a byte set, == output (quine)",
         "add_constraint", ""),
        ("Check", "remove a byte rule", "remove_constraint", ""),
        ("PNG", "chunks: add, move, delete, put back (in the file bytes view)", "png_chunks",
         ""),
        ("gzip", "a new gzip member starts here (its own header and trailer); where one "
         "starts already, or at the end, an empty member", "member_add", ""),
        ("gzip", "join this gzip member to the one before", "member_remove", ""),
        # P7: 2b's member 3 after 8 zero bytes had to be pasted into file.tail.
        ("gzip", "bytes before this member: zero padding between members (python's gzip "
         "module reads past it, nothing else does), or junk", "member_before", ""),
        ("PNG", "pixel preview: the image as a reader would draw it (or back to the tape)",
         "toggle_preview", "ctrl+e"),
        ("PNG", "image as pixels: take the image the stream makes, derive its filter bytes",
         "image_from_output", ""),
        ("PNG", "image as pixels: a new one, rows of zeros the IHDR's size", "image_new", ""),
        ("PNG", "image back to text (stop deriving it from pixels)", "image_off", ""),
        ("PNG", "set the pixel under the cursor (in the preview: e)", "edit_pixel", ""),
        ("PNG", "this row's filter (in the preview: f)", "row_filter", ""),
        ("Edit", "insert a token here (3,4 or match 3 4, end, ...)", "insert_token", "ctrl+t"),
        # E2.5: a search for "newline" found nothing (enter follows a match).
        ("Edit", "type bytes in hex (ff 00 1f): a newline is 0a, a tab 09", "type_hex",
         "ctrl+b"),
        ("View", "byte glyphs: CP437 / plain (for terminals that draw them wide)",
         "toggle_glyphs", ""),
        ("Edit", "toggle insert mode", "toggle_insert", "ctrl+o"),
        # H5.22: a search for "find matches" put this first, not the block's.
        ("Edit", "typing makes literals / lets irriflate pick matches for what you type",
         "toggle_matching", "ctrl+l"),
        ("Edit", "find matches in this block (irriflate picks the pairs)", "block_matches", ""),
        ("Edit", "spell this block out as literals", "block_literals", ""),
        ("Edit", "undo", "undo", "ctrl+z"),
        ("Edit", "redo", "redo", "ctrl+r"),
        ("Move", "go to an output position", "goto", "ctrl+g"),
        ("Move", "next match", "next_match", "ctrl+n"),
        ("Move", "previous match", "prev_match", "ctrl+p"),
        ("Move", "follow the match to its source", "follow", "enter"),
        ("Move", "next problem", "next_problem", "tab"),
        ("Move", "previous problem", "prev_problem", "shift+tab"),
        ("Move", "the left pane: fields, tables, problems (esc comes back)", "focus_fields",
         "ctrl+left"),
        ("File", "open a file: a project, or a .gz / .zlib / .png / raw stream", "open_file",
         ""),
        ("File", "new project", "new_project", ""),
        # E2.6: only f2 with the address reached them; "tail", "padding" and
        # "zero bytes" found nothing.
        ("File", "bytes after the stream (file.tail): trailing garbage, zero padding, "
         "another file's bytes", "file_tail", ""),
        ("File", "bytes before the stream (file.head): the file a stream sits in",
         "file_head", ""),
        ("Edit", "preset dictionary: the bytes a decoder has before the start (zlib FDICT)",
         "dictionary", ""),
        ("File", "save the project", "save", "ctrl+s"),
        ("File", "save the project as...", "save_as", ""),
        ("File", "change the format: raw, zlib, gzip (.gz, members), png (chunks, pixels)",
         "container", ""),
        ("File", "write the built file", "write", "ctrl+w"),
        ("File", "help: every key", "help", "f1"),
        ("File", "quit", "quit_app", "ctrl+q"),
    ]

    def check_action(self, action: str, parameters) -> bool | None:
        """Keys that only mean something for some files stay out of the footer
        for the others. (The ctrl+k menu still lists them, and says why not.)"""
        if action == "toggle_preview":
            return self.session.project.container == "png"
        if action == "tables":
            return any(b.kind == "dynamic" for b in self.session.project.blocks)
        return True

    def get_system_commands(self, screen):
        from textual.app import SystemCommand
        if screen is not self.screen_stack[0]:
            return
        container = self.session.project.container
        for group, title, action, key in self.COMMANDS_MENU:
            # PNG and gzip commands only for those (change the format first).
            if (group == "PNG" and container != "png") or \
                    (group == "gzip" and container != "gzip"):
                continue
            shown = f"  ({key.replace('ctrl+', '^').replace('left', '←')})" if key else ""
            yield SystemCommand(f"{group}: {title}{shown}", "", getattr(self, f"action_{action}"))

    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.insert_mode = False
        # What typed bytes become: literals (exactly what was typed), or text
        # irriflate looks for matches in.
        self.find_matches = False
        self.last_error = ""
        self.loud = ""                   # what a quiet edit still says (_edit)
        self._problem_at = -1
        # A message that should outlive the cursor move it causes (a jump to
        # a problem says what the problem is).
        # (message, error, position): shown by the cursor-moved event that
        # lands there; a move anywhere else clears it. Position None: the
        # first move, wherever it goes (the hello, before the first layout).
        self._after_move: tuple[str, bool, int | None] | None = None
        # A problem tab jumped to: the right pane shows it in full after the move.
        self._pending_problem = None
        # Earlier answers to each kind of prompt, for ↑ (PromptModal).
        self._histories: dict[str, list[str]] = {}
        # Files ctrl+w wrote this session: writing them again doesn't ask.
        self._written: set[Path] = set()
        # Where enter followed a match from, for esc to go back (H5.18).
        self._follow_back: list[int] = []

    # ---- layout -------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="main"):
            yield StructurePane(self.session, id="structure")
            yield TapeView(self.session, id="tape")
            yield PreviewView(self.session, id="preview")
            yield BitsPane(self.session, id="bits")
        yield Static("", id="status")
        yield WrapFooter()

    def on_mount(self) -> None:
        self.title = "irriflate"
        self._subtitle()
        self.tape.focus()
        self.refresh_all()
        self._hello()
        start = getattr(self, "_streams_at_start", None)
        if start and start[2]:
            self._ask_stream(*start)

    def _hello(self) -> None:
        hello = ""
        head = self.session.project.fields.get("file.head")
        if self.session.source and head is not None:
            from ..project.containers import outer_kind
            hello = (f"the {self.session.project.container} stream at byte {len(head.value)} "
                     f"of {self.session.source} ({outer_kind(head.value)}): ^w writes the "
                     "whole file back, ^s saves the project")
        elif self.session.source:
            hello = (f"disassembled from {self.session.source}; ^s saves it as a project"
                     + ("; ^e shows the image" if self.session.state.image else ""))
        elif self.session.state.image is not None:
            hello = "a PNG: ^e shows the image"
        elif self.session.path and self.session.path != getattr(self, "_started_on", None):
            hello = f"opened {self.session.path}"       # ctrl+k open: say it took
        counts, _worst = problem_counts(self.session.problems)
        if hello and counts:
            # H5.21: at 80 columns the hello filled the status line and the
            # counts (and zlib's verdict) were dropped from the first screen.
            hello = f"{hello}; {counts}: tab goes to the first"
        if self.size.width < NARROW and getattr(self, "_started_on", 0) == 0:
            hello = f"{hello}; {_FOLDED}" if hello else _FOLDED
        self._started_on = self.session.path
        if hello:
            # Outlives the cursor's first move, which redraws the status line.
            self._after_move = (hello, False, None)
            self.update_status(hello)

    def _subtitle(self) -> None:
        s = self.session
        name = s.path or (f"{s.source} (not saved)" if s.source else "new project (not saved)")
        self.sub_title = name + ("  ·  modified" if s.modified else "")

    @property
    def tape(self) -> TapeView:
        return self.query_one(TapeView)

    def refresh_all(self, message: str = "") -> None:
        tape = self.tape
        before = tape.cursor
        tape.rebuild()
        tape.goto(tape.cursor)
        if tape.cursor != before and message and self._after_move is None:
            # The output got shorter under the cursor: the move redraws the
            # status line after this, and the edit's message must outlive it.
            self._after_move = (message, False, tape.cursor)
        pane = self.query_one(StructurePane)
        pane.rebuild()
        preview = self.query_one(PreviewView)
        if preview.display:
            if self.session.state.image is None:
                self._show_tape()
            else:
                preview.refresh()
        pane.highlight(tape.cursor)
        self.update_bits(tape.cursor)
        self.update_status(message)
        self._subtitle()
        self.refresh_bindings()             # the footer depends on the file
        for screen in self.screen_stack[1:]:
            follow = getattr(screen, "follow_session", None)
            if follow is not None:          # the statistics screen (ctrl+u) follows edits
                follow()

    def update_bits(self, pos: int, problem=None) -> None:
        self.query_one(BitsPane).show(pos, self.tape.symbol_at(pos), problem)

    def update_status(self, message: str = "", error: bool = False) -> None:
        self._status = (message, error)
        self._draw_status()

    def update_status_width(self) -> None:
        """Draw the status line again for a new window width (after it's laid out)."""
        if hasattr(self, "_status"):
            self.call_after_refresh(self._draw_status)

    def _draw_status(self) -> None:
        """Where the cursor is, then the message, then the rest in a fixed
        order; what doesn't fit is left out whole (H2.2, the user's call). A
        message too long for the row wraps onto a second one, alone."""
        message, error = self._status
        s = self.session
        b = s.build
        cur = self.tape.cursor
        t = Text()
        if self.query_one(StructurePane)._in_pane():
            # H5.6: keys act on the left pane while it has focus; after an
            # edit made from it the message no longer said so, and tab
            # (its next problem row) read as tab having moved there.
            t.append(" left pane · esc: tape ", style="black on #5f9fd7")
        t.append(f" out {cur} ", style="bold white")
        bi = s.block_index_at(cur)
        if bi is not None and cur >= 0:
            if s.project.members:
                t.append(f" member {s.member_at(cur)} ", style="#ffc040")
            t.append(f" b{bi} {s.project.blocks[bi].kind} ", style="cyan")
        line = s.scanline_at(cur) if s.state.image is not None else None
        if line is not None:
            w = s.state.image.where(line, cur)
            y = f"{line.pass_}:y{line.y}" if line.pass_ else f"y{line.y}"
            t.append(f" {y} filter " if w["what"] == "filter" else
                     f" {y} x{w['x']} {w.get('channel', '')} ", style="#ffc040")
        status = self.query_one("#status", Static)
        width = max(20, self.size.width - 2)            # the line's padding: 0 1
        if message:
            # Two spaces after it, as between the items ("set gzip.os 5 4272→249 B"
            # read as one value).
            t.append(f" · {message} ", style="bold red" if error else "bold cyan")
            if t.cell_len > width:
                status.update(t)                         # height: auto, it wraps
                return
        # Modes first: they change what a key does.
        items: list[tuple[str, str]] = []
        if self.insert_mode:
            items.append((" INS ", "black on yellow"))
        items.append((" typing: finds matches ", "black on cyan") if self.find_matches
                     else (" typing: literals ", "black on green"))
        counts, worst = problem_counts(s.problems)
        if counts:
            items.append((f" {counts} ", worst))
        z = s.state.zlib
        items.append((" zlib ok ", "green") if z["ok"] else (f" zlib: {z['error']} ", "red"))
        if s.state.divergence:
            items.append((f" diverges @bit {s.state.divergence['bit']} ", "magenta"))
        cons = s.state.constraints
        if len(cons) <= 2:
            for c in cons:
                n = len(c["bad"])
                items.append((f" {c['short']}: {n} bad " if n else f" {c['short']} ✓ ",
                              "bold red" if n else "green"))
        else:
            n = sum(len(c["bad"]) for c in cons)
            items.append((f" {len(cons)} constraints: {n} bad " if n else
                          f" {len(cons)} constraints ✓ ", "bold red" if n else "green"))
        items.append((f" {len(b.readback.output)}→{len(b.data)} B ", "grey62"))
        used = t.cell_len
        for text, style in items:
            n = Text(text).cell_len
            if used + n <= width:
                t.append(text, style=style)
                used += n
        status.update(t)

    # ---- events --------------------------------------------------------------------

    def on_tape_view_cursor_moved(self, event: TapeView.CursorMoved) -> None:
        if event.pos != self.tape.cursor:
            # A later move is queued (an edit moved the cursor, then a goto):
            # that one draws, with whatever message is waiting for it.
            return
        self.update_bits(event.pos, self._pending_problem)
        self._pending_problem = None
        self.query_one(StructurePane).highlight(event.pos)
        message, error = "", False
        if self._after_move is not None:
            m, e, at = self._after_move
            self._after_move = None
            if at is None or at == event.pos:
                message, error = m, e
        self.update_status(message, error)

    def on_structure_pane_block_chosen(self, event: StructurePane.BlockChosen) -> None:
        self.tape.goto(self.session.build.blocks[event.index].out_start)
        self.tape.focus()

    def on_structure_pane_field_chosen(self, event: StructurePane.FieldChosen) -> None:
        self._prompt_set(f"{event.address}={event.value}")

    def on_structure_pane_add_field_chosen(self, event: StructurePane.AddFieldChosen) -> None:
        # T9.11: an optional gzip header field, found in the left pane.
        what = {"name": "the original file's name (FNAME), as text",
                "comment": "a comment (FCOMMENT), as text",
                "extra": "extra field bytes (FEXTRA), in hex",
                "before": "bytes before its header (zero padding between members), in hex"}
        who = "" if not event.member else f" to member {event.member}"

        def value_for(address: str):
            def then(answer: str) -> bool:
                from ..disasm import quote
                kind = address.rsplit(".", 1)[1]
                v = f"hex {answer}" if kind in ("extra", "before") else \
                    quote(answer.encode("utf-8"))
                return self._edit("set", [f"{address}={v}"])
            kind = address.rsplit(".", 1)[1]
            self._prompt(f"{address}: {what[kind]}", "", then,
                         hint="like 0102 ff (bytes in hex)" if kind == "extra" else
                         "like 00*8 (8 zero bytes) or 00 00 ff (bytes in hex)"
                         if kind == "before" else
                         "just the text: no quotes needed", empty=True)
        self.push_screen(ChoiceModal(
            f"add which field{who}?",
            [(f"{a.rsplit('.', 1)[1]}   {what[a.rsplit('.', 1)[1]]}", a)
             for a in event.missing]), lambda a: a and value_for(a))

    def on_structure_pane_chunk_chosen(self, event: StructurePane.ChunkChosen) -> None:
        from .filebytes import FileBytesScreen
        self.push_screen(FileBytesScreen(event.offset), lambda _r: self.refresh_all())

    def on_structure_pane_problem_chosen(self, event: StructurePane.ProblemChosen) -> None:
        self._goto_problem(event.problem)
        self.tape.focus()

    def on_structure_pane_field_highlighted(self, event: StructurePane.FieldHighlighted) -> None:
        self.query_one(BitsPane).explain_field(event.address)

    def on_structure_pane_problem_highlighted(
            self, event: StructurePane.ProblemHighlighted) -> None:
        self.query_one(BitsPane).show_problem(event.problem)

    def on_structure_pane_block_highlighted(
            self, event: StructurePane.BlockHighlighted) -> None:
        self.query_one(BitsPane).explain_block(event.index)

    def on_structure_pane_note_highlighted(self, event: StructurePane.NoteHighlighted) -> None:
        self.query_one(BitsPane).show_note(event.text)

    def on_structure_pane_note_chosen(self, event: StructurePane.NoteChosen) -> None:
        """enter on the divergence (or where the read-back stopped, or a
        patch): the tape goes to the output there."""
        self.goto_bit(event.bit)

    def goto_bit(self, bit: int) -> None:
        """The tape at what a decoder reads over stream bit `bit`."""
        pos = 0
        for sym in self.session.build.readback.symbols:
            if sym.bit_start > bit:
                break
            pos = sym.out_pos + (sym.length if sym.kind == "match" else
                                 1 if sym.kind == "literal" else 0) \
                if sym.bit_end <= bit else sym.out_pos
        self.tape.goto(pos)
        self.tape.focus()

    def on_key(self, event) -> None:
        if event.key in ("f7", "ctrl+e") and self.focused is self.tape and \
                not self.check_action({"f7": "tables", "ctrl+e": "toggle_preview"}[event.key],
                                      ()):
            # Out of the footer here, but pressed anyway: say why nothing happens.
            event.stop()
            (self.action_tables if event.key == "f7" else self.action_toggle_preview)()
            return
        ch = event.character
        if ch is None or not (0x20 <= ord(ch) < 0x7F) or self.focused is not self.tape:
            return
        event.stop()
        event.prevent_default()
        self.type_char(ch)

    def type_char(self, ch: str) -> None:
        """A typed character into the stream at the cursor (the tape's typing;
        the statistics screen, ctrl+u, types through this too)."""
        pos = self.tape.cursor
        if pos < 0:
            self.update_status("that's before the start of the data; nothing to type over",
                               error=True)
            return
        built = self.session.build
        at = pos
        if pos >= len(built.readback.output):
            # The tape is what a decoder reads back. A literal with no code
            # writes nothing, so it isn't on the tape, but it's in the tokens:
            # typing at the end goes after it, never over it.
            at = max(pos, len(built.intended))
        args = [str(at), str(ord(ch))] + (["insert"] if self.insert_mode else []) + \
            (["text"] if self.find_matches else [])
        if self._edit("type", args, quiet=True):
            # Typed, but a decoder won't see it: say why, not nothing.
            lost = [p.message for p in self.session.problems
                    if p.where.endswith(f".tok@{at}") and "has no code" in p.message]
            bi = self.session.block_index_at(at)
            if lost:                           # short: the status line is one row
                ops = "hand-set length ops" in lost[0]
                where = "the hand-set length ops" if ops else "this block's table"
                # T8.5: and the way to one (a disassembled file's table is its own).
                way = f"; f3 b{bi}.header derives a table that has one" if ops else ""
                self._goto_saying(pos + 1, f"typed {show_byte(ord(ch))}: no code for it in "
                                           f"{where}, so a decoder won't see it{way}",
                                  error=True)
            elif "file.truncate" in self.session.project.fields and \
                    pos >= len(self.session.build.readback.output):
                # T9.2: it went in after the cut, where the file doesn't have
                # it, and nothing on screen changed or said so.
                cut = self.session.project.fields["file.truncate"].value
                self._goto_saying(pos, f"typed {show_byte(ord(ch))} after the cut: the file "
                                       f"ends after byte {cut - 1} (file.truncate), so it "
                                       "doesn't have it; ctrl+f T: no cut, or end the stream "
                                       "here. ctrl+z takes it back", error=True)
            elif bi is not None and bi in self.session.build.unread:
                # T6.5: it went into a block after a final one, and nothing said so.
                self._goto_saying(pos, f"typed {show_byte(ord(ch))} into b{bi}, which a "
                                       "decoder never reads (a block before it is final): "
                                       "ctrl+z takes it back", error=True)
            elif self.loud:
                self._goto_saying(pos + 1, self.loud)
            else:
                self.tape.goto(pos + 1)

    # ---- editing -------------------------------------------------------------------

    def _edit(self, command: str, args: list[str], quiet: bool = False) -> bool:
        try:
            changes = self.session.edit(command, args)
        except EditError as e:
            self.last_error = str(e)
            self.update_status(str(e), error=True)
            return False
        except Exception as e:                    # a bug: say so, keep the work
            return self._internal_error(f"{command} {args}", e)
        self._follow_back.clear()                 # positions may have moved
        # A quiet edit (a typed byte) says nothing of itself, but a patch it
        # moved or took away is news (T7.7: it moved silently).
        # So is what keeping the rest of the output did (T8.1).
        self.loud = "; ".join(c for c in changes
                              if re.match(r"^(p\d+ follows|removed p\d|kept the rest)", c))
        self.refresh_all(self.loud if quiet else "; ".join(changes))
        return True

    def _internal_error(self, what: str, e: Exception) -> bool:
        """A bug in an edit: say so and keep the work (the session hasn't
        changed: it takes a new text only once it has built). False, as
        `_fail`, so a prompt comes back."""
        import traceback
        log = Path.home() / ".irriflate-crash.log"
        try:
            log.write_text(f"{what}\n\n{traceback.format_exc()}")
        except OSError:
            pass
        return self._fail(f"internal error ({type(e).__name__}: {e}); nothing was changed. "
                          f"Details in {log}; please report it")

    def action_backspace(self) -> None:
        pos = self.tape.cursor
        if pos <= 0:
            self.update_status("nothing before the start to delete" if pos == 0 else
                               "that's before the start of the data", error=True)
            return
        if self._edit("delete", [str(pos - 1)], quiet=True):
            if self.loud:
                self._goto_saying(pos - 1, self.loud)
            else:
                self.tape.goto(pos - 1)

    def action_delete(self) -> None:
        self._edit("delete", [str(self.tape.cursor)], quiet=True)

    def action_insert_token(self) -> None:
        pos = self.tape.cursor
        if pos < 0:
            self.update_status("that's before the start of the data", error=True)
            return

        # T11.8 (the user's call): with INS off a token is written over the
        # bytes it makes, as a typed byte is; at the end it's added either way.
        over = not self.insert_mode and pos < len(self.session.build.intended)

        def insert(value: str) -> bool:
            try:
                changes = self.session.edit_returning(
                    "token", [str(pos), value] + (["overwrite"] if over else []))
            except EditError as e:
                return self._fail(str(e))
            except Exception as e:                # a bug: the work stays, as in _edit
                return self._internal_error(f"token {pos} {value}", e)
            made = self.session.last_result or 0
            self.refresh_all()
            self._goto_saying(pos + made, "; ".join(changes) or f"inserted {value} at {pos}")
            return True
        self._prompt(f"token to write over the bytes from {pos} (in insert mode, ctrl+o, it's inserted)"
                     if over else f"token to insert at {pos}", "", insert,
                     hint="3,4 (length,distance)   258,1 sym 284   end   "
                          "literal \"ab\"   code 0b0110")

    def action_type_hex(self) -> None:
        pos = self.tape.cursor
        if pos < 0:
            self.update_status("that's before the start of the data", error=True)
            return
        at_end = pos >= len(self.session.build.readback.output)
        how = ("appended" if at_end else "inserted" if self.insert_mode else "typed over") + \
              (", as text" if self.find_matches else ", as literals")

        def typed(value: str) -> bool:
            from ..project.edit import parse_hex
            try:
                n = len(parse_hex(value))
            except EditError as e:
                return self._fail(str(e))
            args = [str(pos)] + value.split() + (["insert"] if self.insert_mode else []) + \
                (["text"] if self.find_matches else [])
            if not self._edit("bytes", args, quiet=True):
                return False
            self._goto_saying(pos + n, f"{how.split(',')[0]} {n} byte{'s' if n != 1 else ''} "
                                       f"at {pos}" + (f"; {self.loud}" if self.loud else ""))
            return True
        self._prompt(f"bytes in hex to type at {pos} ({how})", "", typed,
                     hint="ff 00 1f    ff001f    0xff 0x00    00*16 (16 of them)",
                     history="hex bytes")

    def action_toggle_glyphs(self) -> None:
        from .render import GLYPHS, set_glyphs
        set_glyphs("plain" if GLYPHS["mode"] == "cp437" else "cp437")
        self.tape.refresh()
        self.update_status(f"byte glyphs: {GLYPHS['mode']}"
                           + (" (IRRIFLATE_GLYPHS=plain starts this way)"
                              if GLYPHS["mode"] == "plain" else ""))

    def action_toggle_matching(self) -> None:
        self.find_matches = not self.find_matches
        self.update_status("typing now lets irriflate find matches" if self.find_matches
                           else "typing now makes literals, exactly what you type")

    def action_block_matches(self) -> None:
        self._edit("matches", [f"b{self._block_here()}"])

    def action_block_literals(self) -> None:
        self._edit("literals", [f"b{self._block_here()}"])

    def action_toggle_insert(self) -> None:
        self.insert_mode = not self.insert_mode
        self.update_status("insert mode" if self.insert_mode else "overwrite mode")

    def action_undo(self) -> None:
        note = self.session.undo()
        if note is None:
            self.update_status("nothing to undo")
        else:
            self._after_history("undone", note)

    def action_redo(self) -> None:
        note = self.session.redo()
        if note is None:
            self.update_status("nothing to redo")
        else:
            self._after_history("redone", note)

    def _after_history(self, did: str, note: tuple[str, int | None]) -> None:
        """Say what ctrl+z / ctrl+r took back or did again, and go where it
        was (T8.6: "undone", with the cursor wherever it had been)."""
        what, where = note
        self._follow_back.clear()
        message = f"{did}: {what}"
        self.refresh_all(message)
        if where is not None:
            self._goto_saying(min(where, len(self.session.build.readback.output)), message)

    def _block_here(self) -> int:
        """The block a key acts on: the one highlighted in the left pane while
        it has focus (T6.6), else the tape cursor's."""
        _field, picked = self.query_one(StructurePane).picked()
        if picked is not None:
            return picked
        bi = self.session.block_index_at(max(self.tape.cursor, 0))
        return bi if bi is not None else 0

    def _field_here(self) -> tuple[str, str] | None:
        """(address, value as the set command takes it): the field highlighted
        in the left pane while it has focus, else the token under the cursor."""
        picked, _bi = self.query_one(StructurePane).picked()
        if isinstance(picked, PatchRef):
            # A patch's row: its anchor (another patch beside it).
            anchor = picked.text.split(" ")[0].partition("+")[0]
            return anchor, ""
        if picked is not None:
            return picked.address, "" if picked.value is None else picked.value
        sym = self.tape.symbol_at(self.tape.cursor)
        if sym is None:
            return None
        found = self.session.field_of(sym)
        if not found:
            return None
        addr = found[0]
        if sym.kind == "literal":
            v = sym.literal
            value = f'literal "{chr(v)}"' if 0x20 <= v < 0x7F and chr(v) not in '"\\' \
                else f"literal 0x{v:02x}"
        elif sym.kind == "match":
            value = f"match {sym.length} {sym.distance}"
        else:
            value = "end"
        return addr, value

    def _fail(self, message: str) -> bool:
        """An answer to a prompt didn't take: say why. Returns False, so a
        prompt's action can `return self._fail(...)` and the prompt comes
        back with what was typed and this message (see _prompt)."""
        self.last_error = message
        self.update_status(message, error=True)
        return False

    def _goto_saying(self, pos: int, message: str, error: bool = False) -> None:
        """Move the cursor and keep `message` on the status line: the move
        redraws it, and the message (\"inserted 8,31337 at 8\") was lost."""
        self.tape.goto(pos)
        # Kept for the move's event (or one an edit queued before it, if the
        # cursor was already here), and said now in case no event comes.
        self._after_move = (message, error, self.tape.cursor)
        self.update_status(message, error)

    def _prompt(self, title: str, value: str, then, hint: str = "",
                select: bool = True, error: str = "", history: str | None = None,
                empty: bool = False, cursor: int | None = None,
                select_from: int | None = None) -> None:
        """Ask for one line, then `then(answer)`. If `then` returns False (it
        didn't take), ask again with what was typed and why, so a typo
        costs one fix, not the whole line; esc gives up. Answers that took
        are kept per kind of prompt (`history`, or the title without its
        numbers) for ↑ in the next one. An empty answer is a shrug, like esc,
        unless `empty`: then it's an answer too (no dictionary, no data)."""
        key = history or re.sub(r"-?\d+", "#", title)
        past = self._histories.setdefault(key, [])

        def done(answer: str | None) -> None:
            if answer is None or not (answer.strip() or empty):
                if error and self._status[1]:
                    # Given up after an answer that didn't take: its error
                    # (still on the status line) is about nothing now (H5.2).
                    self.update_status("")
                return
            if answer is not None and (answer.strip() or empty):
                a = answer.strip()
                self.last_error = ""
                if then(a) is False:
                    self._prompt(title, a, then, hint, select=False,
                                 error=self.last_error or "that didn't work", history=key,
                                 empty=empty)
                    return
                if a in past:
                    past.remove(a)
                if a:
                    past.append(a)
                del past[:-100]
        self.push_screen(PromptModal(title, value, hint=hint, select=select, error=error,
                                     history=list(past), cursor=cursor,
                                     select_from=select_from), done)

    def _prompt_set(self, value: str, hint: str = "") -> None:
        def apply(a: str) -> bool:
            pairs = _split_args(a)
            # E6.5: a whole ADDRESS=VALUE typed over the value (as the hint
            # shows) kept the field's address in front: "b0.tok@0=b1.hlit=287"
            # set b0's token to "b1.hlit=287" and said it isn't a token.
            pre = value.split("=", 1)[0] + "=" if "=" in value else ""
            if pre and pairs and pairs[0].startswith(pre):
                rest = pairs[0][len(pre):]
                if re.match(r"^(b\d+\.[^=\s]+|[a-z]+\.[a-z.\[\]0-9]+)=", rest):
                    try:
                        parse_address(rest.split("=", 1)[0])
                        pairs[0] = rest
                    except EditError:
                        pass
            # A session's sync flush has no source line to write it in: set
            # says so (its refusal), not "write it in the source".
            flush = any((m := re.match(r"^b(\d+)\.", pair)) is not None and
                        self.session.project.flush_of(int(m.group(1))) is not None
                        for pair in pairs)
            if a == value.strip() and self._all_derived(pairs) and not flush:
                # enter, enter on a field (left pane, ctrl+f) would hand-set
                # it: never by accident, as in walk mode.
                self.update_status("unchanged: still derived (to hand-set it at this value, "
                                   "write it in the source, f9)")
                return True
            return self._edit("set", pairs)
        # T10.23: examples from this file's format (a PNG got gzip.os=3).
        hint = hint or {
            "png": "png.ihdr.width=21  png.idat.size=8192  image.pixel[3,4]=ff8000  "
                   "b0.hlit=260",
            "gzip": "gzip.os=3  gzip.name=\"a.txt\"  b0.hlit=260  b0.litlen['e']=9",
            "zlib": "zlib.flg=0xda  trailer.adler=1  b0.hlit=260  b0.litlen['e']=9",
        }.get(self.session.project.container,
              "b0.hlit=260  b0.litlen['e']=9  b0.tok@6=match 3 4")
        # Typing replaces the value and keeps the address (H5.3); after a
        # bare "b0." or "trailer.crc=" it adds to them.
        eq = value.find("=")
        whole = 0 < eq < len(value) - 1
        self._prompt("set ADDRESS=VALUE (several, separated by spaces, are fine)", value, apply,
                     hint=hint, select=whole, select_from=eq + 1 if whole else None)

    def _all_derived(self, pairs: list[str]) -> bool:
        from .panes import row_at
        st = self.session.state
        return bool(pairs) and all((row_at(st, p.split("=", 1)[0]) or {}).get("state")
                                   == "derived" for p in pairs)

    def action_file_tail(self) -> None:
        self._prompt_outer("file.tail")

    def action_file_head(self) -> None:
        self._prompt_outer("file.head")

    def _prompt_outer(self, address: str) -> None:
        """E2.6: the set prompt for file.tail or file.head, with its value."""
        from .panes import prompt_value
        r = next((r for r in self.session.state.field_list if r["address"] == address), None)
        if r is not None and self.session.project.fields.get(address) is not None:
            self._prompt_set(f"{address}={prompt_value(r, self.session.project)}")
        else:
            self._prompt_set(f"{address}=", hint=f"{address}=hex 00*8   {address}=\"junk\"   "
                             f"{address}=hex 1f8b0800...   (f3 takes it off)")

    def action_set_field(self) -> None:
        picked, _bi = self.query_one(StructurePane).picked()
        if isinstance(picked, PatchRef):
            self.update_status(f"{picked.address} is a patch, not a field: f3 removes it, "
                               "ctrl+k \"add a raw bit patch\" adds another", error=True)
            return
        here = self._field_here()
        self._prompt_set(f"{here[0]}={here[1]}" if here else f"b{self._block_here()}.")

    def action_release_field(self) -> None:
        # A token can't be released on its own; its block's tokens can. In
        # the left pane, the field highlighted there (T6.6).
        pane = self.query_one(StructurePane)
        picked, _bi = pane.picked()
        # P14: a table's problem row offers that table (it offered the tape's
        # block's tokens, b0.tokens on a problem about b1.dist)
        table = pane.picked_problem_table() if picked is None else None
        value = picked.address if picked is not None else \
            table or f"b{self._block_here()}.tokens"
        self._prompt("release ADDRESS ... (back to derived)", value,
                     lambda a: self._edit("release", a.split()),
                     hint="b0.hlit  b0.litlen['e']  b0.litlen  b0.ops  b0.header (the "
                          "whole table)  b0.tokens  gzip.os  p0 (a patch)")

    def action_freeze(self) -> None:
        # The table highlighted in the left pane, else the whole block (T12.6).
        what = self.query_one(StructurePane).picked_table() or f"b{self._block_here()}"
        self._prompt("freeze (write what's derived as hand-set, as built: the bytes don't "
                     "change)", what,
                     lambda a: self._edit("freeze", a.split()),
                     hint="bN (header and tokens), or bN.tokens / .header / .ops / .clc / "
                          ".litlen / .dist")

    def action_fill(self) -> None:
        """f5: a table's mode, said and switched (T12.6: the prompt didn't say
        which mode the table was in, and f5 on a table in fill mode was an
        error until `off` was typed; f7's f switches either way)."""
        bi = self._block_here()
        blk = self.session.project.blocks[bi]
        picked = self.query_one(StructurePane).picked_table()
        name = picked.split(".")[1] if picked and not picked.endswith(".ops") else "litlen"
        hint = "bN.litlen  bN.dist  bN.clc    add `off` to go back to keep"
        if blk.kind != "dynamic":
            flush = self.session.project.flush_of(bi)
            self._prompt(f"fill mode is for a dynamic block's tables, and b{bi} is "
                         f"{blk.kind} " + ("(f6 changes its type)" if flush is None else
                                           f"(message {flush}'s sync flush)")
                         + "; which table?", "",
                         lambda a: self._edit("fill", a.split()), hint=hint)
            return
        table = f"b{bi}.{name}"
        if name in blk.fill:
            title, value = (f"{table} is in fill mode: enter takes it back to keep "
                            "(derived lengths the best for their counts)", f"{table} off")
        elif blk.asks(name):
            title, value = (f"{table} fills already, because of its ? symbols (only fill "
                            "gives them a length); another table?", f"b{bi}.dist"
                            if name != "dist" else f"b{bi}.litlen")
        else:
            title, value = (f"{table} is in keep mode: fill mode gives its derived lengths "
                            "exactly the space the hand-set ones leave", table)
        self._prompt(title, value, lambda a: self._edit("fill", a.split()), hint=hint)

    def action_kind(self) -> None:
        bi = self._block_here()
        if self.session.project.flush_of(bi) is not None:
            # A session's sync flush: offering a type it can't take (the fuzz
            # find after P15: `kind b4 stored` crashed, b5's was refused).
            self.update_status(flush_words(self.session.project, bi), error=True)
            return
        self._prompt(f"b{bi} is {self.session.project.blocks[bi].kind}; make it",
                     "dynamic" if self.session.project.blocks[bi].kind != "dynamic" else "fixed",
                     lambda a: self._edit("kind", [f"b{bi}", a]),
                     hint="stored  fixed  dynamic")

    def action_cut(self) -> None:
        self._edit("cut", [str(self.tape.cursor)])

    def action_end_here(self) -> None:
        # T9.1: the cut-off download made whole is this at the end of the tape.
        self._edit("end", [str(self.tape.cursor)])

    def action_merge(self) -> None:
        self._prompt("merge which block with the next one?", f"b{self._block_here()}",
                     lambda a: self._edit("merge", [a]))

    def action_patch(self) -> None:
        here = self._field_here()
        anchor = here[0] if here else f"b{self._block_here()}.btype"
        # T7.14: the bits go in stream order, which for a header field is
        # its lowest bit first (btype 1 is 0b10); T7.1: ctrl+f flips one.
        self._prompt("patch ANCHOR[+OFFSET] overwrite|insert 0bBITS, or ... delete N",
                     f"{anchor} overwrite 0b",
                     lambda a: self._edit("bits", a.split()),
                     hint="b0.hlit+2 overwrite 0b1   b0.tok@6 insert 0b0101   b0.tok@6 delete "
                          "3. +OFFSET counts bits from the field's first one; 0bBITS are in "
                          "stream order, first written first (as the right pane shows a "
                          "field's bits: a header field's lowest bit first, so btype 1 is "
                          "0b10). To flip one bit: ctrl+f, then x on its byte")

    def action_release_patches(self) -> None:
        self._edit("release", ["patches"])

    def action_shifted(self) -> None:
        """P3: the bits from the token under the cursor (or the first of the
        block picked in the left pane) read N bits later, beside the block's
        own reading. A view: nothing changes."""
        from .shifted import ShiftScreen
        rb = self.session.build.readback
        _field, picked = self.query_one(StructurePane).picked()
        sym = None
        if picked is not None:
            sym = next((x for x in rb.symbols if x.block == picked), None)
        if sym is None:
            pos = max(self.tape.cursor, 0)
            sym = self.tape.symbol_at(pos) or next(
                (x for x in reversed(rb.symbols) if x.out_pos <= pos), None)
        if sym is None:
            self.update_status("nothing to read: a decoder reads no tokens in this stream",
                               error=True)
            return
        info = rb.blocks[sym.block]
        if info.litlen is None:
            self.update_status(f"b{sym.block} is {info.btype_name}: its bytes are stored as "
                               "they are, not codes, so there's no other way to read them; "
                               "put the cursor on a fixed or dynamic block's bytes", error=True)
            return
        self.push_screen(ShiftScreen(sym))

    def action_align(self) -> None:
        """P4: ask which bit of a byte this block's data should start on."""
        from ..project.edit import align_refusal, data_start, phase_words
        bi = self._block_here()
        b = self.session.build
        why = align_refusal(self.session.project, b, bi)
        if why is not None:
            self.update_status(why, error=True)
            return
        start = data_start(b, bi)
        self._prompt(f"b{bi}'s data starts at bit {start}, {phase_words(start)}. Put it on "
                     "which bit of a byte?", "0" if start % 8 else "",
                     lambda a: self._edit("align", [f"b{bi}", a]),
                     hint="0 (a byte boundary: a byte's first bit, the lowest) .. 7. Only "
                          f"b{bi}'s header changes: hclen, two code-length symbols trading "
                          "lengths, the length ops spelled out; every code the data uses "
                          "stays, and the status line says what changed")

    def action_tables(self) -> None:
        from .tables import TableEditor
        bi = self._block_here()
        blk = self.session.project.blocks[bi]
        if blk.kind != "dynamic":
            flush = self.session.project.flush_of(bi)
            self.update_status(f"b{bi} is {blk.kind}: its tables are fixed or it has none "
                               + ("(f6 makes it dynamic)" if flush is None else
                                  f"(the sync flush that ends message {flush}: a session "
                                  "derives it, empty and stored)"), error=True)
            return
        self.push_screen(TableEditor(bi), lambda _r: self.refresh_all())

    def action_stats(self) -> None:
        from .stats import StatsScreen
        if not self.session.build.blocks:
            self.update_status("no blocks to show", error=True)
            return
        if any(isinstance(s, StatsScreen) for s in self.screen_stack):
            return                  # ctrl+u from a screen on top of it
        self.push_screen(StatsScreen(self._block_here()), lambda _r: self.refresh_all())

    def action_walk(self) -> None:
        from .walk import WalkScreen
        self.push_screen(WalkScreen(self._block_here()), lambda _r: self.refresh_all())

    def _file_bytes(self) -> "FileBytesScreen":
        from .filebytes import FileBytesScreen
        # Start on the first byte of the token under the cursor, if any.
        sym = self.tape.symbol_at(self.tape.cursor)
        b = self.session.build
        start = b.file_offset(sym.bit_start // 8) if sym is not None else None
        screen = FileBytesScreen(start)
        self.push_screen(screen, lambda _r: self.refresh_all())
        return screen

    def action_decoders(self) -> None:
        from .matrix import MatrixScreen
        self.push_screen(MatrixScreen())

    def action_file_bytes(self) -> None:
        self._file_bytes()

    def action_add_constraint(self) -> None:
        screen = self._file_bytes()
        self.call_after_refresh(screen.action_add)

    def action_png_chunks(self) -> None:
        if self.session.project.container != "png":
            self.update_status(f"chunks are PNG's; this is {self.session.project.container}",
                               error=True)
            return
        screen = self._file_bytes()
        self.call_after_refresh(screen.action_chunks)

    def action_remove_constraint(self) -> None:
        screen = self._file_bytes()
        self.call_after_refresh(screen.action_remove)

    def action_source(self) -> None:
        # Open at the line that makes the byte under the cursor (T8.7).
        self._open_source(self.session.text, line=self.session.line_at(self.tape.cursor))

    def _open_source(self, text: str, error: str = "", line: int | None = None) -> None:
        def done(new: str | None) -> None:
            if new is None or new == self.session.text:
                return
            try:
                self.session.replace_text(new)
            except EditError as e:
                self._open_source(new, str(e))
                return
            except Exception as e:                # a bug: keep the text being edited
                self._internal_error("source (f9)", e)
                self._open_source(new, self.last_error)
                return
            self.refresh_all("project source applied")
        self.push_screen(SourceScreen(text, error, line), done)

    # ---- moving -------------------------------------------------------------------

    def action_goto(self) -> None:
        def go(a: str) -> bool:
            try:                                  # 0100 is a hundred, as typed
                pos = int(a, 16) if a.lower().lstrip("-").startswith("0x") else int(a)
            except ValueError:
                return self._fail(f"not a position: {a} (a number, like 4150 or 0x1036)")
            tape = self.tape
            end = tape.hi - 1                     # where typing appends
            if pos > end:
                self._goto_saying(pos, f"{pos} is past the end: the output is {end} "
                                       f"byte{'s' if end != 1 else ''}, the cursor is at "
                                       "the end")
            elif pos < tape.lo:
                self._goto_saying(pos, f"{pos} is before the start: positions start at 0"
                                  if tape.lo == 0 else
                                  f"{pos} is before the history the matches read "
                                  f"(it starts at {tape.lo})")
            else:
                tape.goto(pos)
            return True
        self._prompt("go to output position", "", go)

    def action_next_match(self) -> None:
        self._step_match(False)

    def action_prev_match(self) -> None:
        self._step_match(True)

    def _step_match(self, backwards: bool) -> None:
        before = self.tape.cursor
        if not self.tape.next_match(backwards=backwards):
            self.update_status("no matches")
            return
        at = self.tape.cursor
        if (at > before) if backwards else (at < before):
            # Round the end and back: say so, or it looks like a jump to nowhere.
            self.update_status("no more matches that way: back to the "
                               + ("last" if backwards else "first"))

    def action_follow(self) -> None:
        if self.focused is not self.tape:
            return
        here = self.tape.cursor
        sym = self.tape.symbol_at(here)
        if sym is None or sym.kind != "match":
            back = f" (esc goes back to the match at {self._follow_back[-1]})" \
                if self._follow_back else ""
            # E2.5: enter at the end of a line of text said only this.
            self.update_status("the cursor isn't on a match: enter follows one (a newline "
                               "is ctrl+b 0a)" + back)
            return
        # H5.18: followed to 31,329 before the start, nothing led back (esc
        # did nothing, enter said "isn't on a match"). esc does now.
        self._follow_back.append(here)
        self.tape.selected = sym.out_pos
        src = sym.out_pos - sym.distance
        self._goto_saying(src, f"match {sym.length},{sym.distance} at {sym.out_pos} copies "
                               f"from {src}: esc goes back")

    def _goto_problem(self, prob) -> None:
        if prob.bit is None:
            self.update_status(f"{prob.where or 'problem'}: {prob.message}", error=True)
            self.query_one(BitsPane).show_problem(prob)
            return
        pos = 0
        for sym in self.session.build.readback.symbols:
            if sym.bit_start > prob.bit:
                break
            pos = sym.out_pos
        message = f"{prob.severity}: {prob.message}"
        moved = pos != self.tape.cursor
        if moved:
            self._pending_problem = prob
        self.tape.goto(pos)
        if moved:
            self._after_move = (message, True, self.tape.cursor)
        self.update_status(message, error=True)
        self.update_bits(pos, prob)

    def _step_problem(self, step: int) -> None:
        probs = self.session.problems
        if not probs:
            self.update_status("no problems")
            return
        self._problem_at = (self._problem_at + step) % len(probs)
        self._goto_problem(probs[self._problem_at])

    def action_next_problem(self) -> None:
        self._step_problem(1)

    def action_prev_problem(self) -> None:
        self._step_problem(-1)

    def on_descendant_focus(self, event) -> None:
        """A narrow window's left pane folds again when focus leaves it for
        anything else on the main screen (esc, a click on the tape, a block
        chosen). A prompt opened from it is another screen: it stays open."""
        w = event.widget
        if w.screen is not self.screen_stack[0]:
            return
        pane = self.query_one(StructurePane)
        if pane.has_class("-open") and pane not in w.ancestors_with_self:
            pane.remove_class("-open")
        if hasattr(self, "_status"):
            self._draw_status()                 # "left pane · esc: tape", or not (H5.6)

    def on_resize(self, event) -> None:
        narrow = event.size.width < NARROW
        if narrow != getattr(self, "_narrow", narrow) and self.screen is self.screen_stack[0]:
            self.update_status(_FOLDED if narrow else "")
        self._narrow = narrow
        self.update_status_width()

    def action_focus_tape(self) -> None:
        preview = self.query_one(PreviewView)
        if preview.display and self.focused is not preview:
            # T10.7: esc from the left pane goes back to the preview it came
            # from (esc in the preview itself goes to the tape).
            preview.focus()
            self.update_bits(self.tape.cursor)
            self.update_status()
            return
        if preview.display:
            self._show_tape()
        back = self.focused is not self.tape
        self.tape.focus()
        if not back and self._follow_back:
            # Back to the match enter followed (H5.18).
            at = self._follow_back.pop()
            self._goto_saying(min(at, len(self.session.build.readback.output)),
                              f"back at the match at {at}")
            return
        if back:
            self.update_bits(self.tape.cursor)
            # The left pane's message is over; at 80 columns it took two rows.
            self.update_status()

    def action_focus_fields(self) -> None:
        """Into the left pane, from the keyboard: arrows move, enter sets a
        field or goes to a problem, esc comes back."""
        from textual.widgets import Tree
        pane = self.query_one(StructurePane)
        if self.size.width < NARROW and not pane.has_class("-open"):
            # Folded (a narrow window): open it, and go in once it's laid out.
            pane.add_class("-open")
            self.call_after_refresh(self.action_focus_fields)
            return
        tree = pane.query_one(Tree)
        tree.focus()
        if tree.cursor_node is None or not isinstance(
                tree.cursor_node.data, (FieldRef, ProblemRef, ProblemGroupRef)):
            first = next((n for n in _walk_nodes(tree.root)
                          if isinstance(n.data, FieldRef) and n.line >= 0), None)
            if first is not None:
                tree.move_cursor(first)
        pane.explain(tree.cursor_node)
        # The status line starts "left pane · esc: tape" while you're here.
        self.update_status("enter sets a field, goes to a problem or opens a group of them")

    def action_dictionary(self) -> None:
        """Ask for the preset dictionary: text, "quoted", hex, or `file PATH`
        (P9: its bytes read from a file, which the project names)."""
        from ..project.containers import zdict_of
        from ..project.edit import bytes_text
        from ..project.parse import ParseError, _bytes_arg, _split
        from ..disasm import quote
        d = zdict_of(self.session.project)
        dv = self.session.project.fields.get("file.dictionary")

        def apply(v: str) -> bool:
            # emptied: no dictionary (T3.1; an empty one, FDICT with DICTID 1, is
            # `irriflate set P 'file.dictionary=""'`)
            if v in ('""', "none", ""):
                return self._edit("release", ["file.dictionary"]) if d is not None else True
            if v.startswith("file ") or v == "file":
                path = v[4:].strip()
                if path[:1] == '"':
                    try:
                        path = _bytes_arg(_split(path, 0), 0, "path").decode("utf-8", "replace")
                    except ParseError as e:
                        return self._fail(e.message)
                if not path:
                    return self._fail("file takes a path: file /usr/share/common-licenses/BSD")
                return self._edit("set", [f"file.dictionary=file {quote(path.encode())}"])
            if v.startswith('"') or v.startswith("hex ") or v == "hex":
                try:
                    data = _bytes_arg(_split(v, 0), 0, "dictionary")
                except ParseError as e:
                    return self._fail(e.message)
            else:
                data = v.encode("latin-1", "replace")          # bare text is text
            # Written compact (hex 00*31329), however it was typed or pasted.
            return self._edit("set", [f"file.dictionary={bytes_text(data)}"])
        now = f"file {quote(dv.source.encode())}" if dv is not None and dv.source else \
            bytes_text(d) if d is not None else ""
        self._prompt("preset dictionary: the bytes a decoder has before the start, so a "
                     "match can reach into them (zlib writes FDICT and their Adler-32)",
                     now, apply, empty=True,
                     hint='file /usr/share/common-licenses/BSD   hello world   '
                          '"with \\x00 escapes"   hex 00 ff 10   hex 00*32768   '
                          'empty: none')

    def action_spell_ops(self) -> None:
        bi = self._block_here()
        if self.session.project.blocks[bi].kind != "dynamic":
            self.update_status(f"b{bi} is {self.session.project.blocks[bi].kind}; length ops "
                               "are for dynamic blocks", error=True)
            return
        self._edit("op", [f"b{bi}", "spell"])

    # ---- the pixel preview ----------------------------------------------------------

    def action_toggle_preview(self) -> None:
        preview = self.query_one(PreviewView)
        if preview.display:
            self._show_tape()
            return
        s = self.session
        if s.project.container != "png" or s.state.image is None:
            self.update_status("the preview is for a PNG with an IHDR a reader can use"
                               if s.project.container == "png" else
                               f"the preview is for PNG; this is {s.project.container}",
                               error=True)
            return
        line = s.scanline_at(self.tape.cursor)
        at = s.state.image.pixel_at(line, max(self.tape.cursor, line.start + 1)) \
            if line is not None else None
        self.tape.display = False
        preview.display = True
        if at:
            preview.show_pixel(*at)
        preview.focus()
        self.update_status("pixel preview: enter goes to a pixel's bytes, ctrl+e or esc "
                           "back to the tape")

    def action_member_add(self) -> None:
        self._edit("member", ["add", str(self.tape.cursor)])

    def action_member_before(self) -> None:
        """P7: the set prompt for gzip[N].before, N the member at the cursor."""
        k = self.session.member_at(max(self.tape.cursor, 0))
        if not k:
            self.update_status("this is member 0: bytes before it are file.head (ctrl+k "
                               "\"bytes before the stream\"); put the cursor in a later "
                               "member", error=True)
            return
        address = f"gzip[{k}].before"
        v = self.session.project.fields.get(address)
        from ..project.edit import bytes_text
        self._prompt_set(f"{address}={bytes_text(v.value) if v is not None else 'hex 00*8'}",
                         hint=f"{address}=hex 00*8 (8 zero bytes)   {address}=\"junk\"   "
                              "(f3 on it takes it off)")

    def action_member_remove(self) -> None:
        k = self.session.member_at(max(self.tape.cursor, 0))
        if not k:
            self.update_status("this is the first member: there's none before it to join "
                               "(put the cursor in a later one)", error=True)
            return
        self._edit("member", ["remove", str(k)])

    def action_image_from_output(self) -> None:
        self._edit("image", ["from-output"])

    def action_image_new(self) -> None:
        self._edit("image", ["new"])

    def action_image_off(self) -> None:
        self._edit("image", ["off"])

    def _pixel_here(self) -> tuple[int, int] | None:
        """The pixel the preview or the tape cursor is on."""
        preview = self.query_one(PreviewView)
        if preview.display:
            return preview.px, preview.py
        s = self.session
        line = s.scanline_at(self.tape.cursor) if s.state.image is not None else None
        if line is None:
            return None
        return s.state.image.pixel_at(line, max(self.tape.cursor, line.start + 1))

    def _pixel_or_say(self) -> tuple[int, int] | None:
        """The pixel under the cursor, or None having said why there isn't one."""
        at = self._pixel_here()
        if at is None:
            s = self.session
            self.update_status(
                f"pixels are PNG's; this is {s.project.container}"
                if s.project.container != "png" else
                "no image to set: the IHDR doesn't describe one a reader can draw"
                if s.state.image is None else
                "the cursor isn't on a pixel: put it on an image row, or pick one in the "
                "preview (ctrl+e)", error=True)
        return at

    def _need_pixels(self) -> bool:
        if self.session.project.image is not None:
            return True
        self.update_status("the image isn't pixels yet: ctrl+k, 'image as pixels' (it keeps "
                           "the image and derives the filter bytes from then on)", error=True)
        return False

    def action_edit_pixel(self) -> None:
        at = self._pixel_or_say()
        if at is None or not self._need_pixels():
            return
        x, y = at
        s = self.session
        lay = s.state.image
        rows = s.project.image.rows
        row = rows[y].value if y < len(rows) else b""
        from ..project.image import pixel_hint, png_chunk_data
        plte = png_chunk_data(s.build.data, b"PLTE") if lay.color == 3 else None
        # T10.5: the hint says what this image's pixel is (an index, 2 bytes
        # of grey, ...), not "like ff8000" for all of them.
        hint = pixel_hint(lay, len(plte) // 3 if plte else None)
        if lay.bits_per_pixel >= 8:
            n = lay.bits_per_pixel // 8
            cur = row[x * n:(x + 1) * n].hex()
        else:
            from ..derive.pngfilter import _pixels
            px = _pixels(row, lay.width, lay.bits_per_pixel)
            cur = str(px[x]) if x < len(px) else "0"
        if lay.color == 3 and plte:
            i = int(cur, 16) if lay.bits_per_pixel >= 8 else int(cur)
            hint += (f"; now {cur} (index {i}): #{plte[3 * i:3 * i + 3].hex()}"
                     if 3 * i + 3 <= len(plte) else f"; now {cur} (index {i}), past the PLTE")
        self._prompt(f"pixel {x},{y} ({lay.describe()})", cur,
                     lambda v: self._edit("set", [f"image.pixel[{x},{y}]={v}"]), hint=hint)

    def action_row_filter(self) -> None:
        at = self._pixel_or_say()
        if at is None or not self._need_pixels():
            return
        from .modals import ChoiceModal
        s = self.session
        lay = s.state.image
        y = at[1]
        key = str(y)
        if lay.interlace == 1:
            from ..project.image import ADAM7
            x = at[0]
            p = next(i for i, (x0, y0, dx, dy) in enumerate(ADAM7, 1)
                     if x >= x0 and y >= y0 and (x - x0) % dx == 0 and (y - y0) % dy == 0)
            key = f"{p}:{y}"
        self._choose_filter(key)

    def _choose_filter(self, key: str | None) -> None:
        """The filter list for row `key` (None: the whole image's, T10.16),
        the one in use marked (T10.20)."""
        from .modals import ChoiceModal
        im = self.session.project.image
        whole = im.default.value if im is not None and im.default else "auto"
        mine = im.filters.get(key) if im is not None and key is not None else None
        now = str(mine.value) if mine is not None else whole
        names = ("none", "sub", "up", "average", "paeth")
        words = {"best": "best   the smallest sum of absolute values",
                 "auto": "auto   what libpng would pick"}
        choices = [(words.get(n, n) + ("   (now)" if n == now else ""), n)
                   for n in names + ("best", "auto")]
        tail = f"image.filter[{key}]" if key is not None else "image.filter"
        number = now not in names + ("best", "auto")
        choices.append(("a type number (over 4 is a lie readers stop at)"
                        + (f"   (now {now})" if number else ""), "number"))
        if key is not None:
            choices.append(("back to the image's filter (release this row's)"
                            + (f"   (now: {whole})" if mine is None else ""), "release"))

        def picked(v: str | None) -> None:
            if v is None:
                return
            if v == "release":
                self._edit("release", [tail])
            elif v == "number":
                self._prompt(f"filter type for {'row ' + key if key else 'every row'}", "5",
                             lambda n: self._edit("set", [f"{tail}={n}"]))
            else:
                self._edit("set", [f"{tail}={v}"])
        self.push_screen(ChoiceModal(f"filter for row {key}" if key is not None else
                                     "filter for every row (rows set apart keep theirs)",
                                     choices), picked)

    def on_structure_pane_image_filter_chosen(self, event) -> None:
        if not self._need_pixels():
            return
        self._choose_filter(event.row)

    def _show_tape(self) -> None:
        self.query_one(PreviewView).display = False
        self.tape.display = True
        self.tape.focus()

    def on_preview_view_moved(self, event: PreviewView.Moved) -> None:
        # T10.6: the pixel is the tape's cursor too: the status line and the
        # right pane follow it, an edit keeps it, and the tape is on its bytes
        # when you go back. T10.2: the hidden preview's start isn't a move.
        preview = self.query_one(PreviewView)
        if not preview.display or event.pos >= len(self.session.build.readback.output):
            return
        if self._tape_pixel() != (preview.px, preview.py):
            self.tape.goto(event.pos)

    def _tape_pixel(self) -> tuple[int, int] | None:
        """The pixel the tape's cursor is in (its filter byte: the row's first)."""
        s = self.session
        line = s.scanline_at(self.tape.cursor) if s.state.image is not None else None
        if line is None:
            return None
        return s.state.image.pixel_at(line, max(self.tape.cursor, line.start + 1))

    def on_preview_view_go_to(self, event: PreviewView.GoTo) -> None:
        self._show_tape()
        n = len(self.session.build.readback.output)
        if event.pos >= n:                        # the stream stops before this pixel
            self._goto_saying(event.pos, f"that pixel's bytes would start at {event.pos}, "
                                         f"but the output is {n} bytes: the cursor is at "
                                         "the end")
        else:
            self.tape.goto(event.pos)

    # ---- files --------------------------------------------------------------------

    def action_save(self) -> None:
        if self.session.path:
            self._save(self.session.path)
        else:
            self.action_save_as()

    def action_save_as(self) -> None:
        self._prompt(f"save the project as{_names_go()}", self.session.suggested_path(),
                     self._save, history="save as")

    def _save(self, path: str, sure: bool = False) -> bool:
        target = Path(path).expanduser()
        if target.is_dir():
            return self._fail(f"{path} is a folder: give a file name in it")
        if not sure and not self._ours(target, self.session.path):
            return self._ask_to_replace(
                target, "the project text", lambda: self._save(path, True),
                lambda: self._prompt(f"save the project as{_names_go()}", path, self._save,
                                     select=False, history="save as"))
        try:
            self.session.save(str(target))
        except EditError as e:
            return self._fail(str(e))
        except OSError as e:
            return self._fail(f"can't save to {path}: {os_reason(e)}")
        self._subtitle()
        self.update_status(f"saved {target}")
        return True

    def _ours(self, target: Path, own: str | None) -> bool:
        """Writing `target` loses nothing: it isn't there, or it's this
        project's own file, or this session wrote it already."""
        if not target.exists():
            return True
        here = target.resolve()
        return (own is not None and here == Path(own).expanduser().resolve()) or \
            here in self._written

    def _ask_to_replace(self, target: Path, what: str, go, back) -> bool:
        """`target` is a file this session didn't write: ask before `go()`
        replaces it; no brings the path back with `back()`."""
        src = self.session.source
        if src and target.resolve() == Path(src).expanduser().resolve():
            question = f"{target} is the file you opened. Replace it with {what}?"
        else:
            n = target.stat().st_size
            question = (f"{target} is already there ({n:,} byte{'s' if n != 1 else ''}). "
                        f"Replace it with {what}?")
        self.push_screen(ConfirmScreen(question), lambda yes: go() if yes else back())
        return True

    def action_write(self) -> None:
        base = self.session.path or self.session.source or "untitled"
        suggested = str(Path(base).with_suffix("")) + _EXT[self.session.project.container]
        if self.session.source and Path(suggested) == Path(self.session.source):
            suggested = str(Path(base).with_suffix("")) + ".out" + _EXT[self.session.project.container]

        def write(path: str, sure: bool = False) -> bool:
            target = Path(path).expanduser()
            if target.is_dir():
                return self._fail(f"{path} is a folder: give a file name in it")
            if not sure and not self._ours(target, None):
                n = len(self.session.build.data)
                return self._ask_to_replace(
                    target, f"the built file ({n:,} byte{'s' if n != 1 else ''})",
                    lambda: write(path, True),
                    lambda: self._prompt(f"write the built file to{_names_go()}", path, write,
                                         select=False, history="write"))
            try:
                n = self.session.write_output(str(target))
            except OSError as e:
                return self._fail(f"can't write {path}: {os_reason(e)}")
            self._written.add(target.resolve())
            self.update_status(f"wrote {n} bytes to {target}")
            return True
        self._prompt(f"write the built file to{_names_go()}", suggested, write, history="write")

    def action_container(self) -> None:
        from .modals import ChoiceModal
        names = {"raw": "raw DEFLATE (.deflate)", "zlib": "zlib (.zlib)",
                 "gzip": "gzip (.gz)", "png": "PNG (.png)"}
        now = self.session.project.container
        choices = [(f"{label}{'   (now)' if k == now else ''}", k) for k, label in names.items()]

        def chosen(kind: str | None) -> None:
            if kind and kind != now and self._edit("container", [kind], quiet=True):
                self.update_status(f"now {names[kind]}; ctrl+w writes the file, "
                                   f"ctrl+s saves the project")
        # H5.7: "write the stream as which format?" read as if it wrote a file.
        self.push_screen(ChoiceModal("change the format to (the DEFLATE stream in it stays; "
                                     "ctrl+w writes the file)", choices), chosen)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_new_project(self) -> None:
        self._switch_session(Session.open(None), is_new=True)

    def action_open_file(self) -> None:
        def go(path: str) -> bool:
            # Read it first: a file that won't open brings the prompt back
            # with why, before anything asks about leaving this project.
            p = Path(path).expanduser()
            if p.is_dir():
                return self._fail(f"{path} is a folder: give a file in it")
            try:
                what, streams = Session.streams_in(str(p))
            except OSError as e:
                return self._fail(f"can't open {path}: {os_reason(e)}")
            if streams:
                # T11.4 (the user's call): the streams in a PDF, a zip, ...
                self._ask_stream(str(p), what, streams)
                return True
            try:
                new = Session.open(str(p))
            except OSError as e:
                return self._fail(f"can't open {path}: {os_reason(e)}")
            except (ParseError, BuildError) as e:
                return self._fail(f"can't open {path}: line {e.line}: {e.message} "
                                  "(it's a project with a mistake: fix it in an editor)")
            except FormatError as e:              # says what it couldn't read
                return self._fail(f"can't open {path}: {e}")
            except Exception as e:                # a bug: say so, keep this project
                return self._internal_error(f"open {path}", e)
            self._switch_session(new)
            return True
        here = self.session.path or self.session.source
        start = f"{Path(here).parent}/" if here and str(Path(here).parent) != "." else ""
        self._prompt("open: a project (.irr), or a .gz / .zlib / .png / raw DEFLATE file "
                     "(disassembled)", start, go, select=False)

    def _ask_stream(self, path: str, what: str, streams: list) -> None:
        """Which of the DEFLATE streams in a file to open (T11.4, the user's
        call "Stream + keep file"): the bytes before it are file.head and
        after it file.tail, so ctrl+w writes the whole file back. esc reads
        the file as raw DEFLATE from byte 0, as before."""
        from .modals import ChoiceModal
        choices = [(f.describe(), str(f.offset)) for f in streams]
        choices.append(("read it as raw DEFLATE from byte 0", "raw"))

        def chosen(value: str | None) -> None:
            at = int(value) if value and value != "raw" else 0
            try:
                new = Session.open(path, at=at)
            except FormatError as e:
                self._fail(f"can't open {path}: {e}")
                return
            except Exception as e:                # a bug: say so, keep this project
                self._internal_error(f"open {path} at {at}", e)
                return
            self._switch_session(new)
        self.push_screen(ChoiceModal(
            f"{Path(path).name} is {what}, not a stream irriflate builds. Its DEFLATE "
            f"streams (the file around the one you pick comes along, so ctrl+w writes it "
            "all back):", choices,
            hint="↑↓ and enter · esc: read it as raw DEFLATE from byte 0"), chosen)

    def _switch_session(self, new: Session, is_new: bool = False) -> None:
        """Put another session (an opened file, a new project) in place of this one."""
        def go() -> None:
            self.session.take(new)
            self._written.clear()
            self._follow_back.clear()
            self._problem_at = -1
            self._after_move = None
            self._pending_problem = None
            if self.query_one(PreviewView).display:
                self._show_tape()
            self.tape.focus()
            self.refresh_all()
            if is_new:
                self._goto_saying(0, "new project")
            else:
                self.tape.goto(0)
                self._hello()

        if not self.session.modified:
            go()
            return

        def answer(yes: bool | None) -> None:
            if yes:
                go()
        self.push_screen(ConfirmScreen("The project has unsaved changes. Leave it anyway?"),
                         answer)

    def action_quit_app(self) -> None:
        if not self.session.modified:
            self.exit()
            return

        def answer(yes: bool | None) -> None:
            if yes:
                self.exit()
        self.push_screen(ConfirmScreen("The project has unsaved changes. Quit anyway?"),
                         answer)


def _walk_nodes(node):
    """A tree's nodes, depth first."""
    for child in node.children:
        yield child
        yield from _walk_nodes(child)


def _split_args(text: str) -> list[str]:
    """`a=1 b.tok@3=match 3 4 c=2` -> one argument per ADDRESS=VALUE.

    A value can have spaces (a token), so a new argument starts only at a word
    that looks like ADDRESS=.
    """
    import re
    parts: list[str] = []
    for word in text.split(" "):
        if re.match(r"^(b\d+\.[^=\s]+|[a-z]+\.[a-z.]+)=", word) or not parts:
            parts.append(word)
        else:
            parts[-1] += " " + word
    return [p for p in parts if p]


def run(path: str | None) -> int:
    session = Session.open(path)
    app = IrriflateApp(session)
    if path:
        try:
            app._streams_at_start = (path, *Session.streams_in(path))
        except OSError:
            pass
    app.run()
    return 0
