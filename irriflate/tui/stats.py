"""Huffman statistics (ctrl+u): what a block's codes cost and why each code
is as long as it is. Live: what you type here goes into the stream at the
tape's cursor, as on the tape, and every number follows, with a line saying
what the last key changed.

After ToeKnife's table statistics (its 16x16 map of code lengths, its
declared and measured shares side by side), turned from forensics to
teaching. Top to bottom it tells the story: what the block costs as each
block type (a dynamic block's tables against its data); how often each
symbol is used, the bits that share is worth and the bits its code takes;
the code by length, which is all DEFLATE sends; the byte map. The numbers
are project/huffstats.py's.
"""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from ..core.tables import CODE_LENGTH_ORDER
from ..core.words import char_word, nof
from ..derive.budget import bar
from ..project.huffstats import BlockStats, block_stats, short_name
from .footer import WrapFooter
from .render import BYTE_STYLES, glyph
from .tables import _CELL_STYLE, _bar_char

# Heat by code length, ToeKnife's: absolute bands, so a 6-bit code looks the
# same in every block. Brightness and one cold hue, outside the tape's
# palette (green, cyan, yellow, magenta and red say where a byte came from).
HEAT_EDGES = (4, 6, 8, 10)
HEAT_STYLES = ("bold bright_white", "bright_white", "bright_blue", "blue", "dim blue")
ABSENT = "grey37"
DIM = "grey62"
HEADER_STYLE = "grey50"         # a bar's header part (a dynamic block's tables)
CURSOR = "black on yellow"      # the symbol under the cursor, wherever it's listed
_EIGHTHS = " ▏▎▍▌▋▊▉"

TITLES = {"litlen": "literal/length", "dist": "distance", "clc": "code-length code",
          "bytes": "bytes"}
CODE_NAMES = {"litlen": "literal/length code", "dist": "distance code",
              "clc": "code-length code", "bytes": "bytes"}


def heat(bits: int) -> str:
    if bits <= 0:
        return ABSENT
    for band, edge in enumerate(HEAT_EDGES):
        if bits <= edge:
            return HEAT_STYLES[band]
    return HEAT_STYLES[-1]


def hbar(frac: float, width: int) -> str:
    """A bar `frac` of `width` cells long, to an eighth of a cell."""
    cells = max(0.0, min(1.0, frac)) * width
    full = int(cells)
    part = int((cells - full) * 8)
    return "█" * full + (_EIGHTHS[part] if part and full < width else "")


def _n(n: int, noun: str) -> str:
    """nof, with thousands marked: 2,077 literals."""
    return f"{n:,} {noun if n == 1 else noun + 's'}"


def _pct(x: float) -> str:
    return f"{x * 100:5.1f}%"


def _what(st: BlockStats) -> str:
    """The block's tokens, in words: 23 literals, 2 matches, end of block."""
    if st.kind == "stored":
        return _n(st.literals, "byte")
    bits = [_n(st.literals, "literal")]
    if st.matches:
        bits.append(f"{st.matches:,} match" + ("es" if st.matches != 1 else ""))
    if st.ends:
        bits.append("end of block" if st.ends == 1 else nof(st.ends, "end of block"))
    if st.raw:
        bits.append(f"{nof(st.raw, 'raw bit')}")
    return ", ".join(bits)


def zlib_pick(st: BlockStats) -> str:
    """The block type zlib's _tr_flush_block picks for these tokens: it
    compares whole bytes (the 3-bit header and the padding rounded in)."""
    c = st.cost
    # zlib's opt_len and static_len leave out the 3-bit block header, then
    # add it back rounding up: (len + 3 + 7) >> 3. Ours include it.
    opt_lenb = (c.dynamic + 7) >> 3
    static_lenb = (c.fixed + 7) >> 3
    if static_lenb <= opt_lenb:
        opt_lenb = static_lenb
    if st.size + 4 <= opt_lenb:
        return "stored"
    return "fixed" if static_lenb == opt_lenb else "dynamic"


# ---- the sections ------------------------------------------------------------------

def _rows_of_cost(st: BlockStats) -> list[tuple[str, int, int, bool]]:
    """(label, bits, header bits, is this block) for each block type; this
    block's own row is as built, and where that isn't what the type would
    make of the tokens (hand-set lengths), zlib's row follows it."""
    c = st.cost
    own = st.kind if st.kind in ("stored", "fixed", "dynamic") else None
    rows = []
    for kind in ("stored", "fixed", "dynamic"):
        alt = {"stored": (c.stored, c.stored - 8 * st.size), "fixed": (c.fixed, 3),
               "dynamic": (c.dynamic, c.dynamic_header)}[kind]
        if kind == own:
            rows.append((kind, c.actual, c.header, True))
            if c.actual != alt[0]:
                rows.append(("zlib's" if kind == "dynamic" else "as made", alt[0], alt[1],
                             False))
        else:
            rows.append((kind, alt[0], alt[1], False))
    return rows


def glance(t: Text, st: BlockStats, width: int) -> None:
    """The cost in a line (two if it's long): b0 is 293 bits (189 header +
    104 data); as stored 344, fixed 223 (cheaper). When nothing listed is
    cheaper the line says so of the block itself, so no number reads as the
    cheapest: as stored 5,368, fixed 4,237; b0 is cheapest as it is."""
    c = st.cost
    first = Text(f"b{st.index} is {c.actual:,} bits", style="bold")
    if st.kind in ("dynamic", "stored") and c.header > 3:
        first.append(f" ({c.header:,} header + {c.data:,} data)", style=DIM)
    others = [(k, b) for k, b, _h, mine in _rows_of_cost(st) if not mine]
    best = min([c.actual] + [b for _k, b in others])
    rest = Text("as ")
    for i, (k, b) in enumerate(others):
        if i:
            rest.append(", ")
        rest.append(f"{k} {b:,}", style="green" if b == best and b < c.actual else "")
    if best < c.actual:
        rest.append(" (cheaper)", style="green")
    else:
        rest.append(f"; b{st.index} is cheapest as it is", style="green")
    t.append_text(first)
    if len(first) + 2 + len(rest) <= width:
        t.append("; ")
    else:
        t.append("\n  ")
    t.append_text(rest)
    t.append("\n")


def cost_section(t: Text, st: BlockStats, width: int) -> None:
    c = st.cost
    t.append(f"what b{st.index} costs as each block type, in bits\n", style="bold")
    t.append(f"  the same {_what(st)}" + (", all literals (a fixed or dynamic block could "
                                          "find matches too)" if st.kind == "stored" else "")
             + "\n", style=DIM)
    if st.kind == "reserved":
        t.append(f"  b{st.index} is a reserved block type (BTYPE 3): a decoder stops at it\n",
                 style="yellow")
    rows = _rows_of_cost(st)
    top = max(r[1] for r in rows) or 1
    barw = max(12, min(50, width - 44))
    cheapest = min(r[1] for r in rows)
    for kind, bits, header, mine in rows:
        t.append("▸ " if mine else "  ", style="bold")
        t.append(f"{kind:<9}", style="bold" if mine else "")
        hcells = round(header / top * barw)
        body = hbar(bits / top, barw)
        t.append("▒" * min(hcells, len(body)), style=HEADER_STYLE)
        t.append(body[hcells:], style="white" if mine else "grey70")
        t.append(" " * (barw - len(body)))
        t.append(f" {bits:>7,}", style="bold" if mine else "")
        notes = []
        if mine:
            notes.append(("this block", "bold"))
        if bits == cheapest:
            notes.append(("cheapest", "green"))
        if kind == "zlib's":
            notes.append(("with zlib's own tables", DIM))
        for i, (n, s) in enumerate(notes):
            t.append("  " if i == 0 else " · ", style=DIM)
            t.append(n, style=s)
        t.append("\n")
    t.append(" " * 11)
    t.append("▒", style=HEADER_STYLE)
    t.append(" header (dynamic: the tables)  ", style=DIM)
    t.append("█", style="grey70")
    t.append(" data\n", style=DIM)
    head = [(p, n) for p, n in c.parts if p != "data"]
    if len(head) > 1:
        words = {"block header": "type", "LEN and NLEN": "LEN and NLEN"}
        _listed(t, "header: ", [f"{n:,} {words.get(p, p)}" for p, n in head], width, DIM)
    pick = zlib_pick(st)
    by_bits = min(("stored", c.stored), ("fixed", c.fixed), ("dynamic", c.dynamic),
                  key=lambda kb: kb[1])[0]
    why = {"fixed": f"fixed is cheapest: the tables would cost more than they save",
           "dynamic": "dynamic is cheapest: its tables pay for themselves",
           "stored": "stored is cheapest: nothing here compresses"}[by_bits]
    t.append(f"  {why}\n")
    t.append(f"  zlib picks {pick} for these tokens")
    if by_bits != pick:
        t.append(f" (it counts whole bytes: {by_bits} saves less than one)", style=DIM)
    own = st.kind if st.kind in ("stored", "fixed", "dynamic") else None
    if own and own != pick:
        t.append(f"; f6 changes b{st.index}'s type", style=DIM)
    t.append("\n")


def _listed(t: Text, head: str, items: list[str], width: int, style: str) -> None:
    """`head` and the items, comma-separated, broken between items to fit."""
    line = "  " + head
    for k, item in enumerate(items):
        piece = item + ("," if k < len(items) - 1 else "")
        if len(line) + 1 + len(piece) > width and line.strip() != head.strip():
            t.append(line + "\n", style=style)
            line = "  " + " " * len(head) + piece
        else:
            line += ("" if line.endswith(head) else " ") + piece
    t.append(line + "\n", style=style)


def summary_section(t: Text, st: BlockStats, a) -> None:
    if a.key == "bytes":
        t.append(f"b{st.index} is stored: no Huffman code, every byte goes as its 8 bits\n",
                 style="bold")
    else:
        used = [L for L in a.lengths if L]
        if a.sent:
            t.append(f"sent in b{st.index}'s header", style="bold")
            t.append(f": {a.n_codes} of {len(a.lengths)} symbols have a code")
        else:
            t.append("the fixed code", style="bold")
            t.append(": built into every decoder, never sent")
        if used:
            lo, hi = min(used), max(used)
            t.append(f", {lo} bit{'s' if lo != 1 else ''}" if lo == hi else
                     f", {lo} to {hi} bits")
        style = {"complete": "green", "incomplete": "yellow", "oversubscribed": "red",
                 "empty": DIM}[a.budget.state]
        t.append("; ")
        t.append(a.budget.state, style=style)
        t.append("\n")
    if a.key == "litlen":
        lens = sum(r.count for r in a.rows if 257 <= r.sym)
        ends = sum(r.count for r in a.rows if r.sym == 256)
        lits = a.total - lens - ends
        words = [_n(lits, "literal")]
        if lens:
            words.append(_n(lens, "match length"))
        if ends:
            words.append("an end of block" if ends == 1 else nof(ends, "end of block"))
        t.append(f"{_n(a.total, 'use')}: {', '.join(words)}\n", style=DIM)
    elif a.key == "dist":
        t.append(f"{nof(a.total, 'use')}: one for each match, after its length\n", style=DIM)
    elif a.key == "clc":
        t.append(f"{nof(a.total, 'use')}: the length ops, which send the other two codes' "
                 "lengths\n", style=DIM)
    elif a.key == "bytes":
        t.append(f"{nof(a.total, 'byte')}, {nof(sum(1 for r in a.rows if r.count), 'value')}"
                 "; below, what a code would have to work with\n", style=DIM)
    if a.total:
        t.append("8 bits a byte" if a.key == "bytes" else f"{a.average:.2f} bits a use on average",
                 style="bold")
        t.append("; ", style=DIM)
        t.append(f"entropy {a.entropy:.2f}", style="bold")
        if a.budget.state == "oversubscribed" and a.average < a.entropy:
            t.append(": only a code no decoder can read averages less, as this "
                     "one does\n", style="yellow")
        else:
            t.append(": no code can average less\n", style=DIM)
    if a.no_code:
        t.append(f"{nof(len(a.no_code), 'symbol')} used here with no code: a decoder can't "
                 "read them\n", style="red")


def _fit(a) -> str:
    """How the code's average compares with the entropy, in words."""
    avg, ent = f"{a.average:.2f}", f"{a.entropy:.2f}"
    if not a.sent:
        return f"The fixed code doesn't know these counts: {avg} a use against {ent}"
    if a.budget.state == "oversubscribed":
        return f"This code overspends the space: {avg} a use against {ent}"
    if a.average - a.entropy < 1:
        return f"Whole bits come close: {avg} a use against {ent}"
    return f"This code is far off: {avg} a use against {ent}"


def rows_section(t: Text, st: BlockStats, a, width: int, here: set[int],
                 changed: dict[int, int]) -> None:
    rows = a.rows
    if not rows:
        t.append("nothing yet: type something\n" if a.key in ("litlen", "bytes") else
                 "no uses in this block\n", style=DIM)
        return
    bw = 8 if width < 100 else 12
    # The name column gives way to what follows it (E6.11: at 80 columns a
    # distance tab whose names were 18 wide, "distance 1025-1536" and up,
    # wrapped its header, and a +13 row). Past the name, the header takes
    # 25 + (bw + 7) + 17 ("of the code space"), a row 39 + 2 * bw and its
    # extra bits and change mark.
    tail = max((len(f" +{r.extra}") if r.extra else 0) + (5 if r.sym in changed else 0)
               for r in rows)
    nw = max(10, min(18, max(len(r.name) for r in rows),
                     width - max(25 + bw + 7 + max(bw + 7, 17), 39 + 2 * bw + tail)))
    show_code = width >= 2 + nw + 7 + 2 * (bw + 9) + 7 + 7 + 8
    top = max(max(r.share for r in rows), max(r.space for r in rows)) or 1
    head = Text("  ")
    head.append(f"{'symbol':<{nw}}{'uses':>6}  {'of the uses':<{bw + 7}}  "
                f"{'of the code space':<{bw + 7}} {'ideal':>6} {'bits':>5}", style=DIM)
    if show_code:
        head.append("   code", style=DIM)
    t.append_text(head)
    t.append("\n")
    for r in rows:
        mine = r.sym in here
        t.append("▸ " if mine else "  ", style="bold yellow")
        t.append(f"{r.name:<{nw}}"[:nw] if len(r.name) <= nw else r.name[:nw - 1] + "…",
                 style=CURSOR if mine else heat(r.bits) if r.bits else "red")
        t.append(f"{r.count:>6}", style="" if r.count else DIM)
        t.append("  ")
        t.append(f"{hbar(r.share / top, bw):<{bw}} ", style="grey70")
        t.append(_pct(r.share) if r.count else "     —", style="" if r.count else DIM)
        t.append("  ")
        t.append(f"{hbar(r.space / top, bw):<{bw}} ", style=heat(r.bits))
        t.append(_pct(r.space) if r.bits else "     —", style="" if r.bits else DIM)
        t.append(f" {r.ideal:>6.2f}" if r.ideal is not None else f" {'—':>6}",
                 style="" if r.ideal is not None else DIM)
        if r.bits:
            t.append(f" {r.bits:>5}", style="bold")
        else:
            t.append(f" {'none':>5}", style="bold red")
        if r.sym in changed:
            was = changed[r.sym]
            t.append(" ↓" if r.bits and was and r.bits < was else
                     " ↑" if r.bits and was and r.bits > was else " •",
                     style="green" if r.bits and was and r.bits < was else "yellow")
            t.append(f"{was}" if was else "new", style=DIM)
        elif show_code:
            t.append("   ")
        if show_code and r.code:
            t.append(f" {r.code}", style="yellow")
            if r.extra:
                t.append(f" +{r.extra}", style=DIM)
        elif r.extra and not show_code:
            t.append(f" +{r.extra}", style=DIM)
        t.append("\n")
    if a.key == "bytes":
        t.append(f"  share: uses ÷ {a.total} · stored, every byte takes 8 bits whatever its\n"
                 "  share. ideal = −log₂(share): what a Huffman code would aim for\n",
                 style=DIM)
        return
    t.append(f"  share: uses ÷ {a.total} · code space: an n-bit code takes 1/2ⁿ (3 bits: 1/8)\n"
             "  ideal = −log₂(share): the bits the share is worth if a code could be\n"
             f"  a fraction of a bit. {_fit(a)}\n", style=DIM)
    marks = []
    if any(r.extra for r in rows):
        marks.append("+n: extra bits after the code")
    if changed:
        marks.append("↓↑: shorter, longer since the last key")
    if marks:
        t.append("  " + " · ".join(marks) + "\n", style=DIM)


def code_section(t: Text, st: BlockStats, a, width: int, here: set[int]) -> None:
    if a.key == "bytes" or not a.by_length:
        return
    rows = a.per_length
    t.append("the code space by length\n", style="bold")
    t.append("  an n-bit code takes 1/2ⁿ of it: a bit more, half as much\n", style=DIM)
    for L, n, share in rows:
        t.append(f"  {L:>2} bit{'s' if L != 1 else ' '}", style=heat(L))
        t.append(f" {n:>4} × 1/{1 << L:<5}", style=DIM)
        t.append(f"= {share * 100:5.1f}%  ")
        t.append(f"{hbar(share, 16)}\n", style=heat(L))
    total_share = sum(r[2] for r in rows)
    t.append(f"  {'all':>7} {a.n_codes:>4}{'':<10}= {total_share * 100:5.1f}%  ", style=DIM)
    style = {"complete": "green", "incomplete": "yellow", "oversubscribed": "red",
             "empty": DIM}[a.budget.state]
    t.append(a.budget.state + "\n", style=style)
    if a.budget.state in ("incomplete", "oversubscribed"):
        for line in a.budget.lines():
            t.append(f"  {line}\n", style=style)
    # The code space as one bar, f7's: the same picture, symbol by symbol.
    w = max(16, min(96, width - 32))
    if a.n_codes > w:               # a cell for many codes each: nothing to see
        return _codes(t, a, width, here)
    cells = bar(a.lengths, w, a.max_bits, _bar_char(a.key))
    t.append("  code space ", style=DIM)
    t.append("┃", style="white")
    for i, c in enumerate(cells):
        if i == w:
            t.append("┃", style="white")
        t.append(c.char, style=CURSOR if here & set(c.syms) else _CELL_STYLE[c.kind])
    if len(cells) <= w:
        t.append("┃", style="white")
    t.append("\n" + " " * 14 + "0" + "·" * (w - 2) + "1", style="grey42")
    t.append("  all 0s to all 1s\n", style="grey42")
    _codes(t, a, width, here)


def _codes(t: Text, a, width: int, here: set[int]) -> None:
    t.append("\nthe codes\n", style="bold")
    t.append("  the header sends only lengths; each length's codes\n" if a.sent else
             "  the same in every fixed block; each length's codes\n", style=DIM)
    t.append("  count up in symbol order from where the shorter ones end\n", style=DIM)
    room = max(20, width - 2)
    for L in sorted(a.by_length):
        items = [(s, f"{a_code(a, s)} {short_name(a.key, s)}") for s in a.by_length[L]]
        for line in _code_lines(items, room):
            t.append(" ")
            for it in line:
                if isinstance(it, str):
                    t.append(f" {it}", style=DIM)
                    continue
                s, item = it
                code, name = item.split(" ", 1)
                mine = s in here
                t.append(" ")
                t.append(code, style=CURSOR if mine else "yellow")
                t.append(f" {name}", style=CURSOR if mine else heat(L))
                t.append(" ")
            t.append("\n")
    if a.key == "clc":
        t.append("  its own lengths go first, 3 bits each, in the order\n  "
                 + " ".join(str(s) for s in CODE_LENGTH_ORDER)
                 + ";\n  zeros at the end are left off (HCLEN: how many go)\n", style=DIM)


def _code_lines(items: list[tuple[int, str]], room: int, most: int = 3) -> list[list]:
    """The codes of one length on at most `most` lines of `room` cells; when
    they don't fit, the last line ends "… n more …" and the last code."""
    def width(line):
        return sum(len(i) + 1 if isinstance(i, str) else len(i[1]) + 2 for i in line) + 1
    lines: list[list] = [[]]
    for item in items:
        if lines[-1] and width(lines[-1] + [item]) > room:
            lines.append([])
        lines[-1].append(item)
    if len(lines) <= most:
        return lines
    lines = lines[:most]
    shown = sum(len(l) for l in lines)
    last = lines[-1]
    while True:
        more = f"… {len(items) - shown - 1} more …"
        if width(last + [more, items[-1]]) <= room or len(last) <= 1:
            break
        last.pop()
        shown -= 1
    last.extend([more, items[-1]])
    return lines


def a_code(a, s: int) -> str:
    return a.codes.get(s, "?")


def byte_map(t: Text, a, here: set[int]) -> None:
    if a.key not in ("litlen", "bytes"):
        return
    t.append("code length of each byte value\n", style="bold")
    t.append("  in hex (a: 10 bits), · no code; brighter is cheaper\n", style=DIM)
    t.append("       " + " ".join(f"{c:x}" for c in range(16)) + "\n", style=DIM)
    for row in range(16):
        t.append(f"   {row:x}0  ", style=DIM)
        for col in range(16):
            v = row * 16 + col
            bits = a.lengths[v] if v < len(a.lengths) else 0
            style = CURSOR if v in here else heat(bits) if bits else ABSENT
            t.append(f"{bits:x}" if bits else "·", style=style)
            if col < 15:
                t.append(" ")
        t.append("\n")
    t.append("  ")
    for band, style in enumerate(HEAT_STYLES):
        lo = 1 if band == 0 else HEAT_EDGES[band - 1] + 1
        hi = HEAT_EDGES[band] if band < len(HEAT_EDGES) else 15
        t.append(f"  {lo}-{hi} bits", style=style)
    t.append("   · no code\n", style=ABSENT)


# ---- the screen -------------------------------------------------------------------

class StatsScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "close"),
        Binding("tab", "next_tab", "next code", priority=True),
        Binding("shift+tab", "prev_tab", "previous code", show=False, priority=True),
        Binding("left", "move(-1)", "move", show=False, priority=True),
        Binding("right", "move(1)", "move", show=False, priority=True),
        Binding("backspace", "backspace", "delete before", show=False),
        Binding("delete", "delete", "delete", show=False),
        Binding("ctrl+z", "undo", "undo"),
        Binding("ctrl+r", "redo", "redo", show=False),
        Binding("f6", "kind", "btype"),
        Binding("f7", "tables", "tables"),
        Binding("ctrl+l", "toggle_matching", "typing"),
        Binding("insert", "toggle_insert", "insert mode", show=False),
        Binding("ctrl+o", "toggle_insert", "insert mode", show=False),
    ]

    def __init__(self, bi: int, tab: str = "litlen"):
        super().__init__()
        self.bi = bi
        self.tab = tab
        self.stats: BlockStats | None = None
        self.message: Text | None = None
        self.change: Text | None = None
        self.changed: dict[str, dict[int, int]] = {}     # alphabet -> {sym: was}
        self._key = ""                  # what the next edit came from ("typed 'd'")
        self._dirty = False             # edited while another screen was on top
        self._busy = False              # inside one of this screen's own edits
        self._edited = False
        # The block shown: the one it opened on (the left pane's pick, or the
        # cursor's), then, after a key here, the cursor's.
        self._follow = False

    def compose(self) -> ComposeResult:
        with Vertical(id="stats-box"):
            yield Static("", id="stats-head")
            yield Static("", id="stats-strip")
            with VerticalScroll(id="stats-scroll"):
                yield Static("", id="stats-body")
            yield Static("", id="stats-hint")
        yield WrapFooter()

    @property
    def session(self):
        return self.app.session

    def check_action(self, action: str, parameters) -> bool | None:
        if action == "tables":
            return self.stats is not None and self.stats.kind == "dynamic"
        return True

    def on_mount(self) -> None:
        self.query_one("#stats-box").border_title = "Huffman statistics"
        self.redraw()
        self.query_one("#stats-scroll").focus()

    def on_resize(self, event) -> None:
        self.call_after_refresh(self.redraw)

    # ---- following the session ------------------------------------------------------

    def follow_session(self) -> None:
        """The app's refresh_all: something changed the project (a key here, f6,
        the table editor on top of this screen)."""
        if self._busy:
            self._edited = True
        elif self.app.screen is self:
            self.redraw(edited=True)
        else:
            self._dirty = True

    def on_screen_resume(self) -> None:
        if self._dirty:
            self._dirty = False
            self.redraw(edited=True)

    def _cursor(self) -> int:
        return self.app.tape.cursor

    def _block(self) -> int:
        bi = self.session.block_index_at(max(self._cursor(), 0))
        return self.bi if bi is None else bi

    # ---- drawing -----------------------------------------------------------------

    def redraw(self, edited: bool = False) -> None:
        if not self.session.build.blocks:
            self.query_one("#stats-body", Static).update(Text("no blocks", style=DIM))
            return
        if self._follow or edited:
            self._follow = True
            self.bi = self._block()
        self.bi = min(self.bi, len(self.session.build.blocks) - 1)
        before = self.stats
        st = block_stats(self.session.build, self.bi)
        self.stats = st
        keys = [a.key for a in st.alphabets]
        if self.tab not in keys:
            self.tab = keys[0] if keys else "litlen"
        if edited:
            self._note_change(before, st)
        elif before is not None and before.index != st.index:
            self.change, self.changed = None, {}
        w = self.query_one("#stats-scroll").size.width
        if w <= 0:
            w = self.app.size.width - 4
        width = max(40, w - 2)          # the scroll bar's columns
        self.query_one("#stats-head", Static).update(self._head(st, width + 2))
        self.query_one("#stats-strip", Static).update(self._strip(st, width))
        self.query_one("#stats-body", Static).update(self._body(st, width))
        self._hint()
        self.refresh_bindings()

    def _note_change(self, before: BlockStats | None, st: BlockStats) -> None:
        what = self._key or "the last edit"
        self._key = ""
        if before is None:
            return
        t = Text()
        t.append(f"{what}: ", style="bold")
        if before.index != st.index:
            t.append(f"now in b{st.index}", style=DIM)
            self.change, self.changed = t, {}
            return
        d = st.cost.actual - before.cost.actual
        t.append(f"b{st.index} {before.cost.actual:,} → {st.cost.actual:,} bits")
        t.append(f" ({d:+,})" if d else " (the same)", style="green" if d < 0 else
                 "yellow" if d > 0 else DIM)
        if before.kind != st.kind:
            t.append(f"; now {st.kind}", style="bold")
            self.change, self.changed = t, {}
            return
        self.changed = {}
        for a in st.alphabets:
            b = before.alphabet(a.key)
            if b is None:
                continue
            for s in range(max(len(a.lengths), len(b.lengths))):
                was = b.lengths[s] if s < len(b.lengths) else 0
                now = a.lengths[s] if s < len(a.lengths) else 0
                if was != now:
                    self.changed.setdefault(a.key, {})[s] = was
        if not self.changed:
            t.append(" · no code changed length", style=DIM)
        mine = self.changed.get(self.tab, {})
        a = st.alphabet(self.tab)
        listed = sorted(mine, key=lambda s: (-(a.row(s).count if a.row(s) else 0), s))
        for s in listed[:5]:
            was, now = mine[s], a.lengths[s] if s < len(a.lengths) else 0
            t.append(" · ", style=DIM)
            t.append(short_name(self.tab, s), style="bold")
            t.append(f" {was or 'none'}→{now or 'none'}",
                     style="green" if now and was and now < was else "yellow")
        if len(listed) > 5:
            t.append(f" · {len(listed) - 5} more", style=DIM)
        for key, syms in self.changed.items():
            if key != self.tab:
                t.append(f" · {len(syms)} in the {CODE_NAMES[key]}", style=DIM)
        self.change = t

    def _head(self, st: BlockStats, width: int) -> Text:
        t = Text()
        for a in st.alphabets:
            t.append(f" {TITLES[a.key]} ", style="black on cyan" if a.key == self.tab else
                     "grey62")
            t.append(" ")
        bfinal = f"b{st.index}.bfinal"
        final = next((r for r in self.session.state.field_list
                      if r["address"] == bfinal), {}).get("value") == 1
        n = len(self.session.build.blocks)
        name = f"b{st.index}" + (f" of {n}" if n > 1 else "")
        room = width - len(t.plain) - 2
        size = _n(st.size, "byte")
        for info in (f" · {st.kind}{', final' if final else ''} · {size}",
                     f" · {st.kind} · {size}", f" {st.kind}", ""):
            if len(name) + len(info) <= room:
                break
        t.append(f"  {name}", style="bold")
        t.append(info, style=DIM)
        if st.index in self.session.build.unread:
            t.append(" · after a final block: no decoder reads it", style="yellow")
        return t

    def _here(self, st: BlockStats) -> set[int]:
        """Symbols the cursor's token uses, in this tab's code."""
        pos = self._cursor()
        out = self.session.build.readback.output
        if pos < 0 or pos >= len(out):
            return set()
        if st.kind == "stored":
            return {out[pos]} if self.tab == "bytes" else set()
        sym = self.app.tape.symbol_at(pos)
        if sym is None:
            return set()
        if self.tab == "litlen" and sym.code_sym is not None:
            return {sym.code_sym}
        if self.tab == "dist" and sym.dist_sym is not None:
            return {sym.dist_sym}
        return set()

    def _strip(self, st: BlockStats, width: int) -> Text:
        """The output around the cursor (literals and copies as the tape
        colours them), then what the last key changed."""
        out = self.session.build.readback.output
        pos = self._cursor()
        t = Text()
        label = f"out {pos:<6}"
        t.append(label, style=DIM)
        room = max(10, width - len(label) - 2)
        lo = max(0, min(pos - room * 2 // 3, len(out) + 1 - room))
        hi = min(len(out), lo + room)
        copies = self._copies(lo, hi)
        if lo > 0:
            t.append("…", style=DIM)
        for p in range(lo, hi):
            v = out[p]
            style = BYTE_STYLES[("copy" if p in copies else "literal", "derived")]
            if p == pos:
                style = "reverse"
            t.append(glyph(v), style=style)
        if pos >= len(out):
            t.append("▏", style="bold yellow")
        elif hi < len(out):
            t.append("…", style=DIM)
        t.append("\n")
        if self.change is not None:
            t.append_text(self.change)
        else:
            t.append("type and the stream changes at the cursor, as on the tape; every "
                     "number below follows", style=DIM)
        return t

    def _copies(self, lo: int, hi: int) -> set[int]:
        out = set()
        for s in self.session.build.readback.symbols:
            if s.kind == "match" and s.out_pos < hi and s.out_pos + (s.length or 0) > lo:
                out.update(range(max(lo, s.out_pos), min(hi, s.out_pos + s.length)))
        return out

    def _body(self, st: BlockStats, width: int):
        """One column, or two from 140 columns: the symbols on the left, the
        cost, the code space, the codes and the byte map on the right."""
        a = st.alphabet(self.tab)
        here = self._here(st) if a is not None else set()
        if width < 140 or a is None:
            t = self._left(st, a, width, here)
            t.append("\n")
            t.append_text(self._right(st, a, width, here))
            return t
        from rich.cells import cell_len
        from rich.table import Table
        probe = Text()
        rows_section(probe, st, a, min(100, width - 60), here, self.changed.get(a.key, {}))
        lw = max(cell_len(line) for line in probe.plain.split("\n"))
        left = self._left(st, a, lw, here)
        rw = width - lw - 3
        grid = Table.grid(padding=(0, 3, 0, 0))
        grid.add_column(width=lw)
        grid.add_column(width=rw)
        grid.add_row(left, self._right(st, a, rw, here))
        return grid

    def _left(self, st: BlockStats, a, width: int, here: set[int]) -> Text:
        t = Text()
        glance(t, st, width)
        if a is None:
            t.append(f"b{st.index} has no Huffman code to show\n", style=DIM)
            return t
        summary_section(t, st, a)
        t.append("\n")
        rows_section(t, st, a, width, here, self.changed.get(a.key, {}))
        return t

    def _right(self, st: BlockStats, a, width: int, here: set[int]) -> Text:
        t = Text()
        cost_section(t, st, width)
        if a is not None and a.key != "bytes" and a.by_length:
            t.append("\n")
            code_section(t, st, a, width, here)
        if a is not None and a.key in ("litlen", "bytes"):
            t.append("\n")
            byte_map(t, a, here)
        return t

    def _hint(self) -> None:
        if self.message is not None:
            self.query_one("#stats-hint", Static).update(self.message)
            return
        app = self.app
        mode = ("finds matches" if app.find_matches else "literals") + \
            (", insert" if app.insert_mode else "")
        t = Text("type: the stream changes at the cursor (", style=DIM)
        t.append(mode, style="white")
        t.append(") · ←→ move · ↑↓ scroll", style=DIM)
        self.query_one("#stats-hint", Static).update(t)

    # ---- keys ---------------------------------------------------------------------

    def on_key(self, event) -> None:
        self.message = None
        if event.key == "f7" and not self.check_action("tables", ()):
            event.stop()                # out of the footer, pressed anyway: say why
            self.action_tables()
            return
        ch = event.character
        if ch is None or not (0x20 <= ord(ch) < 0x7F) or event.key == "tab":
            return
        event.stop()
        event.prevent_default()
        self._key = f"typed {char_word(ord(ch))}"
        self._via_app(lambda: self.app.type_char(ch))

    def _via_app(self, do) -> None:
        """Run an app action that edits, then draw once (the cursor moves
        after the edit). The app's status line is under this screen, so an
        error it gives is said here."""
        self.app._status = ("", False)
        self._busy, self._edited, self._follow = True, False, True
        try:
            do()
        finally:
            self._busy = False
        msg, error = getattr(self.app, "_status", ("", False))
        if error and msg:
            self.message = Text(msg, style="bold red")
        self.redraw(edited=self._edited)
        if not self._edited:
            self._key = ""

    def action_close(self) -> None:
        self.dismiss(None)

    def action_toggle_matching(self) -> None:
        self.app.action_toggle_matching()
        self._hint()

    def action_toggle_insert(self) -> None:
        self.app.action_toggle_insert()
        self._hint()

    def action_next_tab(self) -> None:
        self._turn(1)

    def action_prev_tab(self) -> None:
        self._turn(-1)

    def _turn(self, step: int) -> None:
        if not self.stats or not self.stats.alphabets:
            return
        keys = [a.key for a in self.stats.alphabets]
        i = keys.index(self.tab) if self.tab in keys else 0
        self.tab = keys[(i + step) % len(keys)]
        self.redraw()

    def action_move(self, step: int) -> None:
        self._follow = True
        self.app.tape.move_cursor(step)
        self.redraw()

    def action_backspace(self) -> None:
        self._key = "backspace"
        self._via_app(self.app.action_backspace)

    def action_delete(self) -> None:
        self._key = "delete"
        self._via_app(self.app.action_delete)

    def action_undo(self) -> None:
        self._key = "undo"
        self._via_app(self.app.action_undo)

    def action_redo(self) -> None:
        self._key = "redo"
        self._via_app(self.app.action_redo)

    def action_kind(self) -> None:
        self._key = "f6"
        self.app.action_kind()

    def action_tables(self) -> None:
        st = self.stats
        if st is None or st.kind != "dynamic":
            kind = st.kind if st else "?"
            self.message = Text(f"b{self.bi} is {kind}: its code isn't in its header to edit "
                                "(f6 makes it dynamic)", style="bold red")
            self._hint()
            return
        from .tables import TableEditor
        self._key = "f7"
        self.app.push_screen(TableEditor(self.bi, self.tab if self.tab in ("litlen", "dist",
                                                                           "clc") else "litlen"))
