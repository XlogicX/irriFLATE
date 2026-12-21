"""Walk mode: every header field, in the order it goes on the wire.

Legacy irriflate asked for each field in turn, and that order was deliberate:
it's the order a tampering happens in. This keeps the order and drops the
trap: you can step back, edit anything, and see what each field is for.

Each field shows its bits as they sit in the stream, its value, whether it's
hand-set or derived, and what RFC 1951 says it does. Editing hand-sets it
through the same commands as everywhere else.
"""
from __future__ import annotations

import re

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from ..core.bitreader import bit_string
from ..core.tables import CODE_LENGTH_ORDER
from .footer import WrapFooter

_HEADER = re.compile(r"^b\d+\.(bfinal|btype|hlit|hdist|hclen|pad|len|nlen|clc\[\d+\]|ops\[\d+\])$")

EXPLAIN = {
    "bfinal": "BFINAL, 1 bit (RFC 1951 3.2.3). 1 means this is the last block: a decoder "
              "stops after it. 0 means another block follows.",
    "btype": "BTYPE, 2 bits: 0 stored, 1 fixed Huffman codes, 2 dynamic Huffman codes, "
             "3 reserved (an error). Like every number in DEFLATE's header it goes in least "
             "significant bit first, so dynamic (binary 10) is the bits 0 then 1.",
    "hlit": "HLIT, 5 bits: how many literal/length code lengths follow, minus 257. The "
            "format uses 257..286; the field can say up to 288. Lie here and the lengths "
            "after it shift between the two tables.",
    "hdist": "HDIST, 5 bits: how many distance code lengths follow, minus 1. The format "
             "allows 1..32 (codes 30 and 31 never appear in data, but can have lengths); "
             "zlib refuses past 30.",
    "hclen": "HCLEN, 4 bits: how many code-length code lengths follow, minus 4 (4..19). "
             "They come in a shuffled order, 16 17 18 0 8 7 9 6 10 5 11 4 12 3 13 2 14 1 15, "
             "so the ones that are usually zero sit at the end and can be left off.",
    "clc": "A code-length code length, 3 bits (0..7). These lengths build the Huffman code "
           "that the literal/length and distance lengths are then written in.",
    "ops": "A length op, written in the code-length code. Symbols 0-15 write one code "
           "length. 16 repeats the previous length 3-6 times (2 extra bits). 17 writes 3-10 "
           "zeros (3 extra bits), 18 writes 11-138 zeros (7 extra bits). All the lengths "
           "form one sequence, literal/length then distance, and a run can cross from one "
           "into the other.",
    "pad": "Stored block: bits up to the next byte boundary. Decoders skip them; they're "
           "normally zero.",
    "len": "LEN, 16 bits: how many bytes the stored block holds.",
    "nlen": "NLEN, 16 bits: the one's complement of LEN, a check. Most decoders refuse a "
            "block where it doesn't match.",
}
_CLC_MEANS = {16: "repeat the previous length 3-6 times", 17: "3-10 zeros", 18: "11-138 zeros"}

_TABLE_EXPLAIN = {
    "litlen": "A literal/length code length, 0..15 (0: no code). Symbols 0-255 are the "
              "bytes, 256 ends the block, 257-285 are match lengths (286 and 287 have no "
              "meaning: libdeflate, and irriflate's read-back, take them as 285, length 258).",
    "dist": "A distance code length, 0..15 (0: no code). Symbols 0-29 are the distances "
            "1..32768, in ranges with extra bits (30 and 31 have no meaning: libdeflate, and "
            "irriflate's read-back, take them as 29).",
    "tok": "A token: a literal byte, a match (length, distance) or the end of the block, "
           "written in this block's codes.",
}


_FILE_EXPLAIN = {
    "file.head": "Bytes before the stream: the file it sits in (a PDF, a zip), up to where "
                 "the stream starts. Written as they are; irriflate doesn't read them, so "
                 "that file's own fields about the stream (a PDF's /Length, a zip's CRC-32 "
                 "and sizes) stay as they were, and a note says when they no longer fit. f3 "
                 "drops them: the file is then the stream alone.",
    "file.tail": "Bytes after everything else, written as they are: the rest of the file a "
                 "stream sits in, a gzip member that didn't read, junk after IEND.",
}


def explain(address: str) -> str:
    """What a field does, in walk mode's words, from its address (b0.hlit,
    b0.clc[16], b0.litlen[65], ...). Empty when there's nothing to say."""
    if address in _FILE_EXPLAIN:
        return _FILE_EXPLAIN[address]
    m = re.match(r"^b\d+\.([a-z]+)(?:\[(\d+)\])?", address)
    if not m:
        return ""
    name, index = m.group(1), m.group(2)
    if name == "clc" and index is not None and int(index) in _CLC_MEANS:
        return f"{EXPLAIN['clc']} Symbol {index} means: {_CLC_MEANS[int(index)]}."
    return EXPLAIN.get(name) or _TABLE_EXPLAIN.get(name, "")


class WalkScreen(ModalScreen[None]):
    # Enter moves on, as legacy irriflate's prompts did: walking through a
    # header never changes it. Editing is asked for: e, or start typing a
    # value.
    BINDINGS = [
        Binding("escape", "close", "done"),
        Binding("right", "step(1)", "next"),
        Binding("enter", "step(1)", "next", show=False),
        Binding("space", "step(1)", "next", show=False),
        Binding("left", "step(-1)", "back"),
        Binding("home", "first", "first", show=False),
        Binding("end", "last", "last", show=False),
        Binding("e", "edit", "edit"),
        Binding("r", "release", "release"),
    ]

    def __init__(self, start_block: int = 0, address: str | None = None):
        super().__init__()
        self.at = 0
        self.start_block = start_block
        self.start_address = address

    def compose(self) -> ComposeResult:
        with Vertical(id="walk-box"):
            yield Static("", id="walk-head")
            yield Static("", id="walk-body")
            yield Static("", id="walk-foot")
        yield WrapFooter()

    @property
    def session(self):
        return self.app.session

    def fields(self) -> list[dict]:
        rows = [r for r in self.session.state.field_list
                if "bits" in r and _HEADER.match(r["address"])]
        return sorted(rows, key=lambda r: r["bits"][0])

    def on_mount(self) -> None:
        rows = self.fields()
        self.at = next((i for i, r in enumerate(rows) if r["address"] == self.start_address),
                       next((i for i, r in enumerate(rows)
                             if r["address"].startswith(f"b{self.start_block}.")), 0))
        self.redraw()

    def redraw(self, message: str = "", error: bool = False) -> None:
        rows = self.fields()
        head, body, foot = Text(), Text(), Text()
        if not rows:
            body.append("no header fields to walk")
            self._show(head, body, foot)
            return
        self.at = max(0, min(self.at, len(rows) - 1))
        r = rows[self.at]
        addr = r["address"]
        bi, name = addr.split(".", 1)
        kind = re.split(r"[\[]", name)[0]
        head.append(f"walk  ·  {bi} header  ·  field {self.at + 1} of {len(rows)}  ·  "
                    f"bits {r['bits'][0]}..{r['bits'][1] - 1}", style="bold cyan")
        body.append(f"\n{name}", style="bold white")
        body.append(f"   {addr}   ", style="grey62")
        body.append(r["state"] + "\n\n", style="yellow" if r["state"] == "set" else "grey62")
        if r.get("derived") is not None and r["derived"] != r["value"]:
            # A set value that isn't the derived one: say both, as the panes do.
            from .panes import _set_note
            body.append(_set_note(addr, r["value"], r["derived"], rows) + "\n",
                        style="magenta")
        body.append("value  ", style="grey62")
        body.append(f"{r['value']}", style="bold white")
        bias = {"hlit": 257, "hdist": 1, "hclen": 4}.get(kind)
        if bias is not None:
            body.append(f"   sent as {r['value'] - bias} (value - {bias})", style="grey62")
        body.append("\n")
        bits = bit_string(self.session.build.deflate, r["bits"][0], r["bits"][1])
        body.append("bits   ", style="grey62")
        body.append(bits, style="bold yellow")
        body.append("   in stream order\n\n", style="grey50")
        body.append(EXPLAIN.get(kind, "") + "\n", style="white")
        if kind == "clc":
            s = int(name[4:-1])
            pos = CODE_LENGTH_ORDER.index(s)
            body.append(f"\nThis one is for symbol {s} ("
                        f"{_CLC_MEANS.get(s, f'a code length of {s}')}), sent "
                        f"{_ordinal(pos + 1)} in the shuffled order.\n", style="grey70")
        if kind == "ops":
            k = int(name[4:-1])
            blk_i = int(bi[1:])
            bb = self.session.build.blocks[blk_i]
            first, last = _op_span(bb, k)
            from .tables import _entries
            body.append(f"\nThis one writes {_entries(first, last, bb.hlit)}.\n", style="grey70")
        nxt = rows[self.at + 1]["address"].split(".", 1)[1] if self.at + 1 < len(rows) else None
        if nxt:
            foot.append(f"next: {nxt}    ", style="grey50")
        foot.append("← → or enter: step · type a value: set it, next field · e: edit here · "
                    "r release · esc done",
                    style="grey62")
        if message:
            foot.append(f"\n{message}", style="bold red" if error else "bold cyan")
        self._show(head, body, foot)

    def _show(self, head, body, foot) -> None:
        self.query_one("#walk-head", Static).update(head)
        self.query_one("#walk-body", Static).update(body)
        self.query_one("#walk-foot", Static).update(foot)

    # ---- actions ---------------------------------------------------------------

    def action_step(self, delta: int) -> None:
        self.at += delta
        self.redraw()

    def action_first(self) -> None:
        self.at = 0
        self.redraw()

    def action_last(self) -> None:
        self.at = len(self.fields()) - 1
        self.redraw()

    def _current(self) -> dict | None:
        rows = self.fields()
        return rows[self.at] if rows else None

    def _after_edit(self, ok: bool, label: str, onward: bool = False) -> None:
        if ok:
            # Find the same field even if fields before it changed size.
            rows = self.fields()
            self.at = next((i for i, r in enumerate(rows) if r["address"] == label), self.at)
            if onward and self.at + 1 < len(rows):
                self.at += 1
                self.redraw(f"set {label.split('.', 1)[1]}; next field")
            else:
                self.redraw("done")
        else:
            self.redraw(self.app.last_error, error=True)

    def on_key(self, event) -> None:
        # A digit starts an edit with that digit already typed.
        if event.character and event.character.isdigit():
            event.stop()
            self.action_edit(start=event.character)

    def action_edit(self, start: str | None = None) -> None:
        r = self._current()
        if r is None:
            return
        addr = r["address"]
        bi, name = addr.split(".", 1)
        current = str(r["value"])

        # A value typed straight in answers this field and moves on to the
        # next, as legacy irriflate's prompts did; `e` edits and stays.
        onward = start is not None

        def apply(v: str) -> bool:
            if v.strip() == current:
                if onward:
                    self.action_step(1)
                self.redraw("unchanged" + ("; next field" if onward else ""))
                return True                           # never hand-set by accident
            if name.startswith("ops["):
                ok = self.app._edit("op", [bi, "set", name[4:-1]] + v.split())
            else:
                ok = self.app._edit("set", [f"{addr}={v}"])
            self._after_edit(ok, addr, onward)
            return ok                                 # False: the prompt comes back

        hint = "lens 4   lens 0*12   repeat 3   zeros 138" if name.startswith("ops[") else ""
        if name.startswith("ops[") and not self.session.project.blocks[int(bi[1:])].ops_set:
            hint = "this op gets anchored: hand-set here, the others stay derived   " + hint
        self.app._prompt(addr, start if start is not None else current, apply, hint=hint)

    def action_release(self) -> None:
        r = self._current()
        if r is None:
            return
        addr = r["address"]
        target = addr.rsplit("[", 1)[0] if ".ops[" in addr else addr
        self._after_edit(self.app._edit("release", [target]), addr)

    def action_close(self) -> None:
        self.dismiss(None)


def _ordinal(n: int) -> str:
    return f"{n}{'tsnrhtdd'[(n // 10 % 10 != 1) * (n % 10 < 4) * n % 10::4]}"


def _op_span(bb, k: int) -> tuple[int, int]:
    at = 0
    for i, op in enumerate(bb.ops):
        n = 1 if op.kind == "lens" else op.n
        if i == k:
            return at, at + n - 1
        at += n
    return at, at
