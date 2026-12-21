"""What a project file says, before anything is built from it.

Only what was written is here. A field that's absent is derived at build time;
a field that's present is hand-set, and keeps the line it came from so problems
can point back at it.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Value:
    """A hand-set value and where it was set. `source`: the path its bytes
    were read from (`file.dictionary file "PATH"`, P9), as written; `error`:
    why that file couldn't be read (the value is then empty)."""
    value: int | bytes
    line: int
    source: str = ""
    error: str = ""


@dataclass(slots=True)
class Op:
    """One length op: 'lens' (value), 'repeat', 'zeros', 'zeros17', 'zeros18' (count).

    `at`: an anchored op (`@98 zeros 138`): hand-set at that length entry,
    with derived ops filling around it. None: either one of a block's
    all-hand-set ops, or a derived one.
    """
    kind: str
    n: int
    line: int
    at: int | None = None


@dataclass(slots=True)
class Token:
    """One token, as written.

    kind: 'literal' (data), 'match' (length, distance), 'end',
          'code' (bits: a code given by its raw bits),
          'bits' (bits: raw bits, no meaning attached),
          'text' (data: plaintext; its tokens are derived by LZ77),
          'image' (length: the next N bytes of the PNG image data, or -1 for
                   the rest of it, as text)
    """
    kind: str
    line: int
    data: bytes = b""
    length: int = 0
    distance: int = 0
    bits: str = ""
    sym: int | None = None      # match: hand-set length symbol (258 as 284, or 286)
    dsym: int | None = None     # match: hand-set distance symbol (30 or 31: P15)
    from_text: bool = False     # derived from a `text` line, not written by hand


BLOCK_KINDS = ("stored", "fixed", "dynamic", "reserved")
BTYPE_OF = {"stored": 0, "fixed": 1, "dynamic": 2, "reserved": 3}


@dataclass(slots=True)
class Block:
    kind: str
    line: int
    set: dict[str, Value] = field(default_factory=dict)   # bfinal, btype, hlit, ...
    clc: dict[int, int] | None = None                     # code-length code lengths
    clc_line: int = 0
    ops: list[Op] = field(default_factory=list)
    litlen: dict[int, Value] = field(default_factory=dict)
    dist: dict[int, Value] = field(default_factory=dict)
    tokens: list[Token] = field(default_factory=list)
    image_take: int | None = None   # stored block: `image [N]` (-1: the rest)
    data: bytes | None = None                             # stored blocks
    data_line: int = 0
    lz77: str = "lazy"                                    # how `text` is tokenized
    ops_set: bool = False         # length ops hand-set (even if there are none)
    # Tables whose derived lengths fill the code space the hand-set ones leave,
    # instead of keeping their optimal lengths: 'litlen', 'dist', 'clc'.
    # (A lambda: inside this class, `set` is the field above, not the builtin.)
    fill: "set[str]" = field(default_factory=lambda: set())
    # Which source lines hold which group of statements, for editing:
    # 'field:<name>', 'clc', 'litlen', 'dist', 'ops', 'data', 'tokens'.
    groups: dict[str, list[int]] = field(default_factory=dict)
    last_line: int = 0                                    # last line of the block

    def asks(self, name: str) -> bool:
        """Whether a table ('litlen', 'dist', 'clc') has a `?` symbol: one
        that gets a code whatever the data, its length chosen by fill."""
        if name == "clc":
            return any(v is None for v in (self.clc or {}).values())
        return any(v.value is None for v in getattr(self, name).values())

    def fills(self, name: str) -> bool:
        """Whether a table's derived lengths fill the space the hand-set
        ones leave: fill mode is on, or it has a `?` symbol (only fill can
        give that a length, so such a table is filled either way; T12.1)."""
        return name in self.fill or self.asks(name)


@dataclass(slots=True)
class Patch:
    """A raw bit edit, applied after everything else is built.

    Anchored to a field (its address) plus a bit offset into it, so it follows
    the field when things before it change size.
    op: 'overwrite' / 'insert' (bits) or 'delete' (count bits).
    """
    address: str
    offset: int
    op: str
    bits: str
    count: int
    line: int


@dataclass(slots=True)
class Chunk:
    """A PNG chunk statement, in file order.

    kind 'raw': `chunk TYPE BYTES`, written exactly (any type, IHDR and IDAT
    included). 'ihdr', 'iend': where the built IHDR / IEND go (`omit` leaves
    it out). 'idat': where the next piece of the zlib stream goes; the last
    `idat` takes every piece left. Whatever isn't written is placed by
    default: IHDR first, IDAT after the last chunk before IEND, IEND last.
    """
    kind: str
    line: int
    ctype: bytes = b""
    data: bytes = b""
    omit: bool = False
    last_line: int = 0              # last line of its statements (indented data)
    # P8: `stream FILE` lines under the chunk. Each (path, line) builds that
    # project and appends its zlib stream (a PNG's IDATs joined) to the data,
    # after c.data, in order. Resolved at build time, so the file can change.
    streams: list = field(default_factory=list)


@dataclass(slots=True)
class ImageSpec:
    """A PNG's image as pixels: the `image` group.

    rows: each image row's raw sample bytes, top to bottom (full rows, also
    when interlaced: irriflate splits them into Adam7 passes). The filtered
    scanlines, filter bytes included, are derived from them; blocks take that
    data with `image` statements. A `filter` sets the filter for all rows or
    one ('3', or '3:4' for pass 3's row at y 4); `byte` hand-sets one byte of
    the filtered data, filter bytes included, and wins over everything.
    """
    line: int
    last_line: int
    rows: list[Value] = field(default_factory=list)
    default: Value | None = None                      # filter name for every row
    filters: dict[str, Value] = field(default_factory=dict)
    bytes: dict[int, Value] = field(default_factory=dict)


@dataclass(slots=True)
class Constraint:
    """A rule the built bytes should meet. Checked and reported, never enforced.

    scope: 'deflate' (the DEFLATE stream), 'file' (everything built, container
    too) or 'output' (what the stream inflates to). lo..hi is an inclusive
    range of offsets in that scope, or the whole of it. The rule is either a
    set of allowed byte values (`allowed`, named `rule`), or `==` another
    scope (`other`): byte i of one must equal byte i of the other.
    """
    scope: str
    rule: str                       # 'printable', ..., 'bytes 20-7e,0a', '== output'
    line: int
    lo: int | None = None
    hi: int | None = None
    allowed: frozenset[int] | None = None
    other: str | None = None

    def text(self) -> str:
        rng = f" {self.lo}..{self.hi}" if self.lo is not None else ""
        return f"constrain {self.scope}{rng} {self.rule}"


@dataclass(slots=True)
class Project:
    container: str = "raw"
    container_line: int = 0
    fields: dict[str, Value] = field(default_factory=dict)  # container fields
    blocks: list[Block] = field(default_factory=list)
    patches: list[Patch] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)       # PNG chunk statements
    image: ImageSpec | None = None                           # PNG pixels, `image` group
    # gzip: where members 1, 2, ... start, as the index of their first block
    # (member 0 starts at block 0). A `member` line, in file order.
    members: list[Value] = field(default_factory=list)      # value: first block; line
    # session (P11): where each `message` starts, as the index of its first
    # (content) block. A `message` line, in file order; member 0 is implicit
    # at block 0. Each message is a content block plus a derived sync-flush
    # stored block (an empty block, BFINAL 0, ending 00 00 ff ff), so block
    # 2k is message k's content and 2k+1 its sync flush.
    messages: list[Value] = field(default_factory=list)     # value: content block; line
    path: str = ""

    def flush_of(self, bi: int) -> int | None:
        """In a session, the message whose derived sync flush block bi is
        (block 2k+1 ends message k); else None. A sync flush has no line of
        its own: its Block borrows the next `message` line (the last one
        the last message's last line), so nothing may be written there."""
        if self.container == "session" and bi % 2 == 1 and 0 <= bi < len(self.blocks):
            return bi // 2
        return None
