"""Read from another bit (ctrl+k): the bits from the token under the cursor,
read twice with its block's tables: as the block reads them, and from N bits
later (or earlier), where a decoder that slipped would start. The bits in
the middle, each reading's tokens over the bits they come from (blue the
block's own, orange the other), and where the two are back in step. ← and →
move the second reading's start a bit. A view: nothing in the project
changes (a bit patch is the edit that makes a decoder do this). P3, from
experiment 1c: the picture is 1c-twoways.png's, in the terminal.
"""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from ..core.words import char_word, nof
from ..project.containers import zdict_of
from ..project.shifted import Reading, Tok, read_shifted, shift_words
from .footer import WrapFooter
from .render import glyph, match_label

GUTTER = 7
# Two shades each, every other token, so neighbours stay apart.
OWN = ("bold white on #1f5fa8", "bold white on #2f78c8")
OTHER = ("bold black on #e07b2e", "bold black on #f29a55")
SAME = ("#a9c8ee on #1d3a5c", "#a9c8ee on #27496f")     # back in step: the block's own
GAP = "grey62 on #303030"
ERROR = "bold white on #a01818"
BITS = ("white on #262626", "white on #4a4a4a")         # every other byte
OUTSIDE = "grey35"
OWN_TEXT = "bold #6fb0ff"
OTHER_TEXT = "bold #ff9d4d"
DIM = "grey62"


def _label(t: Tok, width: int) -> str:
    if width <= 0:
        return ""
    if t.kind == "literal":
        return "␣" if t.value == 0x20 else glyph(t.value)    # a space: a box with a mark
    if t.kind == "match":
        if t.distance is None:
            return f"{t.length},✗"[:width]
        return match_label(t.length, t.distance, width)
    if t.kind == "end":
        return "end" if width >= 3 else "█"
    if t.kind == "error":
        word = "no code" if t.value is None else f"{t.value}?"
        return word if width >= len(word) else "✗"
    return t.words if width >= len(t.words) + 2 else ""


def label_rows(toks: list[Tok], lo: int, w: int) -> dict[int, int]:
    """Where each token's label goes: the row (its first bit) holding the
    widest part of it, the first of equals (a token can run over rows)."""
    rows = {}
    for t in toks:
        best, most = None, 0
        r0 = lo + max(0, (t.start - lo) // w) * w
        while r0 < t.end:
            part = min(t.end, r0 + w) - max(t.start, r0)
            if part > most:
                best, most = r0, part
            r0 += w
        rows[id(t)] = best
    return rows


def token_row(toks: list[Tok], r0: int, w: int, styles,
              labels: dict[int, int]) -> list[tuple[str, str | None]]:
    """One row of boxes, bits r0..r0+w-1: each token over its bits."""
    cells: list[tuple[str, str | None]] = [(" ", None)] * w
    for i, t in enumerate(toks):
        a, z = max(t.start, r0), min(t.end, r0 + w)
        if z <= a:
            continue
        if t.kind == "gap":
            style = GAP
        elif t.kind == "error":
            style = ERROR
        else:
            style = (SAME if t.same else styles)[i % 2]
        for c in range(a - r0, z - r0):
            cells[c] = (" ", style)
        if labels.get(id(t)) == r0:
            label = _label(t, z - a)
            off = a - r0 + (z - a - len(label)) // 2
            for k, ch in enumerate(label):
                cells[off + k] = (ch, style)
    return cells


def _text(cells) -> Text:
    t = Text()
    for ch, style in cells:
        t.append(ch, style=style or "")
    return t


def picture(r: Reading, data: bytes, width: int) -> Text:
    """The bits shown, a row of bytes at a time: the block's own tokens, the
    bits, the other reading's tokens, a line for marks."""
    w = max(8, (width - GUTTER) // 8 * 8)
    nbits = len(data) * 8
    lo = r.lo - r.lo % 8
    out = Text()
    shift = f"+{r.shift}" if r.shift >= 0 else str(r.shift)
    labels = label_rows(r.own, lo, w) | label_rows(r.other, lo, w)
    for r0 in range(lo, max(r.hi, lo + 1), w):
        out.append(f"{'b' + str(r.block):>{GUTTER - 1}} ", style=DIM)
        out.append(_text(token_row(r.own, r0, w, OWN, labels)))
        out.append("\n")
        out.append(f"{r0:>{GUTTER - 1}} ", style=DIM)
        for i in range(r0, r0 + w):
            if i >= nbits:
                break
            bit = (data[i >> 3] >> (i & 7)) & 1
            style = BITS[(i // 8) % 2] if r.lo <= i < r.hi else OUTSIDE
            out.append(str(bit), style=style)
        out.append("\n")
        out.append(f"{shift:>{GUTTER - 1}} ", style=DIM)
        out.append(_text(token_row(r.other, r0, w, OTHER, labels)))
        out.append("\n")
        mark = ""
        if r.meet is not None and r0 <= r.meet < r0 + w and r.count:
            mark, at = "▲ back in step", r.meet - r0
        elif r.why == "end" and r.other and r0 <= r.other[-1].start < r0 + w:
            mark, at = "▲ a false end", r.other[-1].start - r0
        if mark:
            if at + len(mark) > w:
                mark, at = mark[2:] + " ▲", max(0, at + 1 - len(mark[2:] + " ▲"))
            out.append(" " * (GUTTER + at) + mark, style="bold")
        out.append("\n")
    return out


def _shown(data: bytes, limit: int) -> str:
    s = "".join(glyph(v) for v in data)
    return s if len(s) <= limit else s[:max(0, limit - 1)] + "…"


class ShiftScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "close"),
        Binding("left", "shift(-1)", "a bit earlier", priority=True),
        Binding("right", "shift(1)", "a bit later", priority=True),
        Binding("shift+left", "shift(-8)", "a byte earlier", show=False, priority=True),
        Binding("shift+right", "shift(8)", "a byte later", show=False, priority=True),
    ]

    def __init__(self, ref, shift: int = 1):
        super().__init__()
        self.ref = ref
        self.shift = shift
        self.reading: Reading | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="shift-box"):
            yield Static("", id="shift-head")
            with VerticalScroll(id="shift-scroll"):
                yield Static("", id="shift-body")
            yield Static("", id="shift-hint")
        yield WrapFooter()

    @property
    def session(self):
        return self.app.session

    def on_mount(self) -> None:
        self.query_one("#shift-box").border_title = "read from another bit"
        self.redraw()
        self.query_one("#shift-scroll").focus()

    def on_resize(self, event) -> None:
        self.call_after_refresh(self.redraw)

    def action_shift(self, step: int) -> None:
        self.shift = max(self.shift + step, -self.ref.bit_start)
        self.redraw()

    def action_close(self) -> None:
        self.dismiss(None)

    def redraw(self) -> None:
        b = self.session.build
        r = read_shifted(b, self.ref, self.shift, history=zdict_of(self.session.project) or b"")
        self.reading = r
        self.shift = r.shift
        w = self.query_one("#shift-scroll").size.width
        if w <= 0:
            w = self.app.size.width - 4
        width = max(24, w - 2)
        self.query_one("#shift-head", Static).update(self._head(r, width))
        self.query_one("#shift-body", Static).update(picture(r, b.readback.data, width))
        self.query_one("#shift-hint", Static).update(self._hint(r))

    def _head(self, r: Reading, width: int) -> Text:
        ref = self.ref
        t = Text()
        t.append(f"b{r.block}'s bits read two ways with its tables: from its token at out "
                 f"{ref.out_pos} ({ref.label()}, bit {ref.bit_start}), and from "
                 f"{shift_words(r.shift)}, bit {r.start}", style="bold")
        info = self.session.build.readback.blocks[r.block]
        first = next((s.bit_start for s in self.session.build.readback.symbols
                      if s.block == r.block), info.bit_end)
        if r.start < first and r.start >= info.bit_start:
            t.append(f" (in b{r.block}'s header)", style="bold")
        t.append("\n")
        name = f"b{r.block}'s own"
        later = shift_words(r.shift)
        pad = max(len(name), len(later)) + 2
        t.append(f"  {name:<{pad}}", style=DIM)
        t.append(_shown(r.own_text, width - pad - 2) + "\n", style=OWN_TEXT)
        t.append(f"  {later:<{pad}}", style=DIM)
        t.append(_shown(r.other_text, width - pad - 2) + "\n", style=OTHER_TEXT)
        t.append(r.outcome, style="bold cyan" if r.why == "stop" else "bold yellow")
        return t

    def _hint(self, r: Reading) -> Text:
        """What the colours on screen mean (only those there), and what isn't
        in the footer."""
        t = Text()
        parts = [("blue", OWN_TEXT, f"b{r.block}'s own reading")]
        if r.other and not all(x.same for x in r.other):
            parts.append(("orange", OTHER_TEXT, f"from {shift_words(r.shift)}"))
        if any(x.same for x in r.other):
            parts.append(("dim blue", "#a9c8ee", "back in step, the same"))
        if any(x.kind == "gap" for x in r.own):
            parts.append(("grey", "grey70", "no token (a header)"))
        if any(x.kind == "error" for x in r.other):
            parts.append(("red", "bold #ff6060", "no meaning: a decoder stops"))
        for k, (word, style, what) in enumerate(parts):
            t.append(" · " if k else "", style=DIM)
            t.append(word, style=style)
            t.append(f": {what}", style=DIM)
        t.append(". Bits in stream order, every other byte shaded; shift+← →: a byte. "
                 "Nothing in the project changes.", style=DIM)
        return t
