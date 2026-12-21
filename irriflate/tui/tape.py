"""The two-row tape: tokens above, bytes below, one column per output byte.

Adapted from ToeKnife's. What's drawn is what the read-back decoder got out of
the bits, so a lie shows up on the tape as what a decoder would actually
produce. Each byte is coloured by the field that made it: derived, hand-set,
or not what was built at all.

Two things ToeKnife's tape doesn't have:
- One cell past the last byte, so the cursor can sit there and typing appends.
- Positions before 0, when a match reaches back before the start of the data:
  drawn as the zeros (or dictionary bytes) the read-back copied. Only what
  some match reads is laid out; a stretch nobody reads is one row that says
  so (a 32 KB reach is a few rows, not 400), and the cursor steps over it.
"""
from __future__ import annotations

from bisect import bisect_right

from rich.segment import Segment
from textual import events
from textual.binding import Binding
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.scroll_view import ScrollView
from textual.strip import Strip

from .render import (BAD_TICK, BYTE_STYLES, STYLE_FILTER, STYLE_FILTER_BAD,
                     STYLE_GUTTER_ROW, STYLE_GUTTER_ROW_CUR, STYLE_PIXEL_ALT, STYLE_BAD, STYLE_BAD_BYTE, STYLE_CURSOR, STYLE_END, STYLE_EOB, STYLE_FAR,
                     STYLE_GUTTER, STYLE_GUTTER_CUR, STYLE_LIT_TICK, STYLE_MATCH,
                     STYLE_MATCH_ALT, STYLE_MATCH_SEL, STYLE_PRE, STYLE_SOURCE, STYLE_BLOCK_EDGE,
                     STYLE_EMPTY_BLOCK, end_glyph, glyph,
                     is_text, match_label)
from rich.style import Style

_DIM = Style(dim=True)

GUTTER = 8
LINES_PER_ROW = 3          # token row, byte row, spacer


def _empty_notes(empties: list[tuple[int, str, bool]], firsts: dict[int, int]) -> list[str]:
    """What the tape says between rows for empty blocks, (index, kind, at the
    start) each: "b1: an empty stored block", and three or more of one kind
    one after another as one note, "b0..b999: 1,000 empty dynamic blocks"
    (E4.10: 1,000 notes on one line showed b0 and b1, cut at the pane's edge,
    and nothing said there were more). T9.10: one that starts a member is
    drawn above its m row, and a member's first block starts a new note."""
    out = []
    k = 0
    while k < len(empties):
        i, kind, at_start = empties[k]
        j = k
        while j + 1 < len(empties) and empties[j + 1][0] == empties[j][0] + 1 \
                and empties[j + 1][1] == kind and empties[j + 1][0] not in firsts:
            j += 1
        lead = f"m{firsts[i]} " if i in firsts else ""
        where = ", at the start" if at_start else ""
        if j - k >= 2:
            out.append(f"{lead}b{i}..b{empties[j][0]}: {j - k + 1:,} empty {kind} "
                       f"blocks{where}")
            k = j + 1
        else:
            out.append(f"{lead}b{i}: an empty {kind} block{where}")
            k += 1
    return out


class TapeView(ScrollView):
    can_focus = True
    cursor = reactive(0)
    selected = reactive(-1)          # out_pos of the selected match, -1 for none

    BINDINGS = [
        Binding("left", "move(-1)", "left", show=False),
        Binding("right", "move(1)", "right", show=False),
        Binding("up", "move_row(-1)", "up", show=False),
        Binding("down", "move_row(1)", "down", show=False),
        Binding("home", "row_start", "row start", show=False),
        Binding("end", "row_end", "row end", show=False),
        Binding("pageup", "page(-1)", "page up", show=False),
        Binding("pagedown", "page(1)", "page down", show=False),
        # On the tape, not the app, so tab still means tab in a prompt or the
        # source editor; priority so it beats focus-cycling here.
        Binding("tab", "app.next_problem", "next problem", show=False, priority=True),
        Binding("shift+tab", "app.prev_problem", "prev problem", show=False, priority=True),
    ]

    class CursorMoved(Message):
        def __init__(self, pos: int) -> None:
            self.pos = pos
            super().__init__()

    def __init__(self, session, **kw):
        super().__init__(**kw)
        self.session = session
        self.cols = 64
        self.lo = 0
        self.hi = 1
        self._span_start: dict[int, object] = {}
        self._kind: list[str] = []
        self._state: list[str] = []
        self._far: set[int] = set()
        self._source_range: range | None = None
        self._bad_syms: set[int] = set()
        self._scan_start: dict = {}
        self._member_start: dict = {}
        # Blocks as a decoder reads them (T6.1): where each one with output
        # starts (a row of its own, labelled bN), the end-of-block codes, and
        # the empty ones ("╌╌ b1: an empty stored block ╌╌" between rows).
        self._block_start: dict[int, int] = {}
        self._eob_at: set[int] = set()
        self._empty_blocks: list[tuple[int, int, str]] = []
        self._member_gaps: list[tuple[int, str]] = []    # P7: (output pos, words)
        self.starts: list[int] = [0]
        self.reads: list[tuple[int, int]] = []   # [a, b) before 0 that matches read
        self.gaps: dict[int, int] = {}            # gap row start -> end: read by nobody
        self.rebuild()

    # ---- model --------------------------------------------------------------

    @property
    def trace(self):
        return self.session.build.readback

    def rebuild(self) -> None:
        """Re-index after any edit."""
        tr = self.trace
        out = tr.output
        self._span_start = {s.out_pos: s for s in tr.symbols}
        kind = [""] * len(out)
        state = [""] * len(out)
        far: set[int] = set()
        lo = 0
        reads: list[tuple[int, int]] = []
        for s in tr.symbols:
            found = self.session.field_of(s)
            st = found[1] if found else "unbuilt"
            if s.kind == "literal":
                if s.out_pos < len(out):
                    kind[s.out_pos], state[s.out_pos] = "literal", st
            elif s.kind == "match":
                src = s.out_pos - s.distance
                lo = min(lo, src)
                if src < 0:
                    reads.append((src, min(src + s.length, 0)))
                for k in range(s.length):
                    p = s.out_pos + k
                    if p < len(out):
                        kind[p], state[p] = "copy", st
                        if src + k < 0:
                            far.add(p)
        self._kind, self._state, self._far = kind, state, far
        merged: list[list[int]] = []
        for a, b in sorted(reads):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.reads = [(a, b) for a, b in merged]
        # Tokens whose bits land in a byte that breaks a constraint.
        bad = self.session.state.bad_file
        fo = self.session.build.file_offset
        self._bad_syms = {
            s.out_pos * 4 + (s.kind == "eob") for s in tr.symbols
            if bad and s.bit_end > s.bit_start and any(
                fo(k) in bad for k in range(s.bit_start // 8, (s.bit_end - 1) // 8 + 1))}
        self.lo = lo
        self.hi = len(out) + 1           # one cell past the end, to append at
        self._scan_start = {r.start: r for r in self.session.state.scanlines}
        self._member_start = {o: k for k, o in enumerate(self.session.member_starts(), 1)}
        self._block_start = {b.out_start: b.index for b in tr.blocks
                             if b.index and b.out_end > b.out_start}
        self._eob_at = {s.out_pos for s in tr.symbols if s.kind == "eob"}
        self._empty_blocks = [(b.out_start, b.index, b.btype_name) for b in tr.blocks
                              if b.out_end == b.out_start and b.status == "eob"]
        # P7: bytes between two members (gzip[N].before), said between rows.
        fields = self.session.project.fields
        self._member_gaps = []
        for k, o in enumerate(self.session.member_starts(), 1):
            v = fields.get(f"gzip[{k}].before")
            if v is not None and v.value:
                n = len(v.value)
                self._member_gaps.append(
                    (o, (f"{n} zero byte{'s' if n != 1 else ''}" if not v.value.strip(b"\0")
                         else f"{n} byte{'s' if n != 1 else ''}") + f" before m{k}"))
        self._recompute_layout()
        if self._gap_at(self.cursor) is not None:
            self.cursor = self._off_gap(self.cursor, 1)
        self._update_source_range()
        self.refresh()

    def _history(self) -> list[tuple[int, int, bool]]:
        """Before 0: (start, end, gap) stretches from lo up to 0. What matches
        read is shown; so is anything between that's shorter than a row; a
        longer stretch nobody reads is a gap."""
        out: list[tuple[int, int, bool]] = []

        def add(a: int, b: int, gap: bool) -> None:
            if out and not gap and not out[-1][2]:
                out[-1] = (out[-1][0], b, False)
            else:
                out.append((a, b, gap))
        p = self.lo
        for a, b in self.reads:
            if a > p:
                add(p, a, a - p >= self.cols)
            add(a, b, False)
            p = b
        if p < 0:
            add(p, 0, -p >= self.cols)
        return out

    def _recompute_layout(self) -> None:
        """Rows of up to `cols` bytes. Output 0 always starts a row, and in a
        PNG so does every scanline, so a row is a scanline (wrapped if it's
        wider than the screen). Before 0, see _history."""
        full = max(self.size.width, GUTTER + 8)
        # Rows taller than the view bring a scrollbar, which covers the
        # last columns: lay them out without those (H2.10: rows for the full
        # width brought a horizontal scrollbar too, and hid two bytes a row).
        for width in (full, full - self.styles.scrollbar_size_vertical):
            self.cols = max(8, width - GUTTER)
            self.starts, self.gaps = self._rows()
            if len(self.starts) * LINES_PER_ROW <= self.size.height:
                break
        self.virtual_size = Size(width, len(self.starts) * LINES_PER_ROW)

    def _rows(self) -> tuple[list[int], dict[int, int]]:
        """Each row's first position for `cols` bytes a row, and the gaps."""
        breaks = sorted([0] + [r.start for r in self.session.state.scanlines]
                        + self.session.member_starts()
                        + ([] if self._png else list(self._block_start)))
        starts, pos, bi = [], self.lo, 0
        gaps: dict[int, int] = {}
        if self.lo < 0:
            for a, b, gap in self._history():
                if gap:
                    starts.append(a)
                    gaps[a] = b
                    continue
                while a < b:
                    starts.append(a)
                    a = min(a + self.cols, b)
            pos = 0
        while pos < self.hi:
            starts.append(pos)
            nxt = pos + self.cols
            while bi < len(breaks) and breaks[bi] <= pos:
                bi += 1
            if bi < len(breaks) and breaks[bi] < nxt:
                nxt = breaks[bi]
            pos = nxt
        return starts or [self.lo], gaps

    def on_resize(self, event: events.Resize) -> None:
        # The rows change with the width, so the old scroll offset points at
        # some other row. The first layout runs before the tape has a size
        # (8 columns): without this, a file opened with history before 0
        # showed the end of the tape while the cursor sat at 0.
        self._recompute_layout()
        self.scroll_to_cursor()
        self.refresh()

    # ---- cursor -------------------------------------------------------------

    def action_move(self, delta: int) -> None:
        self.move_cursor(delta)

    def action_move_row(self, direction: int) -> None:
        self.cursor = self._row_move(self.cursor, direction)

    def _row_move(self, pos: int, rows: int) -> int:
        """Same column, `rows` rows up or down (the row's end if it's shorter)."""
        r = self.row_of(pos)
        col = pos - self.starts[r]
        t = max(0, min(len(self.starts) - 1, r + rows))
        step = 1 if rows > 0 else -1
        while self.starts[t] in self.gaps and 0 <= t + step < len(self.starts):
            t += step                                   # a gap row has no bytes
        if self.starts[t] in self.gaps:
            return pos
        return min(self.starts[t] + col, self._row_end(t))

    def _row_end(self, r: int) -> int:
        nxt = self.starts[r + 1] if r + 1 < len(self.starts) else self.hi
        return nxt - 1

    def action_row_start(self) -> None:
        self.goto(self.starts[self.row_of(self.cursor)])

    def action_row_end(self) -> None:
        self.goto(self._row_end(self.row_of(self.cursor)))

    def action_page(self, direction: int) -> None:
        rows = max(1, self.size.height // LINES_PER_ROW)
        self.cursor = self._row_move(self.cursor, direction * rows)

    def watch_cursor(self, pos: int) -> None:
        self._update_source_range()
        self.post_message(self.CursorMoved(pos))
        self.scroll_to_cursor()
        self.refresh()

    def watch_selected(self, _pos: int) -> None:
        self._update_source_range()
        self.refresh()

    def _update_source_range(self) -> None:
        sym = self.symbol_at(self.selected) if self.selected >= 0 else None
        if sym is not None and sym.kind == "match":
            src = sym.out_pos - sym.distance
            self._source_range = range(src, src + sym.length)
        else:
            self._source_range = None

    def symbol_at(self, pos: int):
        """The read-back symbol that produced output position pos."""
        syms = self.trace.symbols
        lo, hi = 0, len(syms) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            s = syms[mid]
            if pos < s.out_pos:
                hi = mid - 1
            elif pos >= s.out_pos + max(s.out_len, 1):
                lo = mid + 1
            else:
                # Several symbols can start at one position (an end-of-block
                # and the next block's first token): prefer the one with output.
                while mid + 1 < len(syms) and syms[mid].out_len == 0 and \
                        syms[mid + 1].out_pos == pos:
                    mid += 1
                return syms[mid]
        return None

    def move_cursor(self, delta: int) -> None:
        pos = max(self.lo, min(self.hi - 1, self.cursor + delta))
        self.cursor = self._off_gap(pos, 1 if delta > 0 else -1)

    def goto(self, pos: int) -> None:
        pos = max(self.lo, min(self.hi - 1, pos))
        self.cursor = self._off_gap(pos, 1)
        self.scroll_to_cursor()

    def _gap_at(self, pos: int) -> tuple[int, int] | None:
        """The unread stretch (start, end) holding pos, if any."""
        if pos >= 0 or not self.gaps:
            return None
        r = self.row_of(pos)
        start = self.starts[r]
        end = self.gaps.get(start)
        return (start, end) if end is not None and start <= pos < end else None

    def _off_gap(self, pos: int, direction: int) -> int:
        """pos, or the nearest shown position past its gap that way."""
        gap = self._gap_at(pos)
        if gap is None:
            return pos
        return gap[1] if direction > 0 or gap[0] - 1 < self.lo else gap[0] - 1

    def row_of(self, pos: int) -> int:
        return max(0, bisect_right(self.starts, pos) - 1)

    def scroll_to_cursor(self) -> None:
        row = self.row_of(self.cursor)
        top = row * LINES_PER_ROW
        _, sy = self.scroll_offset
        height = self.size.height
        # force: right after an edit grows the tape past the screen, Textual
        # hasn't laid out its scrollbar yet and would drop the scroll (the
        # cursor ended up off screen). The target is still clamped.
        if top < sy:
            self.scroll_to(y=top, animate=False, force=True)
        elif top + 2 >= sy + height:
            self.scroll_to(y=max(0, top + 3 - height), animate=False, force=True)

    def next_match(self, backwards: bool = False) -> bool:
        matches = [s.out_pos for s in self.trace.symbols if s.kind == "match"]
        if not matches:
            return False
        if backwards:
            prior = [m for m in matches if m < self.cursor]
            target = prior[-1] if prior else matches[-1]
        else:
            later = [m for m in matches if m > self.cursor]
            target = later[0] if later else matches[0]
        self.cursor = target
        self.selected = target
        return True

    def jump_to_source(self) -> bool:
        sym = self.symbol_at(self.cursor)
        if sym is None or sym.kind != "match":
            return False
        self.selected = sym.out_pos
        self.goto(sym.out_pos - sym.distance)
        return True

    # ---- drawing --------------------------------------------------------------

    def render_line(self, y: int) -> Strip:
        scroll_x, scroll_y = self.scroll_offset
        row, sub = divmod(y + scroll_y, LINES_PER_ROW)
        if row >= len(self.starts):
            return Strip.blank(self.size.width)
        start = self.starts[row]
        if start in self.gaps:
            if sub != 1:
                return Strip.blank(self.size.width)
            n = self.gaps[start] - start
            segs = [self._gutter(start, False),
                    Segment(f"··· {n:,} bytes before the start that no match reads "
                            f"({start}..{self.gaps[start] - 1}) ···", STYLE_PRE + _DIM)]
            return Strip(segs).crop(scroll_x, scroll_x + self.size.width)
        count = self._row_end(row) - start + 1
        if sub == 0:
            segs = self._token_segments(start, count)
        elif sub == 1:
            segs = self._byte_segments(start, count)
        else:
            segs = self._spacer_segments(row, start, count)
            if segs is None:
                return Strip.blank(self.size.width)
        return Strip(segs).crop(scroll_x, scroll_x + self.size.width)

    @property
    def _png(self) -> bool:
        return self.session.project.container == "png"

    def _spacer_segments(self, row: int, start: int, count: int) -> list[Segment] | None:
        """The line under a row's bytes: the empty blocks between it and the
        next row (or after the last byte, or before the first), and in a PNG,
        whose rows are scanlines, a ▲ where a block starts inside the row.
        None: nothing to say, a blank line."""
        end = start + count                    # the next row's first position
        last = row == len(self.starts) - 1
        notes, marks = [], []
        firsts = {m.value: k for k, m in enumerate(self.session.project.members, 1)}
        for p, words in self._member_gaps:
            if p == end and not last or last and start < p <= end or \
                    p == 0 == start and self.lo == 0:
                notes.append(words)
        empties = []
        for p, i, kind in self._empty_blocks:
            if p == end and not last or last and start < p < end or \
                    p == 0 == start and self.lo == 0:
                empties.append((i, kind, p == 0 == start))
            elif self._png and start < p < end:
                marks.append((p, f"▲b{i} (empty)"))
        notes += _empty_notes(empties, firsts)
        if self._png:
            marks += [(p, f"▲b{i}") for p, i in self._block_start.items() if start < p < end]
        if not notes and not marks:
            return None
        segs = [Segment(" " * GUTTER)]
        used = 0
        for p, label in sorted(marks):
            at = p - start
            if at < used:
                continue
            segs.append(Segment(" " * (at - used)))
            segs.append(Segment(label, STYLE_BLOCK_EDGE))
            used = at + len(label)
        if notes:
            segs.append(Segment(" " * (2 if used else 0)))
            segs.append(Segment("╌╌ " + "  ".join(notes) + " ╌╌", STYLE_EMPTY_BLOCK))
        return segs

    def _gutter(self, start: int, active: bool) -> Segment:
        # A PNG scanline's row says which image row it is: y12, or 3:y4 in
        # Adam7 pass 3. Everything else (and a wrapped scanline's
        # continuation) says its output offset.
        k = self._member_start.get(start)
        if k is not None:
            return Segment(f"{'m' + str(k):>{GUTTER - 1}} ",
                           STYLE_GUTTER_ROW_CUR if active else STYLE_GUTTER_ROW)
        k = self._block_start.get(start)
        if k is not None and not self._png:
            return Segment(f"{'b' + str(k):>{GUTTER - 1}} ",
                           STYLE_GUTTER_ROW_CUR if active else STYLE_GUTTER_ROW)
        line = self._scan_start.get(start)
        if line is not None:
            label = f"{line.pass_}:y{line.y}" if line.pass_ else f"y{line.y}"
            if len(label) <= GUTTER - 1:
                return Segment(f"{label:>{GUTTER - 1}} ",
                               STYLE_GUTTER_ROW_CUR if active else STYLE_GUTTER_ROW)
        return Segment(f"{start:>{GUTTER - 1}} ",
                       STYLE_GUTTER_CUR if active else STYLE_GUTTER)

    def _byte_segments(self, start: int, count: int) -> list[Segment]:
        out = self.trace.output
        pol = self.session.policy
        from ..project.containers import zdict_of
        d = zdict_of(self.session.project) or (
            pol.dictionary if pol.too_far == "dictionary" else b"")
        cursor_row = self.row_of(self.cursor) == self.row_of(start)
        segs = [self._gutter(start, cursor_row)]
        src = self._source_range
        for i in range(count):
            p = start + i
            if p < 0:
                v = d[p] if -p <= len(d) else 0
                ch, style = glyph(v), STYLE_PRE
            elif p >= len(out):
                ch, style = end_glyph(), STYLE_END
            else:
                v = out[p]
                ch = glyph(v)
                st = "set" if p in self.session.state.image_set else self._state[p] or "set"
                style = STYLE_FAR if p in self._far else BYTE_STYLES.get(
                    (self._kind[p] or "literal", st), STYLE_END)
                if not is_text(v):
                    style = style + _DIM
                image = self._image_style(p)
                if image is not None:
                    style = style + image
                if p in self.session.state.bad_output:
                    style = style + STYLE_BAD_BYTE
            if src is not None and p in src:
                style = style + STYLE_SOURCE
            if p == self.cursor:
                style = style + STYLE_CURSOR
            segs.append(Segment(ch, style))
        return segs

    def _token_segments(self, start: int, count: int) -> list[Segment]:
        segs = [Segment(" " * GUTTER)]
        p = start
        end = start + count
        first = self.symbol_at(p)
        if first is not None and first.kind == "match" and first.out_pos < start:
            visible = min(first.out_pos + first.length, end) - p
            st = self._state_of(first)
            style = STYLE_MATCH_SEL if first.out_pos == self.selected else \
                STYLE_BAD if self._is_bad(first) else STYLE_MATCH[st]
            segs.append(Segment("─" * visible, style))
            p += visible
        # T7.13: short matches side by side ran together ("4,15←77501" is
        # 4,15 then ←77 then a 3-byte match at 501): every other one of a run
        # gets a faint background, as every other pixel does in a PNG.
        alt, run_end = False, p if first is not None and first.kind == "match" and \
            first.out_pos < start else None
        while p < end:
            sym = self._span_start.get(p)
            if sym is None or p < 0 or (sym.kind == "eob" and p == start and p > 0
                                        and p in self._member_start and not self._png):
                # (the end of the block before a member: the row above has it)
                segs.append(Segment(" "))
                p += 1
                continue
            st = self._state_of(sym)
            if sym.kind == "match":
                visible = min(sym.length, end - p)
                style = STYLE_MATCH_SEL if sym.out_pos == self.selected else \
                    STYLE_BAD if self._is_bad(sym) else STYLE_MATCH[st]
                alt = (not alt) if run_end == p else False
                if alt and sym.out_pos != self.selected:
                    style = style + STYLE_MATCH_ALT
                segs.append(Segment(match_label(sym.length, sym.distance, visible), style))
                p += visible
                run_end = p
            elif sym.kind == "eob":
                segs.append(Segment("█", STYLE_BAD if self._is_bad(sym) else STYLE_EOB))
                p += 1
            elif self._is_bad(sym):
                segs.append(Segment(BAD_TICK, STYLE_BAD))
                p += 1
            else:
                segs.append(Segment("·", STYLE_LIT_TICK[st]))
                p += 1
        if (end in self._block_start or end in self._member_start) and \
                end in self._eob_at and not self._png and end in self.starts:
            # This row ends where the next block starts: its first token has
            # the cell at `end`, so this block's end-of-block goes here, after
            # its last byte (T6.1: it was hidden under that token). A member
            # whose bytes the cut took has no token there (T9.10).
            segs.append(Segment("█", STYLE_EOB))
        return segs

    def _image_style(self, p: int):
        """PNG: the filter byte gets a background of its own, and every other
        pixel a faint one, so pixels are visible as groups."""
        lay = self.session.state.image
        if lay is None:
            return None
        line = self.session.scanline_at(p)
        if line is None:
            return None
        if p == line.start:
            return STYLE_FILTER_BAD if self.trace.output[p] > 4 else STYLE_FILTER
        if lay.bits_per_pixel >= 8:
            px = (p - line.start - 1) // (lay.bits_per_pixel // 8)
            return STYLE_PIXEL_ALT if px % 2 else None
        return None

    def _is_bad(self, sym) -> bool:
        return sym.out_pos * 4 + (sym.kind == "eob") in self._bad_syms

    def _state_of(self, sym) -> str:
        found = self.session.field_of(sym)
        return found[1] if found else "unbuilt"

    # ---- mouse -----------------------------------------------------------------

    def on_click(self, event: events.Click) -> None:
        offset = event.get_content_offset(self)
        if offset is None:
            return
        _, scroll_y = self.scroll_offset
        row, sub = divmod(offset.y + scroll_y, LINES_PER_ROW)
        if sub > 1:
            return
        col = offset.x - GUTTER
        if col < 0 or row >= len(self.starts) or self.starts[row] in self.gaps:
            return
        pos = self.starts[row] + col
        if self.lo <= pos <= self._row_end(row):
            self.cursor = pos
            sym = self.symbol_at(pos)
            self.selected = sym.out_pos if sym is not None and sym.kind == "match" else -1
