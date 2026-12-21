"""The built file's bytes, with the ones that break a constraint in red.

The tape shows what the stream inflates to; this shows the stream itself (and
its container), which is what a printable-DEFLATE trick or a quine is about.
The cursor's byte is taken apart: its bits in the order DEFLATE fills them,
and the field each bit belongs to. Enter goes to that field.

Constraints are added and removed here from a list, so no syntax is needed;
they're `constrain` lines in the project, and `irriflate constrain` on the
command line does the same.
"""
from __future__ import annotations

import re

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widgets import Static

from ..project.constraints import CLASSES, fields_at, fields_in_file_byte
from .footer import WrapFooter
from .modals import ChoiceModal
from .panes import byte_span
from .render import glyph, is_text
from ..core.words import nof

PER_ROW = 16
GUTTER = 9

_S_CONTAINER = Style(color="grey50")
_S_DEFLATE = Style(color="white")
_S_BAD = Style(color="red", bold=True)
_S_FIELD = Style(bgcolor="grey23")          # bytes sharing a field with the cursor's
_S_CURSOR = Style(reverse=True)
_S_GUTTER = Style(color="grey42")

# One letter per field in the bit map; colours cycle so neighbours differ.
_FIELD_COLOURS = ["cyan", "yellow", "green", "magenta", "bright_blue", "bright_red"]

_HEADER = re.compile(r"^b\d+\.(bfinal|btype|hlit|hdist|hclen|pad|len|nlen|clc\[\d+\]|ops\[\d+\])$")


class HexView(ScrollView):
    """Offset, 16 bytes in hex, the same 16 as glyphs."""
    can_focus = True
    cursor = reactive(0)

    BINDINGS = [
        Binding("left", "move(-1)", show=False),
        Binding("right", "move(1)", show=False),
        Binding("up", "move(-16)", show=False),
        Binding("down", "move(16)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
        Binding("home", "edge(0)", show=False),
        Binding("end", "edge(1)", show=False),
    ]

    def __init__(self, session, **kw):
        super().__init__(**kw)
        self.session = session
        self.lit: set[int] = set()
        self.reindex()

    def reindex(self) -> None:
        n = len(self.session.build.data)
        self.virtual_size = Size(GUTTER + PER_ROW * 4 + 2, max(1, -(-n // PER_ROW)))
        self.cursor = max(0, min(self.cursor, n - 1))
        self.refresh()

    def action_move(self, d: int) -> None:
        self.goto(self.cursor + d)

    def action_page(self, d: int) -> None:
        self.goto(self.cursor + d * max(1, self.size.height - 1) * PER_ROW)

    def action_edge(self, end: int) -> None:
        self.goto(len(self.session.build.data) - 1 if end else 0)

    def goto(self, pos: int) -> None:
        self.cursor = max(0, min(len(self.session.build.data) - 1, pos))

    class Moved(Message):
        pass

    def watch_cursor(self, pos: int) -> None:
        self.post_message(self.Moved())
        self._show_cursor()
        self.refresh()

    def _show_cursor(self) -> None:
        """Scroll just enough that the cursor's row is in view."""
        if not self.size.height:
            return                      # not laid out yet: on_resize does it
        row = self.cursor // PER_ROW
        _, sy = self.scroll_offset
        if row < sy:
            self.scroll_to(y=row, animate=False)
        elif row >= sy + self.size.height:
            self.scroll_to(y=row - self.size.height + 1, animate=False)

    def on_resize(self, event) -> None:
        # The screen's goto (on mount) comes before the first layout, when
        # this has no height: the view stayed on row 0 (H2.6, at 80x24 the
        # cursor's byte 50 wasn't on screen).
        self._show_cursor()

    def render_line(self, y: int) -> Strip:
        sx, sy = self.scroll_offset
        row = y + sy
        b = self.session.build
        data = b.data
        start = row * PER_ROW
        if start >= len(data):
            return Strip.blank(self.size.width)
        bad = self.session.state.bad_file
        segs = [Segment(f"{start:>{GUTTER - 2}}  ", _S_GUTTER)]
        glyphs = []
        for i in range(start, min(start + PER_ROW, len(data))):
            v = data[i]
            style = _S_BAD if i in bad else _S_DEFLATE if b.stream_index(i) is not None \
                else _S_CONTAINER
            if i in self.lit and i != self.cursor:
                style = style + _S_FIELD
            if i == self.cursor:
                style = style + _S_CURSOR
            segs.append(Segment(f"{v:02x}", style))
            segs.append(Segment(" " if (i - start) != 7 else "  "))
            gstyle = style if is_text(v) else style + Style(dim=True)
            glyphs.append(Segment(glyph(v), gstyle))
        pad = PER_ROW - len(glyphs)
        segs.append(Segment(" " * (pad * 3 + (1 if pad > 8 else 0) + 1)))
        segs.extend(glyphs)
        return Strip(segs).crop(sx, sx + self.size.width)

    def on_click(self, event: events.Click) -> None:
        off = event.get_content_offset(self)
        if off is None:
            return
        _, sy = self.scroll_offset
        col = off.x - GUTTER
        if col < 0:
            return
        k = col // 3 if col < 8 * 3 else (col - 1) // 3
        if 0 <= k < PER_ROW:
            self.goto((off.y + sy) * PER_ROW + k)


# T10.9: each chunk type's data, as the user starts typing it and what it is.
# (T10.8: escapes as typed, r'\x00'; a real NUL showed as nothing.)
_CHUNK_DATA = {
    "tEXt": (r'"Comment\x00"', r'keyword, NUL, text (Latin-1): "Comment\x00hello"'),
    "iTXt": (r'"Comment\x00\x00\x00\x00\x00"',
             r'keyword, NUL, compressed 0, method 0, language, NUL, translated keyword, '
             r'NUL, then UTF-8 text: "Comment\x00\x00\x00en\x00\x00hello"'),
    "zTXt": (r'"Comment\x00\x00" hex ',
             r'keyword, NUL, method 0, then the text as a zlib stream (hex, or `stream FILE`)'),
    "iCCP": (r'"ICC\x00\x00" hex ',
             r'profile name, NUL, method 0, then the profile as a zlib stream (hex, or '
             r'`stream FILE`)'),
    "PLTE": ("hex ", "RGB triples, one a colour: hex ff0000 00ff00 0000ff"),
    "tRNS": ("hex ", "a palette's: one alpha a colour, hex ff 80 00; grey: 2 bytes (hex "
                     "0000); RGB: 6 (hex 0000 0000 ffff)"),
    "gAMA": ("hex ", "4 bytes, gamma x 100000: hex 0000b18f (1/2.2)"),
    "fdAT": ("hex 00000001 ", "a sequence number (4 bytes: the fcTL's plus 1), then a zlib "
             "stream (hex, or `stream FILE`); before the IDATs, Pillow draws it, libpng skips "
             "it"),
    "acTL": ("hex 00000001 00000000", "8 bytes: frames, plays (0: for ever)"),
    "pHYs": ("hex ", "9 bytes: pixels a unit across, down (4 each), unit 1 = metre: "
                     "hex 00000b13 00000b13 01"),
    "IDAT": ("hex ", "bytes of the zlib stream: readers join every IDAT's data"),
    "IEND": ("", "an IEND has no data (enter on the empty line)"),
}


def _chunk_start(t: str, session) -> tuple[str, str]:
    """What the data prompt for a `t` chunk starts with, and its hint."""
    if t == "IHDR":
        from ..project.image import ihdr_of
        now = ihdr_of(session.build.data) or bytes(13)
        return ("hex " + " ".join(now[a:b].hex() for a, b in
                                  ((0, 4), (4, 8), (8, 9), (9, 10), (10, 11), (11, 12),
                                   (12, 13))),
                "13 bytes: width, height (4 each), depth, colour, compression, filter, "
                "interlace (this one starts as the file's IHDR)")
    if t == "fcTL":
        # E2.14: the frame the file's IHDR says, sequence 0; the bytes in its fields' groups.
        from ..project.image import ihdr_of
        now = ihdr_of(session.build.data) or bytes(13)
        return (f"hex 00000000 {now[0:4].hex()} {now[4:8].hex()} 00000000 00000000 0001 000a "
                "00 00", "26 bytes: sequence (from 0), width, height, x, y (4 each), delay "
                "numerator, denominator (2 each), dispose, blend (this one: the whole image, "
                "sequence 0)")
    start, hint = _CHUNK_DATA.get(t, ("hex ", r'"text\x00..." or hex 00ff ...'))
    return start, hint + ("" if t == "IEND" else "   (empty: no data)")


def _zlib_byte(build, z: int) -> int | None:
    """The file offset of the zlib stream's byte z (in the IDATs as built)."""
    from ..project.containers import png_chunks
    at = 0
    for c in png_chunks(build.parts, build.data):
        if not c["name"].startswith("png.idat"):
            continue
        a, b = c["data"]
        if at <= z < at + (b - a):
            return a + z - at
        at += b - a
    return None


class FileBytesScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "back"),
        Binding("n", "next_bad(1)", "next bad"),
        Binding("N", "next_bad(-1)", "previous bad", show=False),
        Binding("enter", "go(0)", "go to the field"),
        Binding("a", "add", "add a rule"),
        Binding("d", "remove", "remove a rule"),
        Binding("c", "chunks", "chunks"),
        Binding("s", "split", "split IDAT here"),
        Binding("t", "truncate", "file ends here"),
        Binding("T", "untruncate", "no cut"),
        Binding("x", "flip", "flip a bit"),
    ]

    def __init__(self, start: int | None = None):
        super().__init__()
        self.start = start

    def compose(self) -> ComposeResult:
        with Vertical(id="file-box"):
            yield Static("", id="file-head")
            yield HexView(self.app.session, id="file-hex")
            yield Static("", id="file-detail")
            yield Static("", id="file-hint")
        yield WrapFooter()

    def check_action(self, action: str, parameters) -> bool | None:
        # In the footer only where they work; pressed elsewhere they say why.
        if action in ("split", "chunks"):
            return self.session.project.container == "png"
        if action == "untruncate":
            return "file.truncate" in self.session.project.fields
        return True

    @property
    def session(self):
        return self.app.session

    @property
    def hex(self) -> HexView:
        return self.query_one(HexView)

    def on_mount(self) -> None:
        if self.start is not None:
            self.hex.goto(self.start)
        self.hex.focus()
        self.redraw()

    def on_key(self, event) -> None:
        # 1-9: go to that field of the byte (when it has several).
        if event.character and event.character in "123456789":
            event.stop()
            self.action_go(int(event.character) - 1)
            return
        # Out of the footer here (check_action), but pressed anyway: say why.
        act = {"s": "split", "c": "chunks", "T": "untruncate"}.get(event.key)
        if act and not self.check_action(act, ()):
            event.stop()
            getattr(self, f"action_{act}")()

    # ---- drawing ---------------------------------------------------------------

    def redraw(self, message: str = "", error: bool = False) -> None:
        s = self.session
        b = s.build
        head = Text()
        head.append(f"file bytes  ·  {s.project.container}, {nof(len(b.data), 'byte')}", style="bold cyan")
        if "file.truncate" in s.project.fields:
            head.append("  ·  cut here (file.truncate; T: no cut"
                        + (", or end the stream there" if b.readback.status == "truncated"
                           else "") + ")", style="bold yellow")
        if s.project.container != "raw" and not b.deflate:
            # T9.8: a cut before the stream said "deflate at 25..24".
            head.append(f"  ·  deflate from byte {b.deflate_offset}: cut off, none of it is in "
                        "the file (grey: container)", style="grey62")
        elif s.project.container != "raw":
            pieces = len(b.segments)
            head.append(f"  ·  deflate at {b.deflate_offset}..{b.file_offset(len(b.deflate) - 1)}"
                        + (f" in {pieces} pieces" if pieces > 1 else "")
                        + " (grey: container)", style="grey62")
        head.append("\n")
        if not s.state.constraints:
            head.append("no constraints yet: a adds one (printable, alnum, a byte set, "
                        "or == output for a quine)", style="grey62")
        for c in s.state.constraints:
            n = len(c["bad"])
            head.append(f"{c['id']} ", style="grey62")
            head.append(c["constraint"].removeprefix("constrain "), style="white")
            head.append(f": {n} bad   " if n else ": ok   ", style="bold red" if n else "green")
        self.query_one("#file-head", Static).update(head)
        self._detail()
        # What an edit said comes first: at 24 rows the box cuts its last
        # lines, and the hints are in the footer too (H2.2's rule, T7.1).
        hint = Text()
        if message:
            hint.append(f"{message}\n", style="bold red" if error else "bold cyan")
        hint.append("←→↑↓ move · n / N next / previous bad byte · enter go to the field "
                    "(1-9 picks one) · a add a rule · d remove · esc back", style="grey62")
        hint.append("\nx: flip a bit of this byte (a patch in the stream, a set field in "
                    "the container) · t: the file ends after this byte (a cut-off download) "
                    "· T: no cut (cut inside the stream: or end it there)", style="grey62")
        if s.project.container == "png":
            hint.append("\nPNG: c chunks (add, move, delete) · s split the IDAT at this byte",
                        style="grey62")
        self.query_one("#file-hint", Static).update(hint)

    def _fields(self) -> list[dict]:
        return fields_in_file_byte(self.session.build, self.hex.cursor)

    def _detail(self) -> None:
        s = self.session
        b = s.build
        i = self.hex.cursor
        t = Text()
        if not b.data:
            self.query_one("#file-detail", Static).update(t)
            return
        v = b.data[i]
        k = b.stream_index(i)
        t.append(f"file {i}", style="bold white")
        if k is not None:
            t.append(f"  deflate {k}", style="bold white")
        t.append(f"   0x{v:02x}  {v:3d}  {glyph(v)}\n", style="bold white")
        fields = self._fields()
        # Bytes that share a field with this one get a background.
        lit: set[int] = set()
        for f in fields:
            if f.get("field_bits"):
                a, z = f["field_bits"]
                lit.update(b.file_offset(n) for n in range(a // 8, (z - 1) // 8 + 1))
            elif "bytes" in f:
                lit.update(range(*f["bytes"]))
        self.hex.lit = lit
        self.hex.refresh()
        if k is not None and fields:
            # The bit map: bit 7 on the left as usual, each bit tagged with its
            # field. DEFLATE fills a byte from bit 0 up.
            owner = {}
            for n, f in enumerate(fields):
                for bit in range(f["bits"][0], f["bits"][1] + 1):
                    owner[bit] = n
            t.append("  bit   ", style="grey62")
            t.append(" ".join(str(bit) for bit in range(7, -1, -1)) + "   ← filled from bit 0\n",
                     style="grey62")
            t.append("  value ", style="grey62")
            for bit in range(7, -1, -1):
                n = owner.get(bit)
                t.append(str((v >> bit) & 1) + " ",
                         style=f"bold {_FIELD_COLOURS[n % len(_FIELD_COLOURS)]}"
                         if n is not None else "grey50")
            t.append("\n  field ", style="grey62")
            for bit in range(7, -1, -1):
                n = owner.get(bit)
                t.append((str(n + 1) if n is not None else "-") + " ",
                         style=_FIELD_COLOURS[n % len(_FIELD_COLOURS)] if n is not None
                         else "grey50")
            t.append("\n")
            # T7.2: which bits a patch wrote (they used to replace the field).
            mine = [m for m in b.patches if m.applied and
                    m.start < 8 * k + 8 and max(m.end, m.start + 1) > 8 * k]
            if mine:
                t.append("  patch ", style="grey62")
                for bit in range(7, -1, -1):
                    sb = 8 * k + bit
                    hit = next((m for m in mine if m.start <= sb < m.end), None)
                    t.append((f"p{hit.index}"[:1] if hit else " ") + " ",
                             style="bold magenta" if hit else "grey50")
                t.append("\n")
                for m in mine:
                    t.append(f"  p{m.index} ", style="bold magenta")
                    t.append(m.text, style="magenta")
                    if m.op == "delete":
                        t.append(f"   {nof(len(m.old), 'bit')} deleted before stream bit "
                                 f"{m.start}", style="grey62")
                    else:
                        lo = max(m.start, 8 * k) - 8 * k
                        hi = min(m.end, 8 * k + 8) - 1 - 8 * k
                        t.append(f"   bit{'s' if hi > lo else ''} {lo}"
                                 + (f"-{hi}" if hi > lo else "") + " of this byte", style="grey62")
                        if m.op == "overwrite":
                            a = max(m.start, 8 * k) - m.start
                            z = min(m.end, 8 * k + 8) - m.start
                            was = m.old[a:z]
                            t.append(f", built {was[::-1] or '-'}" if was != m.new[a:z]
                                     else ", as built", style="grey62")
                    t.append("\n")
        for n, f in enumerate(fields):
            colour = _FIELD_COLOURS[n % len(_FIELD_COLOURS)]
            t.append(f"  {n + 1} ", style=f"bold {colour}")
            t.append(f["address"], style=colour)
            if re.match(r"^p\d+$", f["address"]):
                t.append(" (bits a patch put in)", style=colour)
            if "bits" in f:
                lo, hi = f["bits"]
                t.append(f"   bit{'s' if hi > lo else ''} {lo}{'-' + str(hi) if hi > lo else ''}"
                         " of this byte", style="grey62")
                if f.get("field_bits"):
                    a, z = f["field_bits"]
                    t.append(f", stream bits {a}..{z - 1}", style="grey50")
            elif "bytes" in f:
                t.append(f"   {byte_span(f['bytes'][0], f['bytes'][1] - 1)}", style="grey62")
            t.append("\n")
        broken = s.state.bad_file.get(i, [])
        for c in s.state.constraints:
            if c["id"] not in broken:
                continue
            t.append("  breaks ", style="bold red")
            t.append(c["constraint"].removeprefix("constrain "), style="red")
            entry = next((x for x in c["bad"] if x["file_offset"] == i), None)
            if entry is not None and "want" in entry:
                w = entry["want"]
                t.append(f": {c['scope']} {entry['offset']} is 0x{v:02x}, {c['other']} has "
                         + (f"0x{w:02x} {glyph(w)}" if w is not None else "no byte there"),
                         style="red")
            t.append("\n")
        self.query_one("#file-detail", Static).update(t)

    def on_hex_view_moved(self, _event) -> None:
        self._detail()

    # ---- actions ---------------------------------------------------------------

    def action_next_bad(self, step: int) -> None:
        bad = sorted(self.session.state.bad_file)
        if not bad:
            self.redraw("no bad bytes" if self.session.state.constraints else
                        "no constraints yet: a adds one")
            return
        at = self.hex.cursor
        if step > 0:
            later = [x for x in bad if x > at]
            self.hex.goto(later[0] if later else bad[0])
        else:
            prior = [x for x in bad if x < at]
            self.hex.goto(prior[-1] if prior else bad[-1])

    def action_go(self, which: int) -> None:
        fields = [f for f in self._fields() if f["address"] != "(padding)"]
        if not fields:
            self.redraw("no field here (padding after the last block)")
            return
        if which >= len(fields):
            self.redraw(f"this byte has {nof(len(fields), 'field')}", error=True)
            return
        addr = fields[which]["address"]
        app = self.app
        if re.match(r"^p\d+$", addr):               # bits a patch put in
            self.dismiss(None)
            app.goto_bit(fields[which]["field_bits"][0])
            return
        m = re.match(r"^b(\d+)\.(tok@(\d+)|data\[(\d+)\])$", addr)
        if m:
            bi = int(m.group(1))
            pos = int(m.group(3)) if m.group(3) is not None else \
                self.session.build.blocks[bi].out_start + int(m.group(4))
            self.dismiss(None)
            app.tape.goto(pos)
            app.tape.focus()
            return
        if _HEADER.match(addr):
            from .walk import WalkScreen
            self.dismiss(None)
            app.push_screen(WalkScreen(int(addr[1:].split(".")[0]), address=addr),
                            lambda _r: app.refresh_all())
            return
        if "." in addr and not addr.startswith("b"):
            from .panes import prompt_value
            row = next((r for r in self.session.state.field_list if r["address"] == addr), None)
            self.dismiss(None)
            app._prompt_set(f"{addr}={prompt_value(row, self.session.project) if row else ''}")
            return
        self.redraw(f"{addr}: nothing to go to for this one", error=True)

    def action_flip(self) -> None:
        """T7.1: flip a bit of the byte under the cursor, the classic tamper,
        without working out an anchor and an offset. A bit of the DEFLATE
        stream becomes a patch (an overwrite with the other value, anchored
        to the field holding it); flipping it back takes that patch away. A
        bit of a container field sets the field with that bit flipped."""
        b = self.session.build
        if not b.data:
            self.redraw("the file is empty: no bits to flip", error=True)
            return
        i = self.hex.cursor
        v = b.data[i]

        def go(answer: str) -> bool:
            words = answer.replace(",", " ").split()
            if len(words) != 1 or not words[0].isdigit() or not 0 <= int(words[0]) <= 7:
                self.app.last_error = (f"{answer!r}: one bit number, 0 to 7 (bit 0 is the "
                                       "first DEFLATE fills; x again for another)")
                return False
            return self._flip(i, int(words[0]))
        self.app._prompt(f"flip which bit of file byte {i} (0x{v:02x} = {v:08b})?", "", go,
                         hint="0 to 7, as the table under the bytes numbers them: bit 0 is "
                              "the rightmost digit, the first one DEFLATE fills",
                         history="flip a bit")

    def _flip(self, i: int, bit: int) -> bool:
        s = self.session
        b = s.build
        cur = (b.data[i] >> bit) & 1
        k = b.stream_index(i)
        if k is not None and k < len(b.deflate):
            sb = 8 * k + bit
            undo = next((m for m in b.patches if m.applied and m.op == "overwrite"
                         and m.start == sb and m.end == sb + 1), None)
            if undo is not None:
                return self._apply("release", [f"p{undo.index}"])
            live = sorted((it for it in b.items if it.end > it.start), key=lambda it: it.start)
            holder = next((it for it in live if it.start <= sb < it.end), None)
            if holder is None:                      # padding: count from the field before
                holder = next((it for it in reversed(live) if it.start <= sb), None)
            if holder is None:
                self.app.last_error = "no field at or before that bit to anchor a patch to"
                return False
            if re.match(r"^p\d+$", holder.label):
                self.app.last_error = (f"that bit is one {holder.label} put in: change or "
                                       f"remove {holder.label} (f3 on its row in the left "
                                       "pane, or f9)")
                return False
            off = sb - holder.start
            return self._apply("bits", [holder.label + (f"+{off}" if off else ""),
                                        "overwrite", f"0b{1 - cur}"])
        part = next((p for p in b.parts if p.start <= i < p.end and p.label != "deflate"),
                    None)
        from .panes import row_at
        row = row_at(s.state, part.label) if part is not None else None
        if part is None or row is None or not isinstance(row["value"], int) or "pieces" in row:
            name = part.label if part is not None else "this byte"
            self.app.last_error = (f"{name} isn't a number field: set its bytes with f2 "
                                   "instead")
            return False
        n = part.end - part.start
        j = i - part.start
        big = s.project.container in ("zlib", "png") or part.label.startswith(("png.", "zlib."))
        vb = 8 * (n - 1 - j) + bit if big else 8 * j + bit
        return self._apply("set", [f"{part.label}={row['value'] ^ (1 << vb)}"])

    def _apply(self, command: str, args: list[str]) -> bool:
        if self.app._edit(command, args):
            self.hex.reindex()
            # What the edit did, here where it's read (T7.1: a flip said
            # "done", its effect only on the status line under this view).
            said = getattr(self.app, "_status", ("", False))[0]
            self.redraw(said or "done")
            return True
        self.redraw(self.app.last_error, error=True)
        return False                         # a prompt that called this comes back

    def action_add(self) -> None:
        raw = self.session.project.container == "raw"
        choices = [(f"{name}   {desc}", name) for name, (_s, desc) in CLASSES.items()]
        choices += [
            ("bytes   a set of byte values you give in hex (20-7e,0a)", "bytes"),
            ("== output   each stream byte equals the output byte at the same "
             "offset: a quine", "quine"),
            ("output printable   what the stream inflates to must be printable", "outprint"),
            ("type the rule (constrain syntax)", "typed"),
        ]

        def scoped(then) -> None:
            """Which bytes the rule covers, then `then(scope)`. Asked first, so
            a byte set typed after it comes back if it doesn't take."""
            if raw:
                then("deflate")
                return
            self.app.push_screen(
                ChoiceModal("which bytes?", [
                    ("the DEFLATE stream only", "deflate"),
                    ("the whole file, container too", "file")]),
                lambda sc: sc and then(sc))

        def picked(v: str | None) -> None:
            if v is None:
                return
            if v in CLASSES:
                scoped(lambda sc: self._apply("constrain", [sc, v]))
            elif v == "bytes":
                scoped(lambda sc: self.app._prompt(
                    "allowed bytes, in hex", "20-7e",
                    lambda a: self._apply("constrain", [sc, "bytes", a.replace(" ", "")]),
                    hint="20-7e,0a,0d   41-5a   00,ff"))
            elif v == "quine":
                self._apply("constrain", ["deflate", "==", "output"])
            elif v == "outprint":
                self._apply("constrain", ["output", "printable"])
            else:
                self.app._prompt("constrain", "deflate printable",
                                 lambda a: self._apply("constrain", a.split()),
                                 hint="deflate|file|output [FROM..TO] printable|text|alnum|"
                                      "ascii|nonul | bytes 20-7e,0a | == output")
        self.app.push_screen(ChoiceModal("add a byte rule (reported, never enforced)", choices),
                             picked)

    def action_remove(self) -> None:
        cons = self.session.state.constraints
        if not cons:
            self.redraw("there are no constraints to remove")
            return
        choices = [(c["constraint"].removeprefix("constrain "), c["id"]) for c in cons]
        if len(cons) > 1:
            choices.append(("all of them", "all"))
        self.app.push_screen(ChoiceModal("remove which rule?", choices),
                             lambda v: v and self._apply("unconstrain", [v]))

    # ---- PNG chunks ----------------------------------------------------------

    def _png(self) -> bool:
        if self.session.project.container != "png":
            self.redraw(f"chunks are PNG's; this is {self.session.project.container}",
                        error=True)
            return False
        return True

    def action_split(self) -> None:
        if not self._png():
            return
        from ..project.containers import zlib_offset
        b = self.session.build
        z = zlib_offset(b.parts, b.data, self.hex.cursor)
        if z is None:
            self.redraw("this byte isn't in an IDAT: put the cursor on the zlib stream",
                        error=True)
            return
        if z == 0:
            self.redraw("that's the start of the stream already", error=True)
            return
        was = self.hex.cursor
        if self._apply("chunk", ["split", str(z)]):
            # T10.18: the byte the cursor was on moved (a new chunk header went
            # in before it); stay on it, and say it in file bytes.
            at = _zlib_byte(self.session.build, z)
            if at is not None:
                self.hex.goto(at)
                self.redraw(f"split the IDAT at file byte {was}: that byte is now {at}, the "
                            f"first of the next IDAT's data (the zlib stream's byte {z})")

    def _anchors(self) -> list[tuple[str, str]]:
        from ..project.containers import png_layout
        out, raw = [], 0
        for c in png_layout(self.session.project.chunks):
            if c.kind == "raw":
                out.append((f"{c.ctype.decode('latin-1')}  png.chunk[{raw}]", f"png.chunk[{raw}]"))
                raw += 1
            elif c.kind == "idat" and any(a == "png.idat" for _l, a in out):
                continue
            else:
                out.append((f"{c.kind.upper()}" + ("  (left out)" if c.omit else "")
                            + f"  png.{c.kind}", f"png.{c.kind}"))
        return out

    def action_chunks(self) -> None:
        if not self._png():
            return
        choices = [("add a chunk", "add"), ("move a chunk", "move"),
                   ("delete a chunk, or leave out IHDR / IEND", "delete")]
        omitted = [c.kind for c in self.session.project.chunks if c.omit]
        choices += [(f"put back {k.upper()}", f"restore png.{k}") for k in omitted]
        self.app.push_screen(ChoiceModal("PNG chunks", choices), self._chunk_action)

    def _chunk_action(self, v: str | None) -> None:
        app = self.app
        if v is None:
            return
        if v.startswith("restore "):
            self._apply("chunk", v.split())
        elif v == "delete":
            app.push_screen(ChoiceModal("delete which chunk?", [
                a for a in self._anchors() if a[1] != "png.idat"]),
                lambda a: a and self._apply("chunk", ["delete", a]))
        elif v == "move":
            def where(which: str | None) -> None:
                if which:
                    self._place(f"move {which}",
                                lambda side, at: self._apply("chunk", ["move", which, side, at]),
                                skip=which)
            app.push_screen(ChoiceModal("move which chunk?", self._anchors()), where)
        else:
            types = [("tEXt   text: keyword, NUL, text", "tEXt"),
                     ("iTXt   international text", "iTXt"),
                     ("zTXt   compressed text", "zTXt"),
                     ("PLTE   palette: RGB triples", "PLTE"),
                     ("tRNS   transparency", "tRNS"),
                     ("gAMA   gamma, 4 bytes", "gAMA"),
                     ("pHYs   pixel size, 9 bytes", "pHYs"),
                     ("fcTL   APNG frame control, 26 bytes", "fcTL"),
                     ("fdAT   APNG frame data: Pillow's image if before the IDATs", "fdAT"),
                     ("acTL   APNG animation control, 8 bytes", "acTL"),
                     ("IHDR   a second header", "IHDR"),
                     ("IDAT   an extra IDAT with bytes you give", "IDAT"),
                     ("IEND   an extra end", "IEND"),
                     ("another type (4 bytes, you type it)", "")]

            from ..project.parse import ParseError, _bytes_arg, _chunk_type, _split

            def typed(t: str | None) -> None:
                if t is None:
                    return
                if t == "":
                    # T10.8: r'"\x00abc"' is the escape a user types (a real NUL
                    # in the hint showed as nothing).
                    app._prompt("chunk type (4 bytes)", "", type_for,
                                hint=r'prVt   "\x00abc"   (lower-case first letter: '
                                     'readers may skip it)')
                else:
                    data_for(t)

            def type_for(x: str) -> bool | None:
                # Checked here, so a bad type comes back now, not after the data.
                try:
                    _chunk_type(x, 0)
                except ParseError as e:
                    return app._fail(e.message)
                data_for(x)

            def data_for(t: str) -> None:
                def got(d: str) -> bool | None:
                    try:
                        words = [] if d.strip() in ('""', "") else _split(d, 0)
                        # P8: a trailing `stream FILE` appends another project's
                        # zlib stream; it isn't bytes, so check only the bytes.
                        byte_words = words
                        if "stream" in words:
                            si = words.index("stream")
                            if len(words) - si != 2:
                                return app._fail("stream takes one file: "
                                                 "[BYTES] stream FILE")
                            byte_words = words[:si]
                        if byte_words:
                            _bytes_arg(byte_words, 0, "chunk data")   # hex zz: say so here
                    except ParseError as e:
                        self.redraw(e.message, error=True)
                        return app._fail(e.message)  # the prompt comes back with why
                    self._place(f"put the {t} chunk",
                                lambda side, at: self._add_chunk(t, words, side, at))
                start, hint = _chunk_start(t, self.session)
                # Not selected (T10.9): the first key went over `hex `, and the
                # hex after it was refused. Text goes inside its quotes.
                app._prompt(f"{t} data", start, got, hint=hint, empty=True, select=False,
                            cursor=-1 if start.endswith('"') else None)
            app.push_screen(ChoiceModal("add which kind of chunk?", types), typed)

    def _add_chunk(self, t: str, words: list[str], side: str, at: str) -> None:
        """Add the chunk, then show it (T10.19: the view stayed where it was)."""
        from ..project.containers import png_chunks
        b = self.session.build
        before = [(c["type"], c["data"][1] - c["data"][0]) for c in png_chunks(b.parts, b.data)]
        if not self._apply("chunk", ["add", t] + words + [side, at]):
            return
        b = self.session.build
        after = png_chunks(b.parts, b.data)
        new = next((c for i, c in enumerate(after)
                    if i >= len(before) or before[i] != (c["type"],
                                                         c["data"][1] - c["data"][0])), None)
        if new is not None:
            self.hex.goto(new["start"])
            self.redraw(f"{self.app._status[0] if hasattr(self.app, '_status') else 'added'}"
                        f": it's at file bytes {new['start']}..{new['end'] - 1}")

    def _place(self, title: str, then, skip: str | None = None) -> None:
        anchors = [a for a in self._anchors() if a[1] != skip]
        choices = [(f"before {label}", f"before {a}") for label, a in anchors]
        if anchors:
            choices.append((f"after {anchors[-1][0]} (the end)", f"after {anchors[-1][1]}"))
        self.app.push_screen(ChoiceModal(f"{title} where?", choices),
                             lambda v: v and then(*v.split()))

    def action_truncate(self) -> None:
        self._apply("set", [f"file.truncate={self.hex.cursor + 1}"])

    def action_untruncate(self) -> None:
        s = self.session
        cut = s.project.fields.get("file.truncate")
        if cut is None:
            self.redraw("the file isn't cut")
            return
        b = s.build
        if b.readback.status != "truncated":
            self._apply("release", ["file.truncate"])
            return
        # T9.1: the cut ends the stream. Taking the cut away gives back what's
        # built after it; on a cut-off download that's only its trailer, and
        # the stream still never ends. Ending it where it stops makes what's
        # left a whole file.
        stop = len(b.readback.output)
        back = len(b.uncut) - len(b.data)
        try:
            from ..project.assemble import build as _build
            from ..project.edit import apply as _apply_text
            from ..project.parse import parse as _parse
            whole = _build(_parse(_apply_text(s.text, s.path or "", "release",
                                              ["file.truncate"])[0], s.path or ""), s.policy)
            ends = whole.readback.status != "truncated"
        except Exception:                        # can't tell: say less
            ends = None
        no_cut = (f"no cut   the whole project, {nof(len(b.uncut), 'byte')}: the "
                  f"{nof(back, 'byte')} built after byte {cut.value - 1} go back in"
                  + ("" if ends is None else
                     "; the stream reads to its end" if ends else
                     "; the stream still never ends (the project has no more of it than the "
                     "file had)"))
        end_it = (f"end it there   a whole file of what's left: the stream ends at out "
                  f"{stop}, where a decoder runs out of bits (what's after goes), the "
                  "trailer is derived")

        def chose(v: str | None) -> None:
            if v == "release":
                self._apply("release", ["file.truncate"])
            elif v == "end":
                self._apply("end", [str(stop)])
        self.app.push_screen(ChoiceModal(
            f"cut inside the stream: a decoder stops at out {stop}",
            [(no_cut, "release"), (end_it, "end")]), chose)

    def action_close(self) -> None:
        self.dismiss(None)
