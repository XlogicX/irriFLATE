"""Constants from RFC 1951 (DEFLATE Compressed Data Format Specification v1.3)."""

# Section 3.2.5 -- length codes 257..285
LENGTH_BASE = (
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
    35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258,
)
LENGTH_EXTRA = (
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
    3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
)

# Section 3.2.5 -- distance codes 0..29.  Codes 30 and 31 never occur in valid
# data, but they *are* representable in fixed mode, so irriflate can write them.
DISTANCE_BASE = (
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
    257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
)
DISTANCE_EXTRA = (
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
    7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
)

# Section 3.2.7 -- the shuffled order code-length code lengths arrive in
CODE_LENGTH_ORDER = (16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15)

# Section 3.2.6 -- fixed Huffman code lengths.
#
# The distance table is 32 entries, not 30.  Codes 30/31 are included so that
# they can be written on purpose, and so that reading one is reported as an
# invalid symbol rather than a decode failure.
FIXED_LITLEN_LENGTHS = tuple([8] * 144 + [9] * 112 + [7] * 24 + [8] * 8)
FIXED_DIST_LENGTHS = tuple([5] * 32)


# Literal/length symbols 286 and 287 and distance symbols 30 and 31 mean
# nothing in RFC 1951. libdeflate reads 286 and 287 as 285 (length 258, no
# extra bits) and 30 and 31 as 29 (24577, 13 extra bits): experiment 6b. A
# token that sends one (`match 258 1 sym 286`, `dsym 30`: P15) is written that
# way, and the permissive read-back reads it that way.
def length_reading(sym: int) -> tuple[int, int]:
    """A length symbol's (base, extra bits): 286 and 287 as libdeflate reads them."""
    i = min(sym, 285) - 257
    return LENGTH_BASE[i], LENGTH_EXTRA[i]


def distance_reading(sym: int) -> tuple[int, int]:
    """A distance symbol's (base, extra bits): 30 and 31 as libdeflate reads them."""
    i = min(sym, 29)
    return DISTANCE_BASE[i], DISTANCE_EXTRA[i]

MAX_CODE_BITS = 15          # no DEFLATE Huffman code exceeds 15 bits
MAX_WINDOW = 32768          # LZ77 sliding window
END_OF_BLOCK = 256

BTYPE_STORED = 0
BTYPE_FIXED = 1
BTYPE_DYNAMIC = 2
BTYPE_RESERVED = 3

BTYPE_NAMES = {
    BTYPE_STORED: "stored",
    BTYPE_FIXED: "fixed",
    BTYPE_DYNAMIC: "dynamic",
    BTYPE_RESERVED: "reserved",
}

