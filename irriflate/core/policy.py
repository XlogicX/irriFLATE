"""Decoder policies: the choices a decoder makes where the format doesn't.

irriflate writes streams no encoder would, and decoders disagree about them.
The read-back decoder doesn't pretend there's one answer. It takes a Policy,
and each real decoder is (roughly) a preset of one.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Policy:
    # A match reaching before the first output byte.
    #   'error'      stop (modern zlib)
    #   'zeros'      copy zero bytes (old GNU gzip, watched in gdb)
    #   'dictionary' copy from `dictionary`, a preset dictionary (zlib FDICT)
    too_far: str = "zeros"
    dictionary: bytes = b""
    # With 'dictionary': a match reaching before the dictionary too.
    #   'zeros'      copy zero bytes there
    #   'error'      stop (zlib given a preset dictionary: H4.4)
    past_dictionary: str = "zeros"

    # A table that leaves code space unused.
    #   'reject'     stop, except a lone 1-bit code (zlib)
    #   'accept'     decode with it; a bit pattern with no code stops there
    incomplete: str = "accept"

    # A table that claims more code space than exists.
    #   'reject'     stop (zlib, and every reader experiment 5a found)
    #   'first'      decode anyway; on a collision the first canonical code wins
    #                (irriflate's own reading: no reader here decodes one)
    oversubscribed: str = "first"

    # A literal/length table with no code for end-of-block (256): the block
    # can never end.
    #   'reject'     stop at the header (zlib: "invalid code -- missing
    #                end-of-block", before it builds the table)
    #   'accept'     read on until the bits run out (7-Zip does; with a
    #                complete table gzip, busybox, libdeflate, funzip too: 6a)
    missing_end: str = "accept"

    # HLIT over 286 or HDIST over 30. The 5-bit fields can say 288 and 32.
    #   'reject'     stop (zlib: "too many length or distance symbols")
    #   'accept'     read that many lengths
    over_count: str = "accept"

    # A stored block whose NLEN isn't the complement of LEN.
    #   'reject'     stop (zlib, and every reader experiment 6b ran)
    #   'trust-len'  copy LEN bytes anyway (irriflate's own: no reader here does)
    bad_nlen: str = "trust-len"

    # Literal/length symbols 286 and 287 and distance symbols 30 and 31:
    # codes a fixed table has (a dynamic one can give them codes too) that
    # mean nothing in RFC 1951. What readers do (experiment 6b): libdeflate
    # reads 286 and 287 as length 258 (symbol 285's, no extra bits) and 30
    # and 31 as 29 (24577 + 13 extra bits); 7-Zip reads 286 and 287 as length
    # 3 (base 0, no extra bits) and stops at 30 and 31; zlib, gzip, busybox
    # and funzip stop at all four.
    #   'reject'      stop (zlib)
    #   'libdeflate'  read them as libdeflate does (P15)
    # Length 258 as 284 + 31 isn't one of them: every reader takes it, and so
    # does the read-back (a note says so).
    no_meaning: str = "libdeflate"

    # A code-length sequence that doesn't add up: repeat (16) with nothing
    # before it, or a run past the end of HLIT + HDIST.
    #   'reject'     stop (zlib, and every reader experiment 6a ran on a run
    #                past the end)
    #   'repair'     repeat a 0 (gzip, busybox and funzip do, 6a), cut the
    #                run short (irriflate's own: no reader here does), and
    #                carry on
    bad_lengths: str = "repair"

    def with_(self, **kw) -> "Policy":
        return replace(self, **kw)


# Read back as far as possible, reporting everything on the way.
PERMISSIVE = Policy()

# What zlib's inflate does.
ZLIB = Policy(too_far="error", incomplete="reject", oversubscribed="reject",
              over_count="reject", bad_nlen="reject", bad_lengths="reject",
              past_dictionary="error", missing_end="reject", no_meaning="reject")
