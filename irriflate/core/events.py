"""Decoded structure, annotated with the exact bits it came from.

Copied from ToeKnife and trimmed: no tape or unknown bytes, since everything
irriflate reads back is a stream it just wrote. Added: the problems found on
the way, because the read-back keeps going where a normal inflate would stop.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .words import char_word


@dataclass(slots=True)
class BitField:
    """One named run of bits and what it decoded to."""
    label: str
    start: int
    end: int
    detail: str = ""

    @property
    def nbits(self) -> int:
        return self.end - self.start


@dataclass(slots=True)
class Item:
    """One thing in the stream, in a form both sides can compare.

    The assembler lists what it wrote and the read-back lists what it read,
    both as Items, so "where do they part ways" is a walk down two lists.
    key: ('bfinal', 1), ('hlit', 263), ('clc', 18, 2), ('op', sym, n),
         ('pad', v), ('len', n), ('nlen', n), ('literal', b),
         ('match', length, distance, length_symbol, distance_symbol), ('eob',),
         ('raw', bits)
    For an op, n is the length for symbols 0..15 and the run count for 16..18.
    """
    start: int
    end: int
    key: tuple
    label: str = ""


@dataclass(slots=True)
class Problem:
    """Something a decoder could object to.

    severity: 'error' stops at least some decoders; 'odd' decodes but is
    something an encoder would never write; 'note' is information.
    `where` is a field address when the problem is about a built field, or
    empty when only a bit position is known.
    """
    severity: str
    message: str
    where: str = ""
    bit: int | None = None
    line: int | None = None

    def __str__(self) -> str:
        loc = []
        if self.line is not None:
            loc.append(f"line {self.line}")
        if self.where:
            loc.append(self.where)
        if self.bit is not None:
            loc.append(f"bit {self.bit}")
        head = f"{self.severity}: " + (f"{', '.join(loc)}: " if loc else "")
        return head + self.message


@dataclass(slots=True)
class Symbol:
    """A literal, a match, or an end-of-block marker, as read back."""
    kind: str                       # 'literal' | 'match' | 'eob'
    out_pos: int
    bit_start: int
    bit_end: int
    block: int = 0
    literal: int | None = None
    length: int | None = None
    distance: int | None = None
    fields: tuple[BitField, ...] = ()
    # Which alphabet entry carried it. Length 258 can be symbol 285, or 284
    # with its extra bits maxed; the meaning doesn't say which.
    code_sym: int | None = None     # litlen alphabet
    dist_sym: int | None = None     # distance alphabet, matches only

    @property
    def out_len(self) -> int:
        if self.kind == "literal":
            return 1
        if self.kind == "match":
            return self.length or 0
        return 0

    @property
    def nbits(self) -> int:
        return self.bit_end - self.bit_start

    def label(self) -> str:
        if self.kind == "literal":
            v = self.literal
            return f"literal {char_word(v)}"
        if self.kind == "match":
            return f"match {self.length},{self.distance}"
        return "end of block"


@dataclass(slots=True)
class CodeLengthOp:
    """One instruction in a dynamic block's code-length sequence."""
    op: str                         # 'lens' | 'repeat' | 'zeros'
    value: int                      # the code length written
    count: int                      # how many entries it filled
    index: int                      # first entry filled
    bit_start: int
    bit_end: int
    code_sym: int = 0               # 0..18, which code-length symbol carried it


@dataclass(slots=True)
class BlockInfo:
    index: int
    bit_start: int
    bit_end: int = 0
    bfinal: int = 0
    btype: int = -1
    btype_name: str = "?"
    out_start: int = 0
    out_end: int = 0
    fields: list[BitField] = field(default_factory=list)
    clen_ops: list[CodeLengthOp] = field(default_factory=list)
    litlen: object | None = None            # HuffmanTable
    dist: object | None = None              # HuffmanTable
    codelen: object | None = None           # HuffmanTable for the length code
    hlit: int = 0
    hdist: int = 0
    hclen: int = 0
    stored_len: int = 0
    n_literals: int = 0
    n_matches: int = 0
    status: str = "ok"

    @property
    def nbits(self) -> int:
        return self.bit_end - self.bit_start


@dataclass(slots=True)
class Trace:
    """Everything one read-back produced."""
    data: bytes
    bit_start: int
    bit_end: int
    blocks: list[BlockInfo]
    symbols: list[Symbol]
    output: bytes
    status: str                     # 'end', or why it stopped
    error: str | None = None
    problems: list[Problem] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "end"

    @property
    def bits_left(self) -> int:
        return len(self.data) * 8 - self.bit_end
