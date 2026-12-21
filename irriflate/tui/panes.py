"""Left pane (the project's structure) and right pane (the bits under the cursor).

The left pane is ToeKnife's block tree turned toward building: every field is
listed with whether it's hand-set or derived, and choosing one offers to set
it. Problems are listed there too, and choosing one goes to it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.message import Message
from textual.binding import Binding
from textual.widgets import Static, Tree

from ..core.bitreader import bit_string
from ..core.tables import END_OF_BLOCK
from ..core.events import Problem
from .render import show_byte
from ..core.words import nof
from ..project.containers import shown_value

STATE_STYLE = {"set": "yellow", "pinned": "yellow", "derived": "grey62",
               "derived (fill)": "cyan", "derived (solved)": "cyan",
               "derived (spare, not needed)": "grey62", "unbuilt": "magenta"}


def state_style(state: str) -> str:
    """A field state's colour: `from op @85` (a length an anchored op
    makes over the derived one, H5.30) is cyan, as f7's "from ops"."""
    return "cyan" if state.startswith("from op") else STATE_STYLE.get(state, "white")


def _hand_set(session, address: str) -> bool:
    """Whether a problem's field is one f2 / f3 can act on from its row: a
    hand-set field, a container's (T10.1) or a block's (T11.7: b1.hdist,
    b1.hclen opened the bare release prompt instead)."""
    if address in session.project.fields:
        return True
    return any(r["address"] == address and r["state"] == "set"
               for r in session.state.field_list)


def _table_hand_set(session, address: str) -> bool:
    """P14: a table's problem carries the table (b1.dist); f3 on its row
    releases the table's hand-set lengths, when it has any."""
    if not re.fullmatch(r"b\d+\.(litlen|dist|clc)", address or ""):
        return False
    return any(r["address"].startswith(address + "[") and r["state"] == "set"
               for r in session.state.field_list)


@dataclass
class FieldRef:
    address: str
    value: object


@dataclass
class BlockRef:
    index: int


@dataclass
class AddFieldRef:
    """Optional gzip header fields a member doesn't have (T9.11: naming a
    member took typing `gzip[1].name=...` from memory): enter picks one."""
    member: int
    missing: list


@dataclass
class ProblemRef:
    problem: Problem


@dataclass
class ImageFilterRef:
    """The image group's filter row (row None) or a row's own (T10.16:
    enter on them did nothing): enter picks a filter from a list."""
    row: str | None
    about: str


@dataclass
class PatchRef:
    """A raw bit patch's row (T7.6): its words on the right, enter goes to
    its bits on the tape, f3 removes it (release pN). `address` and
    `value` so picked() can hand it to f3 as it does a field."""
    index: int
    text: str
    bit: int | None
    about: str = ""

    @property
    def address(self) -> str:
        return f"p{self.index}"

    @property
    def value(self) -> str:
        return self.text


@dataclass
class ProblemGroupRef:
    """A row standing for several problems alike: enter opens it (Tree's
    own toggle), highlighting it shows the first."""
    problem: Problem


_PLURAL = {"error": "errors", "note": "notes", "odd": "odd"}
_SEVERITY_STYLE = {"error": "red", "odd": "yellow", "note": "grey62"}


def problem_counts(problems) -> tuple[str, str]:
    """'29 errors · 15 odd · 3 notes' and the style of the worst of them;
    ('', '') for none. A note isn't a fault, so it isn't red."""
    n = {k: sum(1 for p in problems if p.severity == k) for k in ("error", "odd", "note")}
    parts = [f"{c} {_PLURAL[k] if c != 1 else k}" for k, c in n.items() if c]
    worst = next((k for k in ("error", "odd", "note") if n[k]), None)
    return " · ".join(parts), _SEVERITY_STYLE.get(worst, "")


@dataclass
class PreviewRef:
    pass


@dataclass
class ChunkRef:
    offset: int                 # file offset where the chunk starts


@dataclass
class NoteRef:
    """A row that is neither a field nor a problem (read-back, zlib, the
    divergence): what the right pane says about it, and a stream bit that
    enter goes to. T6.4: such rows left the last field's text up."""
    text: str
    bit: int | None = None


def table_use(bb, name: str) -> tuple[list[int], list[int]]:
    """A built block's literal/length or distance table: (the symbols with a
    code that its tokens use, the ones with a code they never use)."""
    lengths = bb.litlen if name == "litlen" else bb.dist
    counts = bb.litlen_counts if name == "litlen" else bb.dist_counts
    used, unused = [], []
    for s, n in enumerate(lengths):
        if n:
            (used if s < len(counts) and counts[s] else unused).append(s)
    return used, unused


def _symbol_words(name: str, s: int) -> str:
    if name == "dist":
        return f"distance code {s}"
    return show_byte(s) if s < 256 else "end-of-block" if s == 256 else f"length code {s}"


def table_about(bi: int, name: str, label: str, n_codes: int, n_set: int,
                used: list[int], unused: list[int]) -> str:
    """The right pane for a table's row in the left pane (T11.1)."""
    what = "literal/length" if name == "litlen" else "distance"
    how = ("all hand-set" if n_set >= n_codes else "derived" if not n_set
           else f"{n_set} hand-set")
    text = f"{label}\nb{bi}'s {what} table: {nof(n_codes, 'symbol')} with a code ({how}). "
    if not used:
        text += f"No token in b{bi} uses any of them."
    elif not unused:
        text += f"b{bi}'s tokens use every one."
    else:
        named = (" (" + " and ".join(_symbol_words(name, s) for s in used) + ")"
                 if len(used) <= 3 else "")
        text += f"b{bi}'s tokens use {len(used)} of them{named}."
    if unused:
        text += (f" The other {len(unused)} are codes no token here uses: an encoder gives "
                 "codes only to what it codes (zopfli's padding and a few precomputed tables "
                 "aside), so they're room to hide bits in: which symbols have a code, and "
                 "how long it is.")
    return text + "\n\nf7 shows each code's count (0: unused); → lists them here"


def patch_about(m) -> str:
    """A patch's row explained (T7.6: the right pane repeated the row)."""
    t = f"patch p{m.index}: {m.text}\n\n"
    if not m.applied:
        t += ("Not applied: its field isn't in the stream (or the bit is past its "
              "end). The problems say which.\n\n")
    else:
        t += f"It {m.effect.get('does', '')}.\n\n"
        eff = m.effect.get("text", "")
        if eff and eff != m.effect.get("does"):
            if eff.startswith(m.effect.get("does", "\0")):
                eff = eff[len(m.effect["does"]):].lstrip("; ")
            t += eff[0].upper() + eff[1:] + ".\n\n"
    t += ("A patch is a raw bit edit, applied after everything else is built, and "
          "it moves with its field when you edit. Bits are in stream order, first "
          "written first.\n\nenter: go to its bits on the tape\nf3: remove this patch "
          "(release " + f"p{m.index})\nctrl+k \"remove all patches\": all of them")
    return t


def divergence_text(div: dict, patches=()) -> str:
    """The divergence in words: where the read-back parts from the build.
    T7.4: when a patch did it, it says which (it said "the problems say
    why" with no problem about the patch)."""
    def item(d: dict) -> str:
        a, b = d["bits"]
        where = f"bit {a}" if b - a == 1 else f"bits {a}..{b - 1}"
        return f"{d['meaning']} ({d['label']}, {where})"
    t = f"diverges at bit {div['bit']}\n\n"
    built = div.get("built")
    read = div.get("read")
    why = div["why"].replace(" (end)", ", the end of a final block")
    if built and read is None:
        t += f"You built {item(built)} here, and a decoder never reads it: {why}."
    elif built is None:
        t += f"A decoder reads {item(read)} here, past everything you built."
    else:
        t += f"You built {item(built)} here; a decoder reads {item(read)}: {why}."
    cause = next((m for m in patches if m.applied and m.effect.get("diverge") == div["bit"]),
                 None)
    if cause is not None:
        t += (f"\n\nPatch p{cause.index} ({cause.text}) did it: {cause.effect['does']}. "
              f"{cause.effect['text'][0].upper()}{cause.effect['text'][1:]}.")
        t += ("\n\nWhere a decoder reads something else, the tape shows what it makes "
              "of the bits, in magenta.\n\nenter: go there")
    else:
        t += ("\n\nFrom here on the tape shows what a decoder makes of the bits, not "
              "what you built: the problems say why.\n\nenter: go there")
    return t


def _bytes_of(r: dict) -> bytes | None:
    """A bytes field's value (fields() gives it in hex), or None."""
    v = r["value"]
    if isinstance(v, str) and "bytes" in r and re.fullmatch(r"(?:[0-9a-f]{2})+", v):
        return bytes.fromhex(v)
    return None


_TABLE_OF = {"literal/length": "litlen", "distance": "dist", "code-length code": "clc"}


def fill_hint(session, prob) -> str:
    """Under a table the decoder found over or short of its code space,
    when hand-set lengths in keep mode did it: fill mode is the way out
    (H5.10: set from the left pane, the problem said nothing of it)."""
    m = re.match(r"^(literal/length|distance|code-length code) table is "
                 r"(?:oversubscribed|incomplete)", prob.message)
    if not m or prob.bit is None:
        return ""
    b = session.build
    # The table is checked as soon as its lengths are read: the bit before
    # is the header's last, in the block that has the table.
    bi = next((int(x.group(1)) for it in b.items if it.start <= prob.bit - 1 < it.end
               for x in [re.match(r"^b(\d+)\.", it.label)] if x), None)
    if bi is None or bi >= len(b.blocks):
        return ""
    from ..project.edit import table_fit_note
    note = table_fit_note(session.project, b.blocks[bi], bi, _TABLE_OF[m.group(1)])
    if not note:
        return ""
    why = note.split("): ", 1)[1]          # the problem above says how far off it is
    return why[0].upper() + why[1:]


def prompt_value(r: dict, project) -> str:
    """A field's value as `set` takes it back: bytes as "text" or hex (the
    hex fields() gives was "expected a number"), a name without its NUL."""
    data = _bytes_of(r)
    if data is None:
        return shown_value(r["address"], r["value"])     # a CRC in hex (H5.4)
    own = project.fields.get(r["address"])
    if own is not None and isinstance(own.value, bytes):
        data = own.value
    elif r["address"].endswith((".name", ".comment")) and data.endswith(b"\0"):
        data = data[:-1]
    from ..project.edit import bytes_text
    return bytes_text(data)


def _field_label(r: dict, short: str | None = None) -> Text:
    t = Text()
    name = short or r["address"]
    value = shown_value(r["address"], r["value"])
    data = _bytes_of(r)
    if data is not None and sum(0x20 <= c < 0x7F for c in data) >= 0.75 * len(data):
        from ..disasm import quote
        value = quote(data)                       # "hello.txt\x00", not 68656c6c...
    # T9.6: a file.truncate clips it. Said on the row, which has 35 columns:
    # before the end of a long value, and for a number before the state
    # (the right pane has both).
    cut = ""
    if r.get("cut"):
        have, whole = r["cut"]
        cut = "cut off" if not have else f"cut {have}/{whole} B"
    state = r["state"]
    # The state matters more than the end of a long value: keep it on the row.
    room = 32 - len(name) - len(state) - (len(cut) + 2 if cut else 0)
    if cut and len(value) > room and (data is None or room < 8):
        state, room = "", room + len(state) + 2
    room = max(8, room)
    if len(value) > room:
        value = value[:room - 1] + "…"
    t.append(f"{name} ", style="white")
    t.append(value, style="bold white")
    if state:
        t.append(f"  {state}", style=state_style(state))
    if r.get("derived") is not None and r["derived"] != r["value"]:
        t.append(f" (derived {r['derived']})", style="magenta")
    if cut:
        t.append(f"  {cut}", style="yellow")
    return t


def field_value_text(r: dict) -> str:
    """A field's value for the right pane: a mostly printable bytes field as
    text, as the left pane shows it (T9.6: a name was 6f7a796d616e...)."""
    data = _bytes_of(r)
    if data is not None and data and sum(0x20 <= c < 0x7F for c in data) >= 0.75 * len(data):
        from ..disasm import quote
        return quote(data)
    return shown_value(r["address"], r["value"])


_BLOCK_ROW = re.compile(r"^b(\d+)\.")


def row_at(state, address: str) -> dict | None:
    """The field row with this address (the first, as a scan finds it),
    from an index made once a state (E4.7: a scan of 359,013 rows on every
    highlight)."""
    idx = state.__dict__.get("_irr_rows_at")
    if idx is None:
        idx = {}
        for r in state.field_list:
            idx.setdefault(r["address"], r)
        state._irr_rows_at = idx
    return idx.get(address)


def block_bits(b, bi: int) -> tuple[int, int] | None:
    """(first bit, end) of what block bi built, from an index made once a
    build (E4.7)."""
    spans = b.__dict__.get("_irr_block_bits")
    if spans is None:
        spans = {}
        for it in b.items:
            m = _BLOCK_ROW.match(it.label)
            if m:
                k = int(m.group(1))
                old = spans.get(k)
                spans[k] = (old[0] if old else it.start, it.end)
        b._irr_block_bits = spans
    return spans.get(bi)


def block_cut(b, bi: int) -> str | None:
    """Where a file.truncate cut leaves block bi: "off" (the file ends before
    it), "inside", or None (whole, or no cut). T9.8: a block the cut took
    away still said "out 0..562 (563 B)"."""
    if not b.uncut:
        return None
    span = block_bits(b, bi)
    if span is None:
        return None
    kept = 8 * len(b.deflate)
    if span[0] >= kept:
        return "off"
    if span[1] > kept:
        return "inside"
    return None


# What each container field is, from RFC 1952 (gzip), RFC 1950 (zlib) and
# the PNG spec (H5.17: "gzip.os 5 set" said nothing of what 5 is, and f8,
# which says what the RFC says, walks only a block's header).
_FIELD_ABOUT = {
    "gzip.id1": "ID1, the first magic byte: 0x1f (with ID2 0x8b, a gzip member starts so)",
    "gzip.id2": "ID2, the second magic byte: 0x8b (after ID1 0x1f)",
    "gzip.cm": "CM, the compression method: 8 is deflate, the only one there is",
    "gzip.flg": "FLG, what follows the header: 0x01 FTEXT (probably text), 0x02 FHCRC (a "
                "header CRC-16), 0x04 FEXTRA, 0x08 FNAME, 0x10 FCOMMENT; 0xe0 must be 0",
    "gzip.mtime": "MTIME, the original file's modification time in Unix seconds (0: none)",
    "gzip.xfl": "XFL, extra flags: 2 the compressor's slowest, best setting, 4 its fastest",
    "gzip.os": "OS, the system it was made on: 0 FAT, 1 Amiga, 2 VMS, 3 Unix, 4 VM/CMS, "
               "5 Atari TOS, 6 HPFS, 7 Macintosh, 8 Z-System, 9 CP/M, 10 TOPS-20, 11 NTFS, "
               "12 QDOS, 13 Acorn RISCOS, 255 unknown",
    "gzip.xlen": "XLEN, the extra field's length in bytes (FEXTRA)",
    "gzip.extra": "the extra field (FEXTRA): subfields, each SI1 SI2, a 2-byte length, data",
    "gzip.name": "FNAME, the original file name, NUL-terminated (ISO 8859-1)",
    "gzip.comment": "FCOMMENT, a comment, NUL-terminated (ISO 8859-1)",
    "gzip.hcrc": "the header's CRC-16 (FHCRC): the low two bytes of the CRC-32 of the "
                 "header before it",
    "trailer.crc": "CRC32, the CRC-32 of the uncompressed data (gzip -d checks it)",
    "trailer.isize": "ISIZE, the uncompressed size mod 2^32 (gzip -d checks it)",
    "zlib.cmf": "CMF: CM in its low 4 bits (8 is deflate), CINFO in the high 4 (the "
                "window, 2^(CINFO+8) bytes: 7 is 32K)",
    "zlib.flg": "FLG: FCHECK in its low 5 bits (CMF*256+FLG a multiple of 31), FDICT 0x20 "
                "(a preset dictionary, DICTID follows), FLEVEL in the high 2 (how hard the "
                "compressor tried, information only)",
    "zlib.dictid": "DICTID, the Adler-32 of the preset dictionary (FDICT)",
    "trailer.adler": "ADLER32, the Adler-32 of the uncompressed data (zlib checks it)",
    "png.signature": "the PNG signature: 89 50 4e 47 0d 0a 1a 0a",
    "png.ihdr.width": "the image's width in pixels",
    "png.ihdr.height": "the image's height in pixels",
    "png.ihdr.depth": "bit depth: bits a sample (a palette index): 1, 2, 4, 8 or 16, as the "
                      "color type allows",
    "png.ihdr.color": "color type: 0 grey, 2 RGB, 3 palette, 4 grey and alpha, 6 RGBA",
    "png.ihdr.compression": "compression method: 0, zlib's deflate, the only one",
    "png.ihdr.filter": "filter method: 0, the five filter types, the only one",
    "png.ihdr.interlace": "interlace method: 0 none, 1 Adam7",
    "png.idat.split": "where the zlib stream is split into IDAT chunks (offsets in it)",
    "png.idat.size": "the most bytes of the zlib stream one IDAT holds",
    "png.idat.tail": "bytes after the zlib stream, in the last IDAT",
    "length": "the chunk's length: its data's bytes (not its type or CRC)",
    "crc": "the chunk's CRC-32, of its type and data (libpng checks it)",
    "file.head": "the bytes before the stream: the file it sits in",
    "file.tail": "bytes after everything built",
    "file.truncate": "the file ends after this many bytes, whatever was built after them",
}


def field_about(address: str) -> str:
    """What a container field is, in a line, or ""."""
    a = re.sub(r"^(gzip|trailer)\[\d+\]\.", r"\1.", address)
    if a in _FIELD_ABOUT:
        return _FIELD_ABOUT[a]
    m = re.match(r"^png\.(?:\w+|(?:idat|chunk)\[\d+\])\.(length|crc)$", a)
    return _FIELD_ABOUT[m.group(1)] if m else ""


def byte_span(a: int, b: int) -> str:
    """File bytes a..b inclusive, one byte said as one: 'file byte 0'."""
    return f"file byte {a}" if a == b else f"file bytes {a}..{b}"


def bit_span(a: int, b: int) -> str:
    """Stream bits [a, b) as the rest of the screen writes ranges: inclusive.
    "deflate": they count from the stream's first bit, not the file's (H5.19:
    in a .gz, "bit 67" is file byte 18)."""
    n = b - a
    if n <= 0:
        return f"deflate bit {a}  (no bits)"
    return f"deflate bit {a}  (1 bit)" if n == 1 else f"deflate bits {a}..{b - 1}  ({n} bits)"


class FieldTree(Tree):
    """The left pane's tree. One click on a field only selects it (the right
    pane says what it is); enter or a double click edits it. Everything else
    acts on one click, as before: a block, a problem, a chunk. tab and
    shift+tab go to the next / previous problem row, as they go to the next
    problem on the tape (T6.7: they moved focus to the tape, silently)."""

    BINDINGS = [
        Binding("tab", "problem_row(1)", "next problem", show=False, priority=True),
        Binding("shift+tab", "problem_row(-1)", "previous problem", show=False,
                priority=True),
        # T7.12: → and ← scrolled the pane a column sideways (the tree's
        # lines went, the rows shifted). As in a file tree: → opens a row
        # (or steps into it), ← closes it (or goes up to its parent).
        Binding("right", "open_row", "open", show=False),
        Binding("left", "close_row", "close", show=False),
    ]

    def action_open_row(self) -> None:
        node = self.cursor_node
        if node is not None and getattr(node, "_irr_fill", None) is not None \
                and isinstance(self.parent, StructurePane):
            self.parent.fill(node)                  # a closed block's rows (E4.7)
        if node is None or not node.children:
            return
        if not node.is_expanded:
            node.expand()
        else:
            self.move_cursor(node.children[0])

    def action_close_row(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if node.children and node.is_expanded:
            node.collapse()
        elif node.parent is not None and node.parent is not self.root:
            self.move_cursor(node.parent)

    def action_problem_row(self, step: int) -> None:
        lines = []
        line = 0
        while (node := self.get_node_at_line(line)) is not None:
            if isinstance(node.data, (ProblemRef, ProblemGroupRef)):
                lines.append(line)
            line += 1
        if not lines:
            self.app.update_status("no problems")
            return
        here = self.cursor_line
        later = [x for x in lines if x > here] if step > 0 else \
            [x for x in reversed(lines) if x < here]
        self.move_cursor_to_line(later[0] if later else lines[0 if step > 0 else -1])

    async def _on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        if "line" in meta and not meta.get("toggle", False) and event.chain < 2:
            node = self.get_node_at_line(meta["line"])
            if node is not None and isinstance(node.data, FieldRef):
                event.prevent_default()           # Tree's own click selects (edits)
                self.cursor_line = meta["line"]


class StructurePane(VerticalScroll):
    class FieldChosen(Message):
        def __init__(self, address: str, value) -> None:
            super().__init__()
            self.address, self.value = address, value

    class BlockChosen(Message):
        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    class ChunkChosen(Message):
        def __init__(self, offset: int) -> None:
            super().__init__()
            self.offset = offset

    class ProblemChosen(Message):
        def __init__(self, problem: Problem) -> None:
            super().__init__()
            self.problem = problem

    class FieldHighlighted(Message):
        def __init__(self, address: str) -> None:
            super().__init__()
            self.address = address

    class ProblemHighlighted(Message):
        def __init__(self, problem: Problem) -> None:
            super().__init__()
            self.problem = problem

    class BlockHighlighted(Message):
        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    class NoteHighlighted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class ImageFilterChosen(Message):
        def __init__(self, row: str | None) -> None:
            super().__init__()
            self.row = row

    class NoteChosen(Message):
        def __init__(self, bit: int) -> None:
            super().__init__()
            self.bit = bit

    class AddFieldChosen(Message):
        def __init__(self, member: int, missing: list) -> None:
            super().__init__()
            self.member, self.missing = member, missing

    def __init__(self, session, **kw):
        super().__init__(**kw)
        self.session = session
        self._open: set[str] = {"file", "container", "chunks", "image", "b0", "patches",
                                "problems"}
        self._block_nodes: dict[int, object] = {}
        self._showing: int | None = None
        # The session state the tree was last built from: building it again
        # for the same state (the app's first refresh, closing f7 or ctrl+u
        # with nothing changed) changes nothing (E4.7).
        self._built = None

    def compose(self) -> ComposeResult:
        tree: Tree = FieldTree("project")
        tree.show_root = False
        tree.guide_depth = 2
        yield tree

    def on_mount(self) -> None:
        self.rebuild()

    def on_resize(self, event) -> None:
        # The tree scrolls to the tape's block before its first layout (and
        # while folded, H2.1), when it has no height: it opened scrolled down,
        # the file's rows off the top (H2.9). With a size, the least scroll
        # that shows the block.
        self.call_after_refresh(self._scroll_to_cursor)

    def _scroll_to_cursor(self) -> None:
        tree = self.query_one(Tree)
        line, h = tree.cursor_line, tree.scrollable_content_region.height
        if line >= 0 and h > 0:
            tree.scroll_to(y=max(0, line - h + 1), animate=False)

    def _node(self, parent, label, key: str, data=None):
        node = parent.add(label, data=data, expand=key in self._open)
        node._irr_key = key
        return node

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        key = getattr(event.node, "_irr_key", None)
        if key:
            self._open.add(key)
        self.fill(event.node)

    def fill(self, node) -> None:
        """A block's rows, made the first time it's opened (E4.7: 1,000
        blocks were 359,013 rows, three minutes before the first screen)."""
        todo = getattr(node, "_irr_fill", None)
        if todo is not None:
            node._irr_fill = None
            self._fill_block(node, *todo)

    def fill_all(self) -> None:
        """Every closed block's rows, as if each had been opened (a tree's
        expand_all() opens them a message later, too late for a caller that
        walks the nodes straight after)."""
        for node in list(self._block_nodes.values()):
            self.fill(node)

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        key = getattr(event.node, "_irr_key", None)
        if key:
            self._open.discard(key)

    def _in_pane(self) -> bool:
        """You're working in the pane (its screen's focus; a prompt over it
        doesn't count as leaving)."""
        try:
            tree = self.query_one(Tree)
        except Exception:
            return False
        return tree.screen.focused is tree

    @staticmethod
    def _identity(node) -> tuple:
        d = node.data
        if isinstance(d, FieldRef):
            return ("field", d.address)
        if isinstance(d, BlockRef):
            return ("block", d.index)
        if isinstance(d, PatchRef):
            return ("patch", d.index)
        key = getattr(node, "_irr_key", None)
        if key:
            return ("key", key)
        return ("label", node.label.plain if hasattr(node.label, "plain") else str(node.label))

    def _find(self, ident: tuple):
        todo = list(self.query_one(Tree).root.children)
        while todo:
            node = todo.pop(0)
            if self._identity(node) == ident:
                return node
            todo[:0] = list(node.children)
        return None

    def rebuild(self) -> None:
        try:
            tree = self.query_one(Tree)
        except Exception:
            return
        if self._built is self.session.state:
            return
        self._built = self.session.state
        # T10.15: an edit made from the pane (enter on width, then height ...)
        # leaves its highlight where it was, not on the tape's block.
        keep = None
        if self._in_pane() and tree.cursor_node is not None:
            keep = (self._identity(tree.cursor_node), tree.cursor_line)
        self._rebuild(tree)
        if keep is not None:
            tree.get_node_at_line(0)
            node = self._find(keep[0])
            if node is not None:
                tree.move_cursor(node)
            else:
                tree.cursor_line = min(keep[1], max(0, tree.last_line))

    def _rebuild(self, tree) -> None:
        tree.clear()
        self._block_nodes.clear()
        self._showing = None
        s = self.session
        st = s.state
        b = st.build
        root = tree.root

        f = self._node(root, "file", "file")
        head = st.project.fields.get("file.head")
        if head is None:
            f.add_leaf(f"{st.project.container}, {nof(len(b.data), 'byte')}")
        else:
            # T11.4: a stream opened inside another file (a PDF, a zip).
            from ..project.containers import outer_kind
            outer = outer_kind(head.value)
            short = outer.removeprefix("a ") if outer.startswith("a ") else "the file"
            f.add_leaf(f"{st.project.container} in {outer}, {nof(len(b.data), 'byte')}")
            def ref(address: str) -> FieldRef:
                r = row_at(st, address)
                return FieldRef(address, prompt_value(r, st.project) if r else None)
            # 35 columns: "file.head 63 B: the PDF before it"
            f.add_leaf(Text(f"file.head {len(head.value)} B: the {short} before it",
                            style="yellow"), data=ref("file.head"))
            tail = st.project.fields.get("file.tail")
            if tail is not None:
                f.add_leaf(Text(f"file.tail {len(tail.value)} B: the {short} after it",
                                style="yellow"), data=ref("file.tail"))
        tail = st.project.fields.get("file.tail")
        if tail is not None and tail.value and head is None \
                and st.project.container == "gzip":
            # E2.8: 2b's tail held a whole gzip member (python's gzip module
            # read it) and nothing on screen said so but a row of hex.
            from ..decoders import tail_parts, tail_words
            zeros, more, out, rest = tail_parts(tail.value)
            bits = ([f"{zeros} zeros"] if zeros else []) \
                + ([nof(more, "member") if more > 1 else "a member"] if more else []) \
                + ([f"{len(rest)} B more"] if rest and (zeros or more) else [])
            words, _ = tail_words(tail.value)
            about = (f"file.tail: {nof(len(tail.value), 'byte')} after the last member, "
                     f"which the read-back doesn't read: {words}.\n\nSome decoders read on "
                     "into them (a gzip member there is one more member to them), some stop, "
                     "some refuse the file: ctrl+d shows which. f2 on file.tail (container "
                     "fields) changes them, f3 takes them off.")
            # 35 columns: "file.tail 73 B: 8 zeros, a member"
            f.add_leaf(Text(f"file.tail {len(tail.value)} B"
                            + (": " + ", ".join(bits) if bits else ": not a member"),
                            style="yellow"), data=NoteRef(about))
        cut = st.project.fields.get("file.truncate")
        if cut is not None:
            # T9.3: on a cut-off download nothing "comes back"; say what T does.
            gone = len(b.uncut) - len(b.data)
            in_stream = b.readback.status == "truncated"
            about = (f"cut at {cut.value} bytes (file.truncate)\n\nThe file ends after byte "
                     f"{cut.value - 1}: the {nof(gone, 'byte')} built after it aren't in it"
                     + (", and a decoder runs out of bits in the stream" if in_stream else "")
                     + ".\n\nctrl+f T: no cut (they go back in)"
                     + (", or end the stream where it stops: a whole file of what's left "
                        "(also ctrl+k \"end the output here\" at the end of the tape)"
                        if in_stream else ""))
            f.add_leaf(Text(f"cut at {cut.value} bytes (file.truncate): {nof(gone, 'byte')} "
                            "left off; ^f T: no cut" + (" or end the stream there"
                                                         if in_stream else ""),
                            style="yellow"), data=NoteRef(about))
        pieces = len(b.segments)
        f.add_leaf(f"deflate at byte {b.deflate_offset}, {nof(len(b.deflate), 'byte')}"
                   + (f" in {pieces} pieces" if pieces > 1 else "")
                   + (" (cut off)" if b.uncut and not b.deflate else ""))
        rb = b.readback
        about = (f"read-back: {'ok' if rb.ok else rb.status}, {nof(len(rb.output), 'byte')} "
                 "out\n\nirriflate's own decoder, reading the stream as a decoder "
                 "would: the tape is what it made. "
                 + ("It read to the end of the final block." if rb.ok else
                    f"It stopped at bit {rb.bit_end}: {rb.error}.\n\nenter: go there"))
        f.add_leaf(Text(f"read-back: {'ok' if rb.ok else rb.status}, "
                        f"{nof(len(rb.output), 'byte')} out",
                        style="green" if rb.ok else "red"),
                   data=NoteRef(about, None if rb.ok else rb.bit_end))
        z = st.zlib
        about = ("zlib: " + ("ok" if z["ok"] else z["error"]) + "\n\nReal zlib's verdict "
                 "on the built file" + (": it accepts it." if z["ok"] else
                                         ": it stops with this.")
                 + " ctrl+d runs every decoder on this machine.")
        f.add_leaf(Text("zlib: ok" if z["ok"] else f"zlib: {z['error']}",
                        style="green" if z["ok"] else "red"), data=NoteRef(about))
        dv = st.project.fields.get("file.dictionary")
        if dv is not None:
            from ..project.edit import bytes_text
            import os
            if dv.source:
                # P9: read from a file, which the project names
                from ..disasm import quote
                # the pane is 35 columns: "dictionary: BSD, 1499 bytes"
                label = (f"dictionary: {os.path.basename(dv.source) or dv.source}, "
                         f"{nof(len(dv.value), 'byte')}"
                         if not dv.error else f"dictionary: {dv.error}")
                f.add_leaf(Text(label, style="red" if dv.error else "yellow"),
                           data=FieldRef("file.dictionary", f"file {quote(dv.source.encode())}"))
            else:
                f.add_leaf(Text(f"dictionary: {nof(len(dv.value), 'byte')} (preset)",
                                style="yellow"),
                           data=FieldRef("file.dictionary", bytes_text(dv.value)))
        if st.divergence:
            f.add_leaf(Text(f"diverges at bit {st.divergence['bit']}", style="magenta"),
                       data=NoteRef(divergence_text(st.divergence, b.patches),
                                    st.divergence["bit"]))
        if st.image is not None:
            have, need = len(b.readback.output), st.image.size
            # The pane shows 35 columns: the image and whether its bytes are
            # all there first, the hint last (^e is in the footer too).
            # T10.3: "image 24x24 palette 8-bit, all 600 B" was 36 columns.
            t = Text(f"image {st.image.describe().replace(', Adam7', ' Adam7')}"
                     + (f": {need} B" if have == need else
                        f": {have} of {need} B" if have < need else
                        f": {have} B, {need} needed"),
                     style="green" if have == need else "red")
            t.append("  enter: see it", style="grey62")
            f.add_leaf(t, data=PreviewRef())

        rows = st.field_list
        cont = [r for r in rows if "bytes" in r]
        png = st.project.container == "png"
        if png:
            # A chunk's own fields go under the chunk, below.
            own = re.compile(r"^png\.(ihdr|iend|idat(\[\d+\])?|chunk\[\d+\])\.")
            mine = [r for r in cont if own.match(r["address"]) and
                    not r["address"].startswith("png.idat.s") and
                    r["address"] != "png.idat.tail"]
            cont = [r for r in cont if r not in mine]
        if cont:
            c = self._node(root, "container fields", "container")
            have = {r["address"] for r in cont}
            for r in cont:
                m = re.match(r"^trailer(?:\[(\d+)\])?\.crc$", r["address"])
                if m and st.project.container == "gzip":
                    # Before the member's trailer: the optional header fields
                    # it hasn't got, so they can be found (T9.11).
                    k = int(m.group(1) or 0)
                    pre = "gzip." if not k else f"gzip[{k}]."
                    # P7: and from member 1 on, bytes before its header.
                    missing = [pre + n for n in ("name", "comment", "extra")
                               + (("before",) if k else ()) if pre + n not in have]
                    if missing:
                        c.add_leaf(Text(("+ add: " if not k else f"+ add to member {k}: ")
                                        + ", ".join(a.rsplit(".", 1)[1] for a in missing),
                                        style="grey62"), data=AddFieldRef(k, missing))
                c.add_leaf(_field_label(r),
                           data=FieldRef(r["address"], prompt_value(r, st.project)))

        if st.project.container == "png":
            import os
            from ..project.containers import chunk_stream_len, png_chunks, png_layout
            chunks = png_chunks(b.parts, b.data)
            raws = [c for c in png_layout(st.project.chunks) if c.kind == "raw"]
            ch = self._node(root, f"chunks ({len(chunks)})", "chunks")
            crc_bad = {p.where for p in s.problems if p.where.endswith(".crc")}
            for c in chunks:
                t = Text()
                t.append(c["type"].decode("latin-1"), style="bold white")
                t.append(f" {c['data'][1] - c['data'][0]} B  ", style="white")
                t.append(c["name"].removeprefix("png."), style="grey62")
                if f"{c['name']}.crc" in crc_bad:
                    t.append("  bad crc", style="red")
                node = self._node(ch, t, f"chunk:{c['name']}", ChunkRef(c["start"]))
                node.add_leaf(Text("enter: its bytes (ctrl+f)", style="grey50"),
                              data=ChunkRef(c["start"]))
                m = re.match(r"png\.chunk\[(\d+)\]$", c["name"])
                model = raws[int(m.group(1))] if m and int(m.group(1)) < len(raws) else None
                if model is not None and model.streams:
                    lit = len(model.data)
                    sl = chunk_stream_len(model, st.project.path)
                    files = ", ".join(os.path.basename(p) or p for p, _ln in model.streams)
                    size = f" ({nof(sl, 'byte')})" if sl is not None else ""
                    lead = f"{nof(lit, 'byte')}, then " if lit else ""
                    node.add_leaf(Text(f"{lead}{files}'s stream{size}", style="grey62"),
                                  data=ChunkRef(c["start"]))
                for r in mine:
                    rest = r["address"][len(c["name"]) + 1:]
                    if r["address"].startswith(c["name"] + ".") and "." not in rest \
                            and rest != "data":
                        node.add_leaf(_field_label(r, rest),
                                      data=FieldRef(r["address"], prompt_value(r, st.project)))

        im = st.project.image
        if im is not None:
            whole = str(im.default.value) if im.default else "auto"
            about = (f"image as pixels ({nof(len(im.rows), 'row')})\n\nThe image is rows of "
                     "pixels in the project; the filter bytes and the data the blocks "
                     "compress are derived from them. In the preview (ctrl+e): e sets a "
                     "pixel, f a row's filter. ctrl+k \"image back to text\" stops it.")
            n = self._node(root, f"image as pixels ({nof(len(im.rows), 'row')})", "image",
                           NoteRef(about))
            n.add_leaf(Text(f"filter {whole}  (every row)", style="white"),
                       data=ImageFilterRef(None, (
                           f"filter {whole}, every row's\n\nWhat each scanline is filtered "
                           "with: none, sub, up, average, paeth; best (the smallest sum of "
                           "absolute values), auto (what libpng picks: none for a palette or "
                           "under 8 bits, else best). Rows set apart keep their own.\n\n"
                           "enter: pick another")))
            for k, v in im.filters.items():
                n.add_leaf(Text(f"row {k}: filter {v.value}  set", style="yellow"),
                           data=ImageFilterRef(k, (
                               f"row {k}: filter {v.value}, set apart from the image's "
                               f"({whole})\n\nenter: pick another, or back to the image's")))
            for off, v in sorted(im.bytes.items()):
                n.add_leaf(Text(f"byte {off} = 0x{v.value:02x}  set", style="yellow"))

        # Each block's own rows, found once (E4.7: every block looked through
        # all of them, twice: 1,000 blocks was 700 million comparisons).
        per_block: dict[int, list] = {}
        for r in rows:
            m = _BLOCK_ROW.match(r["address"])
            if m:
                per_block.setdefault(int(m.group(1)), []).append(r)
        for bi, (blk, bb) in enumerate(zip(st.project.blocks, b.blocks)):
            self._add_block(root, bi, blk, bb, per_block.get(bi, []))

        if st.project.patches:
            p = self._node(root, f"patches ({len(st.project.patches)})", "patches", NoteRef(
                f"patches ({len(st.project.patches)})\n\nRaw bit edits, applied after "
                "everything else is built, each anchored to a field (pN counts them from "
                "0). Each one's row says what it does and what a decoder makes of it; "
                "enter goes to its bits on the tape, f3 removes it. ctrl+f then x flips a "
                "bit; ctrl+k \"add a raw bit patch\" inserts or deletes them too, and "
                "\"remove all patches\" takes them all away."))
            for m in b.patches:
                p.add_leaf(Text(f"p{m.index}  {m.text}", style="yellow" if m.applied else "red"),
                           data=PatchRef(m.index, m.text, m.start if m.applied else None,
                                         patch_about(m)))

        probs = s.problems
        _, worst = problem_counts(probs)
        pr = self._node(root, Text(f"problems ({len(probs)})", style=worst or "green"),
                        "problems")
        # Problems that differ only in their numbers are one row, with all of
        # them underneath it. The count leads: the pane cuts a row at 40
        # columns, and "(+28 more)" at the end of one was never seen.
        groups: dict[tuple, list[Problem]] = {}
        for prob in probs:
            key = (prob.severity, re.sub(r"\d+", "#", prob.where or ""),
                   re.sub(r"\d+", "#", prob.message))
            groups.setdefault(key, []).append(prob)
        for i, group in enumerate(groups.values()):
            first = group[0]
            style = _SEVERITY_STYLE.get(first.severity, "grey62")
            if len(group) == 1:
                # What's wrong first: the row is cut at 40 columns, and
                # "error: bit 234: length run of 37 at" left the gist off.
                # Where it is follows (and the right pane has it all).
                where = first.where or (f"bit {first.bit}" if first.bit is not None else "")
                if first.where and first.message.startswith("set to "):
                    # "set to 0x33555f56, but the data says ..." names no field:
                    # the row would be cut before its (where). Lead with it.
                    text = f"{first.severity}: {first.where} {first.message}"
                else:
                    text = f"{first.severity}: {first.message}" + (f"  ({where})" if where
                                                                   else "")
                pr.add_leaf(Text(text, style=style), data=ProblemRef(first))
                continue
            label = Text(f"{len(group)} {_PLURAL.get(first.severity, first.severity)}: ",
                         style=f"bold {style}")
            label.append(first.message, style=style)
            g = self._node(pr, label, f"problems.{i}", ProblemGroupRef(first))
            for prob in group[:200]:
                where = prob.where or (f"bit {prob.bit}" if prob.bit is not None else "")
                g.add_leaf(Text(f"{where}: {prob.message}", style=style),
                           data=ProblemRef(prob))
            if len(group) > 200:
                g.add_leaf(Text(f"... {len(group) - 200} more (tab steps through all "
                                "of them)", style="grey62"))

    def _add_block(self, root, bi, blk, bb, mine) -> None:
        final = any(r["address"] == f"b{bi}.bfinal" and r["value"] == 1 for r in mine)
        size = bb.out_end - bb.out_start
        out = f"out {bb.out_start}..{bb.out_end - 1} ({size} B)" if size else "no output"
        if bi in self.session.build.unread:
            # After a final block: what it would make isn't on the tape (T6.2).
            out = "never read"
        cut = block_cut(self.session.build, bi)
        if cut == "off":                          # T9.8: the file ends before it
            out = "cut off"
        elif cut == "inside":
            out = "cut  " + out
        title = Text(f"b{bi}  {blk.kind}{' final' if final else ''}  {out}", style="bold")
        if bi in self.session.build.unread or cut:
            title.stylize("yellow", len(title.plain) - len(out))
        k = next((i for i, m in enumerate(self.session.project.members, 1) if m.value == bi),
                 None)
        if k is not None:
            title = Text(f"member {k} · ", style="bold #ffc040") + title
        node = self._node(root, title, f"b{bi}", BlockRef(bi))
        self._block_nodes[bi] = node
        # A closed block's rows wait until it's opened (fill): the tree
        # makes and draws every node it has, and a block can have 350.
        node._irr_fill = (bi, blk, bb, mine)
        if node.is_expanded:
            self.fill(node)

    def _fill_block(self, node, bi, blk, bb, mine) -> None:
        for name in ("bfinal", "btype", "hlit", "hdist", "hclen", "pad", "len", "nlen"):
            for r in mine:
                if r["address"] == f"b{bi}.{name}":
                    node.add_leaf(_field_label(r, name), data=FieldRef(
                        r["address"], prompt_value(r, self.session.project)))
        if blk.kind == "dynamic":
            tb = self.session.build.readback.blocks
            rbb = tb[bi] if bi < len(tb) else None
            if rbb is not None and rbb.litlen is not None:
                from ..verdict import table_info
                lines = []
                for name, t in (("litlen", rbb.litlen), ("dist", rbb.dist),
                                ("clc", rbb.codelen)):
                    info = table_info(t)
                    if name == "litlen" and t is not None and t.codes and \
                            END_OF_BLOCK not in t.codes:
                        # E5.4: codes, but none to end the block: zlib stops at
                        # the header, whatever the table's shape ("(ok)" before)
                        lines.append(("litlen has no end-of-block", "yellow"))
                        continue
                    if not info or info["state"] == "complete":
                        continue
                    # RFC 1951 3.2.7 allows a lone 1-bit litlen or distance
                    # code, and no distance codes at all; zlib takes both.
                    if name != "clc" and info["state"] == "incomplete" and \
                            info["codes"] == 1 and info["max_bits"] == 1:
                        lines.append((f"{name} lone 1-bit code (ok)", "cyan"))
                    elif name == "dist" and info["state"] == "empty":
                        lines.append(("dist no codes (ok)", "cyan"))
                    else:
                        lines.append((f"{name} {info['state']}", "yellow"))
                # One short line each, so it fits the pane (35 columns).
                for text, style in lines or [("all complete", "cyan")]:
                    node.add_leaf(Text(f"tables: {text}", style=style))
            clc = [r for r in mine if r["address"].startswith(f"b{bi}.clc[")]
            if clc:
                c = self._node(node, f"code-length code ({len(clc)} sent)", f"b{bi}.clc")
                for r in clc:
                    c.add_leaf(_field_label(r, r["address"].split(".", 1)[1]),
                               data=FieldRef(r["address"], prompt_value(r, self.session.project)))
            ops = [r for r in mine if r["address"].startswith(f"b{bi}.ops[")]
            if ops:
                o = self._node(node, f"length ops ({len(ops)}, "
                               f"{'hand-set' if blk.ops_set else 'derived'})", f"b{bi}.ops")
                for r in ops[:400]:
                    o.add_leaf(_field_label(r, r["address"].split(".", 1)[1]),
                               data=FieldRef(r["address"], prompt_value(r, self.session.project)))
            for name in ("litlen", "dist"):
                ls = [r for r in mine if r["address"].startswith(f"b{bi}.{name}[")]
                if ls:
                    n_set = sum(r["state"] == "set" for r in ls)
                    # A length set to 0 is listed, but it isn't a code.
                    n_codes = sum(1 for r in ls if r["value"])
                    used, unused = table_use(bb, name)
                    # T11.1: codes no token uses are what a covert table is
                    # made of; the row said only "125 codes, 125 set".
                    label = f"{name}: {nof(n_codes, 'code')}, " + (
                        f"{len(unused)} unused" if unused else f"{n_set} set")
                    t = self._node(node, label, f"b{bi}.{name}", NoteRef(
                        table_about(bi, name, label, n_codes, n_set, used, unused)))
                    for r in ls:
                        sym = int(r["address"].split("[")[1][:-1])
                        name_ = f"{sym} {show_byte(sym)}" if sym < 256 else \
                                "256 end" if sym == 256 else f"{sym}"
                        t.add_leaf(_field_label(r, name_), data=FieldRef(
                            r["address"], prompt_value(r, self.session.project)))
        if blk.kind != "stored":
            toks = bb.tokens
            n_lit = sum(len(t.data) for t in toks if t.kind == "literal")
            n_m = sum(1 for t in toks if t.kind == "match")
            n_text = sum(1 for t in toks if t.from_text)
            # Derived or hand-written first: the end of a row is cut at 35
            # columns, and "(hand-written)" was the end.
            how = "derived" if n_text == len(toks) else "hand-written" if not n_text \
                else "partly derived"
            node.add_leaf(Text(f"tokens {how}: {nof(n_lit, 'literal')}, "
                               f"{nof(n_m, 'match', 'matches')}", style="grey62"))

    # ---- what's highlighted ----------------------------------------------------

    def picked_table(self) -> str | None:
        """While the pane has focus: the table ("b1.litlen", "b1.dist",
        "b1.clc", "b1.ops") whose row, or a row under it, is highlighted, so
        f4 and f5 act on it (T12.6)."""
        tree = self.query_one(Tree)
        if not tree.has_focus:
            return None
        node = tree.cursor_node
        while node is not None:
            key = getattr(node, "_irr_key", None)
            if key and re.match(r"^b\d+\.(litlen|dist|clc|ops)$", key):
                return key
            node = node.parent
        return None

    def picked_problem_table(self) -> str | None:
        """While the pane has focus, on a problem's row whose address is a
        table with hand-set lengths: that table, what f3 releases (P14)."""
        tree = self.query_one(Tree)
        node = tree.cursor_node if tree.has_focus else None
        if node is None or not isinstance(node.data, ProblemRef):
            return None
        where = node.data.problem.where
        return where if _table_hand_set(self.session, where) else None

    def picked(self) -> tuple[FieldRef | None, int | None]:
        """While the pane has focus: the highlighted field (if the row is one)
        and the block it's in (a block's row, or anything under it). T6.6:
        f2, f3, f6, f7, ... acted on the tape cursor's field and block
        instead, and an empty block (no output) couldn't be reached at all."""
        tree = self.query_one(Tree)
        if not tree.has_focus:
            return None, None
        node = tree.cursor_node
        field = node.data if node is not None and isinstance(node.data, (FieldRef, PatchRef)) \
            else None
        if node is not None and isinstance(node.data, ProblemRef):
            # A problem at a hand-set field (a CRC that lies): f2 / f3 act on
            # that field, as on its own row (T10.1).
            where = node.data.problem.where
            if where and _hand_set(self.session, where):
                # With its value, as its own row has it (H5.1: f2 here
                # offered "trailer.crc=None", then refused it).
                st = self.session.state
                r = row_at(st, where)
                field = FieldRef(where, prompt_value(r, st.project) if r else "")
        bi = None
        while node is not None:
            if isinstance(node.data, BlockRef):
                bi = node.data.index
                break
            node = node.parent
        if bi is None and field is not None:
            m = re.match(r"^b(\d+)\.", field.address)
            bi = int(m.group(1)) if m else None
        return field, bi

    # ---- following the tape ----------------------------------------------------

    def highlight(self, pos: int) -> None:
        if self._in_pane():
            return                      # T10.15: you're in the pane; it stays put
        bi = self.session.block_index_at(pos)
        if bi is None or bi == self._showing:
            return
        node = self._block_nodes.get(bi)
        if node is None:
            return
        self._showing = bi
        tree = self.query_one(Tree)
        tree.get_node_at_line(0)
        tree.move_cursor(node)

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        # Only while you're in the pane: the tape moves this tree's cursor too.
        if not self.query_one(Tree).has_focus:
            return
        self.explain(event.node)

    def explain(self, node) -> None:
        """Put what the node is in the right pane (via the app)."""
        data = node.data if node is not None else None
        if isinstance(data, FieldRef):
            self.post_message(self.FieldHighlighted(data.address))
        elif isinstance(data, (ProblemRef, ProblemGroupRef)):
            self.post_message(self.ProblemHighlighted(data.problem))
        elif isinstance(data, BlockRef):
            self.post_message(self.BlockHighlighted(data.index))
        elif isinstance(data, NoteRef):
            self.post_message(self.NoteHighlighted(data.text))
        elif isinstance(data, PatchRef):
            self.post_message(self.NoteHighlighted(data.about))
        elif isinstance(data, ImageFilterRef):
            self.post_message(self.NoteHighlighted(data.about))
        elif isinstance(data, AddFieldRef):
            who = "this file" if not data.member else f"member {data.member}"
            words = {"name": "name: the original file's name (FNAME), text",
                     "comment": "comment: a comment (FCOMMENT), text",
                     "extra": "extra: extra field bytes (FEXTRA), hex",
                     "before": "before: bytes before its header, after the member before "
                               "it (zero padding: python's gzip module reads past it, no "
                               "other reader here does), hex"}
            self.post_message(self.NoteHighlighted(
                f"Optional fields {who} hasn't got:\n\n"
                + "\n".join("  " + words[a.rsplit(".", 1)[1]] for a in data.missing)
                + "\n\nenter: pick one and give it a value; FLG gets its bit. A header CRC "
                "(FHCRC) is written when FLG has bit 1 (0x02) set, or gzip.hcrc is set"))
        elif node is not None:
            # Any other row: its own words, so the last field's text (and its
            # "enter sets it") isn't left up beside it (T6.4).
            label = node.label.plain if hasattr(node.label, "plain") else str(node.label)
            self.post_message(self.NoteHighlighted(label))

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        # A group row (ProblemGroupRef) does nothing here: Tree opens or
        # closes it, so enter shows the problems in it.
        data = event.node.data
        if isinstance(data, FieldRef):
            self.post_message(self.FieldChosen(data.address, data.value))
        elif isinstance(data, BlockRef):
            self.post_message(self.BlockChosen(data.index))
        elif isinstance(data, ProblemRef):
            self.post_message(self.ProblemChosen(data.problem))
        elif isinstance(data, ChunkRef):
            self.post_message(self.ChunkChosen(data.offset))
        elif isinstance(data, (NoteRef, PatchRef)) and data.bit is not None:
            self.post_message(self.NoteChosen(data.bit))
        elif isinstance(data, PreviewRef):
            self.app.action_toggle_preview()
        elif isinstance(data, AddFieldRef):
            self.post_message(self.AddFieldChosen(data.member, data.missing))
        elif isinstance(data, ImageFilterRef):
            self.post_message(self.ImageFilterChosen(data.row))


def describe_image_byte(session, pos: int) -> tuple[str, str] | None:
    """PNG: what output byte `pos` is in the image, and a style."""
    lay = session.state.image
    if lay is None:
        return None
    from ..project.image import FILTERS
    line = session.scanline_at(pos)
    if line is None:
        if pos >= lay.size:
            return (f"past the end of the image ({lay.describe()} needs {lay.size} bytes)",
                    "yellow")
        return None
    row = f"row {line.y}" + (f", pass {line.pass_}" if line.pass_ else "")
    w = lay.where(line, pos)
    st = session.state
    img = st.image_out.get(pos)
    made = ""
    if img is not None:
        made = f"\nimage byte {img}" + (", hand-set" if pos in st.image_set else ", derived")
    if w["what"] == "filter":
        v = session.build.readback.output[pos]
        name = FILTERS[v] if v < len(FILTERS) else "no such filter (0-4), readers stop"
        how = next((r.how for r in session.build.image_rows if r.start == img), None) \
            if img is not None else None
        why = {"auto": " (auto: what libpng picks)", "best": " (best: smallest sum)",
               "set": " (set for this row)", "all": " (the image's filter)"}.get(how, "")
        return (f"{row}: filter type {v}, {name}{why}{made}",
                "bold #ffc040" if v < 5 else "bold red")
    if made:
        return (f"{row}: pixel x {w['x']}" + (f", {w['channel']}" if "channel" in w else "")
                + made, "#ffc040")
    if w["what"] == "pixel":
        part = f" {w['channel']}" + (" high byte" if w["high"] else
                                     " low byte" if lay.depth == 16 else "")
        return (f"{row}: pixel x {w['x']},{part}", "#ffc040")
    return (f"{row}: pixels x {w['x']}..{w['x_last']} ({lay.depth}-bit)", "#ffc040")


class BitsPane(VerticalScroll):
    """What the byte under the cursor came from, down to the bits."""

    def __init__(self, session, **kw):
        super().__init__(**kw)
        self.session = session
        self._prefix: Text | None = None

    def compose(self) -> ComposeResult:
        yield Static("", id="bits-body")

    def show(self, pos: int, sym, problem: Problem | None = None) -> None:
        """What output byte `pos` came from. With a problem (tab jumped to
        it), the problem in full comes first."""
        self._prefix = self._problem_words(problem) + Text("\n") if problem is not None else None
        self._show(pos, sym)

    def _show(self, pos: int, sym) -> None:
        s = self.session
        b = s.build
        out = b.readback.output
        t = Text()
        if pos < 0:
            t.append(f"out {pos}\n", style="bold white")
            from ..project.containers import zdict_of
            d = zdict_of(s.project)
            if d and -pos <= len(d):
                v = d[pos]
                t.append(f"{show_byte(v)}  0x{v:02x}  {v:08b}\n", style="bold white")
                t.append(f"byte {len(d) + pos} of the preset dictionary (file.dictionary, "
                         f"{nof(len(d), 'byte')})\n\n", style="grey62")
                t.append("A match reaches back here and copies it, as a decoder given "
                         "the same dictionary would.\n", style="grey62")
            else:
                t.append("before the start of the data\n\n", style="grey62")
                if d:
                    t.append(f"Past the start of the {len(d)}-byte preset dictionary: "
                             "a decoder stops here.\n", style="grey62")
                else:
                    t.append("A match reaches back here. The read-back copies zeros "
                             "(old GNU gzip and busybox do; zlib stops). To give it "
                             "bytes to read instead, set file.dictionary (ctrl+k "
                             "\"dictionary\").\n", style="grey62")
            self._update(t)
            return
        if pos >= len(out):
            bi = s.block_index_at(pos)
            t.append(f"out {pos}\n", style="bold white")
            t.append("end of the output\n\n", style="grey62")
            cut = s.project.fields.get("file.truncate")
            if cut is not None and b.readback.status == "truncated":
                # T9.2 / T9.3: typing here goes after the cut, where the file
                # doesn't have it; say so, and how to end the stream here.
                t.append(f"The file is cut here (file.truncate {cut.value}): a decoder runs "
                         "out of bits. Typed bytes go after the cut, so the file won't have "
                         "them.\n\nctrl+f T: no cut, or end the stream here (a whole file of "
                         "what's left); ctrl+k \"end the output here\" does that too\n",
                         style="yellow")
            elif bi is not None and bi in b.unread:
                t.append(f"typing here appends to b{bi}, which a decoder never reads: "
                         "a block before it is final\n", style="yellow")
            elif bi is not None:
                t.append(f"typing here appends to b{bi}\n", style="grey62")
            self._update(t)
            return
        v = out[pos]
        t.append(f"out {pos}   {show_byte(v)}  0x{v:02x}  {v:08b}\n", style="bold white")
        image = describe_image_byte(s, pos)
        if image:
            t.append(image[0] + "\n", style=image[1])
        if sym is None:
            self._update(t)
            return
        found = s.field_of(sym)
        t.append(f"\n{sym.label()}\n", style="bold")
        if found:
            addr, state = found
            t.append(f"{addr}  ", style="white")
            t.append(f"{state}\n", style=state_style(state))
        else:
            t.append("not what was built: the decoder reads these bits differently\n",
                     style="magenta")
            for line in s.unbuilt_why(sym):
                t.append(line + "\n", style="magenta")
        t.append(bit_span(sym.bit_start, sym.bit_end) + "\n", style="grey62")
        if sym.kind == "match":
            src = sym.out_pos - sym.distance
            t.append(f"out {sym.out_pos}..{sym.out_pos + sym.length - 1}, "
                     f"reads {src}..{src + sym.length - 1}\n", style="grey62")
        t.append("\n")
        for f in sym.fields:
            bits = bit_string(b.deflate, f.start, f.end)
            # H5.20: extra bits are a number sent low bit first; shown as
            # read, 0001011001011 is +6760, not 715. A code reads as shown.
            t.append(f"{f.label}" + ("  (low bit first)" if f.label.endswith("extra")
                                     and f.end - f.start > 1 else "") + "\n", style="cyan")
            t.append(f"  {bits}\n", style="bold yellow")
            # "sym 262 length base 8  code 0000110": the code is the line
            # above, and repeating it wrapped the line at this pane's width.
            detail = f.detail.removesuffix(f"  code {bits}")
            t.append(f"  {detail}\n", style="white")
        if not sym.fields:
            t.append("raw\n", style="cyan")
            t.append(f"  {bit_string(b.deflate, sym.bit_start, sym.bit_end)}\n",
                     style="bold yellow")
        # Where those bits are in the file.
        # (A split IDAT can put a chunk header in the middle of them.)
        own = {b.file_offset(k) for k in range(sym.bit_start // 8,
                                                max(sym.bit_end - 1, sym.bit_start) // 8 + 1)}
        first, last = min(own), max(own)
        lo, hi = max(0, first - 2), min(len(b.data), last + 3)
        t.append(f"\n{byte_span(first, last)}\n", style="cyan")
        bad = s.state.bad_file
        # Where the row starts: its own bytes are bright, those around them
        # dim (H5.19: which 4 of these 8 are 18..21?)
        t.append(f"{lo}: ", style="grey50")
        for i in range(lo, hi):
            mine = i in own
            style = ("bold red reverse" if mine else "red") if i in bad else \
                "bold yellow" if mine else "grey50"
            t.append(f"{b.data[i]:02x}", style=style)
            t.append(" ")
        t.append("\n")
        broken = sorted({cid for i in own for cid in bad.get(i, ())})
        if pos in s.state.bad_output:
            broken = sorted(set(broken) | {c["id"] for c in s.state.constraints
                                           if c["scope"] == "output" and
                                           any(x["offset"] == pos for x in c["bad"])})
        if broken:
            names = {c["id"]: c["short"] for c in s.state.constraints}
            t.append("breaks " + ", ".join(names[c] for c in broken) + "\n", style="bold red")
            t.append("ctrl+f shows the file's bytes\n", style="grey62")
        self._update(t)

    def _problem_words(self, prob: Problem) -> Text:
        """A problem in full, and the way out when it's a table hand-set
        lengths broke in keep mode (H5.10; tab and the left pane alike)."""
        t = problem_text(prob)
        fit = fill_hint(self.session, prob)
        if fit:
            t.append(fit + "\n", style="grey62")
        return t

    def show_problem(self, prob: Problem, then: Text | None = None) -> None:
        """A problem in full (the left pane and the status line cut it off),
        then what the cursor is on, if given. A hand-set value that lies about
        the data says how to give it back to the data (T10.1)."""
        t = self._problem_words(prob)
        if prob.where and _hand_set(self.session, prob.where):
            t.append(f"f3 on this row releases {prob.where}: derived, it's right again "
                     "(f3 on the tape asks which field)\n" if "but the data says" in prob.message
                     else f"f3 on this row releases {prob.where} (derived again), f2 sets "
                     "it\n", style="grey62")
        elif _table_hand_set(self.session, prob.where):
            t.append(f"f3 on this row releases {prob.where}: its hand-set lengths go back "
                     "to derived (f7 edits the table)\n", style="grey62")
        self._update(t + (Text("\n") + then if then else Text()))

    def show_note(self, text: str) -> None:
        """A left-pane row that isn't a field: what it is."""
        head, _, rest = text.partition("\n")
        t = Text()
        t.append(head + "\n", style="bold white")
        if rest:
            t.append(rest + "\n", style="grey70")
        self._update(t)

    def explain_block(self, bi: int) -> None:
        """A block's row in the left pane: what it is, where, and the keys
        that act on it from there."""
        s = self.session
        b = s.build
        blk = s.project.blocks[bi]
        bb = b.blocks[bi]
        flush = s.project.flush_of(bi)
        final = (row_at(s.state, f"b{bi}.bfinal") or {}).get("value") == 1
        t = Text()
        t.append(f"b{bi}  {blk.kind}{'  final' if final else ''}\n", style="bold white")
        span = block_bits(b, bi)
        if span is not None:
            t.append(bit_span(*span) + "\n", style="grey62")
        if blk.kind != "stored" and bi not in b.unread:
            # P4: where its data starts in a byte, and what moves it.
            from ..project.edit import data_start, phase_words
            start = data_start(b, bi)
            if start is not None:
                t.append(f"data starts at bit {start}, {phase_words(start)}"
                         + (" (ctrl+k \"align\" moves it)" if blk.kind == "dynamic" else "")
                         + "\n", style="grey62")
        size = bb.out_end - bb.out_start
        cut = block_cut(b, bi)
        if cut:
            at = s.project.fields["file.truncate"].value
            t.append((f"cut off: the file ends after byte {at - 1} (file.truncate), before "
                      "this block, so no decoder sees it" if cut == "off" else
                      f"cut: the file ends after byte {at - 1} (file.truncate), inside this "
                      f"block; a decoder runs out of bits at bit {b.readback.bit_end}")
                     + ". ctrl+f T: no cut\n", style="yellow")
        if bi in b.unread:
            t.append("never read: a block before it is final, so a decoder stops before "
                     "it gets here\n", style="yellow")
        elif size:
            t.append(f"out {bb.out_start}..{bb.out_end - 1} ({nof(size, 'byte')})\n",
                     style="grey62")
        elif flush is not None:
            t.append(f"no output: message {flush}'s sync flush, which the session derives: "
                     "an empty stored block (00 00 ff ff after its 3 header bits) with no "
                     "line of its own to set; a raw bit patch (ctrl+k) changes its bits\n",
                     style="grey62")
        else:
            # T11.2: an empty dynamic block was explained with a stored one.
            bits = span[1] - span[0] if span else 0
            t.append({"stored": "no output: an empty stored block, what a sync flush "
                                "writes (00 00 ff ff after its 3 header bits)",
                      "fixed": f"no output: an empty fixed block, {nof(bits, 'bit')} (its "
                               "header and an end-of-block code): what zlib's partial flush "
                               "writes, and zopfli between blocks",
                      "dynamic": f"no output: an empty dynamic block, {nof(bits, 'bit')} of "
                                 "header and tables for nothing. No encoder writes one: a "
                                 "table that codes no data is a place to hide bits in (a "
                                 "covert-channel tell)"}.get(blk.kind, "no output")
                     + "\n", style="grey62")
        # A session's sync flush takes no f6; in a session merge joins
        # messages (the fuzz finds after P15, H5.25).
        session = s.project.container == "session"
        nxt = "; ctrl+k \"merge\" joins " + (
            "it to the next one" if not session else "this message to the next one"
            if bi // 2 + 1 < len(s.project.messages) else "")
        keys = "f8 walks its header" if flush is not None else \
            "f6 changes its type, " + ("f7 its tables, " if blk.kind == "dynamic" else "") \
            + "f8 walks its header" + (nxt if not nxt.endswith("joins ") else "")
        t.append(f"\nenter: go to its first byte\nhere in the pane: {keys}\n"
                 "esc: back to the tape\n", style="grey50")
        self._update(t)

    def explain_field(self, address: str) -> None:
        """A field from the left pane: its value, state, bits, what it does."""
        s = self.session
        row = row_at(s.state, address)
        t = Text()
        t.append(f"{address}\n", style="bold white")
        if address == "file.dictionary":
            from ..project.containers import zdict_of
            d = zdict_of(s.project) or b""
            dv = s.project.fields.get("file.dictionary")
            src = f", read from {dv.source}" if dv is not None and dv.source else ""
            t.append(f"{nof(len(d), 'byte')}, set{src}\n\n", style="yellow")
            if dv is not None and dv.error:
                t.append(f"{dv.error}\n\n", style="red")
            t.append("A preset dictionary: the bytes a decoder has before the start of "
                     "the data, so a match can reach back into it. Not in the file: a zlib "
                     "header says there is one (FDICT) and gives its Adler-32 (DICTID); "
                     "raw DEFLATE leaves it to the decoder; gzip has no way to say it.\n",
                     style="grey70")
            t.append("\nenter or a double click sets it\nesc: back to the tape\n",
                     style="grey50")
            self._update(t)
            return
        if row is None:
            t.append("not in the build\n", style="grey62")
            self._update(t)
            return
        t.append(f"{field_value_text(row)}  ", style="bold white")
        t.append(f"{row['state']}\n", style=state_style(row["state"]))
        about = field_about(address)
        if about:
            t.append(about + "\n", style="grey70")
            if row["state"] == "derived" and address.split(".")[0].startswith(
                    ("trailer", "png", "zlib", "gzip")):
                # H5.17: "derived" didn't say it matches the file.
                t.append("derived: worked out from what's built"
                         + (", and the file's own was right (a file opened here keeps a "
                            "field derived only then)" if s.source else "") + "\n",
                         style="grey62")
        if row.get("derived") is not None and row["derived"] != row["value"]:
            t.append(_set_note(address, row["value"], row["derived"], s.state.field_list),
                     style="magenta")
        if row.get("cut"):
            have, whole = row["cut"]
            at = s.project.fields["file.truncate"].value
            t.append((f"cut off: the file ends after byte {at - 1} (file.truncate), before "
                      "it" if not have else
                      f"cut: the file ends after byte {at - 1} (file.truncate), so it has "
                      f"{have} of these {whole} bytes")
                     + "; ctrl+f T: no cut\n", style="yellow")
        if "bits" in row:
            a, b = row["bits"]
            t.append(bit_span(a, b) + "\n", style="grey62")
            if b > a:
                t.append(f"  {bit_string(s.build.deflate, a, b)}\n", style="bold yellow")
        elif "bytes" in row:
            a, b = row["bytes"]
            t.append(f"{byte_span(a, b - 1)}\n", style="grey62")
        from .walk import explain
        about = explain(address)
        if about:
            t.append(f"\n{about}\n", style="grey70")
        m = re.match(r"^b(\d+)\.", address)
        flush = s.project.flush_of(int(m.group(1))) if m else None
        if flush is not None:
            # Set is refused there: its line would be the next message's.
            t.append(f"\nmessage {flush}'s sync flush is derived, with no line of its own "
                     "to set: a raw bit patch (ctrl+k) changes these bits\nesc: back to "
                     "the tape\n", style="grey50")
        else:
            t.append("\nenter or a double click sets it\nesc: back to the tape\n",
                     style="grey50")
        self._update(t)

    def _update(self, t: Text) -> None:
        if self._prefix is not None:
            t, self._prefix = self._prefix + t, None
        self.query_one("#bits-body", Static).update(t)


def _set_note(address: str, value: int, derived: int, rows: list | None = None) -> str:
    """What a hand-set header field does differently from its derived value.
    `rows` (the field list) lets NLEN say what LEN's complement is."""
    name = address.split(".", 1)[1]
    if name == "bfinal":
        if value:
            return (f"derived: {derived}. Set, it lies: a decoder stops after this block, "
                    "so what's built after it is never read.\n")
        return (f"derived: {derived}. Set, it lies: a decoder reads on past this block, "
                "the last one, into what follows it (a trailer, or nothing).\n")
    if name == "len":
        if value > derived:
            return (f"derived: {derived}, the data's length. Set higher, it lies: a decoder "
                    f"copies these {derived} bytes and {value - derived} more, from what's "
                    "built after them.\n")
        return (f"derived: {derived}, the data's length. Set lower, it lies: a decoder "
                f"copies {value} bytes and reads the other {derived - value} as the next "
                "block's header (or stops, if this block is final).\n")
    if name == "nlen":
        ln = next((r["value"] for r in rows or () if r["address"] == address[:-4] + "len"),
                  None)
        if ln is None:
            return f"derived: {derived}, the complement of the data's length.\n"
        ok = (~ln & 0xFFFF) == value
        return (f"derived: {derived}, the complement of the data's length. "
                + (f"Set to the complement of LEN {ln}: a decoder's check passes.\n" if ok
                   else f"Set: not the complement of LEN {ln} ({~ln & 0xFFFF}), so a "
                        "decoder refuses the block.\n"))
    if name == "pad":
        return (f"derived: {derived}. Set: padding bits that aren't zero; decoders skip "
                "them unread.\n")
    if name == "hclen":
        if value > derived:
            return (f"derived: {derived}. Set higher: {value - derived} more code-length "
                    "code lengths go out, all 0.\n")
        return (f"derived: {derived}. Set lower: the code-length code lengths after the "
                f"first {value} aren't sent.\n")
    if name == "btype":
        kind = {0: "stored", 1: "fixed", 2: "dynamic", 3: "reserved (an error)"}.get(value)
        return f"derived: {derived}. Set, it lies: a decoder reads this block as {kind}.\n"
    return (f"derived: {derived}. Set, it lies: only its own bits change; the length ops "
            "still send what they did.\n")


def problem_text(prob: Problem) -> Text:
    style = {"error": "red", "odd": "yellow"}.get(prob.severity, "grey62")
    t = Text()
    t.append(f"{prob.severity}", style=f"bold {style}")
    if prob.where:
        t.append(f"  {prob.where}", style="white")
    if prob.bit is not None:
        t.append(f"  deflate bit {prob.bit}", style="grey62")      # H5.19
    t.append(f"\n{prob.message}\n", style=style)
    return t
