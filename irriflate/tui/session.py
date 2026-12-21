"""The TUI's working state: a project's text, its build, and its history.

The project text is the single source of truth, the same as on the command
line. Every edit goes through irriflate.project.edit, which works on that text,
so anything done in the TUI is something a script could have done, and the
file on disk is always a normal project.

Undo and redo are snapshots of the text. Projects are small; that's simpler
and harder to get wrong than inverse operations.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..core.events import Problem
from ..core.policy import PERMISSIVE, Policy
from ..core.words import nof
from ..project import Build, BuildError, ParseError, build, parse
from ..project.edit import (EditError, apply, cached_build, fields as field_rows,
                            remember_build)
from ..project.constraints import (bad_file_offsets, bad_output_positions,
                                   check as check_constraints)
from ..project.model import Project
from ..verdict import first_divergence, zlib_verdict

NEW_PROJECT = """irriflate 3
container raw

block fixed final
  end
"""

_WBITS = {"raw": -15, "zlib": 15, "gzip": 31, "png": 15, "session": -15}


@dataclass
class State:
    """Everything the screen draws from, rebuilt after each edit."""
    project: Project
    build: Build
    zlib: dict
    divergence: dict | None
    states: dict[int, str]            # bit start of each written item -> 'set' / 'derived'
    labels: dict[int, str]            # bit start -> address
    field_list: list[dict] = field(default_factory=list)
    # Byte constraints: one result per `constrain` line (bad bytes without
    # their fields; ask constraints.fields_at for the one under the cursor),
    # and the bad bytes indexed for drawing.
    constraints: list[dict] = field(default_factory=list)
    bad_file: dict[int, list[str]] = field(default_factory=dict)   # file offset -> ids
    bad_output: set[int] = field(default_factory=set)
    # PNG: the image layout a reader would use, and its scanlines (as far as
    # the output goes). None / empty for anything else.
    image: object = None
    scanlines: list = field(default_factory=list)
    image_out: dict[int, int] = field(default_factory=dict)     # output pos -> image offset
    image_set: set[int] = field(default_factory=set)            # ... hand-set by `byte`
    # Built and read-back items by their first bit, (end, key): made when
    # first asked for (Session.field_of).
    items_at: tuple | None = None


# An edit's message that says the state it left reads backwards after
# "undone:" (H5.11: "undone: b0.litlen is back in keep mode", and it was in
# fill mode again). Said as what was done instead.
_AS_ACTION = [
    (r"^(\S+) is (?:now )?in fill mode\b.*", r"put \1 in fill mode"),
    (r"^(\S+) is back in keep mode\b.*", r"put \1 back in keep mode"),
    (r"^(b\d+) is now (\w+)$", r"made \1 \2"),
    (r"^now (.+?) \(was (.+)\)$", r"changed the format from \2 to \1"),
    (r"^(b\d+) is all literals now$", r"spelled \1 out as literals"),
    (r"^(b\d+)'s matches are irriflate's to find now$", r"left \1's matches to irriflate"),
    (r"^the image's bytes are text in the blocks now\b.*",
     "made the image's pixels text in the blocks"),
]


def _as_action(change: str) -> str:
    for pattern, action in _AS_ACTION:
        if re.match(pattern, change, re.S):
            return re.sub(pattern, action, change, flags=re.S)
    return change


def _undo_note(changes: list[str], command: str) -> str:
    """What ctrl+z / ctrl+r say an edit was: all it did when that's short
    (T12.10: setting two lengths was "undone: set b0.litlen['.'] 1"), else
    the first change and how many more."""
    # What follows from an edit (the rest kept, a patch moved with its
    # field) isn't what was done: "undone: typed 't' at 51" (T8.6).
    done = [_as_action(c) for c in changes
            if not re.match(r"^(kept the rest|p\d+ follows|removed p\d)", c)] or changes
    if not done:
        return command
    whole = "; ".join(done)
    if len(done) == 1 or len(whole) <= 100:
        return whole
    return f"{done[0]} (and {nof(len(done) - 1, 'more change')})"


class Session:
    def __init__(self, text: str, path: str | None = None, source: str = "",
                 policy: Policy = PERMISSIVE):
        self.path = path              # where ^s saves; None until chosen
        self.source = source          # what was opened, if it wasn't a project
        self.written: str | None = None   # the last file ctrl+w wrote (save-as names after it)
        self.policy = policy
        self.text = text
        # Modified means changed since it was opened (or saved): just opening
        # a file, or starting a new project, has nothing to lose yet.
        self.saved_text = text
        self.last_result: int | None = None
        self.undo_stack: list[str] = []
        self.redo_stack: list[str] = []
        # What each undo / redo step does, and the output position it did it
        # at (None: no one place), so ctrl+z can go there and say it (T8.6).
        self.undo_notes: list[tuple[str, int | None]] = []
        self.redo_notes: list[tuple[str, int | None]] = []
        self.state = self._evaluate(text)

    # ---- opening -------------------------------------------------------------

    @classmethod
    def open(cls, path: str | None, at: int = 0) -> "Session":
        """A project, or a file disassembled; `at`: the stream starts there,
        in a file around it (a PDF, a zip: file.head and file.tail)."""
        if path is None:
            return cls(NEW_PROJECT)
        p = Path(path)
        if _is_project(p):
            return cls(p.read_text(encoding="utf-8"), str(p))
        from ..disasm import disassemble
        text = disassemble(p.read_bytes(), None, str(p), at=at)
        return cls(text, None, source=str(p))

    @staticmethod
    def streams_in(path: str) -> tuple[str, list]:
        """(what the file is, the DEFLATE streams in it) for a file that is
        neither a project nor a stream irriflate builds (trial 11: a PDF read
        as raw DEFLATE from byte 0). No streams for a project, a gzip, zlib
        or PNG file, or a raw stream that reads to its end."""
        p = Path(path)
        if _is_project(p):
            return "", []
        from ..fileformat import detect, find_streams, raw_reads_whole
        data = p.read_bytes()
        if not data or detect(data) != "raw" or raw_reads_whole(data):
            return "", []
        what = "a PDF" if data.startswith(b"%PDF") else \
            "a zip" if data.startswith(b"PK\x03\x04") else \
            "not a gzip, zlib, PNG or raw DEFLATE file"
        return what, find_streams(data)

    def take(self, other: "Session") -> None:
        """Become another session (open / new in the TUI). The panes hold this
        object, so it changes in place."""
        self.__dict__.clear()
        self.__dict__.update(other.__dict__)

    # ---- building ------------------------------------------------------------

    def _evaluate(self, text: str) -> State:
        from ..project.assemble import no_gc
        with no_gc():                   # E4.8: as in build, and its rows too
            return self._evaluate_text(text)

    def _evaluate_text(self, text: str) -> State:
        hit = cached_build(text, self.policy)
        if hit is not None:
            project, b = hit
        else:
            project = parse(text, self.path or "")
            b = build(project, self.policy)
            remember_build(text, project, b, self.policy)
        from ..project.containers import zdict_of
        z = zlib_verdict(_WBITS[project.container], b.zlib_input, zdict_of(project))
        z.pop("output", None)
        rows = field_rows(project, b)
        states, labels = {}, {}
        for r in rows:
            if "bits" in r:
                states.setdefault(r["bits"][0], r["state"])
                labels.setdefault(r["bits"][0], r["address"])
        div = first_divergence(b.items, b.readback.items, b.readback)
        cons = check_constraints(project, b, with_fields=False)
        image, lines = None, []
        if project.container == "png":
            from ..project.image import layout
            image = layout(b.data)
            if image is not None:
                lines = image.rows(len(b.readback.output))
        st = State(project, b, z, div, states, labels, rows, cons,
                   bad_file_offsets(cons), bad_output_positions(cons), image, lines)
        # Output bytes an `image` group made, and which of them are hand-set.
        if project.image is not None:
            hand = {o for o in project.image.bytes}
            for bb in b.blocks:
                for out, n, off in bb.image:
                    for k in range(n):
                        st.image_out[out + k] = off + k
                        if off + k in hand:
                            st.image_set.add(out + k)
        return st

    @property
    def project(self) -> Project:
        return self.state.project

    @property
    def build(self) -> Build:
        return self.state.build

    @property
    def problems(self) -> list[Problem]:
        return self.state.build.problems

    @property
    def modified(self) -> bool:
        return self.text != self.saved_text

    # ---- editing -------------------------------------------------------------

    def edit(self, command: str, args: list[str]) -> list[str]:
        """Run an edit command. Raises EditError, leaving everything as it was.
        An edit that leaves the project text as it was is no undo step
        (T12.8: ctrl+z then "undid" it, and nothing changed)."""
        new, changes = apply(self.text, self.path or "", command, args)
        if new == self.text:
            return changes
        where = int(args[0]) if command in _AT_POSITION and args and args[0].isdigit() \
            else None
        self._replace(new, (_undo_note(changes, command), where))
        return changes

    def edit_returning(self, command: str, args: list[str]) -> list[str]:
        """The same, keeping how many output bytes a token made. Through
        `apply` like every edit (patches follow it); the rest of the output
        stays as it was, so the output grew by just those bytes."""
        if command != "token":
            return self.edit(command, args)
        from ..project.edit import token_made
        words = [w for w in args[1:] if w != "overwrite"] or args[1:]
        made = token_made(self.build, int(args[0]), " ".join(words))
        changes = self.edit(command, args)
        # The token's own bytes: written over the output, it grows by less.
        self.last_result = made
        return changes

    def replace_text(self, new: str) -> None:
        """Take a whole new project text (the source editor). Checked first."""
        try:
            self._evaluate(new)
        except (ParseError, BuildError) as e:
            raise EditError(str(e)) from None
        self._replace(new, ("the source edit (f9)", None))

    def _replace(self, new: str, note: tuple[str, int | None] = ("an edit", None)) -> None:
        state = self._evaluate(new)
        self.undo_stack.append(self.text)
        self.undo_notes.append(note)
        self.redo_stack.clear()
        self.redo_notes.clear()
        self.text, self.state = new, state

    def undo(self) -> tuple[str, int | None] | None:
        """Take back the last edit: (what it was, where), or None if there's
        nothing to take back."""
        if not self.undo_stack:
            return None
        note = self.undo_notes.pop() if self.undo_notes else ("an edit", None)
        self.redo_stack.append(self.text)
        self.redo_notes.append(note)
        self.text = self.undo_stack.pop()
        self.state = self._evaluate(self.text)
        return note

    def redo(self) -> tuple[str, int | None] | None:
        if not self.redo_stack:
            return None
        note = self.redo_notes.pop() if self.redo_notes else ("an edit", None)
        self.undo_stack.append(self.text)
        self.undo_notes.append(note)
        self.text = self.redo_stack.pop()
        self.state = self._evaluate(self.text)
        return note

    def line_at(self, pos: int) -> int | None:
        """The project line that makes output byte `pos`: its token, or its
        stored block's data (f9 opens there, T8.7)."""
        from ..project.edit import Doc, _locate
        try:
            bi, _k, _start, t = _locate(Doc(self.text, self.path or ""), max(pos, 0),
                                        self.build)
        except EditError:
            return None
        b = self.project.blocks[bi]
        if t is not None and t.line:
            return t.line
        if b.kind == "stored":
            return b.data_line or b.line
        return b.last_line or b.line

    # ---- files ----------------------------------------------------------------

    def suggested_path(self) -> str:
        if self.path:
            return self.path
        if self.source:
            return str(Path(self.source).with_suffix("")) + ".irr"
        if self.written:
            # H5.13: the file ctrl+w just wrote names the project next to it
            # (save-as offered untitled.irr in the working folder).
            return str(Path(self.written).with_suffix("")) + ".irr"
        return "untitled.irr"

    def save(self, path: str | None = None) -> str:
        path = path or self.path
        if not path:
            raise EditError("no file name yet")
        Path(path).write_text(self.text, encoding="utf-8")
        self.path = path
        self.saved_text = self.text
        return path

    def write_output(self, path: str) -> int:
        data = self.build.data
        Path(path).write_bytes(data)
        self.written = path
        return len(data)

    # ---- looking things up -----------------------------------------------------

    def block_index_at(self, pos: int) -> int | None:
        """The block whose intended output holds `pos` (the end belongs to the
        last; in a session to the last message, where typing there goes: the
        sync flush after it is derived, with no lines of its own)."""
        blocks = self.build.blocks
        for i, bb in enumerate(blocks):
            if bb.out_start <= pos < bb.out_end:
                return i
        last = len(blocks) - (2 if self.project.container == "session" else 1)
        return max(last, 0) if blocks and pos >= blocks[-1].out_end else None

    def member_starts(self) -> list[int]:
        """Output positions where gzip members 1, 2, ... start, in what a
        decoder reads (the tape's output): a patch can move them (E1.3)."""
        reads = self.build.member_reads
        if len(reads) == len(self.build.member_cuts):
            return [r[2] for r in reads[1:]]
        return [o for _bit, o in self.build.member_cuts[1:]]

    def member_at(self, pos: int) -> int:
        return sum(pos >= o for o in self.member_starts())

    def scanline_at(self, pos: int):
        """The PNG scanline holding output byte `pos`, or None."""
        from bisect import bisect_right
        lines = self.state.scanlines
        starts = getattr(self.state, "_scan_starts", None)
        if starts is None:
            starts = self.state._scan_starts = [r.start for r in lines]
        i = bisect_right(starts, pos) - 1
        if i >= 0 and pos < lines[i].end:
            return lines[i]
        return None

    def field_at_bit(self, bit: int) -> tuple[str, str] | None:
        """(address, state) of the written item that starts at `bit`."""
        if bit in self.state.labels:
            return self.state.labels[bit], self.state.states[bit]
        return None

    def field_of(self, sym) -> tuple[str, str] | None:
        """(address, state) of what was built where the decoder read the
        read-back symbol `sym`, or None when something else was built there:
        a decoder that reads a stored block's header as data (a LEN that
        lies) didn't read what was built. T6.10: the bits' first field
        alone decided, so those bytes took the colour of whatever field
        started on the same bit ("b2.bfinal set" for a data byte). Raw bits
        (`code`, `bits`) were written on purpose: whatever they read as is
        theirs."""
        st = self.state
        if st.items_at is None:
            built: dict[int, tuple] = {}
            for it in st.build.items:
                if it.end > it.start:
                    built.setdefault(it.start, (it.end, it.key))
            read: dict[int, tuple] = {}
            for it in st.build.readback.items:
                read.setdefault(it.start, (it.end, it.key))
            st.items_at = (built, read)
        built, read = st.items_at
        b = built.get(sym.bit_start)
        if b is None:
            return None
        if b[1][0] == "raw":
            # Theirs only if what's read stays inside them: a decoder that
            # reads an inserted bit and the code after it as one match
            # didn't read what was built (T7.3).
            if sym.bit_end > b[0]:
                return None
        elif b != read.get(sym.bit_start):
            return None
        return self.field_at_bit(sym.bit_start)

    def unbuilt_why(self, sym) -> list[str]:
        """Why a decoder's reading isn't what was built, in words (T7.3):
        what was built over those bits, and the patch that changed them or
        that the decoder is still out of step after."""
        from bisect import bisect_right
        from ..verdict import describe
        b = self.build
        idx = getattr(self.state, "_built_starts", None)
        if idx is None:
            live = sorted((it for it in b.items if it.end > it.start), key=lambda it: it.start)
            idx = self.state._built_starts = ([it.start for it in live], live)
        starts, live = idx
        out = []
        i = bisect_right(starts, sym.bit_start) - 1
        if i >= 0 and live[i].end > sym.bit_start:
            it = live[i]
            span = f"bit {it.start}" if it.end - it.start == 1 else \
                f"bits {it.start}..{it.end - 1}"
            out.append(f"you built {describe(it.key)} ({it.label}, {span}) "
                       + ("here" if it.start == sym.bit_start else "over these bits"))
        for m in b.patches:
            if not m.applied:
                continue
            name = f"p{m.index} ({m.text})"
            if m.start < sym.bit_end and max(m.end, m.start + 1) > sym.bit_start:
                what = "deleted bits here" if m.op == "delete" else \
                    ("changed " if m.op == "overwrite" else "put in ") + \
                    f"{'bit' if m.end - m.start == 1 else 'bits'} " + (
                        f"{m.start}" if m.end - m.start == 1 else f"{m.start}..{m.end - 1}")
                out.append(f"{name} {what}")
            else:
                d, r = m.effect.get("diverge"), m.effect.get("resync")
                if d is not None and d <= sym.bit_start and (r is None or sym.bit_start < r):
                    out.append(f"a decoder is out of step after {name} at bit {d}"
                               + (f"; back in step at bit {r}" if r is not None else
                                  "; it doesn't get back in step"))
        return out


# Edits whose first argument is the output position they happened at.
_AT_POSITION = ("type", "bytes", "delete", "token", "cut", "end")


def _is_project(p: Path) -> bool:
    if p.suffix == ".irr":
        return True
    try:
        head = p.read_bytes()[:4096]
    except OSError:
        return False
    for line in head.split(b"\n"):
        words = line.split(b"#", 1)[0].split()
        if words:
            return words == [b"irriflate", b"3"]
    return False


ADDRESS_RE = re.compile(r"^(b\d+\.[a-z]+(\[[^\]]+\]|@\d+)?|[a-z]+\.[a-z.]+)$")
