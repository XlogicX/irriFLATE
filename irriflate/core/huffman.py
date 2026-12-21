"""Canonical Huffman codes (RFC 1951 section 3.2.2), built whatever the lengths.

Copied from ToeKnife and changed in one important way: ToeKnife refuses to
build an oversubscribed table, because a decoder can't use one. irriflate has to
build them, because writing one on purpose is the point.

The RFC's construction hands out codes per length in symbol order. When a table
is oversubscribed, the codes for some length run past the largest value that
length can hold. Those codes are wrapped to their length (so they collide with
other codes) and the symbols are listed in `wrapped`. What gets written is
well defined; what a decoder makes of it is a decoder policy.

Decoding uses a flat lookup table indexed by the next max_bits bits. When codes
collide, the first symbol (in canonical order) to claim a slot keeps it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .bitreader import BitEOF, BitReader
from .tables import FIXED_DIST_LENGTHS, FIXED_LITLEN_LENGTHS, MAX_CODE_BITS

# Code space is measured in units of 2**-15, the shortest share any code can
# own. A complete table uses exactly FULL.
FULL = 1 << MAX_CODE_BITS


class HuffmanError(Exception):
    pass


def _reverse(value: int, nbits: int) -> int:
    r = 0
    for _ in range(nbits):
        r = (r << 1) | (value & 1)
        value >>= 1
    return r


@dataclass
class HuffmanTable:
    """A canonical Huffman code built from per-symbol code lengths.

    lengths[sym] == 0 means the symbol has no code.
    """

    lengths: tuple[int, ...]
    codes: dict[int, tuple[int, int]] = field(default_factory=dict)  # sym -> (code, nbits)
    max_bits: int = 0
    used: int = 0                  # code space used, in units of 2**-15
    wrapped: tuple[int, ...] = ()  # symbols whose code overflowed its length
    _lut: list[int] = field(default_factory=list, repr=False)

    def __post_init__(self):
        self.lengths = tuple(self.lengths)
        for sym, length in enumerate(self.lengths):
            if not 0 <= length <= MAX_CODE_BITS:
                raise HuffmanError(
                    f"symbol {sym}: code length {length} is outside 0..{MAX_CODE_BITS}")
        used = [l for l in self.lengths if l]
        if not used:
            return
        self.max_bits = max(used)
        self.used = sum(FULL >> l for l in used)

        bl_count = [0] * (self.max_bits + 1)
        for l in used:
            bl_count[l] += 1
        next_code = [0] * (self.max_bits + 1)
        code = 0
        for b in range(1, self.max_bits + 1):
            code = (code + bl_count[b - 1]) << 1
            next_code[b] = code

        wrapped = []
        for sym, length in enumerate(self.lengths):
            if not length:
                continue
            c = next_code[length]
            next_code[length] += 1
            if c >= (1 << length):
                wrapped.append(sym)
                c &= (1 << length) - 1
            self.codes[sym] = (c, length)
        self.wrapped = tuple(wrapped)

    # ---- code space -------------------------------------------------------

    @property
    def n_codes(self) -> int:
        return len(self.codes)

    @property
    def empty(self) -> bool:
        return not self.codes

    @property
    def complete(self) -> bool:
        return self.used == FULL

    @property
    def incomplete(self) -> bool:
        return 0 < self.used < FULL

    @property
    def oversubscribed(self) -> bool:
        return self.used > FULL

    def kraft(self) -> tuple[int, int]:
        """Code space used as a reduced-enough fraction (numerator, 2**max_bits).

        Uses the table's own longest code as the denominator, which is how
        people read it: three 2-bit codes is 3/4, not 24576/32768.
        """
        if not self.max_bits:
            return 0, 1
        shift = MAX_CODE_BITS - self.max_bits
        return self.used >> shift, 1 << self.max_bits

    # ---- decoding ---------------------------------------------------------

    def _build_lut(self) -> None:
        lut = [0] * (1 << self.max_bits)
        for sym in sorted(self.codes, key=lambda s: (self.codes[s][1], s)):
            code, length = self.codes[sym]
            # The stream delivers a code MSB-first, so as an LSB-first peek it
            # appears bit-reversed. Fill every slot agreeing in the low
            # `length` bits, unless an earlier code already claimed it.
            rev = _reverse(code, length)
            packed = (sym << 5) | length
            for i in range(rev, 1 << self.max_bits, 1 << length):
                if not lut[i]:
                    lut[i] = packed
        self._lut = lut

    def decode(self, br: BitReader) -> tuple[int, int, int]:
        """Decode one symbol. Returns (symbol, nbits, code)."""
        if not self.max_bits:
            raise HuffmanError("decode from a table with no codes")
        if not self._lut:
            self._build_lut()
        packed = self._lut[br.peek(self.max_bits)]
        nbits = packed & 31
        if nbits == 0:
            raise HuffmanError("these bits are not a code in the table")
        if br.remaining < nbits:
            raise BitEOF
        br.skip(nbits)
        sym = packed >> 5
        return sym, nbits, self.codes[sym][0]

    def code_str(self, sym: int) -> str:
        code, nbits = self.codes[sym]
        return format(code, f"0{nbits}b")


_FIXED: dict[str, HuffmanTable] = {}


def fixed_tables() -> tuple[HuffmanTable, HuffmanTable]:
    """Fixed-mode tables, built once and shared."""
    if not _FIXED:
        _FIXED["litlen"] = HuffmanTable(FIXED_LITLEN_LENGTHS)
        _FIXED["dist"] = HuffmanTable(FIXED_DIST_LENGTHS)
    return _FIXED["litlen"], _FIXED["dist"]
