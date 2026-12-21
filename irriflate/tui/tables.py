"""The table editor: one dynamic block's Huffman tables and length ops.

Four tabs: literal/length, distance, the code-length code, and the length ops.
Each table tab shows every symbol that matters (used, given a length, or
hand-set; `a` shows all), what it costs, and the budget: what state the code
space is in, what's free or where it runs out, and the code space drawn as a
bar. The row under the cursor is lit up on the bar, so you can see where its
code sits.

Edits apply as you make them, through the same commands as everywhere else,
and the tape behind this screen follows.
"""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Label, Static

from ..core.huffman import HuffmanTable
from ..core.tables import CODE_LENGTH_ORDER, DISTANCE_BASE, DISTANCE_EXTRA, LENGTH_BASE, \
    LENGTH_EXTRA
from ..derive.budget import analyze, bar
from ..project.edit import EditError
from ..project.parse import ParseError, _split
from .footer import WrapFooter
from .render import glyph, show_byte
from ..core.words import nof

TABS = ("litlen", "dist", "clc", "ops")
TAB_TITLES = {"litlen": "literal/length", "dist": "distance", "clc": "code-length code",
              "ops": "length ops"}
_CELL_STYLE = {"one": "bold white on grey23", "part": "white on grey15", "many": "grey70",
               "free": "grey37", "over": "bold red"}


def litlen_name(s: int) -> str:
    if s < 256:
        return f"{s:>3} {show_byte(s)}"
    if s == 256:
        return "256 end"
    if s - 257 < len(LENGTH_BASE):
        base, nx = LENGTH_BASE[s - 257], LENGTH_EXTRA[s - 257]
        top = base + (1 << nx) - 1     # 284's top, 258, is also symbol 285's
        return f"{s} len {base}" + (f"-{top}" if nx else "")
    # No meaning in RFC 1951; irriflate reads it as libdeflate does (P15).
    return f"{s} read as 285"


def dist_name(s: int) -> str:
    if s < len(DISTANCE_BASE):
        base, nx = DISTANCE_BASE[s], DISTANCE_EXTRA[s]
        return f"{s:>2} dist {base}" + (f"-{base + (1 << nx) - 1}" if nx else "")
    return f"{s:>2} read as 29"


def clc_name(s: int) -> str:
    return {16: "16 repeat 3-6", 17: "17 zeros 3-10", 18: "18 zeros 11-138"}.get(
        s, f"{s:>2} length {s}")


def _bar_char(tab: str):
    if tab == "litlen":
        # Space gets a mark of its own: a blank cell reads as free space.
        return lambda s: "␣" if s == 32 else glyph(s) if s < 256 else (
            "■" if s == 256 else "≡")
    if tab == "dist":
        return lambda s: "0123456789abcdefghijklmnopqrstuv"[s % 32]
    return lambda s: "0123456789abcdefghi"[s]


# Keys that work on one kind of tab. On the other they're out of the footer,
# and pressed anyway they say why (TableEditor.check_action, on_key).
_ON_OPS = {"i": ("insert_op", "i inserts an op"),
           "s": ("spell_ops", "s writes one op per length"),
           "d": ("delete_op", "d deletes an op")}
_ON_LENGTHS = {"c": ("pin_code", "c pins a code"),
               "plus": ("add_symbols", "+ adds symbols"),
               "f": ("fill", "f switches between fill and keep"),
               "a": ("toggle_all", "a lists every symbol")}


class TableEditor(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "close"),
        Binding("tab", "next_tab", "next table", priority=True),
        Binding("shift+tab", "prev_tab", "previous table", priority=True),
        Binding("enter", "apply", "set length / edit op"),
        Binding("r", "release", "release"),
        Binding("R", "release_all", "release all"),
        Binding("f", "fill", "fill"),
        Binding("z", "freeze", "freeze"),
        Binding("c", "pin_code", "pin a code"),
        Binding("plus", "add_symbols", "add symbols"),
        Binding("a", "toggle_all", "all symbols"),
        Binding("i", "insert_op", "insert op"),
        Binding("d", "delete_op", "delete op"),
        Binding("s", "spell_ops", "one op per length"),
        Binding("home", "first_row", "first row", show=False, priority=True),
        Binding("end", "last_row", "last row", show=False, priority=True),
        Binding("backspace", "erase", "erase", show=False),
    ]

    def __init__(self, bi: int, tab: str = "litlen"):
        super().__init__()
        self.bi = bi
        self.tab = tab
        self.show_all = False
        self.typed = ""                 # digits typed for the selected row
        # A message that stays on the hint line until the next key press:
        # redrawing moves the table's cursor, and that mustn't wipe it.
        self.message: Text | None = None
        self.rows: list[int] = []       # symbol (or op index) per table row

    # ---- layout --------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="tables-box"):
            yield Static("", id="tables-tabs")
            yield Static("", id="tables-budget")
            yield Static("", id="tables-bar")
            yield DataTable(id="tables-table", cursor_type="row", zebra_stripes=True)
            yield Static("", id="tables-hint")
        yield WrapFooter()

    def check_action(self, action: str, parameters) -> bool | None:
        if any(action == a for a, _w in _ON_OPS.values()):
            return self.tab == "ops"
        if any(action == a for a, _w in _ON_LENGTHS.values()):
            return self.tab != "ops"
        return True

    def _not_on_this_tab(self, key: str) -> str | None:
        """Why a key does nothing on this tab, or None if it works here."""
        if self.tab == "ops" and key in _ON_LENGTHS:
            return (f"{_ON_LENGTHS[key][1]} on a lengths tab (tab switches); here enter "
                    "edits an op, i inserts one")
        if self.tab != "ops" and key in _ON_OPS:
            return f"{_ON_OPS[key][1]} on the length ops tab (shift+tab goes there)"
        return None

    def on_mount(self) -> None:
        self.redraw()
        self.query_one(DataTable).focus()

    @property
    def session(self):
        return self.app.session

    def _block(self):
        return self.session.project.blocks[self.bi], self.session.build.blocks[self.bi]

    # ---- drawing ---------------------------------------------------------------

    def redraw(self, keep_row: int | None = None) -> None:
        table = self.query_one(DataTable)
        row = table.cursor_row if keep_row is None else keep_row
        blk, bb = self._block()
        t = Text()
        for name in TABS:
            label = f" {TAB_TITLES[name]} "
            t.append(label, style="black on cyan" if name == self.tab else "grey62")
            t.append(" ")
        t.append(f"   b{self.bi}   (tab switches)", style="grey50")
        self.query_one("#tables-tabs", Static).update(t)
        table.clear(columns=True)
        if self.tab == "ops":
            self._draw_ops(table, blk, bb)
        else:
            self._draw_table(table, blk, bb)
        if self.rows:
            table.move_cursor(row=min(max(row, 0), len(self.rows) - 1))
        self._draw_bar()
        self._draw_hint()

    def _lengths(self, blk, bb) -> tuple[list[int], list[int], int, dict]:
        """(lengths, counts, max_bits, hand-set entries) for the table tab."""
        if self.tab == "litlen":
            return list(bb.litlen), list(bb.litlen_counts), 15, \
                {s: v.value for s, v in blk.litlen.items()}
        if self.tab == "dist":
            return list(bb.dist), list(bb.dist_counts), 15, \
                {s: v.value for s, v in blk.dist.items()}
        from ..project.assemble import _op_code
        counts = [0] * 19
        for op in bb.ops:
            counts[_op_code(op)[0]] += 1
        return list(bb.clc), counts, 7, dict(blk.clc or {})

    def _mode_line(self, blk, bb, written: dict, derived_used: bool,
                   any_used: bool) -> tuple[str, str]:
        """What decides the table's derived lengths, truthfully: keep, fill
        (asked for, or because of a `?` symbol: T12.1), a fill that doesn't
        fit (T12.7), pins, or nothing at all when every length a token uses
        is hand-set (a frozen table: T12.4)."""
        name = self.tab
        asks = any(v is None for v in written.values())
        if bb.pinned.get(name) and name in bb.spares:
            spare = [s for s, v in written.items() if v is None]
            got = sum(1 for s in spare if s not in bb.spares[name])
            return (f"mode: solved around the pinned codes. Every symbol the data uses is "
                    f"pinned or hand-set, so the ? symbols are spares: {got} of {len(spare)} got "
                    "codes, the fewest that complete the table", "cyan")
        if bb.pinned.get(name):
            return ("mode: solved around the pinned codes: the derived lengths take "
                    "exactly the space the pins and the hand-set ones leave", "cyan")
        if any(isinstance(v, str) for v in written.values()):
            # E1.2: pins that can't be met, said here with the solver's reason
            # (it read "nothing here is derived ... hand-set" before).
            why = next((p.message for p in self.session.problems
                        if p.where == f"b{self.bi}.{name}"
                        and p.message.startswith(f"can't pin {name}")), "")
            why = why.split(": ", 1)[1] if ": " in why else "they can't all be met"
            if "no ? symbols" in why:
                every = {"litlen": "0..285", "dist": "0..29", "clc": "0..18"}[name]
                left = why.split(" of the code space")[0].split()[-1]
                return (f"mode: pinned codes, not met: the pins leave {left} of the code "
                        f"space and no symbol to fill it. + then `{every} ?` makes every "
                        "other symbol a spare (the pins are kept), and the fewest get codes",
                        "yellow")
            return f"mode: pinned codes, not met: {why}", "yellow"
        if any_used and not derived_used and not asks:
            # E6.6: keep mode can still give an unused symbol a code, zlib's
            # dummy for a tree with fewer than two used symbols; fill mode
            # takes it away. This said "nothing here is derived" over it.
            extra = [s for s, ln in enumerate(getattr(bb, name) or [])
                     if ln and s not in written]
            if blk.fills(name) and not extra:
                return ("mode: fill: every length a token uses is hand-set, so every derived "
                        "length is 0 (f: back to keep). r releases one (derived again), R all",
                        "cyan")
            if extra and not blk.fills(name):
                which = ", ".join(f"b{self.bi}.{name}[{s}]" for s in extra[:3]) + (
                    f" and {len(extra) - 3} more" if len(extra) > 3 else "")
                return (f"mode: keep: every length a token uses is hand-set, but keep gives "
                        f"{which} a code anyway, zlib's dummy (a tree with fewer than two used "
                        "symbols gets one). f, fill mode, takes it away; r releases a hand-set "
                        "one, R all", "yellow")
            if not extra:
                return ("mode: nothing here is derived: every length a token uses is hand-set "
                        "(as freeze writes them), so keep and fill have nothing to choose. r "
                        "releases one (derived again), R all", "grey62")
        if blk.fills(name) and not bb.filled.get(name):
            why = next((p.message for p in self.session.problems
                        if p.where == f"b{self.bi}.{name}"
                        and p.message.startswith("can't fill")), "")
            why = why.split(":", 1)[1].split(";")[0].strip() if ":" in why else "it doesn't fit"
            return (f"mode: fill, but no fill fits ({why}), so the derived lengths are "
                    "keep lengths until one does. f switches back to keep", "yellow")
        if asks:
            return ("mode: fill, because of the ? symbols (only fill gives them a length). "
                    "Derived lengths take exactly the space the hand-set ones leave, and "
                    "stay derived. Give the ? ones lengths (or r releases them) to go back "
                    "to keep", "cyan")
        if name in blk.fill:
            return ("mode: fill. Derived lengths take exactly the space the hand-set ones "
                    "leave, and stay derived. f switches back to keep", "cyan")
        return ("mode: keep. Derived lengths are the best ones for their counts, whatever "
                "the hand-set ones do. f switches to fill", "grey62")

    def _draw_table(self, table, blk, bb) -> None:
        lengths, counts, max_bits, written = self._lengths(blk, bb)
        lengths = lengths + [0] * (len(counts) - len(lengths)) if len(lengths) < len(counts) \
            else lengths
        self.budget = analyze(lengths, max_bits, self.tab if self.tab != "ops" else "")
        b = self.budget
        style = {"complete": "green", "incomplete": "yellow", "oversubscribed": "red",
                 "empty": "grey62"}[b.state]
        lines = b.lines()
        derived_used = any(counts[s] and s not in written for s in range(len(counts)))
        for i, line in enumerate(lines):
            # (a lone code-length code's words are the budget's own: E5.4)
            if line.startswith("zlib rejects incomplete tables") and \
                    any(isinstance(v, str) for v in written.values()):
                lines[i] = "zlib rejects incomplete tables; the pins aren't met (the mode, below)"
            elif line.startswith("zlib rejects incomplete tables") and not derived_used:
                lines[i] = ("zlib rejects incomplete tables; every used symbol here is "
                            "hand-set, so fill has nothing to spread (r releases one)")
        bt = Text()
        for i, line in enumerate(lines):
            bt.append(line + "\n", style=style if i == 0 else "grey70")
        # T11.1 (the user's call, "Count only"): the codes nothing uses, the
        # room a covert table hides its bits in, counted.
        unused = [s for s, n in enumerate(lengths) if n and not (counts[s] if s < len(counts)
                                                                else 0)]
        if unused:
            who = "length op" if self.tab == "clc" else "token"
            bt.append(f"{nof(len(unused), 'code')} no {who} in b{self.bi} uses "
                      "(count 0 below)\n", style="white")
        if not (self.tab != "clc" and blk.ops_set):
            line, style = self._mode_line(blk, bb, written, derived_used, any(counts))
            bt.append(line + "\n", style=style)
        if self.tab != "clc" and blk.ops_set:
            bt.append("these lengths come from the hand-set length ops: a length typed here "
                      "goes into the op that sends it; r releases the ops (lengths derived "
                      "again)\n", style="cyan")
        self.query_one("#tables-budget", Static).update(bt)
        codes = HuffmanTable(tuple(lengths)).codes if max(lengths, default=0) else {}
        name = {"litlen": litlen_name, "dist": dist_name, "clc": clc_name}[self.tab]
        if self.tab == "clc":
            hclen = self.session.build.readback.blocks[self.bi].hclen \
                if self.bi < len(self.session.build.readback.blocks) else 19
            order = list(CODE_LENGTH_ORDER)
        else:
            order = list(range(len(lengths)))
        self.rows = []
        cells = []
        for s in order:
            n = counts[s] if s < len(counts) else 0
            l = lengths[s] if s < len(lengths) else 0
            if not (self.show_all or n or l or s in written):
                continue
            code = ""
            if s in codes:
                c, nb = codes[s]
                code = format(c, f"0{nb}b") + (" ⚠" if s in b.wrapped else "")
            pin = written.get(s)
            if isinstance(pin, str) and pin.removeprefix("0b") != code:
                code = f"{code}  wanted {pin.removeprefix('0b')}"
            if self.tab != "clc" and blk.ops_set:
                state = "from ops"
            elif s in written and isinstance(written[s], str):
                state = "pinned"
            elif s in written and written[s] is not None:
                state = "set"
            elif s in written and not l and s in bb.spares.get(self.tab, ()):
                state = "? (spare, not needed)"
            elif s in written and not l:
                state = "? (no room)"
            elif s in bb.by_op.get(self.tab, {}):
                state = f"from op @{bb.by_op[self.tab][s][0]}"     # H5.30
            elif s in bb.filled.get(self.tab, ()):
                state = "derived (solved)" if bb.pinned.get(self.tab) else "derived (fill)"
            else:
                state = "derived"
            if self.tab == "clc" and CODE_LENGTH_ORDER.index(s) >= hclen:
                state += ", not sent"
            missing = n and not l
            cells.append([Text(name(s)), Text(str(n)),
                          Text(str(l), style="bold red" if missing else "bold"),
                          Text(code, style="yellow"), Text(str(n * l)),
                          Text(state, style="yellow" if state.startswith(("set", "pinned")) else
                               "cyan" if state.startswith("from op") or state in (
                                   "derived (fill)", "derived (solved)") else "grey62")])
            self.rows.append(s)
        _put_rows(table, ["symbol", "count", "len", "code", "bits", "state"], cells)

    def _draw_bar(self) -> None:
        w = self.query_one("#tables-bar", Static)
        # No bar (the ops tab, a table with no lengths): its rows go to the
        # table. They were kept blank: at 80x24 the ops table had 2 rows (H2.4).
        w.display = self.tab != "ops"
        if self.tab == "ops":
            return
        blk, bb = self._block()
        lengths, _, max_bits, _ = self._lengths(blk, bb)
        if not any(lengths):
            w.display = False
            return
        width = max(16, min(96, self.size.width - 20))
        cells = bar(lengths, width, max_bits, _bar_char(self.tab))
        sel = self.rows[self.query_one(DataTable).cursor_row] if self.rows else None
        t = Text("code space ", style="grey62")
        t.append("┃", style="white")
        for i, c in enumerate(cells):
            if i == width:
                t.append("┃", style="white")
            style = _CELL_STYLE[c.kind]
            if sel is not None and sel in c.syms:
                style = "black on yellow"
            t.append(c.char, style=style)
        if len(cells) <= width:
            t.append("┃", style="white")
        t.append("\n" + " " * 12 + "0" + "·" * (width - 2) + "1", style="grey42")
        t.append("   ← code values, all 0s to all 1s; past ┃ is overflow" if len(cells) > width
                 else "   ← code values, all 0s to all 1s", style="grey42")
        w.update(t)

    def _draw_ops(self, table, blk, bb) -> None:
        self.budget = None
        anchored = sum(o.at is not None for o in bb.ops)
        if blk.ops_set:
            state = "hand-set"
        elif anchored == len(bb.ops):
            state = "all hand-set (anchored at their length entries)"
        elif anchored:
            state = (f"{anchored} hand-set (anchored at their length entries), "
                     f"{len(bb.ops) - anchored} derived around them")
        else:
            state = "derived (edit one and it's anchored at its entry; the rest stay derived)"
        bt = Text(f"length ops: {len(bb.ops)}, {state}\n", style="cyan")
        bt.append(f"they write {bb.hlit} literal/length lengths, then {bb.hdist} distance "
                  f"length{'s' if bb.hdist != 1 else ''}, each coded with the code-length "
                  "code\n", style="grey70")
        # A count that lies (hlit / hdist set) or ops that don't add up: the
        # problem says what a decoder makes of it; say it here too.
        mine = (f"b{self.bi}.hlit", f"b{self.bi}.hdist", f"b{self.bi}.ops")
        for p in self.session.problems:
            if p.where in mine and p.message.startswith("the header says"):
                bt.append(f"but {p.message}\n", style="yellow")
            elif p.where in mine and "hlit + hdist" in p.message:
                bt.append(f"{p.message}\n", style="yellow")
            elif (p.where or "").startswith(f"b{self.bi}.ops[") and p.severity == "error":
                # E6.2, E6.3: a repeat with nothing before it, a run past the
                # last entry: the read-back says it at the op
                k = p.where[len(f"b{self.bi}.ops["):].rstrip("]")
                bt.append(f"op {k}: {p.message}\n", style="yellow")
        self.query_one("#tables-budget", Static).update(bt)
        clc = HuffmanTable(tuple(bb.clc)) if any(bb.clc) else None
        from ..project.assemble import _op_code
        seq: list[int] = []
        self.rows = []
        cells = []
        for k, op in enumerate(bb.ops):
            sym, extra, nx = _op_code(op)
            first = len(seq)
            if op.kind == "lens":
                seq.append(op.n)
                writes = str(op.n)
            elif op.kind == "repeat":
                seq.extend([seq[-1] if seq else 0] * op.n)
                writes = f"{seq[-1] if seq else 0} ×{op.n}"
            else:
                seq.extend([0] * op.n)
                writes = f"0 ×{op.n}"
            last = len(seq) - 1
            code = ""
            if clc and sym in clc.codes:
                c, nb = clc.codes[sym]
                code = format(c, f"0{nb}b") + (f" + {extra} in {nx} bits" if nx else "")
            elif clc:
                code = "no code!"
            cells.append([Text(str(k)), Text(f"{op.kind} {op.n}"), Text(writes),
                          Text(_entries(first, last, bb.hlit)), Text(code, style="yellow")])
            self.rows.append(k)
        _put_rows(table, ["#", "op", "writes", "entries", "code"], cells)

    def _draw_hint(self) -> None:
        if self.message is not None:
            self.query_one("#tables-hint", Static).update(self.message)
            return
        t = Text()
        if self.tab == "ops":
            t.append("enter edit op · i insert after · d delete · s one op per length (no "
                     "repeat codes) · r release (derived again) · z freeze · esc close",
                     style="grey62")
        else:
            limit = 7 if self.tab == "clc" else 15
            if self.typed == "?":
                t.append("length: ? (fill picks it)_  ", style="bold yellow")
            elif self.typed:
                t.append(f"length: {self.typed}_  ", style="bold yellow")
            t.append(f"type a length 0-{limit} or ?, enter to set · c pin a code · + add symbols · "
                     "r release · R release all · f fill/keep · z freeze · a all · esc",
                     style="grey62")
        self.query_one("#tables-hint", Static).update(t)

    # ---- events ------------------------------------------------------------------

    def on_data_table_row_highlighted(self, event) -> None:
        self.typed = ""
        self._draw_bar()
        self._draw_hint()

    def on_data_table_row_selected(self, event) -> None:
        # The table takes enter itself, as "row selected"; that's our cue.
        self.action_apply()

    def on_key(self, event) -> None:
        if self.message is not None:
            self.message = None
            self._draw_hint()
        why = self._not_on_this_tab(event.key)
        if why:
            event.stop()
            self.say(why, style="yellow")
            return
        if self.tab != "ops" and event.character and event.character.isdigit():
            self.typed = ("" if self.typed == "?" else self.typed)
            self.typed = (self.typed + event.character)[-2:]
            self._draw_hint()
            event.stop()
        elif self.tab != "ops" and event.character == "?":
            # Like a length, but fill picks it: the symbol gets a code either way.
            self.typed = "?"
            self._draw_hint()
            event.stop()

    def _selected(self) -> int | None:
        if not self.rows:
            return None
        return self.rows[self.query_one(DataTable).cursor_row]

    def _edit(self, command: str, args: list[str]) -> bool:
        row = self.query_one(DataTable).cursor_row
        if self.app._edit(command, args):
            self.redraw(keep_row=row)
            return True
        # The status line is under this screen; say it here too.
        self.say(self.app.last_error or "that didn't work")
        return False

    def say(self, message: str, style: str = "bold red") -> None:
        self._say_text(Text(message, style=style))

    def _say_text(self, t: Text) -> None:
        self.message = t
        self._draw_hint()

    def action_apply(self) -> None:
        s = self._selected()
        if s is None:
            return
        if self.tab == "ops":
            blk, bb = self._block()
            op = bb.ops[s]
            self.app._prompt(f"op {s} of b{self.bi}", f"{op.kind} {op.n}",
                             lambda v: self._edit("op", [f"b{self.bi}", "set", str(s)]
                                                  + v.split()),
                             hint="lens 4   lens 0*12   repeat 3   zeros 138")
            return
        if not self.typed:
            self._say_text(
                Text("type the length first (digits), then enter", style="yellow"))
            return
        value, self.typed = self.typed, ""
        self._edit("set", [f"b{self.bi}.{self.tab}[{s}]={value}"])

    def action_pin_code(self) -> None:
        """Give the selected symbol an exact code; the rest is solved around it."""
        s = self._selected()
        if s is None or self.tab == "ops":
            return
        blk, bb = self._block()
        if self.tab != "clc" and blk.ops_set:
            self._say_text(Text(
                "pins need derived lengths, and these come from the hand-set length ops "
                "(r releases them)", style="yellow"))
            return
        lengths, _, max_bits, _ = self._lengths(blk, bb)
        table = HuffmanTable(tuple(lengths)) if any(lengths) else None
        current = table.code_str(s) if table and s in table.codes else ""
        name = {"litlen": litlen_name, "dist": dist_name, "clc": clc_name}[self.tab](s).strip()

        def pin(bits: str) -> bool | None:
            bits = bits.strip().removeprefix("0b")
            if not self._edit("set", [f"b{self.bi}.{self.tab}[{s}]=0b{bits}"]):
                return False                     # the prompt comes back with why
            # The pin always applies; whether it could be met is a problem.
            trouble = [p.message for p in self.session.problems
                       if p.message.startswith(f"can't pin {self.tab}")]
            if trouble:
                self.say(trouble[0])
        self.app._prompt(f"code for {name} (its length is how many bits you type)", current,
                         pin, hint=f"up to {max_bits} bits; everything else is solved around it. "
                                   "r on this row unpins it")

    def action_add_symbols(self) -> None:
        """Give several symbols lengths at once, used in the data or not."""
        if self.tab == "ops":
            return
        blk, _ = self._block()
        hand_ops = self.tab != "clc" and blk.ops_set

        def add(text: str) -> bool:
            try:
                parts = _split(text, 0)
            except ParseError as e:
                parts = []
                self.app.last_error = e.message
            if len(parts) < 2:
                self.app.last_error = self.app.last_error or \
                    "give the symbols, then a length: 'A'..'Z' 6, or 48,50,52 4"
                self.say(self.app.last_error)
                return False
            spec, value = "".join(parts[:-1]), parts[-1]
            if hand_ops and (value == "?" or value.lower().startswith("0b")):
                # A length goes into the hand-set ops; a ? or a pin needs a
                # solver, and the ops leave it nothing to solve.
                self.app.last_error = ("? and pinned codes need derived lengths, and these "
                                       "come from the hand-set length ops (r releases them)")
                self.say(self.app.last_error, style="yellow")
                return False
            return self._edit("set", [f"b{self.bi}.{self.tab}[{spec}]={value}"])
        self.app._prompt(
            "add symbols: SYMBOLS LENGTH (a range or a list is fine; ? lets fill pick)",
            "", add,
            hint="'A'..'Z' 6    48,50,'H' 4    'A'..'Z' ?    200..210 9    'q' 0b1110")

    def action_erase(self) -> None:
        self.typed = self.typed[:-1]
        self._draw_hint()

    def action_release(self) -> None:
        blk, _ = self._block()
        if self.tab == "ops" or (self.tab != "clc" and blk.ops_set):
            # With hand-set ops, the ops *are* these lengths: releasing a
            # length means releasing them.
            if not blk.ops_set:
                self._say_text(
                    Text("the length ops are already derived", style="yellow"))
                return
            self._edit("release", [f"b{self.bi}.ops"])
            return
        s = self._selected()
        if s is not None:
            self._edit("release", [f"b{self.bi}.{self.tab}[{s}]"])

    def action_release_all(self) -> None:
        """Every hand-set entry on this tab back to derived."""
        blk, _ = self._block()
        if self.tab == "ops" or (self.tab != "clc" and blk.ops_set):
            self.action_release()
            return
        written = (blk.clc if self.tab == "clc" else getattr(blk, self.tab)) or {}
        if not written:
            self._say_text(
                Text("nothing on this tab is hand-set", style="yellow"))
            return
        self._edit("release", [f"b{self.bi}.{self.tab}"])

    def action_fill(self) -> None:
        """Switch this table between keep and fill."""
        if self.tab == "ops":
            return
        blk, _ = self._block()
        # A table with ? symbols fills whatever its fill line says: f asks
        # to go back to keep, and the edit says why it can't (T12.1).
        args = [f"b{self.bi}.{self.tab}"] + (["off"] if blk.fills(self.tab) else [])
        self._edit("fill", args)

    def action_freeze(self) -> None:
        self._edit("freeze", [f"b{self.bi}.{self.tab}"])

    def action_toggle_all(self) -> None:
        self.show_all = not self.show_all
        self.redraw(keep_row=0)

    def action_insert_op(self) -> None:
        if self.tab != "ops":
            return
        s = self._selected()
        k = -1 if s is None else s
        # "lens " is a start to type after, not a value to replace (E4.6)
        self.app._prompt(f"insert after op {k} of b{self.bi}", "lens ",
                         lambda v: self._edit("op", [f"b{self.bi}", "insert", str(k)] + v.split()),
                         hint="lens 4   lens 0*12   repeat 3   zeros 138", select=False)

    def action_spell_ops(self) -> None:
        if self.tab == "ops":
            self._edit("op", [f"b{self.bi}", "spell"])

    def action_first_row(self) -> None:
        if self.rows:
            self.query_one(DataTable).move_cursor(row=0)

    def action_last_row(self) -> None:
        if self.rows:
            self.query_one(DataTable).move_cursor(row=len(self.rows) - 1)

    def action_delete_op(self) -> None:
        s = self._selected()
        if self.tab == "ops" and s is not None:
            self._edit("op", [f"b{self.bi}", "delete", str(s)])

    def action_next_tab(self) -> None:
        self._to_tab(TABS[(TABS.index(self.tab) + 1) % len(TABS)])

    def action_prev_tab(self) -> None:
        self._to_tab(TABS[(TABS.index(self.tab) - 1) % len(TABS)])

    def _to_tab(self, tab: str) -> None:
        self.tab = tab
        self.typed = ""
        # tab is a priority key (on_key never sees it): a message about the
        # last tab ("pins need derived lengths ...") stayed on this one.
        self.message = None
        self.redraw(keep_row=0)
        self.refresh_bindings()             # the footer has keys for this tab

    def action_close(self) -> None:
        self.dismiss(None)


def _put_rows(table: DataTable, headers: list[str], rows: list[list[Text]]) -> None:
    """Columns as wide as their widest cell. Textual measures auto-width
    columns lazily, and after a big edit it had measured only some rows: the
    ops tab came back with 'le' for 'lens 8'."""
    widths = [len(h) for h in headers]
    for r in rows:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], cell.cell_len)
    for h, w in zip(headers, widths):
        table.add_column(h, width=w)
    table.add_rows(rows)


def _entries(first: int, last: int, hlit: int) -> str:
    def one(i: int) -> str:
        if i < hlit:
            return f"litlen {i}" + (f" {show_byte(i)}" if i < 256 else "")
        return f"dist {i - hlit}"
    if last < first:
        return "-"
    return one(first) if first == last else f"{one(first)} .. {one(last)}"
