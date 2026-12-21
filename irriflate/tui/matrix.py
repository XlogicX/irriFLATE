"""The decoder matrix as a screen: what every decoder here makes of the build.

The decoders run in a thread (they're other programs, a few hundred ms in
all), so the screen opens at once and fills in. `r` runs them again. The
arrows pick a row; enter on an image decoder's row (Pillow, ImageMagick)
shows the picture as that decoder draws it (T10.11, the user's call: a PNG
that draws "ALIVE" in Pillow and "DEAD" in ImageMagick was only words).
"""
from __future__ import annotations

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from .. import decoders
from ..core.words import nof
from ..project.image import Picture
from .footer import WrapFooter
from .preview import PreviewView


def foot_words(kind: str, inner: bool = False) -> str:
    """What the matrix's columns mean, for this container only (P5: with 13
    or more rows, the note under them must not take half of 80x24). The
    footer has esc and r; the arrows only matter for a PNG's pictures.
    `inner`: the stream sits in another file (a PDF, a zip)."""
    words = ("↑↓ pick a row · enter: an image decoder's picture.  " if kind == "png" else "")
    words += "Each decoder gets the built file"
    if kind == "png":
        words += " (its stream decoders the IDAT data)"
    elif inner:
        words += " (the stream alone, not the file around it)"
    words += (", compared with irriflate's own read-back. exit: a command's exit code, what "
              "a script sees (gzip's 2 and 7-Zip's 1 are warnings); error: a library call "
              "that raised. output is what it gave before it stopped (-: none at all).")
    if kind != "gzip":
        words += (" \"as .gz\": the DEFLATE in a plain gzip member (CRC from the "
                  "read-back) for tools that only read .gz.")
    return words


class MatrixScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "back"), Binding("r", "rerun", "run again"),
                Binding("up", "pick(-1)", "pick", show=False, priority=True),
                Binding("down", "pick(1)", "pick", show=False, priority=True),
                Binding("enter", "picture", "its picture")]

    def __init__(self) -> None:
        super().__init__()
        self.results: list = []
        self.kind = ""
        self.pick = 0
        self.reference: bytes | None = None
        self._rows: list[int] = []            # each result's first line in the body

    def compose(self) -> ComposeResult:
        with Vertical(id="matrix-box"):
            yield Static("", id="matrix-head")
            with VerticalScroll(id="matrix-scroll"):
                yield Static("", id="matrix-body")
            yield Static("", id="matrix-msg")
            yield Static(Text(foot_words(self.app.session.project.container),
                              style="grey62"), id="matrix-foot")
        yield WrapFooter()

    def check_action(self, action: str, parameters) -> bool | None:
        if action == "picture":
            return self.app.session.project.container == "png"
        return True

    def on_mount(self) -> None:
        self.action_rerun()

    def action_rerun(self) -> None:
        s = self.app.session
        kind = s.project.container
        self.query_one("#matrix-head", Static).update(
            Text(f"decoder matrix · {kind}, {nof(len(s.build.data), 'byte')} · running the decoders "
                 "on this machine…", style="bold cyan"))
        self.query_one("#matrix-body", Static).update("")
        self.query_one("#matrix-msg", Static).update("")
        b = s.build
        img = decoders.image_reference(b.data, b.readback.output) if kind == "png" else None
        self.reference = img

        def work():
            from ..project.containers import zdict_of
            results = decoders.run(kind, b.data, b.zlib_input, b.readback.output, img,
                                   deflate=b.deflate, dictionary=zdict_of(s.project),
                                   stream_end=decoders.stream_end(b.readback),
                                   tail_at=decoders.tail_at(b))
            self.app.call_from_thread(self.show, kind, results)
        self.run_worker(work, thread=True, exclusive=True)

    def show(self, kind: str, results: list) -> None:
        self.kind, self.results = kind, results
        b = self.app.session.build
        self.query_one("#matrix-foot", Static).update(Text(
            foot_words(kind, inner=kind != "png" and b.zlib_input != b.data), style="grey62"))
        # The pick starts on the first picture that differs (the one to see).
        self.pick = next((i for i, r in enumerate(results)
                          if r.kind == "image" and r.same is False), next(
            (i for i, r in enumerate(results) if r.kind == "image"), 0))
        self._draw()
        self.call_after_refresh(self._show_pick)

    def _draw(self) -> None:
        results = self.results
        n_ok = sum(r.ok for r in results)
        head = Text(f"decoder matrix · {self.kind} · ", style="bold cyan")
        head.append(f"{n_ok} of {len(results)} accept it",
                    style="bold green" if n_ok == len(results) else
                    "bold red" if not n_ok else "bold yellow")
        self.query_one("#matrix-head", Static).update(head)
        t = Text()
        width = max((len(r.name) for r in results), default=10) + 2
        # What happened wraps under itself, not under the names (H2.7).
        indent = 2 + width + 9 + 10 + 8 + 2
        # Less 2 for the scrollbar, which comes once the list is filled in.
        body = (self.query_one("#matrix-body").content_size.width or 120) - 2
        # P5: 13 or more rows with an exit column leave a narrow window (80
        # columns) under 24 cells for what happened: there it goes on its own
        # line(s) under the row.
        under = body - indent < 24
        if under:
            indent = 4
        room = max(20, body - indent)
        self._rows = []
        line = 0
        if results:
            # H5.9: "11 B" / "0 B" / "-" didn't say what they counted.
            t.append(f"  {'decoder':<{width}}{'':<9}{'exit':<10}{'output':>8}  "
                     f"{'' if under else 'result'}\n", style="grey50")
            line = 1
        for i, r in enumerate(results):
            self._rows.append(line)
            picked = i == self.pick
            t.append("› " if picked else "  ", style="bold cyan")
            t.append(f"{r.name:<{width}}", style="bold white" if picked else "white")
            t.append(f"{'accepts' if r.ok else 'rejects':<9}",
                     style="bold green" if r.ok else "bold red")
            ended = r.ended()
            t.append(f"{ended:<10}", style="grey70" if ended in ("", "exit 0") else "yellow")
            if r.kind == "image":
                size = "-" if r.output is None else f"{len(r.output) // 4} px"
            else:
                size = "-" if r.output is None else f"{len(r.output)} B"
            t.append(f"{size:>8}  ", style="grey70")
            what = Text()
            what.append(r.words(), style="red" if not r.ok else "green" if r.same else
                        "bold yellow" if r.same is False else "white")
            if r.note:                          # what it salvaged, against ours (T9.5)
                what.append(f"  ({r.note})", style="grey62")
            if under:
                t.append("\n" + " " * indent)
                line += 1
            for k, part in enumerate(what.wrap(self.app.console, room)):
                if k:
                    t.append("\n" + " " * indent)
                    line += 1
                part.rstrip()
                t.append_text(part)
            t.append("\n")
            line += 1
        if not results:
            t.append("no decoders found", style="grey62")
        self.query_one("#matrix-body", Static).update(t)

    def action_pick(self, step: int) -> None:
        if not self.results:
            return
        self.pick = max(0, min(len(self.results) - 1, self.pick + step))
        self.query_one("#matrix-msg", Static).update("")
        self._draw()
        self._show_pick()

    def _show_pick(self) -> None:
        """Scroll the picked row into view (P5: a PNG's 15 rows at 80x24 left
        the pick, Pillow's row, below the list's bottom)."""
        if not self._rows:
            return
        scroll = self.query_one("#matrix-scroll", VerticalScroll)
        y = self._rows[self.pick]
        if y < scroll.scroll_y or y >= scroll.scroll_y + scroll.size.height:
            scroll.scroll_to(y=y, animate=False)

    def _say(self, words: str) -> None:
        self.query_one("#matrix-msg", Static).update(Text(words, style="bold yellow"))

    def action_picture(self) -> None:
        if not self.results:
            self._say("the decoders are still running")
            return
        r = self.results[self.pick]
        if r.kind != "image":
            names = ", ".join(x.name for x in self.results if x.kind == "image")
            self._say(f"{r.name} makes bytes, not a picture: ↑↓ pick an image decoder's row"
                      + (f" ({names})" if names else ""))
            return
        if not r.ok or r.output is None or not r.size:
            self._say(f"{r.name} drew nothing: {r.words()}")
            return
        self.app.push_screen(PictureScreen(r, self.reference))

    def action_close(self) -> None:
        self.dismiss(None)


def picture_of(rgba: bytes, size: tuple[int, int]) -> Picture:
    w, h = size
    px = [[tuple(rgba[4 * (y * w + x):4 * (y * w + x) + 4]) for x in range(w)]
          for y in range(h)]
    return Picture(w, h, px, set())


class PictureView(PreviewView, inherit_bindings=False):
    """One decoder's picture, drawn as the preview draws irriflate's; the
    pixel under the cursor is said beside irriflate's."""
    BINDINGS = [
        Binding("left", "move(-1,0)", show=False),
        Binding("right", "move(1,0)", show=False),
        Binding("up", "move(0,-1)", show=False),
        Binding("down", "move(0,1)", show=False),
        Binding("n", "next_diff", "next that differs"),
        Binding("plus", "zoom(1)", "zoom in"),
        Binding("equals_sign", "zoom(1)", show=False),
        Binding("minus", "zoom(-1)", "zoom out"),
        Binding("0", "fit", "fit"),
    ]

    def __init__(self, session, result, reference: bytes | None, **kw):
        super().__init__(session, **kw)
        self.result = result
        self.mine = picture_of(result.output, result.size)
        lay = session.state.image
        self.ref = picture_of(reference, (lay.width, lay.height)) \
            if reference is not None and lay is not None else None
        self.said = ""

    @property
    def picture(self):
        return self.mine

    def _moved(self) -> None:
        self.said = ""
        self.refresh()

    def action_bytes(self) -> None:
        pass

    def _theirs_and_ours(self, x: int, y: int):
        p = self.mine.pixels[y][x]
        q = self.ref.pixels[y][x] if self.ref is not None and y < self.ref.height \
            and x < self.ref.width else None
        return p, q

    def action_next_diff(self) -> None:
        if self.ref is None:
            self.said = "irriflate has no picture to compare with"
            self.refresh()
            return
        w, h = self.mine.width, self.mine.height
        start = self.py * w + self.px
        for k in range(1, w * h + 1):
            i = (start + k) % (w * h)
            x, y = i % w, i // w
            p, q = self._theirs_and_ours(x, y)
            if p != q:
                self.show_pixel(x, y)
                return
        self.said = "every pixel is the same as irriflate's"
        self.refresh()

    def _header(self, y: int) -> list[Segment]:
        r = self.result
        pic = self.mine
        s = self.scale()
        zoom = f"×{round(1 / s)}" if s < 1 else ("1:1" if s == 1 else f"1/{int(s)}")
        if y == 0:
            head = [Segment(f"as {r.name} draws it  ", Style(color="cyan", bold=True)),
                    Segment(f"{pic.width}x{pic.height}  {zoom}"
                            f"{' fit' if self.zoom is None else ''}  ", Style(color="grey62"))]
            if r.same:
                head.append(Segment("the same as irriflate's", Style(color="green")))
            elif r.diff:
                head.append(Segment(r.diff.split(";")[0], Style(color="yellow", bold=True)))
            return head
        p, q = self._theirs_and_ours(self.px, self.py)
        hexs = lambda c: "#" + "".join(f"{v:02x}" for v in c)
        out = [Segment(f"pixel {self.px},{self.py} {r.name} {hexs(p)}  ", Style(color="white"))]
        if q is not None:
            out.append(Segment(f"irriflate {hexs(q)}  ",
                               Style(color="white" if p == q else "yellow")))
        if self.said:
            out.append(Segment(self.said, Style(color="yellow")))
        return out


class PictureScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "back to the matrix")]

    def __init__(self, result, reference: bytes | None) -> None:
        super().__init__()
        self.result = result
        self.reference = reference

    def compose(self) -> ComposeResult:
        with Vertical(id="picture-box"):
            yield PictureView(self.app.session, self.result, self.reference, id="picture")
        yield WrapFooter()

    def on_mount(self) -> None:
        self.query_one(PictureView).focus()

    def action_close(self) -> None:
        self.dismiss(None)
