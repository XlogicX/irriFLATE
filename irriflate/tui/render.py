"""Glyphs and colours for the terminal views.

ToeKnife's colours say how a byte is known. irriflate's say whose it is: green
and cyan bytes come from tokens irriflate derived (from `text`), yellow ones
from tokens you wrote, magenta ones the decoder read from bits that don't mean
what you built, and red ones a match copied from before the start of the data.
Within derived and hand-set, a literal and a copy are still told apart, the
way ToeKnife does it.
"""
from __future__ import annotations

import os

from rich.style import Style

HIGH_GLYPH = "·"

# Code page 437, the IBM PC's character set and the VGA BIOS text-mode font:
# every byte gets a visible glyph of its own. Python's cp437 codec turns
# 0x01-0x1F and 0x7F into control characters, so those come from the glyphs
# the PC actually drew. Three bytes CP437 draws as nothing get a mark instead:
# 0x00 is ␀, and 0xFF (a non-breaking space in CP437) is ¤, which CP437
# doesn't otherwise have. 0x20 stays a space; it is one.
_LOW = "␀☺☻♥♦♣♠•◘○◙♂♀♪♫☼►◄↕‼¶§▬↨↑↓→←∟↔▲▼"
CP437 = (list(_LOW) + [chr(c) for c in range(0x20, 0x7F)] + ["⌂"] +
         list(bytes(range(0x80, 0xFF)).decode("cp437")) + ["¤"])
assert len(CP437) == 256

# 'cp437', or 'plain' for terminals that draw box and shade characters two
# cells wide: control pictures for 0x00-0x1F and ␡, and one dot for every
# byte above 0x7F. IRRIFLATE_GLYPHS=plain picks it at start.
GLYPHS = {"mode": "plain" if os.environ.get("IRRIFLATE_GLYPHS", "").lower() == "plain"
          else "cp437"}


def set_glyphs(mode: str) -> None:
    GLYPHS["mode"] = mode


def glyph(value: int | None) -> str:
    """One cell per byte."""
    if value is None:
        return " "
    if GLYPHS["mode"] == "cp437":
        return CP437[value]
    if 0x20 <= value < 0x7F:
        return chr(value)
    if value < 0x20:
        return chr(0x2400 + value)
    if value == 0x7F:
        return "␡"
    return HIGH_GLYPH


def is_text(value: int) -> bool:
    """Printable ASCII: drawn at full strength. Everything else is dimmed, so
    a CP437 glyph reads as a byte and not as a character in your data."""
    return 0x20 <= value < 0x7F


def end_glyph() -> str:
    """The cell after the last byte. Not ·, which is CP437's 0xFA."""
    return "▸" if GLYPHS["mode"] == "cp437" else "·"


def show_byte(v: int) -> str:
    if 0x20 <= v < 0x7F:                 # plainly: '\' (not '\\'); "'" for a quote
        return f"'{chr(v)}'" if v != 0x27 else '"\'"'
    return f"0x{v:02x}"


BYTE_STYLES = {
    ("literal", "derived"): Style(color="green", bold=True),
    ("copy", "derived"):    Style(color="cyan"),
    ("literal", "set"):     Style(color="yellow", bold=True),
    ("copy", "set"):        Style(color="yellow"),
    ("literal", "unbuilt"): Style(color="magenta", bold=True),
    ("copy", "unbuilt"):    Style(color="magenta"),
}
STYLE_FAR = Style(color="red", bold=True)           # copied from before the start
STYLE_PRE = Style(color="grey37")                   # the zeros before the start
STYLE_END = Style(color="grey42")                   # the cell after the last byte
STYLE_CURSOR = Style(reverse=True)
STYLE_SOURCE = Style(bgcolor="grey30")              # bytes a selected match reads
STYLE_MATCH = {"derived": Style(color="cyan", bold=True),
               "set": Style(color="yellow", bold=True),
               "unbuilt": Style(color="magenta", bold=True)}
STYLE_MATCH_SEL = Style(color="black", bgcolor="yellow", bold=True)
STYLE_MATCH_ALT = Style(bgcolor="grey19")      # every other match of a run side by side
STYLE_LIT_TICK = {"derived": Style(color="green", dim=True),
                  "set": Style(color="yellow", dim=True),
                  "unbuilt": Style(color="magenta", dim=True)}
STYLE_EOB = Style(color="magenta", bold=True)
# Byte constraints: a token whose bits land in a bad byte, a bad output byte.
STYLE_BAD = Style(color="red", bold=True)
STYLE_BAD_BYTE = Style(underline=True, color="red")
BAD_TICK = "×"
# PNG scanlines on the tape.
STYLE_FILTER = Style(bgcolor="#3a2c00", underline=True)     # a row's filter-type byte
STYLE_FILTER_BAD = Style(bgcolor="#5a0000", underline=True)  # ... over 4
STYLE_PIXEL_ALT = Style(bgcolor="grey15")                    # every other pixel
STYLE_GUTTER_ROW = Style(color="#b08a30")
STYLE_GUTTER_ROW_CUR = Style(color="#ffc040", bold=True)
STYLE_BLOCK_EDGE = Style(color="white", bold=True)          # ▲bN: a block starts (PNG)
STYLE_EMPTY_BLOCK = Style(color="grey62", italic=True)      # ╌╌ b1: an empty ... block ╌╌
STYLE_GUTTER = Style(color="grey42")
STYLE_GUTTER_CUR = Style(color="white", bold=True)

LEGEND = [
    ("derived literal", BYTE_STYLES[("literal", "derived")]),
    ("derived copy", BYTE_STYLES[("copy", "derived")]),
    ("hand-set", BYTE_STYLES[("literal", "set")]),
    ("not what was built", BYTE_STYLES[("literal", "unbuilt")]),
    ("from before the start", STYLE_FAR),
]


def _centre(label: str, width: int, fill: str = "─") -> str:
    pad = width - len(label)
    left = pad // 2
    return fill * left + label + fill * (pad - left)


def match_label(length: int, distance: int, width: int) -> str:
    """A back-reference drawn across the bytes it produces (ToeKnife's)."""
    if width <= 0:
        return ""
    label = f"{length},{distance}"
    if width >= len(label) + 4:
        return "◀" + _centre(label, width - 2) + "▶"
    if width >= len(label):
        return _centre(label, width)
    back = f"←{distance}"
    if width >= len(back):
        return _centre(back, width)
    short = str(distance)
    if width >= len(short):
        return _centre(short, width)
    return "─" * width
