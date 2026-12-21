"""The footer: Textual's, on as many rows as its keys need (bug hunt H2.3).

At 80 columns one row showed 8 of the main screen's 16 keys and 5 of f7's
15. The user's call: when the keys don't fit, the footer takes more rows
(only then), and quit goes last.
"""
from __future__ import annotations

from rich.cells import cell_len
from textual.containers import HorizontalGroup
from textual.widgets import Footer
from textual.widgets._footer import FooterKey

# Needed least while working: after everything else.
_LAST = {"quit_app", "quit"}


def key_width(key: FooterKey, compact: bool = False) -> int:
    """The cells a key takes in Textual's footer: the key with a space
    either side, then the description and a space; compact, the key, a
    space, the description, and a space after (its margin)."""
    w = cell_len(key.key_display) + (0 if compact else 2)
    if key.description:
        w += cell_len(key.description) + 1
    return w + (1 if compact else 0)


def rows_for(widths: list[int], width: int) -> list[list[int]]:
    """Indexes of the keys on each row: as many as fit, in order. A row's
    last key may lose its trailing blank (at 160 columns the main screen's
    16 keys need 161 with it)."""
    rows: list[list[int]] = []
    row: list[int] = []
    used = 0
    for i, w in enumerate(widths):
        if row and used + w - 1 > width:
            rows.append(row)
            row, used = [], 0
        row.append(i)
        used += w
    if row:
        rows.append(row)
    return rows


class WrapFooter(Footer):
    """Textual's footer, wrapped. Its keys still run on a click. Compact
    (one space between keys, not two) only when that takes fewer rows."""

    DEFAULT_CSS = """
    WrapFooter { layout: vertical; height: auto; max-height: 4; }
    WrapFooter > HorizontalGroup { height: 1; width: 100%; }
    """

    def __init__(self, **kw) -> None:
        kw.setdefault("show_command_palette", False)
        super().__init__(**kw)
        self._laid_out_for = 0

    def compose(self):
        keys = list(super().compose())
        keys.sort(key=lambda k: isinstance(k, FooterKey) and k.action in _LAST)
        width = self.size.width or self.app.size.width
        self._laid_out_for = width
        def layout(compact: bool) -> list[list[int]]:
            return rows_for([key_width(k, compact) if isinstance(k, FooterKey) else
                             k.outer_size.width for k in keys], width)
        rows, tight = layout(False), layout(True)
        self.compact = len(tight) < len(rows)
        if self.compact:
            rows = tight
        for row in rows:
            yield HorizontalGroup(*(keys[i] for i in row))

    def on_resize(self, event) -> None:
        if self._bindings_ready and event.size.width != self._laid_out_for:
            self.call_after_refresh(self.recompose)
