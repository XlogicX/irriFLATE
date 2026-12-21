"""LSB-first bit writer, the mirror of bitreader.

DEFLATE packs bits from the least significant bit of each byte up. Integers
(extra bits, HLIT, LEN, ...) go in LSB-first; Huffman codes go in MSB-first.
Both live here, same as in the reader.

Every write can be labelled. The writer keeps a list of spans, one per labelled
write, so later stages can say exactly which bits a field became.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(slots=True)
class Span:
    """A labelled run of written bits, [start, end) in bit positions."""
    label: str
    start: int
    end: int

    @property
    def nbits(self) -> int:
        return self.end - self.start


def _check(value: int, n: int) -> None:
    if n < 0 or not 0 <= value < (1 << n):
        raise ValueError(f"{value} does not fit in {n} bits")


# Each (value, width) as its bits, made once: writing is then one append.
# Huffman codes are at most 15 bits, so the code cache stays small; ints are
# cached up to 16 bits wide (a stored block's LEN).
_LSB: dict[tuple[int, int], bytes] = {}
_MSB: dict[tuple[int, int], bytes] = {}
_DIGITS = bytes.maketrans(b"\x00\x01", b"01")


class BitWriter:
    def __init__(self) -> None:
        self.bits = bytearray()          # one entry per bit, 0 or 1
        self.spans: list[Span] = []

    @property
    def pos(self) -> int:
        return len(self.bits)

    def int(self, value: int, n: int, label: str | None = None) -> None:
        """Write n bits of value, least significant first."""
        bits = _LSB.get((value, n))
        if bits is None:
            _check(value, n)
            bits = bytes((value >> i) & 1 for i in range(n))
            if n <= 16:
                _LSB[(value, n)] = bits
        start = len(self.bits)
        self.bits += bits
        if label is not None:
            self.spans.append(Span(label, start, start + n))

    def code(self, code: int, n: int, label: str | None = None) -> None:
        """Write an n-bit Huffman code, most significant bit first."""
        bits = _MSB.get((code, n))
        if bits is None:
            _check(code, n)
            bits = bytes((code >> i) & 1 for i in range(n - 1, -1, -1))
            _MSB[(code, n)] = bits
        start = len(self.bits)
        self.bits += bits
        if label is not None:
            self.spans.append(Span(label, start, start + n))

    def bitstr(self, s: str, label: str | None = None) -> None:
        """Write '0'/'1' characters in stream order, first character first."""
        start = self.pos
        for ch in s:
            if ch not in "01":
                raise ValueError(f"not a bit: {ch!r}")
            self.bits.append(ord(ch) - 48)
        if label is not None:
            self.spans.append(Span(label, start, self.pos))

    def raw(self, data: bytes, label: str | None = None) -> None:
        """Write whole bytes. Each byte goes in LSB-first, as on disk."""
        start = self.pos
        for b in data:
            for i in range(8):
                self.bits.append((b >> i) & 1)
        if label is not None:
            self.spans.append(Span(label, start, self.pos))

    def extend(self, other: "BitWriter", prefix: str = "") -> None:
        """Append another writer's bits and spans, shifting the spans."""
        base = self.pos
        self.bits += other.bits
        for s in other.spans:
            self.spans.append(Span(prefix + s.label, s.start + base, s.end + base))

    @contextmanager
    def span(self, label: str):
        """Label everything written inside the block as one span."""
        start = self.pos
        yield
        self.spans.append(Span(label, start, self.pos))

    def pad_bits(self) -> int:
        """How many bits it takes to reach the next byte boundary."""
        return (-self.pos) % 8

    def to_bytes(self) -> bytes:
        """Pack into bytes. A partial last byte is padded with zero bits."""
        # Bit p is worth 2**p in one little-endian number: read the bits as
        # binary digits, last first.
        if not self.bits:
            return b""
        digits = self.bits.translate(_DIGITS)[::-1]
        return int(digits, 2).to_bytes((len(self.bits) + 7) // 8, "little")
