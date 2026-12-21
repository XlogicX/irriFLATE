"""The PNG pixel preview: what a reader would draw from the stream as built.

Two pixels per terminal cell, one above the other: `▀` in the top pixel's
colour on the bottom pixel's. Transparency shows a checkerboard through it.
It draws the read-back output, so a broken stream previews the way a decoder
would see it: rows the data never reached are dark red (`no data`), a row
with a filter type over 4 gets a red mark in the left margin.

The cursor is a pixel, outlined by inverting it. Enter goes to its bytes on
the tape; the tape's cursor decides where the preview's starts.
"""
from __future__ import annotations

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.binding import Binding
from textual.message import Message
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from ..project.image import decode, stored_words
from ..core.words import nof

_CHECK = ((0x9a, 0x9a, 0x9a), (0x66, 0x66, 0x66))
_MISSING = (0x30, 0x08, 0x10)
_HEADER = 2                 # lines above the image
_MARGIN = 2                 # columns left of it (bad-row marks)


class PreviewView(Widget):
    can_focus = True
    px = reactive(0)
    py = reactive(0)

    BINDINGS = [
        Binding("left", "move(-1,0)", show=False),
        Binding("right", "move(1,0)", show=False),
        Binding("up", "move(0,-1)", show=False),
        Binding("down", "move(0,1)", show=False),
        Binding("plus", "zoom(1)", "zoom in"),
        Binding("equals_sign", "zoom(1)", show=False),
        Binding("minus", "zoom(-1)", "zoom out"),
        Binding("0", "fit", "fit"),
        Binding("enter", "bytes", "its bytes"),
        Binding("e", "app.edit_pixel", "set pixel"),
        Binding("f", "app.row_filter", "row filter"),
    ]

    class GoTo(Message):
        def __init__(self, pos: int) -> None:
            super().__init__()
            self.pos = pos

    def __init__(self, session, **kw):
        super().__init__(**kw)
        self.session = session
        self.zoom: int | None = None        # cells per pixel when zoomed in; None: fit
        self._picture = None
        self._for = None

    # ---- the picture ------------------------------------------------------------

    @property
    def picture(self):
        st = self.session.state
        if self._for is not st:
            self._for = st
            self._picture = decode(st.image, st.build.readback.output, st.build.data) \
                if st.image is not None else None
        return self._picture

    def scale(self) -> float:
        """Pixels per half-cell (below 1: each pixel is several cells)."""
        pic = self.picture
        if pic is None or not pic.width:
            return 1.0
        if self.zoom:
            return 1 / self.zoom
        cols = max(1, self.size.width - _MARGIN)
        rows = max(1, (self.size.height - _HEADER) * 2)
        s = max(pic.width / cols, pic.height / rows)
        if s >= 1:
            return float(int(s) + (s > int(s)))          # whole pixels per cell
        return 1 / max(1, min(16, int(1 / s)))

    # ---- moving ---------------------------------------------------------------

    def show_pixel(self, x: int, y: int) -> None:
        pic = self.picture
        if pic is None or not pic.width:
            return
        self.px = max(0, min(pic.width - 1, x))
        self.py = max(0, min(pic.height - 1, y))

    def action_move(self, dx: int, dy: int) -> None:
        self.show_pixel(self.px + dx, self.py + dy)

    def action_zoom(self, step: int) -> None:
        now = self.zoom or max(1, round(1 / self.scale()))
        self.zoom = max(1, min(32, now + step))
        self.refresh()

    def action_fit(self) -> None:
        self.zoom = None
        self.refresh()

    def action_bytes(self) -> None:
        lay = self.session.state.image
        if lay is None:
            return
        pos = lay.offset_of(self.px, self.py)
        if pos is not None:
            self.post_message(self.GoTo(pos))

    class Moved(Message):
        def __init__(self, pos: int) -> None:
            super().__init__()
            self.pos = pos

    def _moved(self) -> None:
        lay = self.session.state.image
        pos = lay.offset_of(self.px, self.py) if lay is not None else None
        if pos is not None:
            self.post_message(self.Moved(pos))
        self.refresh()

    def watch_px(self, _v) -> None:
        self._moved()

    def watch_py(self, _v) -> None:
        self._moved()

    # ---- drawing ----------------------------------------------------------------

    def _colour(self, x: int, y: int, cx: int, hy: int) -> tuple[int, int, int]:
        pic = self.picture
        if not (0 <= x < pic.width and 0 <= y < pic.height):
            return (0, 0, 0)
        p = pic.pixels[y][x]
        if p is None:
            return _MISSING
        r, g, b, a = p
        if a == 255:
            return (r, g, b)
        bg = _CHECK[((cx // 2) + (hy // 2)) % 2]
        return tuple((c * a + k * (255 - a)) // 255 for c, k in zip((r, g, b), bg))

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        pic = self.picture
        st = self.session.state
        if y < _HEADER:
            return Strip(self._header(y)).adjust_cell_length(width)
        if pic is None or not pic.width:
            msg = pic.note if pic is not None and pic.note else "nothing to preview"
            return Strip([Segment(msg if y == _HEADER else "", Style(color="grey50"))]
                         ).adjust_cell_length(width)
        s = self.scale()
        top, bottom = (y - _HEADER) * 2, (y - _HEADER) * 2 + 1
        ty, by = int(top * s), int(bottom * s)
        if ty >= pic.height:
            return Strip.blank(width)
        bad = any(int(top * s) <= yy <= int(bottom * s) for (_p, yy) in pic.bad_rows)
        segs = [Segment("▌ " if bad else "  ", Style(color="red", bold=True))]
        for cx in range(max(0, width - _MARGIN)):
            x = int(cx * s)
            if x >= pic.width:
                break
            fg = self._colour(x, ty, cx, top)
            bgc = self._colour(x, by, cx, bottom) if by < pic.height else (0, 0, 0)
            if x == self.px and (ty == self.py or by == self.py):
                # The cursor: inverted, so it shows on any colour.
                if ty == self.py:
                    fg = tuple(255 - c for c in fg)
                if by == self.py:
                    bgc = tuple(255 - c for c in bgc)
            segs.append(Segment("▀", Style(color=Color.from_rgb(*fg),
                                           bgcolor=Color.from_rgb(*bgc))))
        return Strip(segs).adjust_cell_length(width)

    def _header(self, y: int) -> list[Segment]:
        st = self.session.state
        lay = st.image
        pic = self.picture
        if lay is None:
            return [Segment("not a PNG with a usable IHDR" if y == 0 else "",
                            Style(color="grey50"))]
        s = self.scale()
        zoom = f"×{round(1 / s)}" if s < 1 else ("1:1" if s == 1 else f"1/{int(s)}")
        head = [Segment(f"{lay.describe()}  ", Style(color="cyan", bold=True)),
                Segment(f"{zoom}{' fit' if self.zoom is None else ''}  ", Style(color="grey62"))]
        here = []
        if pic is not None and pic.width:
            p = pic.pixels[self.py][self.px]
            what = "no data" if p is None else "#" + "".join(f"{c:02x}" for c in p)
            # T10.17: what the pixel holds, where its colour doesn't say it.
            value = stored_words(lay, lay.stored(pic.unfiltered, self.px, self.py)) \
                if p is not None else ""
            here.append(Segment(f"pixel {self.px},{self.py} "
                                + (f"{value} = " if value else "") + f"{what}  ",
                                Style(color="white")))
            if pic.bad_rows:
                here.append(Segment(f"{nof(len(pic.bad_rows), 'row')} with a bad filter  ",
                                    Style(color="red")))
        keys = [Segment("←→↑↓ pixel · enter its bytes · e set it · f row filter · +/- zoom · "
                        "0 fit · ctrl+e/esc tape", Style(color="grey50"))]
        if sum(len(g.text) for g in head + here) > self.size.width:
            # Narrow (80 columns): the pixel under the cursor gets the second
            # line; the keys are in the footer too (H2.12: its colour was cut).
            return head if y == 0 else here
        return head + here if y == 0 else keys
