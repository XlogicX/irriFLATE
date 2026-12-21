"""Editing a project file: what `irriflate set/release/fill/freeze/cut/bits` do.

Edits work on the file's text, not on a model written back out, so comments
and layout survive. Each block's statements fall into groups (a scalar field,
`clc`, `litlen`, `dist`, the length ops, the tokens, the data). An edit
regenerates only the group it touches; everything else stays as written. A
scalar field's line keeps its trailing comment.

Every edit is checked by parsing and building the result. If that fails,
nothing is changed.

Addresses are the ones the problem list and `fields` use:
    gzip.os, trailer.crc, ...           container fields
    b0.hlit, b0.bfinal, b0.lz77, ...     block fields
    b0.litlen[97], b0.litlen['a'], b0.litlen[32..126], b0.dist[3], b0.clc[18]
    b0.ops[4]                            a hand-set length op
    b0.tok@26                            the token starting at output position 26
    b0.litlen, b0.dist, b0.clc, b0.ops, b0.header, b0.tokens, b0
                                         whole groups, for release / freeze / fill
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass

from ..core.huffman import FULL
from ..core.tables import CODE_LENGTH_ORDER, END_OF_BLOCK
from ..core.tokenbits import match_text
from ..derive.fill import FillError, fill_lengths
from .assemble import Build, BuildError, build
from .containers import FIELDS, field_spec
from .model import BTYPE_OF, Block, Op, Project, Token
from .parse import (_OP_RANGES, ParseError, _int, _ranged, _split, _statement, _symbols,
                    length_or_code, parse)
from ..core.words import char_word, nof


class EditError(Exception):
    pass


_ADDR = re.compile(r"^b(\d+)(?:\.([a-z0-9]+)(?:\[(.+)\]|@(\d+))?)?$")
_SCALARS = ("bfinal", "btype", "hlit", "hdist", "hclen", "len", "nlen", "pad", "lz77")
# Where a group goes in a block when it isn't there yet.
_ORDER = ["field:bfinal", "field:btype", "field:lz77", "fill", "field:hlit", "field:hdist",
          "field:hclen", "field:pad", "field:len", "field:nlen", "clc", "litlen", "dist",
          "ops", "data", "tokens"]


@dataclass
class Address:
    block: int | None           # None: a container field
    name: str                   # field / group name, or the container address
    index: str | None = None    # [..] contents
    pos: int | None = None      # @N


def parse_address(text: str) -> Address:
    m = _ADDR.match(text)
    if m:
        name = m.group(2) or "block"
        return Address(int(m.group(1)), name, m.group(3),
                       int(m.group(4)) if m.group(4) is not None else None)
    if re.match(r"^b\d+\.", text):           # a block's, but not one of its forms
        raise EditError(f"not an address: {text!r} (a block's are bN.FIELD, "
                        "bN.TABLE[SYMBOL] or bN.tok@POSITION, like b0.hlit, "
                        "b0.litlen['e'], b0.tok@6)")
    if "." in text:
        return Address(None, text)
    raise EditError(f"not an address: {text!r}")


# ---- the document ----------------------------------------------------------------------

def _code_part(line: str) -> tuple[str, str]:
    """Split a line into code and its trailing comment (with the #)."""
    q = ""
    i = 0
    while i < len(line):
        c = line[i]
        if q:
            if c == "\\":
                i += 2
                continue
            if c == q:
                q = ""
        elif c in "\"'":
            q = c
        elif c == "#":
            return line[:i].rstrip(), line[i:]
        i += 1
    return line.rstrip(), ""


# A few recent builds by project text. One keystroke used to build the same
# text three times: the edit builds the old text (which the TUI already has),
# checks the new one by building it, and the TUI builds it again to draw it.
# Builds are only read after they're made, so sharing them is safe.
_BUILDS: "OrderedDict[tuple, tuple[Project, Build]]" = OrderedDict()


def cached_build(text: str, policy=None) -> tuple[Project, Build] | None:
    from ..core.policy import PERMISSIVE
    key = (text, id(policy or PERMISSIVE))
    hit = _BUILDS.get(key)
    if hit is not None:
        _BUILDS.move_to_end(key)
    return hit


# Past this many built items in all, only the newest two builds are kept
# (E4.8: four builds of 1,000 of the biggest blocks held 2.2 GB, and the
# cycle collector re-scanned them all on every keystroke). The newest two
# are the one on screen and the one an undo goes back to.
_BUILD_ITEMS = 500_000


def remember_build(text: str, project: Project, b: Build, policy=None) -> None:
    from ..core.policy import PERMISSIVE
    _BUILDS[(text, id(policy or PERMISSIVE))] = (project, b)
    while len(_BUILDS) > 4 or len(_BUILDS) > 2 and \
            sum(len(bb.items) for _p, bb in _BUILDS.values()) > _BUILD_ITEMS:
        _BUILDS.popitem(last=False)


class Doc:
    def __init__(self, text: str, path: str = ""):
        self.path = path
        self.lines = text.split("\n")
        self.changes: list[str] = []
        # Later matches _keep_the_rest re-aimed and split, for one message,
        # and those it left as they were because their block's table can't
        # code what keeping their bytes needs (T12.12: a frozen table): (block,
        # position, distance, the bytes it makes now, the bytes with no code).
        self.kept = [0, 0]
        self.left: list[tuple[int, int, int, bytes, list[int]]] = []
        self.p = self._parse()

    def _parse(self) -> Project:
        try:
            return parse(self.text(), self.path)
        except ParseError as e:
            # Almost always a value someone typed: say what's wrong with it
            # first, then the line the edit wrote (its number alone meant
            # nothing to whoever typed the value).
            wrote = self.lines[e.line - 1].strip() if 0 < e.line <= len(self.lines) else ""
            if len(wrote) > 60:
                wrote = wrote[:57] + "..."
            raise EditError(f"{e.message}" + (f" (in: {wrote})" if wrote else "")) from None

    def text(self) -> str:
        return "\n".join(self.lines)

    def reparse(self) -> None:
        self.p = self._parse()

    def block(self, i: int) -> Block:
        if not 0 <= i < len(self.p.blocks):
            raise EditError(f"there's no block {i} (blocks are b0..b{len(self.p.blocks) - 1})")
        return self.p.blocks[i]

    def build(self) -> Build:
        hit = cached_build(self.text())
        if hit is not None:
            return hit[1]
        try:
            b = build(self.p)
        except BuildError as e:
            # As with a parse error: what's wrong, then the line the edit
            # wrote, not its number (nobody typed line 3).
            wrote = self.lines[e.line - 1].strip() if 0 < e.line <= len(self.lines) else ""
            if len(wrote) > 60:
                wrote = wrote[:57] + "..."
            raise EditError(f"that doesn't build: {e.message}"
                            + (f" (in: {wrote})" if wrote else "")) from None
        remember_build(self.text(), self.p, b)
        return b

    # ---- groups --------------------------------------------------------------

    def replace_group(self, bi: int, group: str, new: list[str]) -> None:
        if self.p.flush_of(bi) is not None:     # its lines would land in a message
            raise EditError(flush_words(self.p, bi))
        b = self.block(bi)
        old = [ln for ln in b.groups.get(group, []) if ln != b.line]
        if old:
            at = min(old) - 1
            for ln in sorted(old, reverse=True):
                del self.lines[ln - 1]
        else:
            at = self._insert_at(b, group)
        self.lines[at:at] = new
        self.reparse()

    def _insert_at(self, b: Block, group: str) -> int:
        """Index in self.lines where a missing group should go."""
        if group in ("tokens", "data"):
            return b.last_line
        rank = _ORDER.index(group)
        before = [ln for g, lns in b.groups.items() if g in _ORDER and _ORDER.index(g) < rank
                  for ln in lns if ln != b.line]
        return max(before) if before else b.line

    def set_scalar(self, bi: int, name: str, value: str | None) -> None:
        """Hand-set a block field's line, or with value None remove it."""
        if self.p.flush_of(bi) is not None:
            raise EditError(flush_words(self.p, bi, name, value))
        b = self.block(bi)
        g = f"field:{name}"
        lines = b.groups.get(g, [])
        comment = ""
        if name == "bfinal":
            head, cmt = _code_part(self.lines[b.line - 1])
            words = head.split()
            if words[-1] == "final":
                self.lines[b.line - 1] = " ".join(words[:-1]) + (f"  {cmt}" if cmt else "")
        for ln in sorted((l for l in lines if l != b.line), reverse=True):
            comment = _code_part(self.lines[ln - 1])[1] or comment
        self.reparse()
        new = [] if value is None else [f"  {name} {value}" + (f"  {comment}" if comment else "")]
        self.replace_group(bi, g, new)


# A sync flush's fields, as wide as a patch over them writes.
_FLUSH_BITS = {"bfinal": 1, "btype": 2, "len": 16, "nlen": 16}


def flush_words(p: Project, bi: int, name: str | None = None,
                value: str | None = None) -> str:
    """Why an edit can't write block bi's lines: it's a session's derived
    sync flush (the fuzz find after P15: `set b3.btype=0` wrote `btype 0`
    under the next `message` line, making that message stored, and `kind
    b4 stored` crashed). A patch is the way to change its bits."""
    k = p.flush_of(bi)
    eg = f"bits b{bi}.bfinal overwrite 0b0"
    if name in _FLUSH_BITS and value is not None:
        try:
            v = int(value, 0)
        except ValueError:
            v = -1
        if 0 <= v < 1 << _FLUSH_BITS[name]:     # stream order: its lowest bit first
            eg = f"bits b{bi}.{name} overwrite 0b" + "".join(
                str(v >> i & 1) for i in range(_FLUSH_BITS[name]))
    # Short enough for the status line at 80x24 to show the way out.
    return (f"b{bi} is message {k}'s sync flush, derived: an empty stored block with no line "
            f"of its own to set. A raw bit patch changes its bits (ctrl+k), like {eg}")


def _refuse_flush(doc: Doc, command: str, args: list[str]) -> None:
    """A command aimed at a session's sync flush by address, refused before
    it starts (its own refusals would say "f6 changes its type", and f6
    can't either)."""
    if doc.p.container != "session" or command not in ("set", "freeze", "fill", "op",
                                                         "kind", "align"):
        return
    for arg in args[:1] if command in ("op", "kind", "align") else args:
        address, _eq, value = arg.partition("=")
        m = re.match(r"^b(\d+)(?:\.(\w+))?", address.strip())
        if m and doc.p.flush_of(int(m.group(1))) is not None:
            raise EditError(flush_words(doc.p, int(m.group(1)), m.group(2),
                                        value.strip() if command == "set" else None))


# ---- formatting statements ----------------------------------------------------------------

def quote(data: bytes) -> str:
    from ..disasm import quote as q
    return q(data)


def bytes_text(data: bytes, run: int = 16) -> str:
    """Bytes as a project value that reads back the same, a run of `run` or
    more of one byte written `hex 00*31329` (quote() spells out every byte:
    a 31 KB dictionary of zeros was a 125,000-character line). Starts with
    `"` or `hex`, so a prompt that takes bare words as text knows it."""
    parts: list[str] = []
    i, n = 0, len(data)
    while i < n:
        j = i
        while j < n and data[j] == data[i]:
            j += 1
        if j - i >= run:
            word = f"{data[i]:02x}*{j - i}"
            if parts and parts[-1].startswith("hex "):
                parts[-1] += " " + word
            else:
                parts.append("hex " + word)
            i = j
            continue
        k = j
        while k < n:                         # up to where the next long run starts
            m = k
            while m < n and data[m] == data[k]:
                m += 1
            if m - k >= run:
                break
            k = m
        if _texty(data[i:k]):
            parts.append(quote(data[i:k]))
        else:
            # E2.6: binary as hex, as disasm writes it (2b's file.tail, zeros
            # and a gzip member, came back "\x00\x00...9\xc8,V\xc8\xc9...").
            word = " ".join(_hex_words(data[i:k]))
            if parts and parts[-1].startswith("hex "):
                parts[-1] += " " + word
            else:
                parts.append("hex " + word)
        i = k
    return " ".join(parts) or '""'


def _texty(data: bytes) -> bool:
    """Mostly printable text, so quoted reads better than hex (disasm's rule
    for chunk data, but a NUL counts as binary here)."""
    return sum(0x20 <= c < 0x7F or c in (9, 10, 13) for c in data) * 4 >= len(data) * 3


def _hex_words(data: bytes, run: int = 8) -> list[str]:
    """Hex, a run of `run` or more of one byte as `00*8`."""
    words, i, n = [], 0, len(data)
    while i < n:
        j = i
        while j < n and data[j] == data[i]:
            j += 1
        if j - i >= run:
            words.append(f"{data[i]:02x}*{j - i}")
            i = j
            continue
        k = j
        while k < n:
            m = k
            while m < n and data[m] == data[k]:
                m += 1
            if m - k >= run:
                break
            k = m
        words.append(data[i:k].hex())
        i = k
    return words


def _lv(v) -> str:
    """A length, a pinned code (stored as bits) written back as 0b..., or ?
    for a symbol whose length fill chooses."""
    if v is None:
        return "?"
    return f"0b{v}" if isinstance(v, str) and not v.startswith("0b") else str(v)


def length_lines(name: str, table: dict[int, int]) -> list[str]:
    out, syms = [], sorted(table)
    i = 0
    while i < len(syms):
        j = i
        while j + 1 < len(syms) and syms[j + 1] == syms[j] + 1 and \
                table[syms[j + 1]] == table[syms[i]]:
            j += 1
        if isinstance(table[syms[i]], str):
            j = i                               # a pin is for one symbol
        span = f"{syms[i]}" if i == j else f"{syms[i]}..{syms[j]}"
        out.append(f"  {name} {span} {_lv(table[syms[i]])}")
        i = j + 1
    return out


def clc_lines(clc: dict[int, int]) -> list[str]:
    if not clc:
        return []
    order = [s for s in CODE_LENGTH_ORDER if s in clc]
    return ["  clc " + " ".join(f"{s}:{_lv(clc[s])}" for s in order)]


def _length_runs(vals: list[int]) -> list[tuple[str, int]]:
    """Code lengths as `lens` words: (word, how many entries it writes).
    Three or more of a kind are `L*N`."""
    parts, i = [], 0
    while i < len(vals):
        j = i
        while j < len(vals) and vals[j] == vals[i]:
            j += 1
        n = j - i
        parts.append((f"{vals[i]}*{n}" if n > 2 else " ".join([str(vals[i])] * n), n))
        i = j
    return parts


def _anchored_lines(ops: list[Op]) -> list[str]:
    """Anchored ops as `@ENTRY` lines. `lens` ops at consecutive entries share
    a line (`@0 lens 8*232 9*24`), so one edit doesn't become 316 lines."""
    out, i = [], 0
    while i < len(ops):
        o = ops[i]
        if o.kind != "lens":
            out.append(f"  @{o.at} {o.kind} {o.n}")
            i += 1
            continue
        j = i + 1
        while j < len(ops) and ops[j].kind == "lens" and ops[j].at == ops[j - 1].at + 1:
            j += 1
        at, line = o.at, []
        for word, n in _length_runs([x.n for x in ops[i:j]]):
            if line and len(" ".join(w for w, _ in line)) + len(word) > 60:
                out.append(f"  @{at} lens " + " ".join(w for w, _ in line))
                at += sum(k for _, k in line)
                line = []
            line.append((word, n))
        out.append(f"  @{at} lens " + " ".join(w for w, _ in line))
        i = j
    return out


def op_lines(ops: list[Op]) -> list[str]:
    """Hand-set ops as lines. Anchored ones (op.at set) are `@ENTRY` lines,
    and need no bare `ops` when there are none."""
    if ops and all(o.at is not None for o in ops):
        return _anchored_lines(ops)
    if not ops:
        return ["  ops"]
    out, lens = [], []

    def flush():
        if not lens:
            return
        parts, i = [], 0
        while i < len(lens):
            j = i
            while j < len(lens) and lens[j] == lens[i]:
                j += 1
            n = j - i
            parts.append(f"{lens[i]}*{n}" if n > 2 else " ".join([str(lens[i])] * n))
            i = j
        line = []
        for part in parts:
            line.append(part)
            if len(" ".join(line)) > 60:
                out.append("  lens " + " ".join(line))
                line = []
        if line:
            out.append("  lens " + " ".join(line))
        lens.clear()

    for op in ops:
        if op.kind == "lens":
            lens.append(op.n)
            continue
        flush()
        out.append(f"  {op.kind} {op.n}")
    flush()
    return out


def token_lines(tokens: list[Token]) -> list[str]:
    out, run = [], bytearray()

    def flush():
        for i in range(0, len(run), 48):
            out.append(f"  literal {quote(bytes(run[i:i + 48]))}")
        run.clear()

    for t in tokens:
        if t.kind == "literal":
            run += t.data
            continue
        flush()
        if t.kind == "match":
            out.append("  " + match_text(t.length, t.distance, t.sym, t.dsym))
        elif t.kind == "end":
            out.append("  end")
        elif t.kind in ("code", "bits"):
            out.append(f"  {t.kind} 0b{t.bits}")
        elif t.kind == "text":
            for i in range(0, len(t.data), 48):
                out.append(f"  text {quote(t.data[i:i + 48])}")
        elif t.kind == "image":
            out.append("  image" + (f" {t.length}" if t.length >= 0 else ""))
    flush()
    return out


def data_lines(data: bytes) -> list[str]:
    return [f"  data {quote(data[i:i + 48])}" for i in range(0, len(data), 48)] or ['  data ""']


def _statement_tokens(value: str) -> list[Token]:
    """Tokens from statement text like 'match 3 4' or 'literal "ab"'."""
    if not value.strip():
        raise EditError("no token given: like 3,4 (a match), literal \"ab\" or end")
    tmp = Block("fixed", 0)
    try:
        _statement(tmp, _split(value, 0), 0)
    except ParseError as e:
        if e.message.startswith("unknown statement"):
            # Not "unknown statement ... in a fixed block": that block is
            # this parse's own, whatever the real one is (H5.14).
            raise EditError(f"{value!r} isn't a token: a token is like 3,4 (a match), "
                            "literal \"ab\" or end") from None
        raise EditError(f"bad token {value!r}: {e.message}") from None
    if not tmp.tokens:
        raise EditError(f"{value!r} isn't a token")
    return tmp.tokens


def _statement_op(value: str) -> list[Op]:
    if not value.strip():
        raise EditError("no length op given: like lens 4, repeat 3 or zeros 138")
    if re.match(r"^\s*\d", value):
        # E4.6: bare lengths are `lens` ops, the only op a number can be
        # (the TUI's insert prompt took "0*29" over its "lens " and said
        # "unknown statement '0*29'").
        value = "lens " + value.strip()
    tmp = Block("dynamic", 0)
    try:
        _statement(tmp, _split(value, 0), 0)
    except ParseError as e:
        raise EditError(f"bad length op {value!r}: {e.message}") from None
    if not tmp.ops:
        raise EditError(f"{value!r} isn't a length op")
    return tmp.ops


# ---- set / release ---------------------------------------------------------------------

def _container_line(doc: Doc, address: str) -> int | None:
    v = doc.p.fields.get(address)
    return v.line if v else None


def _set_container(doc: Doc, address: str, value: str | None) -> None:
    address = address.replace("png.idat[0].", "png.idat.").replace(
        "gzip[0].", "gzip.").replace("trailer[0].", "trailer.")
    m = _MEMBER_ADDR.match(address)
    if m and int(m.group(2)) > len(doc.p.members):
        raise EditError(f"there's no member {m.group(2)} (members are 0.."
                        f"{len(doc.p.members)}; `member add POS` makes one)")
    if address == "gzip.before" and doc.p.container == "gzip":
        from .containers import BEFORE_MEMBER_0
        raise EditError(BEFORE_MEMBER_0)
    if field_spec(doc.p.container, address) is None:
        known = ", ".join(FIELDS[doc.p.container]) or "none"
        raise EditError(f"{doc.p.container} has no field {address} (it has: {known})")
    ln = _container_line(doc, address)
    if ln:
        comment = _code_part(doc.lines[ln - 1])[1]
        if value is None:
            del doc.lines[ln - 1]
            i = ln - 1
            if 0 < i < len(doc.lines) and not doc.lines[i - 1].strip() and \
                    not doc.lines[i].strip():
                del doc.lines[i]              # don't leave two blank lines behind
        else:
            doc.lines[ln - 1] = f"{address} {value}" + (f"  {comment}" if comment else "")
    elif value is not None:
        if address.startswith(("trailer.", "file.")):
            at = len(doc.lines) - (1 if doc.lines[-1] == "" else 0)
            new = [f"{address} {value}"]
            if at and doc.lines[at - 1][:1].isspace():
                new.insert(0, "")              # a blank line after the last block
            doc.lines[at:at] = new
        elif _MEMBER_ADDR.match(address):
            k = int(_MEMBER_ADDR.match(address).group(2))
            m = doc.p.members[k - 1]
            mine = [v.line for a, v in doc.p.fields.items()
                    if _MEMBER_ADDR.match(a) and int(_MEMBER_ADDR.match(a).group(2)) == k
                    and v.line > m.line and v.line < doc.block(m.value).line]
            doc.lines.insert(max(mine + [m.line]), f"{address} {value}")
        else:
            first = min([b.line for b in doc.p.blocks] + [c.line for c in doc.p.chunks],
                        default=len(doc.lines) + 1)
            at = first - 1
            while at > 0 and not doc.lines[at - 1].strip():
                at -= 1
            doc.lines.insert(at, f"{address} {value}")
    doc.reparse()


_OPTIONAL_GZIP = {"gzip.extra": 0x04, "gzip.name": 0x08, "gzip.comment": 0x10,
                  "gzip.hcrc": 0x02}


def _flg_follows(doc: Doc, name: str) -> str | None:
    """Adding an optional gzip header field (a name, a comment, extra bytes,
    a header CRC) to a member whose FLG is hand-set to exactly the bits of
    the fields it has, as disassembly writes it: FLG's address, to release
    so the new field gets its bit (T9.11: a name added to member 1 of a
    disassembled file was written with FLG saying there's none, and a
    decoder reads the name as DEFLATE). A FLG set to anything else is a
    choice and stays."""
    m = re.match(r"^gzip(\[\d+\])?\.(extra|name|comment|hcrc)$", name)
    if not m or name in doc.p.fields:
        return None
    k = m.group(1) or ""
    flg = doc.p.fields.get(f"gzip{k}.flg")
    if flg is None or not isinstance(flg.value, int):
        return None
    have = sum(bit for f, bit in _OPTIONAL_GZIP.items()
               if f.replace("gzip.", f"gzip{k}.") in doc.p.fields)
    return f"gzip{k}.flg" if flg.value == have else None


def set_field(doc: Doc, address: str, value: str,
              fits: dict | None = None) -> None:
    """Hand-set one field (_set_field). A table that filled because of its
    `?` symbols keeps filling when this one takes its last `?`: a `fill`
    line goes in, so the value as shown leaves the file as it is (the
    seed-1900 fuzz find, H5.29: `set b0.clc[2]=2`, shown "2 derived (fill)",
    put the code-length code back in keep mode and changed clc[18])."""
    m = re.match(r"^b(\d+)\.(litlen|dist|clc)\[", address)
    asked = None
    if m and int(m.group(1)) < len(doc.p.blocks):
        bi, name = int(m.group(1)), m.group(2)
        b = doc.p.blocks[bi]
        if b.kind == "dynamic" and b.asks(name) and name not in b.fill:
            asked = (bi, name)
    _set_field(doc, address, value, fits)
    if asked is None:
        return
    bi, name = asked
    b = doc.block(bi)
    written = (b.clc or {}).values() if name == "clc" else \
        [v.value for v in getattr(b, name).values()]
    if b.asks(name) or any(isinstance(v, str) for v in written) or \
            (name != "clc" and b.ops_set):
        return                          # still asks, or pinned codes / hand-set ops rule
    doc.replace_group(bi, "fill", [f"  fill {' '.join(sorted(b.fill | {name}))}"])
    doc.changes.append(f"b{bi}.{name} stays in fill mode (fill {name}): that was its last ?, "
                       f"so the rest fill as before (fill b{bi}.{name} off: keep mode)")


def _set_field(doc: Doc, address: str, value: str,
               fits: dict | None = None) -> None:
    """Hand-set one field. A table length set in keep mode that leaves the
    table over or short is said (table_fit_note); with `fits`, the table is
    only noted there, for the caller to say once after its last set (E4.4:
    one `set` of 16 lengths said "oversubscribed now" 14 times about
    in-between tables, and the table it left was complete)."""
    if address.startswith("image."):
        set_image(doc, address, value)
        return
    a = parse_address(address)
    m = re.match(r"^png\.chunk\[(\d+)\]\.(type|data)$", address)
    if m:
        set_chunk(doc, int(m.group(1)), m.group(2), value)
        doc.changes.append(f"set {address} {value}")
        return
    if a.block is None:
        flg_follows = _flg_follows(doc, a.name)
        _set_container(doc, a.name, value)
        doc.changes.append(f"set {address} {value}")
        if flg_follows:
            _set_container(doc, flg_follows, None)
            doc.changes.append(f"{flg_follows} follows the header now (released: it was "
                               "hand-set to the bits of the fields there were, and would "
                               "have said this one isn't there)")
        return
    b = doc.block(a.block)
    if a.name in _SCALARS and a.index is None:
        if a.name == "lz77":
            doc.set_scalar(a.block, "lz77", value)
        else:
            _int(value, 0)
            doc.set_scalar(a.block, a.name, value)
    elif a.name in ("litlen", "dist") and a.index is not None:
        hi = 287 if a.name == "litlen" else 31
        table = {s: v.value for s, v in getattr(b, a.name).items()}
        length = length_or_code(value, 0, 15)
        syms = _symbols(a.index, 0, hi, f"{a.name} symbol")
        if len(syms) == 1 and isinstance(length, int) and not b.ops_set and \
                table.get(syms[0]) is None:
            # H5.30: a length an anchored op makes, set to what it is: as a
            # hand-set length, fill had to leave it room, and other symbols'
            # codes got longer (the fuzz check after the P15 finds).
            built = doc.build().blocks[a.block] if a.block < len(doc.build().blocks) else None
            op = built.by_op.get(a.name, {}).get(syms[0]) if built is not None else None
            lengths = getattr(built, a.name, None) or []
            if op is not None and syms[0] < len(lengths) and lengths[syms[0]] == length:
                doc.changes.append(f"unchanged: the op anchored at entry {op[0]} (@{op[0]}) "
                                   f"makes {address} {length} already (the table gives it "
                                   f"{op[1]}); op b{a.block} changes the op")
                return
        if isinstance(length, str) and len(syms) > 1:
            raise EditError("a pinned code is for one symbol, not a range or a list")
        # A range or a list keeps the pinned codes in it: a pin is set one
        # symbol at a time, so `litlen 0..285 ?` around pins means "every
        # other symbol" (P2). One symbol on its own is overwritten.
        kept = [s for s in syms if isinstance(table.get(s), str)] if len(syms) > 1 else []
        syms = [s for s in syms if s not in kept]
        if not syms:
            raise EditError("every symbol in that range is pinned: set a pinned symbol on its "
                            "own to change it")
        if b.ops_set and isinstance(length, int):
            # The hand-set ops are the lengths: the length goes into them, and
            # the table line below agrees with them.
            _lengths_into_ops(doc, a.block, a.name, syms, length)
        for s in syms:
            table[s] = f"0b{length}" if isinstance(length, str) else length
        doc.replace_group(a.block, a.name, length_lines(a.name, table))
        if kept:
            doc.changes.append(f"{nof(len(kept), 'pinned code')} kept ({_and([str(s) for s in kept])}): "
                               "set a pinned symbol on its own to change it")
        if len(syms) > 4:
            # T11.5: the whole list in one word, wider than the status line,
            # which showed "set" and wrapped the rest out of sight.
            what = "literal/length" if a.name == "litlen" else "distance"
            said = (f"b{a.block}: {nof(len(syms), what + ' symbol')} "
                    f"({min(syms)}..{max(syms)}) set to {value}")
            if length is None:
                try:
                    bb = doc.build().blocks[a.block]
                    have = bb.litlen if a.name == "litlen" else bb.dist
                    got = sorted({have[s] for s in syms if s < len(have) and have[s]})
                    n = sum(1 for s in syms if s < len(have) and have[s])
                    bits = (_and([f"{g}-" for g in got[:-1]] + [str(got[-1])]) + "-bit codes"
                            if got else "")
                    if a.name in bb.spares:
                        said += (f": spares around the pinned codes; the pins needed "
                                 f"{n} of them ({bits})" if n else
                                 ": spares around the pinned codes; the pins needed none")
                    elif got:
                        said += ": fill gave them " + bits
                except EditError:
                    pass
            doc.changes.append(said)
            return
    elif a.name == "clc" and a.index is not None:
        clc = dict(b.clc or {})
        v = length_or_code(value, 0, 7)
        syms = _symbols(a.index, 0, 18, "code-length symbol")
        if isinstance(v, str) and len(syms) > 1:
            raise EditError("a pinned code is for one symbol, not a range or a list")
        kept = [s for s in syms if isinstance(clc.get(s), str)] if len(syms) > 1 else []
        syms = [s for s in syms if s not in kept]
        if not syms:
            raise EditError("every symbol in that range is pinned: set a pinned symbol on its "
                            "own to change it")
        for s in syms:
            clc[s] = f"0b{v}" if isinstance(v, str) else v
        doc.replace_group(a.block, "clc", clc_lines(clc))
        if kept:
            doc.changes.append(f"{nof(len(kept), 'pinned code')} kept ({_and([str(s) for s in kept])}): "
                               "set a pinned symbol on its own to change it")
    elif a.name == "ops" and a.index is not None and not b.ops_set:
        _anchor_op(doc, a.block, "set", _int(a.index, 0, "an op index"), value)
        return
    elif a.name == "ops" and a.index is not None:
        k = _ranged(a.index, 0, 0, max(len(b.ops) - 1, 0), "op index")
        ops = b.ops[:k] + _statement_op(value) + b.ops[k + 1:]
        doc.replace_group(a.block, "ops", op_lines(ops))
    elif a.name == "tok" and a.pos is not None:
        _set_token(doc, a.block, a.pos, value)
    elif a.name == "data" and b.kind == "stored":
        tmp = Block("stored", 0)
        try:
            _statement(tmp, ["data"] + _split(value, 0), 0)
        except ParseError as e:
            raise EditError(e.message) from None
        doc.replace_group(a.block, "data", data_lines(tmp.data or b""))
    else:
        raise EditError(f"can't set {address}")
    doc.changes.append(f"set {address} {value}")
    if a.name in ("litlen", "dist", "clc") and a.index is not None:
        if fits is not None:
            fits[(a.block, a.name)] = None
            return
        note = _fit_note(doc, a.block, a.name)
        if note:
            doc.changes.append(note)


_TABLE_WORDS = {"litlen": "literal/length", "dist": "distance", "clc": "code-length code"}


def _fit_note(doc: Doc, bi: int, name: str) -> str | None:
    try:
        bb = doc.build().blocks[bi]
    except (EditError, IndexError):
        return None
    return table_fit_note(doc.p, bb, bi, name)


def table_fit_note(p: Project, bb, bi: int, name: str) -> str | None:
    """A length set by hand in keep mode can leave its table over or short
    of the code space: the derived lengths stay the best for their counts,
    whatever the hand-set ones need. Say so, and the way out (H5.10: set
    from the left pane, nothing pointed at fill mode; only f7's mode line
    did). None when it fits, or fill can't help (no derived lengths).
    `bb` is block bi's BlockBuild; the TUI says it under the problem too."""
    from ..core.huffman import HuffmanError, HuffmanTable
    if not 0 <= bi < len(p.blocks):
        return None
    b = p.blocks[bi]
    if b.kind != "dynamic" or b.ops_set or b.fills(name):
        return None
    try:
        t = HuffmanTable(tuple(getattr(bb, name)))
    except HuffmanError:
        return None
    lone = name != "clc" and t.n_codes == 1 and t.max_bits == 1     # zlib takes it
    if not (t.oversubscribed or (t.incomplete and not lone)):
        return None
    hand = set(b.clc or {}) if name == "clc" else set(getattr(b, name))
    if not hand or not any(l and s not in hand for s, l in enumerate(getattr(bb, name))):
        return None
    n, d = t.kraft()
    return (f"b{bi}.{name} is {'oversubscribed' if t.oversubscribed else 'incomplete'} now "
            f"({n}/{d} of the code space): in keep mode the derived lengths stay the best "
            f"for their counts, whatever the hand-set ones need. Fill mode (fill b{bi}.{name}, "
            "f5) gives them the space the hand-set ones leave")


def _token_starts(doc: Doc, bi: int) -> list[tuple[int, int, Token]]:
    """(source index, output position, token) for a block's written tokens."""
    bb = doc.build().blocks[bi]
    out, pos = [], bb.out_start
    for k, t in enumerate(doc.block(bi).tokens):
        out.append((k, pos, t))
        if t.kind in ("literal", "text"):
            pos += len(t.data)
        elif t.kind == "match":
            pos += t.length
    return out


def _set_token(doc: Doc, bi: int, pos: int, value: str) -> None:
    b = doc.block(bi)
    new = _statement_tokens(value)
    tokens = list(b.tokens)
    for k, start, t in _token_starts(doc, bi):
        if t.kind == "text" and start <= pos < start + len(t.data):
            raise EditError(f"output position {pos} is inside `text`, whose tokens are "
                            f"derived; `freeze b{bi}.tokens` first")
        if t.kind == "literal" and start <= pos < start + len(t.data):
            off = pos - start
            pieces = []
            if off:
                pieces.append(Token("literal", t.line, data=t.data[:off]))
            pieces += new
            if off + 1 < len(t.data):
                pieces.append(Token("literal", t.line, data=t.data[off + 1:]))
            tokens[k:k + 1] = pieces
            break
        if t.kind != "literal" and start == pos and t.kind != "text":
            tokens[k:k + 1] = new
            break
    else:
        raise EditError(f"no hand-written token starts at output position {pos} in b{bi}")
    doc.replace_group(bi, "tokens", token_lines(tokens))


def release(doc: Doc, address: str) -> None:
    if address.startswith("image."):
        set_image(doc, address, None)
        return
    a = parse_address(address)
    if a.block is None:
        if address == "patches":
            raise EditError("use `release patches` as its own word")
        if not _container_line(doc, a.name):
            raise EditError(f"{address} isn't hand-set")
        was = doc.p.fields.get(a.name)
        _set_container(doc, a.name, None)
        if a.name == "file.truncate" and was is not None:
            # T9.3: "released file.truncate" said nothing of what came back.
            n = len(doc.build().data)
            doc.changes.append(f"the file isn't cut now (it was at {nof(was.value, 'byte')}): "
                               f"{nof(n, 'byte')}, {nof(max(n - was.value, 0), 'more byte')}")
            return
        doc.changes.append(f"released {address}")
        return
    b = doc.block(a.block)
    g = f"field:{a.name}"
    if a.name in _SCALARS and a.index is None:
        if g not in b.groups:
            raise EditError(f"{address} isn't hand-set")
        doc.set_scalar(a.block, a.name, None)
    elif a.name in ("litlen", "dist", "clc"):
        table = dict(b.clc or {}) if a.name == "clc" else \
            {s: v.value for s, v in getattr(b, a.name).items()}
        if a.index is None:
            table = {}
        else:
            hi = {"litlen": 287, "dist": 31, "clc": 18}[a.name]
            for s in _symbols(a.index, 0, hi, f"{a.name} symbol"):
                table.pop(s, None)
        lines = clc_lines(table) if a.name == "clc" else length_lines(a.name, table)
        doc.replace_group(a.block, a.name, lines)
    elif a.name == "ops" and a.index is not None and not b.ops_set:
        built = doc.build().blocks[a.block].ops
        k = _int(a.index, 0, "an op index")
        if not 0 <= k < len(built) or built[k].at is None:
            raise EditError(f"{address} isn't hand-set (anchored ops are the hand-set ones)")
        _unanchor(doc, a.block, built[k].at)
    elif a.name == "ops" and a.index is None and not b.ops_set:
        if not b.ops:
            raise EditError(f"{address} isn't hand-set")
        doc.replace_group(a.block, "ops", [])           # every anchor goes
    elif a.name == "ops" and a.index is None:
        if not b.ops_set:
            raise EditError(f"{address} isn't hand-set")
        old = doc.build()
        told_truth = not any(p.where == f"b{a.block}.ops" and "hlit + hdist" in p.message
                             for p in old.problems)
        ob = old.blocks[a.block]
        # What a count that says only what the old lengths needed would be:
        # one with zero lengths sent past the last code (trial 4's printable
        # HLIT 263) was made that way on purpose.
        minimal = {"hlit": max(257, _last_code(ob.litlen) + 1),
                   "hdist": max(1, _last_code(ob.dist) + 1)} if told_truth else {}
        doc.replace_group(a.block, "ops", [])
        doc.changes.append(f"released {address}")
        _release_ops_header(doc, a.block, minimal)
        return
    elif a.name == "tokens":
        _release_tokens(doc, a.block)
    elif a.name in ("header", "block") and a.index is None:
        # The whole header back to derived (what freeze bN.header hand-sets),
        # and for the block, its tokens too.
        gone = _release_compression(doc, a.block)
        for name in ("bfinal", "btype"):
            blk = doc.block(a.block)
            v = blk.set.get(name)
            if v is not None and v.line != blk.line:        # (`final` on the block line stays)
                doc.set_scalar(a.block, name, None)
                gone.append(name)
        if a.name == "block" and any(t.kind != "text" for t in doc.block(a.block).tokens):
            if _release_tokens(doc, a.block, quiet=True):
                gone.append("tokens")
        if not gone:
            raise EditError(f"nothing in {address} is hand-set")
        doc.changes.append(f"released {', '.join(gone)}")
        return
    else:
        raise EditError(f"can't release {address}")
    doc.changes.append(f"released {address}")


def _last_code(lengths) -> int:
    return max((i for i, n in enumerate(lengths) if n), default=-1)


def _release_ops_header(doc: Doc, bi: int, minimal: dict[str, int]) -> None:
    """After hand-set ops are released, what said things about them goes
    too. Freezing the ops hand-set HLIT and HDIST (hand-set ops need them):
    one that still says what derivation now gives is released, so releasing
    undoes the freeze. T11.6: a disassembled block's HLIT, HDIST, code-length
    code and HCLEN were all hand-set, right for the file's ops and wrong
    for the derived ones (releasing the ops of the HOPE PoC's b1 gave 10
    errors, and three more releases to get out). So HLIT and HDIST go when
    they counted the old ops' lengths and no more (`minimal`: one that lied
    about them, or sent zero lengths past the last code, was made that way
    on purpose, and stays), the code-length code when
    it has no code for an op the derived ones use, and HCLEN when it stops
    before an entry the code-length code sends."""
    from .assemble import _op_code
    bb = doc.build().blocks[bi]
    for name, derived in (("hlit", bb.hlit), ("hdist", bb.hdist)):
        v = doc.block(bi).set.get(name)
        if v is None:
            continue
        if v.value == derived:
            doc.set_scalar(bi, name, None)
            doc.changes.append(f"released b{bi}.{name} (it matched the derived value)")
        elif minimal.get(name) == v.value:
            doc.set_scalar(bi, name, None)
            doc.changes.append(f"released b{bi}.{name} too: {v.value} counted the old ops' "
                               f"lengths; the derived ones need {derived}")
    blk, bb = doc.block(bi), doc.build().blocks[bi]
    need = sorted({_op_code(op)[0] for op in bb.ops})
    missing = [s for s in need if not bb.clc[s]]
    if blk.clc and missing:
        doc.replace_group(bi, "clc", [])
        doc.changes.append(f"released b{bi}.clc too: the code-length code it had has no "
                           f"code for {_and([str(s) for s in missing])}, which the derived "
                           "ops use")
        blk, bb = doc.block(bi), doc.build().blocks[bi]
    v = blk.set.get("hclen")
    if v is not None and v.value < bb.hclen:
        doc.set_scalar(bi, "hclen", None)
        doc.changes.append(f"released b{bi}.hclen too: {v.value} stopped before what the "
                           f"code-length code sends ({bb.hclen} entries)")


def _and(words: list[str]) -> str:
    """a, b and c"""
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _release_tokens(doc: Doc, bi: int, quiet: bool = False) -> bool:
    """Hand-written tokens back to `text`: what they produce, derived again.
    An `image` line stays: its bytes are the image's, derived already (H4.8:
    they became text, and the next block's `image` took the image's bytes
    again from the start). False when there was nothing to release."""
    b = doc.block(bi)
    if b.kind == "stored":
        raise EditError("a stored block's data has nothing to derive it from")
    if any(t.kind in ("code", "bits") for t in b.tokens):
        raise EditError(f"b{bi} has raw code/bits tokens, which have no text to go back to")
    built = doc.build()
    bb = built.blocks[bi]
    sized = _image_sized(doc, bi, built)
    if sized is None:
        data = built.intended[bb.out_start:bb.out_end]
        lines = token_lines([Token("text", 0, data=data)])
        if not lines and doc.p.image is not None:
            # An empty block with nothing in it takes an image no block
            # asks for (H5.23, as H4.18's cut: `end 0` then `matches b0` put
            # a PNG's 600 bytes back): it says it's empty.
            lines = ['  text ""']
        doc.replace_group(bi, "tokens", lines)
        return True
    new, at = [], bb.out_start
    for t, n in sized:
        if t.kind == "image":
            new.append(t)
        elif t.kind != "end":
            new.append(Token("text", 0, data=built.intended[at:at + n]))
        at += n
    new = _joined(new)
    if [(t.kind, t.data, t.length) for t in new] == \
            [(t.kind, t.data, t.length) for t in doc.block(bi).tokens]:
        if quiet:
            return False
        raise EditError(f"b{bi}'s tokens come from the image's pixels: they're derived "
                        "already")
    doc.replace_group(bi, "tokens", token_lines(new))
    return True


def _image_sized(doc: Doc, bi: int, built: Build | None = None):
    """A block's tokens with their sizes (_sized_tokens) if it takes some of
    the image's bytes; None if it doesn't."""
    built = built or doc.build()
    b, bb = doc.block(bi), built.blocks[bi]
    if not bb.image:
        return None
    return _sized_tokens(b, bb, bb.out_start)


def release_patches(doc: Doc, which: list[int] | None = None) -> None:
    """Remove patches: all of them, or pN (counted from 0 in file order).
    T7.6: there was no way to take away one patch of several but f9."""
    from .assemble import patch_text
    ps = doc.p.patches
    if not ps:
        raise EditError("there are no patches")
    if which is None:
        gone = list(range(len(ps)))
    else:
        for k in which:
            if k >= len(ps):
                raise EditError(f"there's no p{k} (patches are "
                                + (f"p0..p{len(ps) - 1})" if len(ps) > 1 else "p0 only)"))
        gone = sorted(set(which))
    for k in sorted(gone, reverse=True):
        del doc.lines[ps[k].line - 1]
    if which is None:
        doc.changes.append(f"released {nof(len(gone), 'patch', 'patches')}")
    else:
        doc.changes.extend(f"removed p{k} ({patch_text(ps[k])})" for k in gone)
    doc.reparse()


# ---- freeze / fill -------------------------------------------------------------------------

def freeze(doc: Doc, address: str, count_lie: bool = False) -> None:
    """Write what's derived as hand-set, as built: the bytes don't change.
    Freezing what's already all hand-set is refused, with why (T12.8: it
    said "froze" and made an undo step that undid nothing). `count_lie`:
    freeze the ops under an hlit / hdist that lies too (the caller is about
    to send what it says: E6.1)."""
    a = parse_address(address)
    if a.block is None or a.index is not None or a.pos is not None:
        raise EditError(f"freeze takes bN.litlen, bN.dist, bN.clc, bN.ops, bN.header, "
                        f"bN.tokens or bN, not {address}")
    bi = a.block
    b = doc.block(bi)
    what = a.name
    before = list(doc.lines)
    old_data = doc.build().data
    if what == "block":
        # Tokens first, from the build as it is: frozen after the header, the
        # block's text was matched again in codes the hand-set table has, a
        # different parse (H4.17: 672 bytes became 673, literals with no code).
        parts = ["tokens", "header"] if b.kind == "dynamic" else \
                ["tokens"] if b.kind in ("fixed", "reserved") else []
        done = []
        for part in parts:
            said = len(doc.changes)
            try:
                freeze(doc, f"b{bi}.{part}")
                done.append(part)
            except EditError as e:
                # Parts already hand-set are fine, and an image's tokens stay
                # the image's (H4.8).
                if "already" not in str(e) and "image's pixels" not in str(e):
                    raise
            del doc.changes[said:]              # one message for the block (T12.3)
        b = doc.block(bi)
        fields = []
        for name in ("bfinal", "btype") + (("len", "nlen") if b.kind == "stored" else ()):
            if f"field:{name}" not in doc.block(bi).groups:
                item = _built_item(doc, f"b{bi}.{name}")
                if item is not None:
                    doc.set_scalar(bi, name, str(item.key[1]))
                    fields.append(name.upper() if name in ("len", "nlen") else name)
        if doc.lines == before:
            raise EditError(f"b{bi} is already frozen: everything in it is hand-set")
        done.sort(key=["header", "tokens"].index)      # said as it always was
        now = doc.build()
        image = bi < len(now.blocks) and bool(now.blocks[bi].image)
        doc.changes.append(
            f"froze b{bi}: its {_and(done + fields)} "
            f"{'is' if len(done + fields) == 1 else 'are'} hand-set now, as built"
            + (" (the bytes don't change)" if now.data == old_data else
               f"; the bytes changed: b{bi}'s "
               + ("bytes come from the image, matched" if image else "output is matched")
               + " in codes its hand-set table has now, a different parse"))
        return
    if what == "tokens":
        if b.kind == "stored":
            raise EditError("a stored block's data is already hand-set")
        bb = doc.build().blocks[bi]
        if bb.image:
            # H4.8: written down, they'd stop being the image's, and the next
            # block's `image` would take the image's bytes again from the start.
            raise EditError(f"b{bi}'s tokens come from the image's pixels and follow them "
                            "as they change: nothing to write down (image off writes the "
                            "image out as text first)")
        if not any(t.from_text for t in bb.tokens):
            raise EditError(f"b{bi}'s tokens are already all hand-written")
        plain = [Token(t.kind, t.line, t.data, t.length, t.distance, t.bits, t.sym, t.dsym)
                 for t in bb.tokens]
        doc.replace_group(bi, "tokens", token_lines(plain))
        doc.changes.append(f"froze b{bi}.tokens: its text is written as the literals and "
                           "matches it made, so typing elsewhere won't parse it again")
        return
    if b.kind != "dynamic":
        raise EditError(f"b{bi} is {b.kind}; {what} is for dynamic blocks")
    bb = doc.build().blocks[bi]
    said = ""
    if what in ("litlen", "dist"):
        if b.ops_set:
            raise EditError(f"b{bi}'s length ops are hand-set, so they are the lengths: "
                            f"{address} is already frozen with them")
        lengths = bb.litlen if what == "litlen" else bb.dist
        # Hand-set entries past the built table stay (H4.21: trial 4's `dist
        # 0..1 0`, no distance codes at all, lost dist[1], and derived it
        # was 1: zlib's rule makes two codes for a stream with no matches).
        entries = {s_: v.value for s_, v in getattr(b, what).items()
                   if s_ >= len(lengths) and v.value is not None}
        entries.update(enumerate(lengths))
        doc.replace_group(bi, what, length_lines(what, entries))
        if what in doc.block(bi).fill:          # nothing derived left to fill
            _drop_fill(doc, bi, what)
            said = " (its fill line went: nothing is left to fill)"
        # The count is worked out from the last length that isn't 0; where the
        # build's is more (an anchored op past it), it's written as built too
        # (H4.21: HDIST went 2 -> 1 and the bytes changed).
        count, built_n = ("hlit", bb.hlit) if what == "litlen" else ("hdist", bb.hdist)
        least = 257 if what == "litlen" else 1
        if max(least, _last_code(lengths) + 1) != built_n and \
                f"field:{count}" not in doc.block(bi).groups:
            doc.set_scalar(bi, count, str(built_n))
            said += f"; and {count.upper()} {built_n}, as built"
        said = ": every length is hand-set now, as built" + said
    elif what == "clc":
        doc.replace_group(bi, "clc", clc_lines(dict(enumerate(bb.clc))))
        if "clc" in doc.block(bi).fill:
            _drop_fill(doc, bi, "clc")
            said = " (its fill line went: nothing is left to fill)"
        said = ": every length is hand-set now, as built" + said
    elif what in ("ops", "header"):
        if what == "ops" and b.ops_set:
            raise EditError(f"b{bi}'s length ops are already hand-set")
        # A count that lies over derived ops (H4.9): hand-set ops are split
        # where hlit and hdist say, so frozen ops would be read with the lie
        # and the bytes would change. The lengths can be frozen instead: the
        # ops stay derived from them, so they don't change either.
        lies = [(n, b.set[n].value, v) for n, v in (("hlit", bb.hlit), ("hdist", bb.hdist))
                if not b.ops_set and n in b.set and b.set[n].value != v]
        if lies and what == "ops" and not count_lie:
            n, said_v, true_v = lies[0]
            raise EditError(f"b{bi}'s {n} is set to {said_v} but its lengths are for "
                            f"{true_v}: hand-set length ops are split where {n} says, so "
                            f"freezing them would change the bytes. freeze b{bi}.litlen and "
                            f"b{bi}.dist freeze the lengths (the ops stay derived from them), "
                            f"or release b{bi}.{n} first")
        if lies and not count_lie:
            for name in ("litlen", "dist"):
                mark = len(doc.changes)
                try:
                    freeze(doc, f"b{bi}.{name}")
                except EditError as e:
                    if "already" not in str(e):
                        raise
                del doc.changes[mark:]
            for name, v in (("hlit", bb.hlit), ("hdist", bb.hdist)):
                if f"field:{name}" not in doc.block(bi).groups:
                    doc.set_scalar(bi, name, str(v))
        elif not b.ops_set:
            doc.replace_group(bi, "ops", op_lines([Op(o.kind, o.n, o.line) for o in bb.ops]))
            # Hand-set ops need the split between literal/length and distance.
            for name, v in (("hlit", bb.hlit), ("hdist", bb.hdist)):
                if f"field:{name}" not in doc.block(bi).groups:
                    doc.set_scalar(bi, name, str(v))
            # The lengths now come from the ops; hand-set entries would only
            # be checked against them. A `?` entry (fill chose its length)
            # is written as the length it has, so nothing is left moot and a
            # later release of the ops gives back the same table.
            # Fill mode is the same: the lengths fill chose are written down,
            # and the fill line, with nothing left to do, goes. A table with
            # a `?` is filled too, so every length fill chose is written
            # (T12.9: only the `?` ones were, and a release of the ops gave
            # the rest their keep lengths: oversubscribed).
            for name, lengths in (("litlen", bb.litlen), ("dist", bb.dist)):
                written = {s: v.value for s, v in getattr(doc.block(bi), name).items()}
                explicit = name in doc.block(bi).fill
                filled = explicit or any(v is None for v in written.values())
                if filled:
                    for s, v in written.items():
                        if v is None:
                            written[s] = lengths[s] if s < len(lengths) else 0
                    for s in bb.filled.get(name, ()):
                        if s not in written:
                            written[s] = lengths[s] if s < len(lengths) else 0
                    doc.replace_group(bi, name, length_lines(name, written))
                    if explicit:
                        _drop_fill(doc, bi, name)
        if what == "header":
            if "field:hclen" not in doc.block(bi).groups:
                doc.set_scalar(bi, "hclen", str(bb.hclen))
            doc.replace_group(bi, "clc", clc_lines(dict(enumerate(bb.clc))))
            if "clc" in doc.block(bi).fill:
                _drop_fill(doc, bi, "clc")
            said = ": HLIT, HDIST, HCLEN, the code-length code and the length ops are " \
                   "hand-set now, as built"
            if lies:
                n, said_v, true_v = lies[0]
                said = (": HLIT, HDIST, HCLEN, the code-length code and every litlen and "
                        f"dist length are hand-set now, as built; the length ops stay "
                        f"derived from the lengths ({n} says {said_v} where they're for "
                        f"{true_v}, and hand-set ops would be split where it says)")
        else:
            said = ": every op is hand-set now, as built (with HLIT and HDIST)"
    else:
        raise EditError(f"can't freeze {address}")
    if doc.lines == before:
        raise EditError(f"{address} is already frozen: all of it is hand-set")
    if what != "tokens" and any(t.kind in ("text", "image") for t in doc.block(bi).tokens):
        if doc.build().data != old_data:
            said += (f"; the bytes changed: b{bi}'s text is matched in codes its hand-set "
                     f"table has now, a different parse (freeze b{bi}.tokens first, or "
                     f"freeze b{bi}, to keep it)")
    doc.changes.append(f"froze {address}{said}")


def _built_item(doc: Doc, label: str):
    """The item the build wrote for a field, or, where a patch took all of
    its bits (`bits b0.bfinal delete 8`), what it was built as before the
    patches went on (H4.7: freeze crashed looking for it)."""
    item = next((it for it in doc.build().items if it.label == label), None)
    if item is None and doc.p.patches:
        lines = {pt.line for pt in doc.p.patches}
        bare = "\n".join(ln for i, ln in enumerate(doc.lines, 1) if i not in lines)
        try:
            items = build(parse(bare, doc.path)).items
        except (ParseError, BuildError):
            return None
        item = next((it for it in items if it.label == label), None)
    return item


def _drop_fill(doc: Doc, bi: int, name: str) -> None:
    """Take a table out of the block's `fill` line, saying nothing: freeze
    wrote every length down, so there's nothing left to fill (T12.3: it said
    "keeps its derived lengths again (fill off)", as if back to keep)."""
    modes = sorted(doc.block(bi).fill - {name})
    doc.replace_group(bi, "fill", [f"  fill {' '.join(modes)}"] if modes else [])


def fill(doc: Doc, address: str, on: bool = True) -> None:
    """Switch a table's derived lengths to fill (or back to keep).

    In fill mode the derived symbols that are used take exactly the code space
    the hand-set ones leave, recomputed on every build; they stay derived. The
    switch is a `fill litlen` line in the block. Turning it on checks that a
    fill fits right now, and refuses with the reason if it doesn't. A table
    with a `?` symbol is filled whatever its fill line says (T12.1), and the
    message says what fill did in words (T12.2, T12.5).
    """
    a = parse_address(address)
    if a.block is None or a.name not in ("litlen", "dist", "clc") or a.index is not None:
        raise EditError(f"fill takes bN.litlen, bN.dist or bN.clc, not {address}")
    bi = a.block
    b = doc.block(bi)
    if b.kind != "dynamic":
        raise EditError(f"b{bi} is {b.kind}: fill is for a dynamic block's tables (f6 "
                        "changes its type)")
    asks = b.asks(a.name)
    if not on:
        if a.name not in b.fill:
            if asks:
                raise EditError(f"{address} fills because it has ? symbols, which only fill "
                                "gives a length; to go back to keep, give them lengths (or "
                                "release them)")
            raise EditError(f"{address} isn't in fill mode: it keeps its derived lengths "
                            "already")
        bb = doc.build().blocks[bi]
        _drop_fill(doc, bi, a.name)
        if asks:
            doc.changes.append(f"{address}: its fill line went, but it still fills: its ? "
                               "symbols need fill to get a length")
            return
        changed = _changed_lengths(doc, bi, a.name, bb)
        doc.changes.append(f"{address} is back in keep mode: its derived lengths are the "
                           "best ones for their counts, whatever the hand-set ones do ("
                           + (f"{nof(changed, 'length')} changed)" if changed else
                              "the same lengths as before)"))
        return
    if a.name in b.fill:
        raise EditError(f"{address} is already in fill mode ({address} off goes back to "
                        "keep)")
    if asks:
        raise EditError(f"{address} fills already: its ? symbols need fill to get a "
                        "length")
    bb = doc.build().blocks[bi]
    if a.name == "clc":
        max_bits = 7
        written = dict(b.clc or {})
        counts = [0] * 19
        from .assemble import _op_code
        for op in bb.ops:
            counts[_op_code(op)[0]] += 1
    else:
        if b.ops_set:
            raise EditError(f"b{bi}'s length ops are hand-set, so they are the lengths")
        max_bits = 15
        written = {s: v.value for s, v in getattr(b, a.name).items()}
        counts = bb.litlen_counts if a.name == "litlen" else bb.dist_counts
    if any(isinstance(v, str) for v in written.values()):
        raise EditError(f"b{bi}.{a.name} has pinned codes, which already solve the rest of "
                        "the table to fill the space; fill mode has nothing to add")
    full = 1 << max_bits
    hand = [l for l in written.values() if isinstance(l, int) and l]
    used = sum(full >> l for l in hand)
    from .assemble import _solve_for
    freqs = _solve_for(written, counts)
    derived = [s for s, l in enumerate(getattr(bb, a.name) or []) if l and s not in written]
    if not freqs and used == full and derived:
        # E6.6: the hand-set lengths fill the table and nothing else is used,
        # yet keep mode gives derived symbols codes (zlib's dummy code for a
        # tree with fewer than two used symbols), which oversubscribe it. The
        # problem's hint (H5.10) points at fill mode, and this said fill had
        # nothing to choose. Fill mode leaves them nothing: they go. (With no
        # derived codes at all, a frozen table, fill changes nothing and the
        # refusal below still says so: T12.4.)
        doc.replace_group(bi, "fill", [f"  fill {' '.join(sorted(b.fill | {a.name}))}"])
        gone = ", ".join(f"{address}[{s}]" for s in derived[:4]) + (
            f" and {len(derived) - 4} more" if len(derived) > 4 else "")
        doc.changes.append(
            f"{address} is in fill mode: the hand-set lengths fill its code space and every "
            f"used symbol is hand-set, so every derived length is 0 now ({gone} had "
            f"{'a code' if len(derived) == 1 else 'codes'}: zlib gives a tree with fewer than "
            "two used symbols a dummy code)")
        return
    if not freqs:
        raise EditError(f"every used symbol of {address} is hand-set, so fill has nothing "
                        f"to choose: release one (r in f7, or f3 {address}[SYMBOL]) and fill "
                        "gives it the space left")
    try:
        lengths = fill_lengths(freqs, full - used, max_bits)
    except FillError as e:
        raise EditError(f"can't fill {address}: {e}") from None
    doc.replace_group(bi, "fill", [f"  fill {' '.join(sorted(b.fill | {a.name}))}"])
    changed = _changed_lengths(doc, bi, a.name, bb)
    got = sorted(set(lengths.values()))
    bits = f"{got[0]} to {got[-1]} bits" if len(got) > 2 else \
        _and([f"{g}-" for g in got[:-1]] + [str(got[-1])]) + "-bit"
    codes = nof(len(lengths), "derived code")
    if not hand:
        doc.changes.append(
            f"{address} is in fill mode, but nothing in it is hand-set yet, so its {codes} "
            "take the whole code space as before (" + (
                f"{nof(changed, 'length')} changed" if changed else "the same lengths")
            + "); fill matters once some lengths are hand-set")
        return
    from fractions import Fraction
    left = Fraction(full - used, full)
    doc.changes.append(
        f"{address} is in fill mode: its {codes} ({bits}) take the {left.numerator}/"
        f"{left.denominator} of the code space the hand-set ones leave (" + (
            f"{nof(changed, 'length')} changed" if changed else "the same lengths as before")
        + ")")


def _changed_lengths(doc: Doc, bi: int, name: str, before) -> int:
    """How many of a table's lengths differ from `before` (a block's build)
    now that its mode changed."""
    try:
        now = doc.build().blocks[bi]
    except EditError:
        return 0
    old = getattr(before, name) or []
    new = getattr(now, name) or []
    return sum((old[s] if s < len(old) else 0) != (new[s] if s < len(new) else 0)
               for s in range(max(len(old), len(new))))


def _sized_tokens(b: Block, bb, start: int) -> list[tuple[Token, int]]:
    """A block's tokens, each with the output bytes it makes as built. An
    `image` line makes the image bytes the build gave it (T10.13: counted as
    none, a cut left the whole image in the first half); a block that took
    the image without saying so (no tokens at all) is one `image` line."""
    tokens = list(b.tokens)
    if not tokens and bb.image:
        tokens = [Token("image", b.line, length=-1)]
    took = {out: n for out, n, _off in bb.image}
    at, out = start, []
    for t in tokens:
        n = len(t.data) if t.kind in ("literal", "text") else \
            t.length if t.kind == "match" else took.get(at, 0) if t.kind == "image" else 0
        out.append((t, n))
        at += n
    return out


def _join_images(tokens: list[Token]) -> list[Token]:
    """`image 300` then `image`: one `image` line again (a merge after a cut
    gives back the same bytes, not two runs compressed apart)."""
    out: list[Token] = []
    for t in tokens:
        if t.kind == "image" and out and out[-1].kind == "image":
            a = out[-1].length
            out[-1] = Token("image", out[-1].line,
                            length=-1 if a < 0 or t.length < 0 else a + t.length)
        else:
            out.append(t)
    return out


def _image_halves(t: Token, k: int, n: int) -> tuple[Token, Token]:
    """An `image` line that made n bytes, split after its first k."""
    rest = -1 if t.length < 0 else max(t.length - k, 0)
    return Token("image", t.line, length=k), Token("image", t.line, length=rest)


def _stored_image(b: Block, bb) -> int | None:
    """The image bytes a stored block took (None: its data is its own)."""
    if b.image_take is None and not (b.data is None and bb.image):
        return None
    return sum(n for _o, n, _s in bb.image)


# ---- cut / merge -------------------------------------------------------------------------

def cut(doc: Doc, pos: int) -> None:
    """A new block starts at output `pos`. In a session a new message does
    (the user's call after the fuzz finds, 2026-12-09: its `block` line was a
    parse error, said of a line nobody wrote): the message splits in two,
    each with its sync flush, the output the same."""
    session = doc.p.container == "session"
    built = doc.build()
    bi = next((i for i, bb in enumerate(built.blocks)
               if bb.out_start < pos < bb.out_end), None)
    if bi is None:
        _empty_block(doc, built, pos)
        return
    b = doc.block(bi)
    intended = built.intended
    split = None
    bb = built.blocks[bi]
    if b.kind == "stored":
        off = pos - bb.out_start
        took = _stored_image(b, bb)
        if took is not None:                    # T10.13: its data is the image's
            rest = -1 if b.image_take is None or b.image_take < 0 else b.image_take - off
            second_lines = ["  image" + (f" {rest}" if rest >= 0 else "")]
            doc.replace_group(bi, "data", [f"  image {off}"])
        else:
            data = b.data or b""
            second_lines = data_lines(data[off:])
            doc.replace_group(bi, "data", data_lines(data[:off]))
        if any(g in b.groups for g in ("field:len", "field:nlen")):
            doc.changes.append(f"note: b{bi}'s hand-set len/nlen now describe the old data")
    else:
        first: list[Token] = []
        second: list[Token] = []
        at = bb.out_start
        for t, n in _sized_tokens(b, bb, at):
            if n == 0:                          # end, raw bits: stay with what's before
                (first if at <= pos else second).append(t)
            elif at + n <= pos:
                first.append(t)
            elif at >= pos:
                second.append(t)
            else:                               # straddles the cut: split it
                k = pos - at
                if t.kind in ("literal", "text"):
                    first.append(Token(t.kind, t.line, data=t.data[:k]))
                    second.append(Token(t.kind, t.line, data=t.data[k:]))
                elif t.kind == "image":
                    a, z = _image_halves(t, k, n)
                    first.append(a)
                    second.append(z)
                else:
                    first.extend(_part_match(t, k, at, intended))
                    second.extend(_part_match(t, n - k, pos, intended))
                    split = (at, t.length, t.distance)
            at += n
        has_end = lambda ts: any(t.kind in ("end", "text", "image") for t in ts)
        if not has_end(first):
            first.append(Token("end", 0))
        if not has_end(second):
            second.append(Token("end", 0))
        doc.replace_group(bi, "tokens", token_lines(first))
        second_lines = token_lines(second)
    b = doc.block(bi)
    final = b.set.get("bfinal")
    head = (f"message {b.kind}" if b.kind != "fixed" else "message") if session else \
        f"block {b.kind}"
    extra = []
    if final is not None:
        doc.set_scalar(bi, "bfinal", None)
        if final.value == 1 and not session:    # `message` takes no `final`
            head += " final"
        else:
            extra.append(f"  bfinal {final.value}")
    b = doc.block(bi)
    doc.lines[b.last_line:b.last_line] = [head] + extra + second_lines
    doc.reparse()
    doc.changes.append((f"cut message {bi // 2} at output position {pos}: message "
                        f"{bi // 2 + 1} (b{bi + 2}) starts there, after a sync flush (b{bi + 1})"
                        if session else
                        f"cut b{bi} at output position {pos}: b{bi + 1} starts there")
                       + (f" (the match {split[1]},{split[2]} at {split[0]} is split around "
                          "it)" if split else "") + _cut_tables(doc, bi))


def _cut_tables(doc: Doc, bi: int) -> str:
    """What a cut did to the tables (T12.11): the new block's are derived
    from its tokens, the first part keeps its hand-set lengths (a
    disassembled file's whole table), now with codes its tokens don't use:
    what a covert-table reader like DeflateDefector takes for a message."""
    b = doc.block(bi)
    if b.kind != "dynamic" or not (b.ops_set or b.litlen or b.dist):
        return ""
    try:
        bb = doc.build().blocks[bi]
    except EditError:
        return ""
    unused = 0
    for lengths, counts in ((bb.litlen, bb.litlen_counts), (bb.dist, bb.dist_counts)):
        unused += sum(1 for s, n in enumerate(lengths)
                      if n and not (counts[s] if s < len(counts) else 0))
    return (f"; b{bi + 1}'s tables are derived from its tokens, b{bi} keeps its hand-set "
            "ones" + (f" ({unused} of their codes unused now)" if unused else ""))


def end_output(doc: Doc, pos: int) -> None:
    """End the output at `pos` (T9.1): what's after it goes (the rest of its
    block, every later block and gzip member), the block ends there with an
    end-of-block code and is the last, and a `file.truncate` goes, so the
    built file is whole. At the end of what a cut-off download decodes,
    that's the download made whole: the bits of the code the cut ended go
    too (`bits 0b001` after "Nothing beside remains." pushed the trailer a
    byte late)."""
    built = doc.build()
    total = len(built.intended)
    if not 0 <= pos <= total:
        raise EditError(f"output position {pos} is outside the output: "
                        + (f"its bytes are 0..{total - 1}, and {total} is its end" if total
                           else "it's empty, so 0 is the only position"))
    # The block that makes the byte before the cursor (at a block edge, the
    # one that ends there); at 0, the first block, which keeps nothing.
    bi = next((i for i, bb in enumerate(built.blocks)
               if bb.out_start < pos <= bb.out_end), 0)
    b = doc.block(bi)
    bb = built.blocks[bi]
    start = bb.out_start
    gone_bytes = total - pos
    raw = 0
    image_before = doc.p.image is not None
    if b.kind == "stored":
        if _stored_image(b, bb) is not None:    # T10.14: its data is the image's
            doc.replace_group(bi, "data", [f"  image {pos - start}"])
        else:
            doc.replace_group(bi, "data", data_lines((b.data or b"")[:pos - start]))
        if any(g in b.groups for g in ("field:len", "field:nlen")):
            doc.changes.append(f"note: b{bi}'s hand-set len/nlen now describe the old data")
    else:
        can = _coder(doc, bi, built)
        base = _member_base(built, max(pos - 1, 0))[0]
        kept: list[Token] = []
        at = start
        for t, n in _sized_tokens(b, bb, start):
            if n == 0:
                if at < pos:                    # a raw code or bits before the cursor stays
                    kept.append(t)
                elif t.kind in ("bits", "code"):
                    raw += len(t.bits)
            elif at + n <= pos:
                kept.append(t)
            elif at < pos:                      # straddles the end: its first part stays
                k = pos - at
                if t.kind in ("literal", "text"):
                    kept.append(Token(t.kind, t.line, data=t.data[:k]))
                elif t.kind == "image":
                    kept.append(_image_halves(t, k, n)[0])
                else:
                    kept.extend(_part_match(t, k, at, built.intended, can, base))
            at += n
        if not any(t.kind in ("text", "image") for t in kept) and \
                not (kept and kept[-1].kind == "end"):
            kept.append(Token("end", 0))
        _rewrite(doc, bi, kept)
    # Later blocks, and the members they start, go with their fields.
    later_members = [k for k, m in enumerate(doc.p.members, 1) if m.value > bi]
    session = doc.p.container == "session"
    later_messages = [k for k, m in enumerate(doc.p.messages) if m.value > bi]
    lines: set[int] = set()
    for j in range(bi + 1, len(doc.p.blocks)):
        if doc.p.flush_of(j) is not None:
            # A session's sync flush has no lines: it borrows the next
            # `message` line, or after the last message its last line (`end`
            # in the last message took that token line too: 126 bytes
            # ended at 100 made 85).
            continue
        bj = doc.block(j)
        lines.update(range(bj.line, bj.last_line + 1))
    for k in later_members:
        lines.add(doc.p.members[k - 1].line)
    for a, v in doc.p.fields.items():
        m = _MEMBER_ADDR.match(a)
        if m and int(m.group(2)) in later_members:
            lines.add(v.line)
    blocks_gone = len(doc.p.blocks) - bi - 1
    for ln in sorted(lines, reverse=True):
        del doc.lines[ln - 1]
    doc.reparse()
    # It's the last block now: a hand-set BFINAL 0 would leave the stream open.
    # (In a session the sync flush after it is the last block, final.)
    final = doc.block(bi).set.get("bfinal")
    if final is not None and final.value == 0 and not session:
        doc.set_scalar(bi, "bfinal", None)
    said = [nof(gone_bytes, "byte") + " after it"] if gone_bytes else []
    if raw:
        said.append(f"{nof(raw, 'raw bit')} (a code the cut ended)"
                    if "file.truncate" in doc.p.fields else nof(raw, "raw bit"))
    if session:
        if later_messages:
            said.append(f"message {later_messages[0]}" if len(later_messages) == 1 else
                        f"messages {later_messages[0]}..{later_messages[-1]}")
    elif blocks_gone:
        said.append(f"b{bi + 1}" if blocks_gone == 1 else f"b{bi + 1}..b{bi + blocks_gone}")
    if later_members:
        said.append(f"member {later_members[0]}" if len(later_members) == 1 else
                    f"members {later_members[0]}..{later_members[-1]}")
    msg = f"ended the output at {pos}: " + (
        f"message {bi // 2} (b{bi}) ends there and is the last message" if session else
        f"b{bi} ends there and is the last block")
    if said:
        msg += "; dropped " + ", ".join(said)
    if image_before:
        nb = doc.build()
        left = len(nb.image_data) - sum(n for x in nb.blocks for _o, n, _s in x.image)
        if left > 0:
            msg += (f"; the image's last {nof(left, 'byte')} "
                    f"{'isn' if left == 1 else 'aren'}'t in the stream now")
    cut_at = doc.p.fields.get("file.truncate")
    if cut_at is not None:
        _set_container(doc, "file.truncate", None)
        msg += "; the file isn't cut now (it was at " + nof(cut_at.value, "byte") + ")"
    doc.changes.append(msg)


def _empty_block(doc: Doc, built: Build, pos: int) -> None:
    """A cut where a block already starts or ends (the start, a block edge,
    the end): a new empty block there, of the kind of the block at `pos`.
    Real streams have them: a sync flush writes an empty stored block
    (T6.12: this said "there's already a cut at N" and nothing made one)."""
    n = len(built.intended)
    if not 0 <= pos <= n:
        raise EditError(f"output position {pos} is outside the output: "
                        + (f"its bytes are 0..{n - 1}, and {n} is its end" if n
                           else "it's empty, so 0 is the only position"))
    if doc.p.container == "session":
        _empty_message(doc, built, pos)
        return
    nb = len(built.blocks)
    # Before the first block holding pos (one with output there), else at the end.
    at = next((i for i, bb in enumerate(built.blocks)
               if bb.out_start == pos and bb.out_end > pos), None)
    if at is None:
        at = next((i for i, bb in enumerate(built.blocks) if bb.out_start >= pos), nb)
    kind = doc.block(min(at, nb - 1)).kind
    # A stored block with nothing in it takes a PNG image no block takes:
    # this one is empty on purpose (H4.18: `cut 0` grew the output by the
    # whole image).
    empty = ['  data ""'] if doc.p.image is not None else []
    lines = [f"block {kind}"] + (empty if kind == "stored" else ["  end"])
    if at == nb:
        # After the last block: the new one is last. A hand-set final moves
        # to it, as a cut moves it to the second half.
        last = doc.block(nb - 1)
        final = last.set.get("bfinal")
        if final is not None:
            doc.set_scalar(nb - 1, "bfinal", None)
            if final.value == 1:
                lines[0] += " final"
            else:
                lines.insert(1, f"  bfinal {final.value}")
        last = doc.block(nb - 1)
        doc.lines[last.last_line:last.last_line] = lines
    else:
        b = doc.block(at)
        doc.lines[b.line - 1:b.line - 1] = lines + [""]
    doc.reparse()
    what = "a sync flush's: 00 00 ff ff after its header bits" if kind == "stored" else \
        "just an end-of-block code" if kind == "fixed" else "a header and an end-of-block code"
    doc.changes.append(f"b{at} is a new empty {kind} block at output position {pos} ({what}); "
                       "in the left pane f6 changes its type")


def _empty_message(doc: Doc, built: Build, pos: int) -> None:
    """A cut in a session where a message already starts or ends: a new empty
    message there (its block and a sync flush), of the kind of the message at
    `pos`: before the first message with output there, else after the last."""
    content = range(0, len(built.blocks), 2)            # block 2k: message k
    at = next((i for i in content if built.blocks[i].out_start == pos
               and built.blocks[i].out_end > pos), None)
    if at is None:
        at = next((i for i in content if built.blocks[i].out_start >= pos), None)
    last = content[-1]
    kind = doc.block(last if at is None else at).kind
    lines = ["message" + (f" {kind}" if kind != "fixed" else "")] + \
        ([] if kind == "stored" else ["  end"])
    if at is None:
        b = doc.block(last)
        doc.lines[b.last_line:b.last_line] = lines
        at = last + 2
    else:
        b = doc.block(at)
        doc.lines[b.line - 1:b.line - 1] = lines
    doc.reparse()
    doc.changes.append(f"message {at // 2} (b{at}) is a new empty {kind} message at output "
                       f"position {pos}, with its own sync flush (b{at + 1}); in the left "
                       "pane f6 changes its type")


def _is_empty(b) -> bool:
    """No output: stored with no data, or no tokens but an end."""
    if b.image_take is not None:
        return False
    if b.kind == "stored":
        return not b.data and not b.tokens
    return all(t.kind == "end" for t in b.tokens)


def _part_match(t: Token, n: int, start: int, intended: bytes, can=None,
                base: int = 0) -> list[Token]:
    """The first n bytes of a match: still a match if it's 3 bytes or more,
    else literals. With `can` (an edit that keeps the block's table, T8.1),
    in lengths the block has codes for."""
    if can is not None:
        return _copy_tokens(intended, start, n, [t.distance], can, base, t.line, t)
    if n >= 3:
        return [Token("match", t.line, length=n, distance=t.distance, dsym=t.dsym)]
    return [Token("literal", t.line, data=intended[start:start + n])]


def _dsym_kept(t: Token, distance: int) -> int | None:
    """A match's hand-picked distance symbol (`dsym 30`, P15), if it can
    still carry `distance` (a re-aimed match moves its distance)."""
    if t.dsym is None:
        return None
    from ..core.tables import distance_reading
    base, nx = distance_reading(t.dsym)
    return t.dsym if base <= distance < base + (1 << nx) else None


def _match_rest(t: Token, used: int, start: int, intended: bytes, can=None,
                base: int = 0) -> list[Token]:
    """What's left of a match after its first `used` bytes, at its own
    distance; _keep_the_rest re-aims it if the edit moved its source. With
    `can`, in lengths the block has codes for (T11.9: a 128-byte rest of a
    disassembled file's 228-byte match was one `match 128 1`, a length its
    table had no code for, so the decoder lost all 128 bytes)."""
    n = t.length - used
    if n > 0 and can is not None:
        return _copy_tokens(intended, start + used, n, [t.distance], can, base, t.line, t)
    if n >= 3:
        return [Token("match", t.line, length=n, distance=t.distance, dsym=t.dsym)]
    return [Token("literal", t.line, data=intended[start + used:start + t.length])] if n > 0 \
        else []


def _joined(tokens: list[Token]) -> list[Token]:
    """Side-by-side `text` runs as one, so irriflate finds matches across
    what was typed a byte at a time (T8.3)."""
    out: list[Token] = []
    for t in tokens:
        if t.kind == "text" and out and out[-1].kind == "text":
            out[-1] = Token("text", out[-1].line, data=out[-1].data + t.data)
        else:
            out.append(t)
    return out


def _hand_set(b) -> list[str]:
    return [g.split(":", 1)[1] for g in b.groups if g.startswith("field:")
            and g != "field:bfinal"] + [g for g in ("clc", "litlen", "dist", "ops")
                                        if g in b.groups]


def merge(doc: Doc, bi: int) -> None:
    """bN with the block after it. In a session, a message with the next
    one (the user's call after the fuzz finds, 2026-12-09: before, merging a
    message's block with its sync flush deleted the next `message` line, two
    messages joined and said as "merged the empty stored b1 away", or after
    the last message its last token line, losing output)."""
    if doc.p.container != "session":
        _merge(doc, bi, bi + 1)
        return
    doc.block(bi)
    k = bi // 2
    if k + 1 >= len(doc.p.messages):
        raise EditError(f"b{bi} is message {k}'s " + ("block" if bi % 2 == 0 else "sync flush")
                        + f", and message {k} is the last: there's no message after it to "
                        "join (in a session merge joins a message with the next one)")
    _merge(doc, 2 * k, 2 * k + 2, session=k)


def _merge(doc: Doc, bi: int, bj: int, session: int | None = None) -> None:
    """Block bj into block bi (bj is bi + 1, or in a session the next
    message's block, the sync flush between them going with its line)."""
    a, b = doc.block(bi), doc.block(bj)
    flush = f"; the sync flush between them (b{bi + 1}) went" if session is not None else ""
    k = next((k for k, m in enumerate(doc.p.members, 1) if m.value == bj), None)
    if k is not None:
        # T9.9: this was a parse error, "a member needs a block of its own
        # after it (in: member)".
        raise EditError(f"b{bi} ends member {k - 1} and b{bj} starts member {k}: merge "
                        "joins blocks of one member. Join the members first (ctrl+k \"join "
                        f"this gzip member to the one before\", or member remove {k})")
    if a.kind != b.kind:
        if not (_is_empty(a) or _is_empty(b)):
            raise EditError(f"b{bi} is {a.kind} and b{bj} is {b.kind}; only blocks of "
                            "the same kind merge, or an empty one into the other (f6 "
                            "changes a block's type)")
        # One of them makes nothing: it goes (T6.12: an empty stored block,
        # a sync flush, couldn't be merged away).
        gone, keep = (b, bi) if _is_empty(b) else (a, bj)
        dropped = _hand_set(gone)
        final = b.set.get("bfinal") if gone is b else None
        del doc.lines[gone.line - 1:gone.last_line]
        doc.reparse()
        if final is not None:
            doc.set_scalar(bi, "bfinal", str(final.value))
        name = f"b{bj}" if gone is b else f"b{bi}"
        what = (f"joined message {session + 1} to message {session}: the empty "
                f"{'second' if gone is b else 'first'} one ({name}) went, b{bi} is the "
                f"{(a if gone is b else b).kind} block{flush}" if session is not None else
                f"merged the empty {gone.kind} {name} away: b{bi} is the "
                f"{(a if gone is b else b).kind} block")
        doc.changes.append(what + (f"; dropped its hand-set {', '.join(dropped)}"
                                   if dropped else ""))
        return
    dropped = _hand_set(b)
    final = b.set.get("bfinal")
    if a.kind == "stored":
        takes = [x.image_take for x in (a, b)]
        if all(t is not None for t in takes):     # both the image's: one `image` line
            n = -1 if -1 in takes else sum(takes)
            merged_lines = ["  image" + (f" {n}" if n >= 0 else "")]
        elif any(t is not None for t in takes):
            raise EditError(f"b{bi}'s data is {'the image' if takes[0] is not None else 'its own'}"
                            f" and b{bj}'s is {'the image' if takes[1] is not None else 'its own'}"
                            ": a stored block holds one or the other (f9: `image N` or "
                            "`data ...`)")
        else:
            merged_lines = data_lines((a.data or b"") + (b.data or b""))
        group = "data"
    else:
        toks = list(a.tokens)
        if toks and toks[-1].kind == "end":
            toks.pop()
        merged_lines = token_lines(_join_images(toks + list(b.tokens)))
        group = "tokens"
    # Remove the second block's lines, then rewrite the first's.
    del doc.lines[b.line - 1:b.last_line]
    doc.reparse()
    doc.replace_group(bi, group, merged_lines)
    if final is not None:
        doc.set_scalar(bi, "bfinal", str(final.value))
    doc.changes.append((f"joined message {session + 1} to message {session}: b{bj}'s "
                        f"{group} are b{bi}'s now{flush}" if session is not None else
                        f"merged b{bj} into b{bi}") +
                       (f"; dropped its hand-set {', '.join(dropped)}" if dropped else ""))
    # b{bi}'s hand-set tables were made for its own tokens: say when they
    # can't write the ones it has now (T6.11: a merged real file broke, and
    # only the problem list said so).
    nocode = [p for p in doc.build().problems
              if p.where.startswith(f"b{bi}.tok@") and "has no code" in p.message]
    if nocode:
        doc.changes.append(f"b{bi}'s hand-set tables have no code for "
                           f"{nof(len(nocode), 'token')} it has now: release b{bi}.header "
                           "(f3) derives them")


# ---- typing: the tape's edits ------------------------------------------------------------

def _locate(doc: Doc, pos: int, built: Build | None = None):
    """The written token (or stored data) that produces intended output `pos`.

    Returns (block index, token index or None for stored data, token start,
    token). A position at the very end of the output belongs to the last block,
    so typing there appends.
    """
    built = built or doc.build()
    total = len(built.intended)
    if not 0 <= pos <= total:
        raise EditError(f"output position {pos} is outside the output: "
                        + (f"its bytes are 0..{total - 1}, and {total} adds at the end" if total
                           else "it's empty, so 0 adds at the start"))
    # A session's last block is the derived sync flush after its last
    # message, which has no lines: typing at the end goes to that message
    # (it went into the flush's `data`, under the message's tokens).
    final = len(built.blocks) - (2 if doc.p.container == "session" else 1)
    for bi, bb in enumerate(built.blocks):
        last = bi == final
        if bb.out_start <= pos < bb.out_end or (pos == bb.out_end and last):
            b = doc.block(bi)
            if b.kind == "stored":
                return bi, None, bb.out_start, None
            at = bb.out_start
            for k, t in enumerate(b.tokens):
                n = len(t.data) if t.kind in ("literal", "text") else \
                    t.length if t.kind == "match" else 0
                if n and at <= pos < at + n:
                    return bi, k, at, t
                at += n
            return bi, len(b.tokens), at, None      # at the end of the block
    # An empty block in the middle produces nothing; nothing to locate there.
    raise EditError(f"nothing produces output position {pos}")


def _can_all(table: str, sym: int) -> bool:
    return True


def _coder(doc: Doc, bi: int, built: Build):
    """`can(table, sym)`: whether block bi can code `sym` once an edit has
    changed its tokens. A fixed block codes everything, and so does a
    dynamic one whose lengths are derived (its table follows the tokens).
    One whose lengths are hand-set (a disassembled file's own table, kept
    on purpose) codes what that table has: lengths from the ops, or a
    hand-set length of 0 for no code."""
    b = doc.block(bi)
    if b.kind != "dynamic":
        return _can_all
    bb = built.blocks[bi] if bi < len(built.blocks) else None
    anchored: dict[int, int] = {}
    if bb is not None and b.ops and not b.ops_set:
        seq = bb.litlen + bb.dist
        for op in b.ops:
            if op.at is not None:
                for e in range(op.at, op.at + (1 if op.kind == "lens" else op.n)):
                    if e < len(seq):
                        anchored[e] = seq[e]

    def can(table: str, sym: int) -> bool:
        if bb is not None and b.ops_set:
            have = bb.litlen if table == "litlen" else bb.dist
            return sym < len(have) and have[sym] > 0
        entry = sym if table == "litlen" else (bb.hlit if bb else 0) + sym
        if entry in anchored:
            return anchored[entry] > 0
        written = b.litlen if table == "litlen" else b.dist
        if sym not in written:
            return True
        v = written[sym].value
        return v is None or isinstance(v, str) or v > 0
    return can


def _copied(out: bytes, pos: int, n: int, d: int, base: int = 0) -> bytes:
    """What a match of n bytes at `pos`, distance d, makes after out[:pos]:
    periodic when it reads what it writes, zeros before `base` (the start of
    the data, or of this gzip member), as `_produce` in the assembler."""
    start = pos - d
    if start >= base:
        src = out[start:pos]
        return (src * (n // d + 1))[:n] if d < n else out[start:start + n]
    made = bytearray()
    for k in range(n):
        s = pos + k - d
        made.append(0 if s < base else out[s] if s < pos else made[s - pos])
    return bytes(made)


def _copy_tokens(out: bytes, at: int, n: int, dists: list[int], can=_can_all,
                 base: int = 0, line: int = 0, was: Token | None = None) -> list[Token]:
    """Tokens that make out[at:at + n] right after out[:at]: the longest copy
    at one of `dists` (first in the list wins a tie), in match lengths and at
    a distance the block can code, else literals.

    What's left of a match after an edit, and a later match that copied
    across the edit (T8.1): the bytes it should make are known, and where
    they now are is one of a few distances. `was`, the match they come from:
    its hand-picked distance symbol (`dsym 30`, P15) goes on with them where
    it can carry their distance."""
    from .assemble import cover, distance_code, match_lengths
    lengths = match_lengths(can)

    def dsym_of(d: int) -> int:
        k = _dsym_kept(was, d) if was is not None else None
        return distance_code(d)[0] if k is None else k

    dists = [d for d in dict.fromkeys(dists)
             if 1 <= d <= 32768 and can("dist", dsym_of(d))]
    toks: list[Token] = []
    lit = bytearray()
    i, end = at, at + n
    while i < end:
        best, bd = 0, 0
        for d in dists:
            k = 0
            while i + k < end:
                s = i + k - d
                if (out[s] if s >= base else 0) != out[i + k]:
                    break
                k += 1
            if k > best:
                best, bd = k, d
        pieces = cover(best, lengths) if best >= 3 else [None]
        for piece in pieces:
            if piece is None:
                lit.append(out[i])
                i += 1
                continue
            if lit:
                toks.append(Token("literal", line, data=bytes(lit)))
                lit = bytearray()
            toks.append(Token("match", line, length=piece, distance=bd,
                              dsym=_dsym_kept(was, bd) if was is not None else None))
            i += piece
    if lit:
        toks.append(Token("literal", line, data=bytes(lit)))
    return toks


def _member_base(built: Build, x: int) -> tuple[int, int]:
    """(start, end) of the gzip member holding output position x: a match
    can't reach out of its member (one stream: the whole output)."""
    starts = [o for _bit, o in built.member_cuts] or [0]
    k = max(0, bisect_right(starts, x) - 1)
    end = starts[k + 1] if k + 1 < len(starts) else len(built.intended)
    return starts[k], end


def _keep_the_rest(doc: Doc, built: Build, x: int, removed: int, added: bytes) -> None:
    """After an edit that replaced output bytes x .. x+removed-1 with `added`:
    the rest of the output reads as it did (T8.1, the user's call, "Keep the
    rest"). A later hand-written match keeps its length and distance, so it
    would now copy from the wrong place (bytes added or removed before it)
    or copy the edited bytes; each one that would is re-aimed (its distance
    moved by what the edit added or removed) or split, in codes the block
    can code. Derived tokens (`text`) are found again from the output
    anyway. `built` is the build from before the edit.

    Where the block's table can't code what that needs (a frozen table: no
    code for a literal the split would write), the match is left as it was
    and copies what's there now (T12.12, the user's call, "Leave that
    match"): the stream stays valid and the table untouched, and the output
    changes there; later matches keep to the output as it now is."""
    old = built.intended
    new = old[:x] + bytes(added) + old[x + removed:]
    delta = len(added) - removed
    after = x + len(added)
    dirty = after                       # output from here on is as it was
    base, stop = _member_base(built, x)
    stop += delta
    for bi, bb in enumerate(built.blocks):
        if bb.out_end < x:
            continue
        start = bb.out_start if bb.out_start <= x else bb.out_start + delta
        if start >= stop:
            break
        b = doc.block(bi)
        if b.kind not in ("fixed", "dynamic", "reserved") or \
                any(t.kind == "image" for t in b.tokens):
            continue
        pos, toks, changed, can = start, [], False, None
        for t in b.tokens:
            n = len(t.data) if t.kind in ("literal", "text") else \
                t.length if t.kind == "match" else 0
            if t.kind == "match" and after <= pos < stop and pos - t.distance < dirty \
                    and _copied(new, pos, n, t.distance, base) != new[pos:pos + n]:
                can = can or _coder(doc, bi, built)
                fresh = _copy_tokens(new, pos, n, [t.distance + delta, t.distance], can,
                                     base, t.line, t)
                missing = sorted({c for k in fresh if k.kind == "literal" for c in k.data
                                  if not can("litlen", c)})
                if missing:                     # T12.12: leave it, say so
                    made = _copied(new, pos, n, t.distance, base)
                    new = new[:pos] + made + new[pos + n:]
                    dirty = max(dirty, pos + n)
                    doc.left.append((bi, pos, t.distance, made, missing))
                    toks.append(t)
                    pos += n
                    continue
                if len(fresh) == 1 and fresh[0].kind == "match":
                    d = fresh[0].distance
                    fresh = [Token("match", t.line, length=n, distance=d, sym=t.sym,
                                   dsym=_dsym_kept(t, d))]
                    doc.kept[0] += 1
                else:
                    doc.kept[1] += 1
                toks += fresh
                changed = True
            else:
                toks.append(t)
            pos += n
        if changed:
            _rewrite(doc, bi, toks)


def _kept_words(moved: int, split: int, left: list | None = None) -> str:
    """The status of _keep_the_rest: how many later matches it changed, and
    where it left one as it was because its block's table can't code what
    keeping it needs (T12.12, the user's call: it said "kept the rest as it
    was" while a decoder read something else from there on)."""
    parts = []
    if moved:
        parts.append(f"{nof(moved, 'later match', 'later matches')} re-aimed")
    if split:
        parts.append(f"{nof(split, 'later match', 'later matches') if not moved else split} "
                     "split")
    said = "kept the rest as it was" + (": " + ", ".join(parts) if parts else "")
    if left:
        bi, pos, d, made, missing = left[0]
        shown = _shown(made[:6]) + ("..." if len(made) > 6 else "")
        said += (f"{';' if parts else ','} except in b{bi}: its hand-set table has no code "
                 f"for {_and([char_word(c) for c in missing[:3]])}"
                 + (" ..." if len(missing) > 3 else "")
                 + f", so its match at {pos} still copies from {pos - d} and makes {shown} "
                 "there")
        if len(left) > 1:
            said += f", and so do {nof(len(left) - 1, 'more match', 'more matches')} after it"
    return said


def _shown(data: bytes) -> str:
    """Bytes in a message, quoted, with \\n and \\xNN for what isn't printable."""
    esc = {0x0A: "\\n", 0x09: "\\t", 0x0D: "\\r", 0x22: '\\"', 0x5C: "\\\\"}
    return '"' + "".join(esc.get(c) or (chr(c) if 0x20 <= c < 0x7F else f"\\x{c:02x}")
                         for c in data) + '"'



def _rewrite(doc: Doc, bi: int, tokens: list[Token]) -> None:
    """A block's tokens, written back. A block that ends on a derived
    end-of-block (it has `text` or `image`, which get one, and no `end`)
    still ends when the edit takes its last `text` away (E4.9: a byte typed
    over `text "h"` left `literal "x"` and no end, and decoders read the
    gzip trailer as more of the block): `end` is written then, where the
    derived one was, after everything."""
    def ends_by_text(ts: list[Token]) -> bool:
        return any(t.kind in ("text", "image") for t in ts) and \
            not any(t.kind == "end" for t in ts)
    if ends_by_text(doc.block(bi).tokens) and \
            not any(t.kind in ("text", "image", "end") for t in tokens):
        tokens = list(tokens) + [Token("end", 0)]
    doc.replace_group(bi, "tokens", token_lines(tokens))


def type_byte(doc: Doc, pos: int, byte: int, insert: bool = False,
              as_text: bool = False) -> None:
    """Overwrite (or insert before) the output byte at `pos` with `byte`.

    What the byte becomes depends on `as_text`. By default it's a hand-written
    literal: exactly what was typed, never paired into a match. With
    `as_text` it goes into `text`, where irriflate looks for matches.

    Typing inside an existing literal or `text` run edits that run in place,
    except that a literal typed into `text` is split out of it, and text
    typed into a literal likewise (T8.3). In a match, the match is split
    around the byte. Nothing after the byte changes: later matches that
    copied across it are re-aimed or split (_keep_the_rest, T8.1).
    """
    said = len(doc.changes)
    _type_run(doc, pos, bytes([byte]), insert, as_text)
    if len(doc.changes) > said:
        return                                      # an image byte: it said what it did
    shown = (f"'{chr(byte)}'" if byte != 0x27 else '"\'"') if 0x20 <= byte < 0x7F else \
        f"0x{byte:02x}"
    doc.changes.append(f"{'inserted' if insert else 'typed'} {shown} at {pos}")


def _type_run(doc: Doc, pos: int, data: bytes, insert: bool, as_text: bool) -> int:
    """type_byte for the first bytes of `data`: as many as the token at
    `pos` takes in one go (all of them inserted, appended at the end, or
    written into a stored block's data; written over a literal, text or
    match, as many as it has from `pos` on). Returns how many it typed.
    One build a token, not a byte (H4.6: `bytes` built once a byte, so a
    1600-byte paste took 7 s and a 286-symbol `?` table 2 s a byte)."""
    built = doc.build()
    img = _image_at(built, pos)
    if img is not None:
        # Image bytes are derived from the pixels: a typed one is a hand-set
        # filtered byte, and everything else keeps following the pixels.
        if insert:
            raise EditError("the image's bytes come from its rows; insert pixels into a row "
                            "(set image.row[Y]=...) instead")
        byte = data[0]
        rows, default, filters, overrides = _image_state(doc)
        overrides.pop(img, None)
        _write_image(doc, rows, default, filters, overrides)
        if doc.build().image_data[img] != byte:
            overrides[img] = byte
            _write_image(doc, rows, default, filters, overrides)
        doc.changes.append(f"image byte {img} = 0x{byte:02x} (hand-set)")
        return 1
    bi, k, start, t = _locate(doc, pos, built)
    b = doc.block(bi)
    off = pos - start
    kind = "text" if as_text else "literal"
    if b.kind == "stored":
        old = bytearray(b.data or b"")
        if insert or off >= len(old):
            run, removed = data, 0
            old[off:off] = run
        else:
            run = data[:len(old) - off]
            removed = len(run)
            old[off:off + removed] = run
        doc.replace_group(bi, "data", data_lines(bytes(old)))
    else:
        tokens = list(b.tokens)
        if t is None:                               # end of the block: append
            run, removed = data, 0
            # before a trailing end-of-block, if there is one
            j = len(tokens)
            while j and tokens[j - 1].kind in ("end", "code", "bits"):
                j -= 1
            prev = tokens[j - 1] if j else None
            if prev is not None and prev.kind == kind:
                tokens[j - 1] = Token(kind, prev.line, data=prev.data + run)
            else:
                tokens.insert(j, Token(kind, 0, data=run))
        elif t.kind in ("text", "literal"):
            run = data if insert else data[:len(t.data) - off]
            removed = 0 if insert else len(run)
            if (t.kind == "literal") == (not as_text):
                d = bytearray(t.data)
                d[off:off + removed] = run
                tokens[k] = Token(t.kind, t.line, data=bytes(d))
            else:
                # Text typed into a hand-written literal (a disassembled
                # file's) is split out of it, so irriflate finds matches for
                # it (T8.3); a literal typed into text likewise stays a literal.
                pieces = [Token(t.kind, t.line, data=t.data[:off]),
                          Token(kind, 0, data=run),
                          Token(t.kind, t.line, data=t.data[off + removed:])]
                tokens[k:k + 1] = [p for p in pieces if p.data]
        else:                                       # inside a match
            run = data if insert else data[:t.length - off]
            removed = 0 if insert else len(run)
            base, _end = _member_base(built, pos)
            can = _coder(doc, bi, built)
            pieces = _part_match(t, off, start, built.intended, can, base) if off else []
            pieces.append(Token(kind, t.line, data=run))
            pieces += _match_rest(t, off + removed, start, built.intended, can, base)
            tokens[k:k + 1] = pieces
        _rewrite(doc, bi, _joined(tokens))
    _keep_the_rest(doc, built, pos, removed, run)
    return len(run)


def parse_hex(text: str) -> bytes:
    """Bytes as typed in hex: `ff 00 1f`, `ff001f`, `0xff 0x00`, `ff,00`, and
    `00*16` for one of them 16 times."""
    words = text.replace(",", " ").split()
    out = bytearray()
    for w in words:
        h, _, times = w.partition("*")
        h = h[2:] if h.lower().startswith("0x") else h
        if not h or len(h) % 2 or any(c not in "0123456789abcdefABCDEF" for c in h) or \
                (times and not (times.isdigit() and 1 <= int(times) <= 1 << 24)):
            raise EditError(f"not hex bytes: {w!r} (try ff 00 1f, ff001f, or 00*16)")
        out += bytes.fromhex(h) * (int(times) if times else 1)
    if not out:
        raise EditError("no bytes given")
    return bytes(out)


def type_bytes(doc: Doc, pos: int, data: bytes, insert: bool = False,
               as_text: bool = False) -> None:
    """type_byte for each byte in turn, as one edit: a run at a time, as
    many as the token there takes (H4.6)."""
    said = len(doc.changes)
    i = 0
    while i < len(data):
        i += _type_run(doc, pos + i, data[i:], insert, as_text)
    shown = data.hex(" ") if len(data) <= 32 else data[:32].hex(" ") + " ..."
    doc.changes[said:] = [f"{'inserted' if insert else 'typed'} "
                          f"{nof(len(data), 'byte')} at {pos}: {shown}"]


def edit_op(doc: Doc, bi: int, action: str, k: int, value: str = "") -> None:
    """Change the length ops: set op k, insert ops after k, delete op k, or
    spell them all out (one op per length).

    On derived ops, set and insert anchor the new ops at their length entry
    and the rest stay derived around them. Deleting a derived op freezes them
    all first (its entries would go unwritten, which only hand-set ops can
    say), and says so.
    """
    b = doc.block(bi)
    if b.kind != "dynamic":
        raise EditError(f"b{bi} is {b.kind}; length ops are for dynamic blocks")
    if action == "spell":
        spell_ops(doc, bi)
        return
    if not b.ops_set and action in ("set", "insert"):
        _anchor_op(doc, bi, action, k, value)
        return
    if not b.ops_set:
        built = doc.build().blocks[bi].ops
        if 0 <= k < len(built) and built[k].at is not None:
            _unanchor(doc, bi, built[k].at)
            doc.changes.append(f"released the op anchored at entry {built[k].at} of b{bi}")
            return
        # Deleting a derived op means its entries go unwritten: that's only
        # sayable with every op hand-set.
        freeze(doc, f"b{bi}.ops")
        doc.changes[-1] = f"froze b{bi}.ops (deleting a derived op hand-sets them all)"
        b = doc.block(bi)
    ops = list(b.ops)
    if action == "insert":
        if not -1 <= k < len(ops):
            raise EditError(f"no op {k} to insert after (b{bi} has {len(ops)})")
        ops[k + 1:k + 1] = _statement_op(value)
    elif not 0 <= k < len(ops):
        raise EditError(f"no op {k} (b{bi} has {len(ops)}: 0..{len(ops) - 1})")
    elif action == "set":
        ops[k:k + 1] = _statement_op(value)
    elif action == "delete":
        del ops[k]
    else:
        raise EditError(f"op action is set, insert or delete, not {action!r}")
    doc.replace_group(bi, "ops", op_lines(ops))
    doc.changes.append(f"{action} op {k} of b{bi}" + (f": {value}" if value else ""))


def spell_ops(doc: Doc, bi: int) -> None:
    """Every code length its own op: no repeat codes (16, 17, 18). The lengths
    a decoder gets stay the same; the header grows. The ops end up hand-set
    (with hlit and hdist written down, so they can be split)."""
    b = doc.block(bi)
    if b.kind != "dynamic":
        raise EditError(f"b{bi} is {b.kind}; length ops are for dynamic blocks")
    built = doc.build().blocks[bi].ops
    seq: list[int] = []
    for op in built:
        if op.kind == "lens":
            seq.append(op.n)
        elif op.kind == "repeat":
            seq.extend([seq[-1] if seq else 0] * op.n)
        else:
            seq.extend([0] * op.n)
    if b.ops_set and all(o.kind == "lens" for o in b.ops):
        raise EditError(f"every length in b{bi} is already its own op ({len(seq)} ops)")
    if not b.ops_set:
        freeze(doc, f"b{bi}.ops")
    doc.replace_group(bi, "ops", op_lines([Op("lens", v, 0) for v in seq]))
    doc.changes.append(f"b{bi}: every code length is its own op now: {len(seq)} ops, "
                       f"no repeat codes (was {len(built)})")


def _op_values(ops: list[Op]) -> list[int]:
    """The code length each entry gets, op by op (a repeat repeats the one
    before it, or 0 at the start)."""
    seq: list[int] = []
    for op in ops:
        if op.kind == "lens":
            seq.append(op.n)
        elif op.kind == "repeat":
            seq.extend([seq[-1] if seq else 0] * op.n)
        else:
            seq.extend([0] * op.n)
    return seq


def _lengths_into_ops(doc: Doc, bi: int, name: str, syms: list[int], length: int) -> bool:
    """With hand-set length ops, the ops are the lengths, so a length set on a
    table entry goes into the op that sends it: a `lens` op is rewritten in
    place, and a run (repeat / zeros) is first spelled out into one op per
    length. False, with nothing changed, if the ops don't send every entry
    (the caller writes the table line, and the build says it disagrees)."""
    b = doc.block(bi)
    ops = [Op(o.kind, o.n, o.line, o.at) for o in b.ops]
    total = len(_op_values(ops))
    hl, hd = b.set.get("hlit"), b.set.get("hdist")
    hlit = hl.value if hl is not None else (total - hd.value if hd is not None else None)
    if hlit is None:
        return False
    entries = [s if name == "litlen" else hlit + s for s in syms]
    if any(e >= total for e in entries) or (name == "litlen" and any(s >= hlit for s in syms)):
        return False
    changed = []
    for s, e in zip(syms, entries):
        at = 0
        for k, op in enumerate(ops):
            n = 1 if op.kind == "lens" else op.n
            if at <= e < at + n:
                break
            at += n
        if op.kind == "repeat":
            # What follows a changed entry would repeat the new length:
            # spell the run out.
            vals = _op_values(ops)[at:at + n]
            ops[k:k + 1] = [Op("lens", v, op.line) for v in vals]
            k += e - at
        elif op.kind != "lens":
            # A run of zeros: split it around the entry (runs under 3 are
            # single zeros).
            def zeros(c: int, kind: str = op.kind, line: int = op.line) -> list[Op]:
                if c < 3:
                    return [Op("lens", 0, line) for _ in range(c)]
                lo, hi = _OP_RANGES[kind]
                return [Op(kind if lo <= c <= hi else "zeros", c, line)]
            before, after = zeros(e - at), zeros(at + n - e - 1)
            ops[k:k + 1] = before + [Op("lens", 0, op.line)] + after
            k += len(before)
        if ops[k].n != length:
            changed.append(f"op {k} ({name} {s}): lens {ops[k].n} → lens {length}")
            ops[k] = Op("lens", length, ops[k].line)
    if changed:
        doc.replace_group(bi, "ops", op_lines(ops))
        shown = "; ".join(changed[:3]) + (f"; and {len(changed) - 3} more"
                                          if len(changed) > 3 else "")
        doc.changes.append(f"b{bi}'s length ops are hand-set, so the length went into "
                           f"them: {shown}")
    return True


def _op_entry(ops: list[Op], k: int) -> int:
    """The length entry op k starts at: its own anchor when it has one (the
    seed-1900 fuzz find, H5.28: after `op b0 insert 19 lens 8*6` the anchors
    overlap, and counting from the start put `set b0.ops[236]=lens 8`, op
    236's value as shown, at entry 236 where op 236 is at 230)."""
    if 0 <= k < len(ops) and ops[k].at is not None:
        return ops[k].at
    at = 0
    for o in ops[:k]:
        at += 1 if o.kind == "lens" else o.n
    return at


def _anchor_op(doc: Doc, bi: int, action: str, k: int, value: str) -> None:
    """Hand-set one op of a derived header: anchor it at its entry (or, for
    insert, at the entry after op k), and leave the rest derived."""
    bb = doc.build().blocks[bi]
    built = bb.ops
    if action == "insert":
        if not -1 <= k < len(built):
            raise EditError(f"no op {k} to insert after (b{bi} has {len(built)})")
        entry = _op_entry(built, k + 1)
        hl = doc.block(bi).set.get("hlit")
        if hl is not None and hl.value > bb.hlit == entry:
            # E6.1: hlit says more literal/length lengths than the ops send,
            # and this goes right after the last one: what the hlit problem
            # asks for. Anchored here, it was entry `entry` of the derived
            # ops, the first distance length, and wrote over the distance
            # lengths; as more literal/length lengths, the ops are hand-set
            # (only they can send entries the table doesn't have).
            freeze(doc, f"b{bi}.ops", count_lie=True)
            del doc.changes[-1]
            ops = list(doc.block(bi).ops)
            new = _statement_op(value)
            ops[k + 1:k + 1] = new
            doc.replace_group(bi, "ops", op_lines(ops))
            n = sum(1 if o.kind == "lens" else o.n for o in new)
            doc.changes.append(
                f"b{bi}: inserted {value} after op {k} as literal/length "
                f"{'length ' + str(entry) if n == 1 else f'lengths {entry}..{entry + n - 1}'}"
                f" (hlit says {hl.value}); every op is hand-set now, the distance lengths "
                "after them")
            return
    else:
        if not 0 <= k < len(built):
            raise EditError(f"no op {k} (b{bi} has {len(built)}: 0..{len(built) - 1})")
        entry = _op_entry(built, k)
    new = _statement_op(value)
    at = entry
    for o in new:
        o.at = at
        at += 1 if o.kind == "lens" else o.n
    b = doc.block(bi)
    keep = [o for o in b.ops if action == "insert" or o.at != entry]
    ops = sorted(keep + new, key=lambda o: o.at)
    doc.replace_group(bi, "ops", op_lines(ops))
    doc.changes.append(f"b{bi}: op anchored at length entry {entry}: {value} (the other ops "
                       "stay derived)")


def _unanchor(doc: Doc, bi: int, entry: int) -> None:
    b = doc.block(bi)
    ops = [o for o in b.ops if o.at != entry]
    doc.replace_group(bi, "ops", op_lines(ops) if ops else [])


def spell_out(doc: Doc, bi: int) -> None:
    """A block's tokens become literals: what it produces, byte for byte."""
    b = doc.block(bi)
    if b.kind == "stored":
        raise EditError(f"b{bi} is stored: its bytes are already literally there")
    if any(t.kind in ("code", "bits") for t in b.tokens):
        raise EditError(f"b{bi} has raw code/bits tokens, which have no bytes to spell out")
    built = doc.build()
    bb = built.blocks[bi]
    sized = _image_sized(doc, bi, built)
    if sized is not None:
        # H4.8: the image's bytes stay the image's (spelled out, the next
        # block's `image` took them again from the start); lz77 none makes
        # them literals, and what else the block has is spelled out.
        new, at = [], bb.out_start
        for t, n in sized:
            new.append(t if t.kind in ("image", "end") else
                       Token("literal", 0, data=built.intended[at:at + n]))
            at += n
        doc.replace_group(bi, "tokens", token_lines(_joined(new)))
        doc.set_scalar(bi, "lz77", "none")
        doc.changes.append(f"b{bi} is all literals now (its image bytes too: lz77 none)")
        return
    tokens = [Token("literal", 0, data=built.intended[bb.out_start:bb.out_end])]
    if any(t.kind == "end" for t in bb.tokens):
        tokens.append(Token("end", 0))
    doc.replace_group(bi, "tokens", token_lines([t for t in tokens
                                                 if t.kind != "literal" or t.data]))
    doc.changes.append(f"b{bi} is all literals now")


def find_matches(doc: Doc, bi: int) -> None:
    """Let irriflate pick a block's matches: its tokens become `text`."""
    b = doc.block(bi)
    if b.kind == "stored":
        raise EditError(f"b{bi} is stored: it has no matches (f6 to change its type)")
    had = "field:lz77" in b.groups
    if had:
        doc.set_scalar(bi, "lz77", None)
    if not _release_tokens(doc, bi, quiet=True) and not had:
        raise EditError(f"b{bi}'s matches are irriflate's to find already (its bytes come "
                        "from the image)")
    doc.changes.append(f"b{bi}'s matches are irriflate's to find now")


def delete_byte(doc: Doc, pos: int) -> None:
    if _image_at(doc.build(), pos) is not None:
        raise EditError("the image's bytes come from its rows; change a pixel or a row "
                        "instead (or `image off` to edit them as text)")
    _delete_byte(doc, pos)


def _delete_byte(doc: Doc, pos: int) -> None:
    """Remove the output byte at `pos` (not an image byte: delete_byte says
    why). Nothing after it changes but its place (_keep_the_rest)."""
    built = doc.build()
    bi, k, start, t = _locate(doc, pos, built)
    b = doc.block(bi)
    off = pos - start
    if b.kind == "stored":
        data = bytearray(b.data or b"")
        if off >= len(data):
            raise EditError("nothing to delete at the end of the output")
        del data[off]
        doc.replace_group(bi, "data", data_lines(bytes(data)))
    else:
        if t is None:
            raise EditError("nothing to delete at the end of the output")
        tokens = list(b.tokens)
        if t.kind in ("text", "literal"):
            d = t.data[:off] + t.data[off + 1:]
            if d:
                tokens[k] = Token(t.kind, t.line, data=d)
            else:
                del tokens[k]
        else:
            base, _end = _member_base(built, pos)
            can = _coder(doc, bi, built)
            pieces = _part_match(t, off, start, built.intended, can, base) if off else []
            pieces += _match_rest(t, off + 1, start, built.intended, can, base)
            tokens[k:k + 1] = pieces
        _rewrite(doc, bi, _joined(tokens))
    doc.changes.append(f"deleted the byte at {pos}")
    _keep_the_rest(doc, built, pos, 1, b"")


_LD = re.compile(r"^\s*(\d+)\s*,\s*(\d+)((?:\s+d?sym\s+\S+)*)\s*$")


def token_from_text(value: str) -> list[Token]:
    """A token as typed: legacy's `3,4` (`258,31337 sym 284` too, and P15's
    `258,1 sym 286`, `16,24577 dsym 30`), or any token statement."""
    m = _LD.match(value)
    if m:
        value = f"match {m.group(1)} {m.group(2)}" + (m.group(3) or "")
    return _statement_tokens(value)


def token_made(built: Build, pos: int, value: str) -> int:
    """How many output bytes what was typed as `value` makes at `pos`."""
    base, _end = _member_base(built, pos)
    before = built.intended[:pos]
    return len(_expand_after(before, token_from_text(value), base)) - len(before)


def _cut_tokens(tokens: list[Token], start: int, x: int, y: int, intended: bytes,
                can, base: int) -> tuple[list[Token], list[Token]]:
    """A block's tokens (its output starts at `start`) with output x..y-1
    taken out: (the tokens before x, the tokens from y on). A token across x
    or y keeps its part outside: a literal's bytes, a match's head or rest
    (in lengths the block can code). Zero-width tokens (end, raw codes)
    stay on the side they were on."""
    before: list[Token] = []
    after: list[Token] = []
    at, phase = start, 0                    # 0 before x, 1 inside, 2 from y on
    for t in tokens:
        n = len(t.data) if t.kind in ("literal", "text") else \
            t.length if t.kind == "match" else 0
        lo, hi = at, at + n
        at = hi
        if n == 0:
            (before if phase == 0 else after).append(t)
            continue
        if hi <= x:
            before.append(t)
            continue
        if lo >= y and phase:
            after.append(t)
            continue
        if lo < x:                              # its head stays
            if t.kind == "match":
                before += _part_match(t, x - lo, lo, intended, can, base)
            else:
                before.append(Token(t.kind, t.line, data=t.data[:x - lo]))
        if hi > y:                              # its rest stays
            if t.kind == "match":
                after += _match_rest(t, y - lo, lo, intended, can, base)
            else:
                after.append(Token(t.kind, t.line, data=t.data[y - lo:]))
        phase = 2 if hi >= y else 1
    return before, after


def insert_token(doc: Doc, pos: int, value: str, overwrite: bool = False) -> int:
    """Insert hand-written tokens before output position `pos`, or with
    `overwrite` write them over the output bytes they make (T11.8, the
    user's call: ctrl+t with INS off, as a typed byte replaces one). Over a
    match making the same bytes that splits it: one copy as two matches,
    the same output (DeepFlate's split pairs).

    Inside `text` or a literal, the run is split around them. Inside a match,
    the match is split, the same as typing a byte, and nothing after them
    changes (_keep_the_rest). Returns how many output bytes they produce.
    """
    new = token_from_text(value)
    built = doc.build()
    bi, k, start, t = _locate(doc, pos, built)
    b = doc.block(bi)
    if b.kind == "stored":
        raise EditError(f"b{bi} is stored: it has data, not tokens (f6 to change its type)")
    tokens = list(b.tokens)
    off = pos - start
    intended = built.intended
    base, _end = _member_base(built, pos)
    added = _expand_after(intended[:pos], new, base)[pos:]
    over = min(len(added), len(intended) - pos) if overwrite else 0
    if over:
        return _write_over(doc, built, pos, over, new, added, value)
    said = ""
    if t is None:                                   # end of the block
        j = len(tokens)
        while j and tokens[j - 1].kind in ("end", "code", "bits"):
            j -= 1
        tokens[j:j] = new
        if any(x.kind in ("bits", "code") for x in new):
            # E6.10: raw bits typed at a block's end go before its
            # end-of-block, never after it, and nothing said so (6b's build
            # meant them as a final block's padding and built a literal).
            said = f", before b{bi}'s end-of-block"
            eob = next((it for it in built.items if it.key == ("eob",)
                        and it.label.startswith(f"b{bi}.tok@")), None)
            last = b.set.get("bfinal")
            final = last.value if last is not None else bi == len(doc.p.blocks) - 1
            if eob is not None and final:
                said += (f" (bits after it are the padding of its last byte: ctrl+f x on one, "
                         f"or irriflate bits {eob.label}+{eob.end - eob.start} overwrite "
                         f"0b...)")
    elif off == 0:
        tokens[k:k] = new
    elif t.kind in ("text", "literal"):
        tokens[k:k + 1] = [Token(t.kind, t.line, data=t.data[:off])] + new + \
                          [Token(t.kind, t.line, data=t.data[off:])]
    else:
        can = _coder(doc, bi, built)
        tokens[k:k + 1] = (_part_match(t, off, start, intended, can, base)
                           + new + _match_rest(t, off, start, intended, can, base))
    _rewrite(doc, bi, _joined(tokens))
    doc.changes.append(f"inserted {value.strip()} at {pos}{said}")
    _keep_the_rest(doc, built, pos, 0, added)
    return len(added)


def _write_over(doc: Doc, built: Build, pos: int, n: int, new: list[Token],
                added: bytes, value: str) -> int:
    """insert_token's overwrite: the tokens take the place of output
    pos..pos+n-1, which can run on into later blocks (they lose their
    first bytes); what the tokens make past the end of the output is
    added there."""
    intended = built.intended
    base, mend = _member_base(built, pos)
    y = pos + n
    if y > mend:
        raise EditError(f"{value.strip()} makes {nof(len(added), 'byte')}, past the end of "
                        f"this gzip member at {mend}: write it in insert mode (ctrl+o), or "
                        "shorter")
    first = True
    for bi, bb in enumerate(built.blocks):
        if bb.out_start >= y:
            break
        if bb.out_end <= pos or bb.out_start == bb.out_end:
            continue                            # before it, or an empty block
        b = doc.block(bi)
        if any(t.kind == "image" for t in b.tokens):
            raise EditError(f"b{bi} holds the image's pixels: its bytes come from the "
                            "rows, so a token can't write over them")
        lo, hi = max(pos, bb.out_start), min(y, bb.out_end)
        if b.kind == "stored":
            if first:
                raise EditError(f"b{bi} is stored: it has data, not tokens (f6 to change "
                                "its type)")
            data = b.data or b""
            doc.replace_group(bi, "data", data_lines(data[hi - bb.out_start:]))
            continue
        can = _coder(doc, bi, built)
        head, rest = _cut_tokens(list(b.tokens), bb.out_start, lo, hi, intended, can, base)
        _rewrite(doc, bi, _joined(head + (new if first else []) + rest))
        first = False
    same = added[:n] == intended[pos:y]
    more = len(added) - n
    doc.changes.append(f"wrote {value.strip()} over {pos}..{y - 1}"
                       + (f", and {nof(more, 'byte')} more at the end" if more else "")
                       + (": the same bytes, so the output didn't change" if same and not more
                          else ""))
    _keep_the_rest(doc, built, pos, n, added)
    return len(added)


def _expand_after(before: bytes, tokens: list[Token], base: int = 0) -> bytes:
    """`before` plus what the tokens produce (reads before `base`, the start
    of the data or of this gzip member, are zeros)."""
    out = bytearray(before)
    for t in tokens:
        if t.kind in ("literal", "text"):
            out += t.data
        elif t.kind == "match":
            for _ in range(t.length):
                src = len(out) - t.distance
                out.append(out[src] if src >= base else 0)
    return bytes(out)


_HEADER_GROUPS = ("clc", "litlen", "dist", "ops", "field:hlit", "field:hdist",
                  "field:hclen")


def set_kind(doc: Doc, bi: int, kind: str) -> None:
    """Change a block's type, keeping what it produces."""
    if kind not in ("stored", "fixed", "dynamic"):
        raise EditError("a block's type is stored, fixed or dynamic (BTYPE can lie: "
                        f"set b{bi}.btype)")
    b = doc.block(bi)
    if doc.p.flush_of(bi) is not None:          # its line is the next message's
        raise EditError(flush_words(doc.p, bi))
    if b.kind == kind:
        raise EditError(f"b{bi} is already {kind}")
    built = doc.build()
    bb = built.blocks[bi]
    produced = built.intended[bb.out_start:bb.out_end]
    if any(t.kind in ("code", "bits") for t in b.tokens):
        raise EditError(f"b{bi} has raw code/bits tokens, which have no meaning to keep")
    # H4.8: a block that takes the image's bytes keeps taking them (written
    # out, the next block's `image` took them again from the start).
    image = None
    if bb.image:
        if b.kind == "stored":
            image = Token("image", 0, length=b.image_take if b.image_take is not None else -1)
        elif kind == "stored":
            own = [t for t in b.tokens if t.kind not in ("image", "end")]
            if own:
                raise EditError(f"b{bi} has the image's bytes and tokens of its own; a "
                                "stored block's data is one or the other (image off "
                                "writes the image out as text first)")
            sized = _image_sized(doc, bi, built)
            lengths = [t.length for t, _n in sized if t.kind == "image"]
            image = Token("image", 0, length=-1 if min(lengths) < 0 else sum(lengths))
    dropped = []
    drop = list(_HEADER_GROUPS) if kind != "dynamic" else []
    drop += ["field:lz77", "tokens"] if kind == "stored" else []
    drop += ["field:len", "field:nlen", "field:pad", "data"] if b.kind == "stored" else []
    for g in drop:
        if g in doc.block(bi).groups:
            if g not in ("tokens", "data"):
                dropped.append(g.split(":")[-1])
            doc.replace_group(bi, g, [])
    b = doc.block(bi)
    head, cmt = _code_part(doc.lines[b.line - 1])
    words = head.split()
    if words[0] == "message":
        words[1:] = [kind]          # a session's `message [KIND]`: the kind is optional
    else:
        words[1] = kind
    doc.lines[b.line - 1] = " ".join(words) + (f"  {cmt}" if cmt else "")
    doc.reparse()
    if kind == "stored":
        doc.replace_group(bi, "data", token_lines([image]) if image is not None
                          else data_lines(produced))
    elif b.kind == "stored":
        doc.replace_group(bi, "tokens", token_lines([image if image is not None
                                                     else Token("text", 0, data=produced)]))
    doc.changes.append(f"b{bi} is now {kind}" +
                       (f"; dropped its hand-set {', '.join(dropped)}" if dropped else ""))


# ---- bits ----------------------------------------------------------------------------------

def add_patch(doc: Doc, anchor: str, op: str, arg: str) -> None:
    line = f"patch {anchor} {op} {arg}"
    doc.lines.insert(len(doc.lines) - (1 if doc.lines and doc.lines[-1] == "" else 0), line)
    doc.reparse()
    built = doc.build()
    name = anchor.partition("+")[0]
    k = len(doc.p.patches) - 1
    if any(p.line == doc.p.patches[-1].line and "isn't in the stream" in p.message
           for p in built.problems):
        if any(part.label == name for part in built.parts):
            # T7.9: "gzip.os isn't a field in the stream", of a field the
            # left pane lists. Patches are for the DEFLATE stream's bits.
            raise EditError(f"{name} is a {doc.p.container} field, outside the DEFLATE "
                            f"stream: patches change the stream's bits. Set it instead "
                            f"(f2, or set {name}=VALUE)")
        raise EditError(f"{name} isn't a field in the stream (patches are anchored to "
                        "one: b0.hlit, b0.tok@6 (the token at output 6), ...)")
    m = built.patches[k] if k < len(built.patches) else None
    # T7.8: say what it did; "changes nothing" when the bits were there.
    doc.changes.append(f"added p{k}: " + (f"{m.text} {m.effect['does']}"
                                          if m is not None and m.applied and m.effect
                                          and "changes nothing" in m.effect["does"]
                                          else f"{m.text}: {m.effect['text']}"
                                          if m is not None and m.applied and m.effect
                                          else line))


# ---- the field list ------------------------------------------------------------------------

def fields(p: Project, built: Build) -> list[dict]:
    """Every field: address, value, derived or hand-set, and where it is."""
    out = []
    # A field cut by a PNG chunk boundary is several parts with one label.
    # A file.truncate cut: the values are what's built (the file before the
    # cut), and "cut" says how much of each the file has (T9.6: a CRC cut to
    # 2 of its 4 bytes read as 27967, "derived"; a name cut to "ozyman").
    cut = bool(built.uncut)
    data = built.uncut if cut else built.data
    joined: dict[str, list] = {}
    for part in (built.uncut_parts if cut else built.parts):
        if part.label in ("deflate",) or part.label.endswith(".type"):
            continue
        joined.setdefault(part.label, []).append(part)
    for label, parts in joined.items():
        raw = b"".join(data[x.start:x.end] for x in parts)
        state = "set" if label in p.fields else "derived"
        spec = field_spec(p.container, label)
        value = int.from_bytes(raw, "big" if p.container in ("zlib", "png") or
                               label.startswith(("png.", "zlib.")) else "little") \
            if isinstance(spec, int) else raw.hex()
        row = {"address": label, "value": value, "state": state,
               "bytes": [parts[0].start, parts[-1].end]}
        if len(parts) > 1:
            row["pieces"] = [[x.start, x.end] for x in parts]
        if cut:
            have = sum(max(0, min(x.end, len(built.data)) - x.start) for x in parts)
            if have < len(raw):
                row["cut"] = [have, len(raw)]    # bytes in the file, of the field's
        out.append(row)
    from ..verdict import describe
    for it in built.items:
        bi = int(it.label[1:].split(".", 1)[0]) if it.label.startswith("b") else None
        b = p.blocks[bi] if bi is not None and bi < len(p.blocks) else None
        k = it.key
        value = k[1] if k[0] in ("bfinal", "btype", "hlit", "hdist", "hclen", "pad", "len",
                                 "nlen") else k[2] if k[0] == "clc" else describe(k)
        row = {"address": it.label, "value": value,
               "state": _state(b, it, built, bi), "bits": [it.start, it.end]}
        # A hand-set descriptor can lie: say what it would be. T6.8: a
        # stored block's LEN / NLEN / padding and any block's BFINAL too.
        if k[0] in ("btype", "hlit", "hdist", "hclen", "bfinal", "len", "nlen", "pad") and \
                row["state"] == "set" and b is not None and bi < len(built.blocks):
            bb = built.blocks[bi]
            n = bb.out_end - bb.out_start
            starts = {m.value for m in p.members}
            last = bi + 1 == len(p.blocks) or bi + 1 in starts
            row["derived"] = {"btype": BTYPE_OF.get(b.kind), "hlit": bb.hlit,
                              "hdist": bb.hdist, "hclen": bb.hclen, "bfinal": int(last),
                              "len": n, "nlen": ~n & 0xFFFF, "pad": 0}[k[0]]
        out.append(row)
    for bi, (b, bb) in enumerate(zip(p.blocks, built.blocks)):
        if b.kind != "dynamic":
            continue
        for name, lengths, written in (("litlen", bb.litlen, b.litlen),
                                       ("dist", bb.dist, b.dist)):
            filled = bb.filled.get(name, set())
            pins = bb.pinned.get(name, {})
            solved = "derived (solved)" if pins else "derived (fill)"
            for s, l in enumerate(lengths):
                if l or s in written:
                    if s in written and isinstance(written[s].value, str):
                        state, value = "pinned", f"0b{written[s].value}"
                    else:
                        hand = s in written and written[s].value is not None
                        op = bb.by_op.get(name, {}).get(s)
                        state = "set" if hand or b.ops_set else \
                            f"from op @{op[0]}" if op is not None else \
                            solved if s in filled else \
                            "derived (spare, not needed)" if s in bb.spares.get(name, ()) \
                            else "derived"
                        value = l
                    out.append({"address": f"b{bi}.{name}[{s}]", "value": value,
                                "state": state})
    return out


def _state(b: Block | None, it, built: Build, bi: int | None) -> str:
    if b is None:
        return "set"                              # patches
    field = it.label.split(".", 1)[1]
    name = re.split(r"[\[@]", field)[0]
    if name in _SCALARS:
        return "set" if name in b.set else "derived"
    if name == "clc":
        s = int(field[4:-1])
        if b.clc and s in b.clc and b.clc[s] is not None:
            return "pinned" if isinstance(b.clc[s], str) else "set"
        return "derived (fill)" if s in built.blocks[bi].filled.get("clc", ()) else "derived"
    if name == "ops":
        if b.ops_set:
            return "set"
        k = int(field[4:-1])
        ops = built.blocks[bi].ops
        return "set" if 0 <= k < len(ops) and ops[k].at is not None else "derived"
    if name == "tok":
        pos = int(field[4:])
        starts, spans = _token_index(built, bi)
        i = bisect_right(starts, pos) - 1
        # Several tokens can start at one position (an end after the last
        # byte): the first that covers pos, as a walk from the start would find.
        while i > 0 and starts[i - 1] == starts[i]:
            i -= 1
        while 0 <= i < len(spans) and spans[i][0] <= pos:
            start, end, derived = spans[i]
            if pos < end:
                return "derived" if derived else "set"
            i += 1
        return "set"
    return "set"


def _token_index(built: Build, bi: int):
    """Block bi's tokens as (start, end, derived), with their starts, for
    bisecting. Made once per build: fields() asks about every token."""
    cache = getattr(built, "_token_index", None)
    if cache is None:
        cache = built._token_index = {}
    if bi not in cache:
        spans = [(start, start + max(_out_len(t), 1), t.from_text)
                 for t, start in _token_positions(built.blocks[bi])]
        cache[bi] = ([sp[0] for sp in spans], spans)
    return cache[bi]


def _out_len(t: Token) -> int:
    return len(t.data) if t.kind == "literal" else t.length if t.kind == "match" else 0


def _token_positions(bb):
    pos = bb.out_start
    for t in bb.tokens:
        yield t, pos
        pos += _out_len(t)


# ---- PNG chunks -------------------------------------------------------------------------

_ANCHOR = re.compile(r"^png\.(ihdr|idat|iend|chunk\[(\d+)\])$")


def _layout(doc: Doc) -> list:
    from .containers import png_layout
    if doc.p.container != "png":
        raise EditError(f"chunks are PNG's; this is {doc.p.container}")
    return png_layout(doc.p.chunks)


def _find(order: list, anchor: str) -> int:
    """Index in the layout of png.ihdr / png.idat (the first) / png.iend / png.chunk[N]."""
    m = _ANCHOR.match(anchor)
    if not m:
        raise EditError(f"{anchor!r} isn't a chunk: png.ihdr, png.idat, png.iend or "
                        "png.chunk[N]")
    if m.group(2) is not None:
        raws = [i for i, c in enumerate(order) if c.kind == "raw"]
        n = int(m.group(2))
        if n >= len(raws):
            raise EditError(f"there's no png.chunk[{n}]" + (
                f" (they're png.chunk[0]..png.chunk[{len(raws) - 1}])" if raws else
                " (the project writes no chunks of its own)"))
        return raws[n]
    return next(i for i, c in enumerate(order) if c.kind == m.group(1))


def _chunk_text(c) -> list[str]:
    from ..disasm import _chunk_line
    if c.kind == "raw":
        return _chunk_line(c.ctype, c.data) + [f"  stream {path}" for path, _ln in c.streams]
    return [c.kind + (" omit" if c.omit else "")]


def _write_chunks(doc: Doc, order: list) -> None:
    """Replace every chunk statement with `order`. The built chunks' lines are
    left out when they'd be placed there anyway."""
    raws = [c for c in order if c.kind == "raw"]
    plain = [c.kind for c in order if c.kind != "raw"]
    default = (plain == ["ihdr", "idat", "iend"] and not any(c.omit for c in order)
               and [c.kind for c in order] == ["ihdr"] + ["raw"] * len(raws) + ["idat", "iend"])
    new: list[str] = []
    for c in (raws if default else order):
        new += _chunk_text(c)
    old = sorted({ln for c in doc.p.chunks for ln in range(c.line, c.last_line + 1)})
    if old:
        at = old[0] - 1
        for ln in reversed(old):
            del doc.lines[ln - 1]
    else:
        at = doc.p.blocks[0].line - 1 if doc.p.blocks else len(doc.lines)
        while at > 0 and doc.lines[at - 1].lstrip().startswith("#"):
            at -= 1
        if new:
            new = new + [""]
            if at > 0 and doc.lines[at - 1].strip():
                new.insert(0, "")
    doc.lines[at:at] = new
    if not new and 0 < at < len(doc.lines) and not doc.lines[at - 1].strip() \
            and not doc.lines[at].strip():
        del doc.lines[at]                 # the group's gone: don't leave two blank lines
    doc.reparse()


def chunk_command(doc: Doc, args: list[str]) -> None:
    from .model import Chunk
    from .parse import _bytes_arg, _chunk_type
    if not args:
        raise EditError("chunk add|delete|move|restore|split ...")
    action, rest = args[0], args[1:]
    order = _layout(doc)
    if action == "add":                     # TYPE [BYTES...] [stream FILE] [before|after ANCHOR]
        where = ("before", "png.idat")
        if len(rest) >= 3 and rest[-2] in ("before", "after"):
            where, rest = (rest[-2], rest[-1]), rest[:-2]
        if not rest:
            raise EditError("usage: chunk add TYPE [BYTES...] [stream FILE] "
                            "[before|after ANCHOR]")
        streams = []                        # P8: trailing `stream FILE` pairs
        while len(rest) >= 3 and rest[-2] == "stream":
            streams.insert(0, (rest[-1], 0))
            rest = rest[:-2]
        if rest and rest[-1] == "stream":
            raise EditError("stream needs a file: chunk add TYPE ... stream FILE")
        try:
            c = Chunk("raw", 0, _chunk_type(rest[0], 0),
                      _bytes_arg(rest[1:], 0, "chunk data") if rest[1:] else b"")
        except ParseError as e:
            raise EditError(e.message) from None
        c.streams = streams
        i = _find(order, where[1]) + (where[0] == "after")
        order.insert(i, c)
        name = c.ctype.decode("latin-1")
        an = "an" if name[:1].lower() in "aeiou" else "a"
        doc.changes.append(f"added {an} {name} chunk {where[0]} {where[1]}")
    elif action in ("delete", "omit"):      # ANCHOR
        if len(rest) != 1:
            raise EditError(f"usage: chunk {action} png.chunk[N] | png.ihdr | png.iend")
        i = _find(order, rest[0])
        c = order[i]
        if c.kind == "raw":
            del order[i]
            doc.changes.append(f"deleted {rest[0]}")
        elif c.kind == "idat":
            raise EditError("the IDATs hold the stream; split it into more or fewer "
                            "(chunk split, png.idat.size) instead")
        else:
            c.omit = True
            doc.changes.append(f"left out {rest[0]} (chunk restore {rest[0]} puts it back)")
    elif action == "restore":
        if len(rest) != 1 or rest[0] not in ("png.ihdr", "png.iend"):
            raise EditError("usage: chunk restore png.ihdr|png.iend")
        order[_find(order, rest[0])].omit = False
        doc.changes.append(f"put back {rest[0]}")
    elif action == "move":                  # ANCHOR before|after ANCHOR
        if len(rest) != 3 or rest[1] not in ("before", "after"):
            raise EditError("usage: chunk move ANCHOR before|after ANCHOR")
        i = _find(order, rest[0])
        if rest[0] == "png.idat" and sum(c.kind == "idat" for c in order) > 1:
            raise EditError("the IDAT pieces are placed by several idat lines; move them "
                            "in the source (f9)")
        # Both found before anything moves (H4.3: png.chunk[1] was looked up
        # with png.chunk[0] taken out, so it meant the chunk after it; and a
        # chunk moved next to itself wasn't there to find, H4.2).
        j = _find(order, rest[2])
        if j == i:
            raise EditError(f"{rest[0]} and {rest[2]} are the same chunk: move it "
                            "before or after another one")
        c = order.pop(i)
        j = j - (j > i) + (rest[1] == "after")
        order.insert(j, c)
        doc.changes.append(f"moved {rest[0]} {rest[1]} {rest[2]}")
    elif action == "split":                 # ZLIB-OFFSET ...
        if not rest:
            raise EditError("usage: chunk split OFFSET  (a byte offset in the zlib stream)")
        b = doc.build()
        cuts = _current_cuts(doc, b)
        for a in rest:
            cuts.append(_int(a, 0, "a split offset"))
        cuts.sort()
        _set_container(doc, "png.idat.size", None)
        _set_container(doc, "png.idat.split", " ".join(map(str, cuts)))
        doc.changes.append("split the IDAT at the zlib stream's byte " + ", ".join(rest))
        return
    else:
        raise EditError(f"unknown chunk action {action!r}: add, delete, move, restore, split")
    _write_chunks(doc, order)


def _current_cuts(doc: Doc, b: Build) -> list[int]:
    """Where the zlib stream is cut now, as offsets."""
    cuts, at = [], 0
    names = [p.label for p in b.parts if re.match(r"^png\.idat(\[\d+\])?\.length$", p.label)]
    for name in names[:-1]:
        part = next(p for p in b.parts if p.label == name)
        at += int.from_bytes(b.data[part.start:part.end], "big")
        cuts.append(at)
    return cuts


def set_chunk(doc: Doc, n: int, what: str, value: str) -> None:
    from .parse import _bytes_arg, _chunk_type
    order = _layout(doc)
    c = order[_find(order, f"png.chunk[{n}]")]
    try:
        if what == "type":
            c.ctype = _chunk_type(value.strip(), 0)
        else:
            c.data = _bytes_arg(_split(value, 0), 0, "chunk data") if value.strip() else b""
    except ParseError as e:
        raise EditError(e.message) from None
    _write_chunks(doc, order)


# ---- PNG image as pixels ------------------------------------------------------------------

def _image_layout(doc: Doc):
    from ..derive.pngfilter import layout_from_fields
    if doc.p.container != "png":
        raise EditError(f"an image is PNG's; this is {doc.p.container}")
    return layout_from_fields(doc.p.fields)


def _row_text(row: bytes, lay) -> str:
    step = lay.bits_per_pixel // 8 if lay.bits_per_pixel >= 8 else 0
    if not row:
        return "  row"
    if not step:
        return f"  row {row.hex()}"
    return "  row " + " ".join(row[i:i + step].hex() for i in range(0, len(row), step))


def _filter_text(v) -> str:
    return v if isinstance(v, str) else str(v)


def _write_image(doc: Doc, rows: list[bytes], default, filters: dict, overrides: dict) -> None:
    """Replace the image group (or add it above the first block)."""
    lay = _image_layout(doc)
    new = ["image"] + [_row_text(r, lay) for r in rows]
    if default is not None:
        new.append(f"  filter {_filter_text(default)}")
    for k in sorted(filters, key=lambda k: tuple(int(x) for x in k.split(":"))):
        new.append(f"  filter {k} {_filter_text(filters[k])}")
    for off in sorted(overrides):
        new.append(f"  byte {off} 0x{overrides[off]:02x}")
    im = doc.p.image
    if im is not None:
        doc.lines[im.line - 1:im.last_line] = new
    else:
        at = doc.p.blocks[0].line - 1 if doc.p.blocks else len(doc.lines)
        while at > 0 and doc.lines[at - 1].lstrip().startswith("#"):
            at -= 1
        doc.lines[at:at] = new + [""]
    doc.reparse()


def _image_state(doc: Doc):
    im = doc.p.image
    if im is None:
        raise EditError("there's no image yet: `image new`, or `image from-output` to "
                        "take the one the stream makes now")
    return ([v.value for v in im.rows], im.default.value if im.default else None,
            {k: v.value for k, v in im.filters.items()},
            {k: v.value for k, v in im.bytes.items()})


def _release_compression(doc: Doc, bi: int) -> list[str]:
    """Everything hand-set about how a block is compressed, back to derived."""
    b = doc.block(bi)
    gone = []
    for name in ("hlit", "hdist", "hclen", "len", "nlen", "pad"):
        if name in doc.block(bi).set:
            doc.set_scalar(bi, name, None)
            gone.append(name)
    for group in ("clc", "ops", "litlen", "dist"):
        if doc.block(bi).groups.get(group):
            doc.replace_group(bi, group, [])
            gone.append(group)
    return gone


def image_command(doc: Doc, args: list[str]) -> None:
    from ..project.image import layout as reader_layout, raw_rows
    from ..derive.pngfilter import image_data
    from .model import ImageSpec, Value
    if not args or args[0] not in ("new", "from-output", "off"):
        raise EditError("usage: image new | from-output | off")
    action = args[0]
    lay = _image_layout(doc)
    from .image import MAX_PIXELS
    if action != "off" and lay is not None and lay.width * lay.height > MAX_PIXELS:
        # (H4.20: a row of 2^32-1 pixels was being written out as text.)
        raise EditError(f"the image is {lay.width}x{lay.height}, too big to write as pixel "
                        f"rows (over {MAX_PIXELS} pixels): set png.ihdr.width and height "
                        "smaller first")
    if action == "off":
        b = doc.build()
        _image_state(doc)
        for bi in reversed(range(len(doc.p.blocks))):
            bb = b.blocks[bi]
            if not bb.image:
                continue
            blk = doc.block(bi)
            data = b.intended[bb.out_start:bb.out_end]
            if blk.kind == "stored":
                doc.replace_group(bi, "data", data_lines(data))
            else:
                toks, it = [], iter(bb.image)
                written = blk.tokens or [Token("image", 0, length=-1)]
                for t in written:
                    if t.kind == "image":
                        out, n, off = next(it, (0, 0, 0))
                        toks.append(Token("text", t.line, data=b.image_data[off:off + n]))
                    else:
                        toks.append(t)
                _rewrite(doc, bi, toks)
        im = doc.p.image
        del doc.lines[im.line - 1:im.last_line]
        if im.line - 1 < len(doc.lines) and not doc.lines[im.line - 1].strip() and \
                im.line > 1 and not doc.lines[im.line - 2].strip():
            del doc.lines[im.line - 1]
        doc.reparse()
        doc.changes.append("the image's bytes are text in the blocks now; no more pixels")
        return
    if doc.p.image is not None:
        raise EditError("there's an image already (image off removes it)")
    # What lied before the image changes the IDAT data: a length or CRC set to
    # lie stays set; one that told the truth goes back to derived (T10.12).
    lied = {p.where for p in doc.build().problems}
    if action == "new":
        rows = [bytes(lay.row_bytes(lay.width))] * lay.height
        default, filters = None, {}
    else:
        b = doc.build()
        rl = reader_layout(b.data)
        if rl is None:
            raise EditError("no IHDR a reader could use, so no image to take")
        out = b.readback.output
        if len(out) != rl.size:
            raise EditError(f"the stream makes {nof(len(out), 'byte')} and the image needs "
                            f"{rl.size}; make them agree first (or keep it as tokens)")
        rows, found = raw_rows(rl, out)
        # The default that fits most rows; the rest get a line each.
        def chosen(default):
            spec = ImageSpec(0, 0, [Value(r, 0) for r in rows],
                             Value(default, 0) if default != "auto" else None)
            return {r.key: r.ftype for r in image_data(spec, lay)[1]}
        best, best_n = "auto", -1
        for cand in ("auto", "none", "sub", "up", "average", "paeth"):
            got = chosen(cand)
            n = sum(got[k] == v for k, v in found.items())
            if n > best_n:
                best, best_n = cand, n
        got = chosen(best)
        default = None if best == "auto" else best
        names = ("none", "sub", "up", "average", "paeth")
        filters = {k: (names[v] if v <= 4 else v) for k, v in found.items() if got[k] != v}
    _write_image(doc, rows, default, filters, {})
    # Every block's content becomes its share of the image; how it's compressed is
    # derived again (the tokens change, so hand-set tables and lengths would lie).
    b = doc.build()
    blocks = doc.p.blocks
    released = []
    if action == "new":
        targets = [(0, -1)]
    else:
        targets = [(bi, -1 if bi == len(blocks) - 1 else bb.out_end - bb.out_start)
                   for bi, bb in enumerate(b.blocks)]
    for bi, n in targets:
        if any(t.kind in ("code", "bits") for t in doc.block(bi).tokens):
            raise EditError(f"b{bi} has raw bits in it; take them out first")
        released += [f"b{bi}.{g}" for g in _release_compression(doc, bi)]
        if doc.block(bi).kind == "stored":
            doc.replace_group(bi, "data", ["  image" + (f" {n}" if n >= 0 else "")])
        else:
            doc.replace_group(bi, "tokens", ["  image" + (f" {n}" if n >= 0 else "")])
    for a in list(doc.p.fields):
        # The split (png.idat.split / .size) is the user's: it stays.
        if re.match(r"^png\.idat(\[\d+\])?\.(length|crc)$", a) and a not in lied:
            _set_container(doc, a, None)
            released.append(a)
    # Checksums and lengths that still tell the truth go back to derived, so they
    # keep telling it when pixels change. One that lies was set that way: it stays.
    from .containers import _DESCRIPTORS
    lying = {p.where for p in doc.build().problems} | lied
    for a in list(doc.p.fields):
        key = re.sub(r"^png\.(chunk|idat)\[\d+\]\.", "png.idat.", a)
        # zlib.flg checks only the header, which the image doesn't change:
        # a right one stays as the file had it (its FLEVEL too).
        if key in _DESCRIPTORS and a not in lying and a != "zlib.flg":
            _set_container(doc, a, None)
            released.append(a)
    if action == "from-output":
        after = doc.build()
        if after.readback.output != b.readback.output:
            raise EditError("internal error: the image as pixels doesn't make the same bytes; "
                            "nothing was changed. Please report it with the file.")
    doc.changes.append(("a new image: " + f"{nof(lay.height, 'row')} of zeros" if action == "new"
                        else f"the image as pixels: {nof(len(rows), 'row')}, filter "
                        f"{default or 'auto'} " + (
                            "for every row" if not filters else
                            f"but for {nof(len(filters), 'row')} with a filter of "
                            f"{'its' if len(filters) == 1 else 'their'} own"))
                       + (f"; released {', '.join(released)} (compression is derived now)"
                          if released else ""))


def set_image(doc: Doc, address: str, value: str | None) -> None:
    """image.filter, image.filter[ROW], image.byte[N], image.row[Y], image.pixel[X,Y]."""
    from .parse import filter_value
    rows, default, filters, overrides = _image_state(doc)
    m = re.match(r"^image\.(filter|byte|row|pixel|bytes)(?:\[([^\]]+)\])?$", address)
    if not m:
        raise EditError(f"not an image address: {address} (image.filter, image.filter[ROW], "
                        "image.byte[N], image.row[Y], image.pixel[X,Y])")
    what, idx = m.group(1), m.group(2)
    try:
        if what == "filter" and idx is None:
            default = None if value is None else filter_value(value, 0)
        elif what == "filter":
            p, _, y = idx.rpartition(":")
            key = f"{int(p)}:{int(y)}" if p else str(int(y))
            if value is None:
                if key not in filters:
                    raise EditError(f"row {key}'s filter isn't set")
                del filters[key]
            else:
                filters[key] = filter_value(value, 0)
        elif what == "bytes" and value is None:
            overrides = {}
        elif what == "byte":
            off = _int(idx, 0, "a byte offset")
            if value is None:
                if off not in overrides:
                    raise EditError(f"image byte {off} isn't hand-set")
                del overrides[off]
            else:
                overrides[off] = _ranged(value, 0, 0, 255, "byte")
        elif what == "row" and value is not None:
            y = _int(idx, 0, "a row")
            data = parse_hex(value)
            while len(rows) <= y:
                rows.append(bytes(len(rows[-1]) if rows else 0))
            rows[y] = data
        elif what == "pixel" and value is not None:
            lay = _image_layout(doc)
            x, _, y = idx.partition(",")
            x, y = _int(x.strip(), 0, "x"), _int(y.strip(), 0, "y")
            if y >= len(rows):
                raise EditError(f"there's no row {y} (the image has {len(rows)})")
            row = bytearray(rows[y])
            bits = lay.bits_per_pixel
            if bits >= 8:
                step = bits // 8
                px = parse_hex(value)
                if len(px) != step:
                    raise EditError(f"a pixel here is {nof(step, 'byte')}; got {len(px)}")
                if (x + 1) * step > len(row):
                    raise EditError(f"there's no pixel {x} in row {y}")
                row[x * step:(x + 1) * step] = px
            else:
                from ..derive.pngfilter import _pack, _pixels
                pixels = _pixels(bytes(row), lay.width, bits)
                if x >= len(pixels):
                    raise EditError(f"there's no pixel {x} in row {y}")
                pixels[x] = _ranged(value, 0, 0, (1 << bits) - 1, "pixel value")
                row = bytearray(_pack(pixels, bits))
            rows[y] = bytes(row)
        else:
            raise EditError(f"can't {'release' if value is None else 'set'} {address}")
    except ParseError as e:
        raise EditError(e.message) from None
    _write_image(doc, rows, default, filters, overrides)
    doc.changes.append(f"{'released' if value is None else 'set'} {address}"
                       + (f" {value}" if value is not None else ""))


def _image_at(built: Build, pos: int) -> int | None:
    """The image-data offset of output byte `pos`, if an `image` made it."""
    for bb in built.blocks:
        for out, n, off in bb.image:
            if out <= pos < out + n:
                return off + pos - out
    return None


# ---- gzip members ---------------------------------------------------------------------------

_MEMBER_ADDR = re.compile(r"^(gzip|trailer)\[(\d+)\]\.")


def _member_ranges(doc: Doc) -> list[tuple[int, int]]:
    """(first block, block after the last) of each member."""
    starts = [0] + [m.value for m in doc.p.members]
    return list(zip(starts, starts[1:] + [len(doc.p.blocks)]))


def member_command(doc: Doc, args: list[str]) -> None:
    if doc.p.container != "gzip":
        raise EditError(f"members are gzip's; this is {doc.p.container}")
    if len(args) != 2 or args[0] not in ("add", "remove"):
        raise EditError("usage: member add OUTPUT-POSITION | member remove N")
    if args[0] == "add":
        pos = _int(args[1], 0, "an output position")
        built = doc.build()
        n = len(built.intended)
        if not 0 <= pos <= n:
            raise EditError(f"output position {pos} is outside the output: a member starts at "
                            f"0..{n} ({n} is its end)")
        starts = [bb.out_start for bb in built.blocks]
        if 0 < pos < n and pos not in starts:
            cut(doc, pos)
            built = doc.build()
        # The first block starting there that doesn't start a member already.
        # None (a member starts there, or it's the end): the new member is
        # empty (E2.1: "a member starts at 22 already", and nothing made one).
        firsts = {0} | {m.value for m in doc.p.members}
        bi = next((i for i, bb in enumerate(built.blocks)
                   if bb.out_start == pos and i not in firsts), None)
        if bi is None:
            _empty_member(doc, built, pos)
            return
        k = sum(m.value < bi for m in doc.p.members) + 1      # the new member's number
        before = built.intended                               # the output to keep
        _renumber(doc, k, +1, reparse=False)          # lines stay where they are
        at = doc.block(bi).line - 1
        doc.lines[at:at] = ["member"] if at and not doc.lines[at - 1].strip() else ["", "member"]
        doc.reparse()
        _localize(doc, k, before)
        doc.changes.append(f"member {k} starts at output position {pos} (b{bi})")
        # The block before ends member k-1's stream now: a hand-set BFINAL 0
        # there would have a decoder read on into member k's header (T9.4).
        prev = doc.block(bi - 1).set.get("bfinal")
        if prev is not None and prev.value == 0:
            doc.set_scalar(bi - 1, "bfinal", None)
            doc.changes.append(f"b{bi - 1} ends member {k - 1} now: its hand-set bfinal 0 is "
                               "released (derived 1)")
        return
    k = _int(args[1], 0, "a member number")
    if not 1 <= k <= len(doc.p.members):
        raise EditError("there's no member {k} to remove" if doc.p.members else
                        "there's only one member")
    m = doc.p.members[k - 1]
    gone = [v.line for a, v in doc.p.fields.items() if _MEMBER_ADDR.match(a) and
            int(_MEMBER_ADDR.match(a).group(2)) == k]
    built = doc.build()
    before = built.intended                           # the output to keep
    first = m.value
    stop = next((n.value for n in doc.p.members[k:]), len(doc.p.blocks))
    start = built.blocks[first].out_start if first < len(built.blocks) else len(before)
    # The last block of member k-1 ended its stream; joined, it doesn't, and
    # a hand-set `final` there (disassembly writes one) would stop a decoder
    # before member k's blocks: 666 bytes became 417 (T9.4). cut and merge
    # move `final` with the stream's end the same way.
    last = m.value - 1
    final = doc.block(last).set.get("bfinal") if last >= 0 else None
    _renumber(doc, k + 1, -1, reparse=False)          # lines stay where they are
    for ln in sorted(gone + [m.line], reverse=True):
        del doc.lines[ln - 1]
    doc.reparse()
    released = final is not None and final.value == 1
    if released:
        doc.set_scalar(last, "bfinal", None)
    doc.changes.append(f"member {k} joined to the one before"
                       + (f"; dropped its {nof(len(gone), 'hand-set field')}" if gone else "")
                       + (f"; b{last} isn't the last block of a member now: its final is "
                          "released" if released else ""))
    # Its matches that reached back before its start read zeros (each member
    # starts afresh); joined, they'd copy the member before's bytes (H4.11).
    _reaching_literals(doc, doc.build(), first, stop, start, before,
                       f"before where member {k} started")


def _empty_member(doc: Doc, built: Build, pos: int) -> None:
    """A new gzip member with nothing in it at output position `pos`, where a
    member starts already (it goes before that one, which moves up a number,
    its fields with it) or at the end. Its block is what gzip writes for an
    empty file: a fixed block with just its end-of-block code, 03 00."""
    firsts = [0] + [m.value for m in doc.p.members]
    k = next((j for j, f in enumerate(firsts)
              if f < len(built.blocks) and built.blocks[f].out_start == pos), None)
    empty = ["block fixed", "  end"]
    if k is None:                               # the end: a last member
        k = len(firsts)
        last = doc.block(len(built.blocks) - 1)
        doc.lines[last.last_line:last.last_line] = ["", "member"] + empty
        where = "after the last one"
    else:
        _renumber(doc, k, +1, reparse=False)    # lines stay where they are
        if k == 0:
            # Member 0's fields are written without a number; it's member 1 now.
            for a, v in doc.p.fields.items():
                if re.match(r"^(gzip|trailer)\.", a):
                    i = v.line - 1
                    doc.lines[i] = re.sub(r"^(\s*)(gzip|trailer)\.", r"\1\2[1].", doc.lines[i])
            at = doc.block(0).line - 1
            doc.lines[at:at] = empty + ["", "member"]
        else:
            at = doc.p.members[k - 1].line - 1
            doc.lines[at:at] = ["member"] + empty + [""]
        where = f"before the one that started there (member {k + 1} now)"
    doc.reparse()
    doc.changes.append(f"member {k} is new and empty, at output position {pos}, {where}: a "
                       "fixed block with only its end-of-block code (03 00, what gzip writes "
                       "for an empty file)")


def _renumber(doc: Doc, from_k: int, step: int, reparse: bool = True) -> None:
    """gzip[k] / trailer[k] lines for members from_k on move by step."""
    def fix(m):
        k = int(m.group(2))
        return f"{m.group(1)}[{k + step}]." if k >= from_k else m.group(0)
    for a, v in doc.p.fields.items():
        if _MEMBER_ADDR.match(a):
            i = v.line - 1
            new = _MEMBER_ADDR.sub(fix, doc.lines[i])
            doc.lines[i] = new.replace("gzip[0].", "gzip.").replace("trailer[0].", "trailer.")
    if reparse:
        doc.reparse()


def _localize(doc: Doc, k: int, intended: bytes) -> None:
    """Hand-written matches in member k that copy from before it would read
    zeros now (a decoder starts each member afresh): make them the literal
    bytes they produced, so the output stays the same."""
    built = doc.build()
    first, stop = _member_ranges(doc)[k]
    _reaching_literals(doc, built, first, stop, built.blocks[first].out_start, intended,
                       f"before member {k}")


def _reaching_literals(doc: Doc, built: Build, first: int, stop: int, base: int,
                       intended: bytes, where: str) -> None:
    """Hand-written matches in blocks first..stop-1 that copy from before
    output position `base`: the literal bytes they made in `intended`. For
    member add (they'd read zeros now) and member remove (they read zeros,
    and joined they'd copy the member before's bytes: H4.11)."""
    wrote = False
    for bi in range(first, stop):
        b = doc.block(bi)
        if b.kind == "stored":
            continue
        at, changed, toks = built.blocks[bi].out_start, False, []
        for t in b.tokens:
            n = len(t.data) if t.kind in ("literal", "text") else \
                t.length if t.kind == "match" else 0
            if t.kind == "match" and at - t.distance < base:
                toks.append(Token("literal", t.line, data=intended[at:at + n]))
                changed = True
            else:
                toks.append(t)
            at += n
        if changed:
            _rewrite(doc, bi, toks)
            doc.changes.append(f"b{bi}: matches reaching back {where} are literals now")
            wrote = True
    if not wrote:
        return
    # Those literals must be codes the block's table has. A real file's
    # table (hand-set ops) was made for the matches, and the changelog split
    # at b1 had no code for 118 of them: the output lost 117 bytes (T9.12).
    # The output is what this edit keeps, so such a block's table is derived.
    nocode = {}
    for p in doc.build().problems:
        m = _TOK_ADDR.match(p.where or "")
        if m and first <= int(m.group(1)) < stop and "has no code" in p.message:
            nocode[int(m.group(1))] = nocode.get(int(m.group(1)), 0) + 1
    for bi, n in sorted(nocode.items()):
        said = len(doc.changes)
        release(doc, f"b{bi}.header")
        del doc.changes[said:]                         # said once, below
        doc.changes.append(f"b{bi}'s own table had no code for {nof(n, 'literal')} it "
                           f"needs now: its table is derived (released b{bi}.header)")


# ---- byte constraints ----------------------------------------------------------------------

def add_constraint(doc: Doc, words: list[str]) -> None:
    """Add a `constrain` line: after the last one, or above the first block."""
    from .constraints import ConstraintError, parse_constraint
    try:
        c = parse_constraint(words, 0)
    except ConstraintError as e:
        raise EditError(str(e)) from None
    p = doc.p
    if any(o.text() == c.text() for o in p.constraints):
        doc.changes.append(f"{c.text()} is already there")
        return
    if p.constraints:
        at = max(o.line for o in p.constraints)
        doc.lines[at:at] = [c.text()]
    else:
        at = p.blocks[0].line - 1 if p.blocks else len(doc.lines)
        while at > 0 and doc.lines[at - 1].lstrip().startswith("#"):
            at -= 1                       # a comment above the block is the block's
        new = [c.text()]
        if at > 0 and doc.lines[at - 1].strip():
            new.insert(0, "")
        doc.lines[at:at] = new + [""]
    doc.reparse()
    doc.changes.append(f"added {c.text()}")


def remove_constraint(doc: Doc, which: list[str]) -> None:
    """Remove constraints: `all`, an id (c0, or 0), or the rule as written."""
    cs = doc.p.constraints
    if not cs:
        raise EditError("there are no constraints")
    if which == ["all"]:
        gone = list(cs)
    elif len(which) == 1 and re.match(r"^c?\d+$", which[0]):
        n = int(which[0].lstrip("c"))
        if n >= len(cs):
            raise EditError(f"there's no c{n} (constraints are c0..c{len(cs) - 1})")
        gone = [cs[n]]
    else:
        from .constraints import ConstraintError, parse_constraint
        try:
            want = parse_constraint(which, 0).text()
        except ConstraintError as e:
            raise EditError(str(e)) from None
        gone = [c for c in cs if c.text() == want]
        if not gone:
            raise EditError(f"no constraint {want}; there are: " +
                            ", ".join(f"c{i} {c.text()}" for i, c in enumerate(cs)))
    for c in sorted(gone, key=lambda c: c.line, reverse=True):
        i = c.line - 1
        del doc.lines[i]
        if 0 < i < len(doc.lines) and not doc.lines[i - 1].strip() and \
                not doc.lines[i].strip():
            del doc.lines[i]              # don't leave two blank lines behind
        doc.changes.append(f"removed {c.text()}")
    doc.reparse()


# ---- entry point -------------------------------------------------------------------------

_FORMAT_NAMES = {"raw": "raw DEFLATE", "zlib": "zlib", "gzip": "gzip", "png": "PNG",
                 "session": "session"}


def set_container_kind(doc: Doc, kind: str) -> None:
    """Change what wraps the DEFLATE stream: raw, zlib, gzip or png. The blocks
    stay as they are; the new wrapper's fields start derived. Lines that only
    mean something to the old one (its fields, gzip `member`s, PNG chunks) go,
    and the change list says which."""
    from .containers import CONTAINERS
    if kind not in CONTAINERS:
        raise EditError(f"the format is one of {', '.join(CONTAINERS)}, not {kind!r}")
    p = doc.p
    old = p.container
    if kind == old:
        raise EditError(f"it's already {_FORMAT_NAMES[kind]}")
    if "session" in (kind, old):
        raise EditError("a session is written by hand with `message` lines (its blocks "
                        "and sync flushes don't map to plain blocks); switching a project "
                        "into or out of `container session` isn't supported")
    if old == "png" and p.image is not None:
        raise EditError("the pixels are an `image` group, which only PNG has: "
                        "`image off` first turns them into plain data, then change it")
    drop: list[tuple[int, int]] = []          # (first line, last line), 1-based
    dropped: list[str] = []
    joined: list[str] = []
    if kind != "gzip" and p.members:
        # The members join into one stream as `member remove` joins them
        # (H4.19: the lines just went, so a member's matches that reached
        # back before it, zeros there, copied the member before's bytes, and
        # its hand-set `final` ended the joined stream early, as T9.4 did).
        n = len(p.members)
        said = len(doc.changes)
        for k in range(n, 0, -1):
            member_command(doc, ["remove", str(k)])
        joined = [c for c in doc.changes[said:] if not c.startswith("member ")]
        joined += [c.split("; ", 1)[1] for c in doc.changes[said:]
                   if c.startswith("member ") and "isn't the last block" in c]
        del doc.changes[said:]
        p = doc.p
        dropped.append(f"{n} member line{'s' if n > 1 else ''} and "
                       f"{'their' if n > 1 else 'its'} fields")
    for address, v in p.fields.items():
        if field_spec(kind, address) is None:
            drop.append((v.line, v.line))
            dropped.append(address)
    if kind != "png":
        for c in p.chunks:
            drop.append((c.line, max(c.line, getattr(c, "last_line", c.line) or c.line)))
        if p.chunks:
            dropped.append(f"{len(p.chunks)} chunk line{'s' if len(p.chunks) > 1 else ''}")
    for first, last in sorted(drop, reverse=True):
        del doc.lines[first - 1:last]
    doc.reparse()
    if doc.p.container_line:
        ln = doc.p.container_line
        comment = _code_part(doc.lines[ln - 1])[1]
        doc.lines[ln - 1] = f"container {kind}" + (f"  {comment}" if comment else "")
    else:                                    # no container line: raw by default
        at = next((i for i, l in enumerate(doc.lines) if _code_part(l)[0].strip()), 0)
        doc.lines.insert(at + 1, f"container {kind}")
    doc.reparse()
    doc.changes.append(f"now {_FORMAT_NAMES[kind]} (was {_FORMAT_NAMES[old]})"
                       + (f"; dropped {', '.join(dropped)}" if dropped else ""))
    doc.changes += joined


# ---- align: a block's data on a chosen bit of a byte (P4) -----------------------------

def data_start(b: Build, bi: int) -> int | None:
    """The stream bit where a decoder starts reading block bi's data: its
    first token (an empty block's end-of-block). None: it reads none."""
    return next((s.bit_start for s in b.readback.symbols if s.block == bi), None)


def phase_words(bit: int) -> str:
    """Where a bit sits in its byte: 'a byte boundary', 'bit 4 of a byte'
    (bit 0 is a byte's first, its lowest: DEFLATE fills bytes from there)."""
    return "a byte boundary" if bit % 8 == 0 else f"bit {bit % 8} of a byte"


def align_refusal(p: Project, b: Build, bi: int, want: int | None = None) -> str | None:
    """Why `align` can't move block bi's data, in words; None if it may.
    The TUI says it before asking for a bit. A stored block's data is on a
    byte boundary already: refused only for another bit."""
    if not 0 <= bi < len(p.blocks):
        return f"there's no block {bi} (blocks are b0..b{len(p.blocks) - 1})"
    kind = p.blocks[bi].kind
    if bi in b.unread:
        return f"b{bi} is never read (a block before it is final), so no decoder reads its data"
    if kind == "stored":
        return None if want == 0 else (
            f"b{bi} is stored: its data always starts on a byte boundary, after its LEN and "
            "NLEN" + (f", so never on bit {want} of a byte" if want else ""))
    start = data_start(b, bi) if bi < len(b.readback.blocks) else None
    if start is None:
        return f"a decoder reads none of b{bi}'s data (it stops before it)"
    if kind == "fixed":
        return (f"b{bi} is fixed: its 3-bit header has no choices, so nothing in it moves its "
                f"data (it starts at bit {start}, {phase_words(start)}); a dynamic block's "
                "header has "
                f"them (f6, or kind b{bi} dynamic)")
    return None


def _align_bits(data: bytes, a: int, z: int) -> str:
    return "".join(str((data[i >> 3] >> (i & 7)) & 1) for i in range(a, z))


def _built(text: str, path: str) -> Build | None:
    """A project text's build (cached: every edit in apply built its result)."""
    hit = cached_build(text)
    if hit is not None:
        return hit[1]
    try:
        p = parse(text, path)
        b = build(p)
    except (ParseError, BuildError):
        return None
    remember_build(text, p, b)
    return b


@dataclass
class _Base:
    """One starting point for align's search, as built."""
    text: str
    words: list[str]                # what made it from the project ("the length ops ...")
    start: int                      # the data's first bit
    hclen: int                      # as written
    hmin: int                       # the fewest the code-length code's lengths allow
    clc: list[int]
    freq: list[int]                 # length ops per code-length symbol


def _align_base(text: str, path: str, bi: int, words: list[str]) -> _Base | None:
    b = _built(text, path)
    start = data_start(b, bi) if b is not None and bi < len(b.readback.blocks) else None
    if start is None:
        return None
    info = b.readback.blocks[bi]
    freq = [0] * 19
    for op in info.clen_ops:
        freq[op.code_sym] += 1
    clc = (list(b.blocks[bi].clc) + [0] * 19)[:19]
    return _Base(text, words, start, info.hclen, b.blocks[bi].hclen, clc, freq)


def _align_moves(base: _Base, want: int, pairs: bool):
    """Header changes that should put the data on bit `want`, the least
    first: (swaps, hclen). Predicted, then built and checked by align: two
    code-length symbols trading lengths moves the data by (f_a - f_b) *
    (L_b - L_a) bits (f: how many length ops each carries), an hclen step
    by 3. `pairs`: two such trades at once."""
    from itertools import combinations
    p = base.start % 8
    used = [s for s in range(19) if base.clc[s] and base.freq[s]]
    trades = []
    for a, c in combinations(used, 2):
        la, lc = base.clc[a], base.clc[c]
        if la != lc:
            trades.append(((a, la), (c, lc), (base.freq[a] - base.freq[c]) * (lc - la)))
    moves = []

    def with_hclen(delta: int, chosen: list) -> None:
        for k in range(-8, 9):
            h = base.hclen + k
            if base.hmin <= h <= 19 and (p + delta + 3 * k) % 8 == want:
                moves.append(((k != 0, abs(delta + 3 * k), abs(k)), chosen, h))
    if not pairs:
        with_hclen(0, [])
        for tr in trades:
            with_hclen(tr[2], [tr])
    else:
        for t1, t2 in combinations(trades, 2):
            if not {t1[0][0], t1[1][0]} & {t2[0][0], t2[1][0]}:
                with_hclen(t1[2] + t2[2], [t1, t2])
    moves.sort(key=lambda m: (len(m[1]) > 0, m[0]))
    return moves[:24]


def _align_bases(text: str, path: str, bi: int, blk: Block, matches: bool):
    """align's starting points, the least change first: the block as it is,
    its length ops spelled out, then (no match uses distances) each of a
    few complete distance tables."""
    yield [], text
    if not (blk.ops_set and all(o.kind == "lens" for o in blk.ops)):
        try:
            yield (["the length ops spelled out (every code length its own op)"],
                   apply(text, path, "op", [f"b{bi}", "spell"])[0])
        except EditError:
            pass
    if matches:
        return
    for shape in _unused_dist_shapes():
        try:
            t = apply(text, path, "set", [f"b{bi}.dist[{i}]={L}" for i, L in enumerate(shape)])[0]
        except EditError:
            continue
        yield [f"a distance table no match uses: lengths {','.join(map(str, shape))}"], t


def align(doc: Doc, bi: int, want: int) -> None:
    """Put block bi's data on bit `want` of a byte (0: a byte boundary) by
    changing only its header, every code the data uses kept: hclen (one more
    or fewer of the code-length code's lengths sent, 3 bits each), two
    code-length symbols trading lengths, the length ops spelled out, a
    distance table no match uses. Least first, each built and checked: the
    same data bits, the same output, no new error or odd problem, zlib no
    worse. What it changed is written as hand-set lines."""
    from ..verdict import zlib_verdict
    from .containers import zdict_of
    blk = doc.block(bi)
    old = doc.build()
    why = align_refusal(doc.p, old, bi, want)
    if why is not None:
        raise EditError(why)
    start = data_start(old, bi)
    if start is None or start % 8 == want:
        where = f"bit {start}, " if start is not None else ""
        doc.changes.append(f"b{bi}'s data already starts at {where}{phase_words(want)}: "
                           "nothing to change")
        return
    syms = [s for s in old.readback.symbols if s.block == bi]
    keep = _align_bits(old.readback.data, syms[0].bit_start, syms[-1].bit_end)
    wbits = {"raw": -15, "zlib": 15, "gzip": 31, "png": 15}[doc.p.container]
    zd = zdict_of(doc.p)
    zok = zlib_verdict(wbits, old.zlib_input, zd)["ok"]
    bad0 = sum(x.severity in ("error", "odd") for x in old.problems)
    phases = {k: data_start(old, k) for k in range(len(old.readback.blocks))}
    text, path = doc.text(), doc.path
    matches = any(s.kind == "match" for s in syms)
    turned_down = ""
    for words, btext in _align_bases(text, path, bi, blk, matches):
        base = _align_base(btext, path, bi, words)
        if base is None:
            continue
        for pairs in (False, True):
            for _key, trades, h in _align_moves(base, want, pairs):
                t, said = base.text, list(base.words)
                try:
                    if trades:
                        frozen = False
                        try:                         # all of it written down first
                            t = apply(t, path, "freeze", [f"b{bi}.clc"])[0]
                            frozen = True
                        except EditError:
                            pass                     # it is already
                        args, pairs_said = [], []
                        for (a, la), (c, lc), _d in trades:
                            args += [f"b{bi}.clc[{a}]={lc}", f"b{bi}.clc[{c}]={la}"]
                            pairs_said.append((f"{a} and {c}", f"{la} and {lc}"))
                        words = (f"symbols {pairs_said[0][0]} trade lengths "
                                 f"({pairs_said[0][1]} bits)")
                        if len(pairs_said) > 1:
                            words += f", {pairs_said[1][0]} too ({pairs_said[1][1]})"
                        said.append(("the code-length code, hand-set: " if frozen else
                                     "code-length ") + words)
                        t = apply(t, path, "set", args)[0]
                    if h != base.hclen:
                        t = apply(t, path, "set", [f"b{bi}.hclen={h}"])[0]
                        n = abs(h - base.hclen)
                        said.append(f"hclen {base.hclen}→{h} ("
                                    + nof(n, f"{'more' if h > base.hclen else 'fewer'} zero "
                                             "length") + " sent)")
                except EditError:
                    continue
                b2 = _built(t, path)
                s2 = [s for s in b2.readback.symbols if s.block == bi] if b2 else []
                if not s2 or s2[0].bit_start % 8 != want or \
                        _align_bits(b2.readback.data, s2[0].bit_start, s2[-1].bit_end) != keep \
                        or b2.readback.output != old.readback.output:
                    continue
                bad = [x for x in b2.problems if x.severity in ("error", "odd")]
                if len(bad) > bad0:
                    turned_down = turned_down or bad[-1].message
                    continue
                if zok and not zlib_verdict(wbits, b2.zlib_input, zd)["ok"]:
                    turned_down = turned_down or "zlib rejects it"
                    continue
                new = s2[0].bit_start
                grew = new - start
                msg = (f"b{bi}'s data: bit {start}→{new}, {phase_words(new)}: "
                       + "; ".join(said) + f"; {nof(abs(grew), 'header bit')} "
                       + ("more" if grew > 0 else "fewer"))
                moved = []
                for k, was in phases.items():
                    now = data_start(b2, k)
                    if k != bi and was is not None and now is not None and was % 8 != now % 8:
                        moved.append(f"b{k}'s to {phase_words(now)}")
                if moved:
                    msg += "; later data moved too: " + ", ".join(moved[:3]) + \
                        (f" and {len(moved) - 3} more" if len(moved) > 3 else "")
                doc.lines = t.split("\n")
                doc.reparse()
                doc.changes.append(msg)
                return
    raise EditError(f"nothing puts b{bi}'s data on {phase_words(want)} (it starts at bit "
                    f"{start}, {phase_words(start)}): no hclen, no trade of code-length-code "
                    "lengths, not the length ops spelled out"
                    + ("" if matches else ", no distance table no match uses")
                    + (f" lands it there without adding a problem ({turned_down})"
                       if turned_down else " lands it there"))


def _unused_dist_shapes() -> list[list[int]]:
    """Complete distance tables for a block whose data has no match: any is
    as good, and each sends a different number of header bits (1b's)."""
    shapes = [[L] * (1 << L) for L in (2, 3, 4)]
    shapes += [list(range(1, k + 1)) + [k] for k in range(2, 15)]
    shapes += [[2, 2, 2] + list(range(3, k + 1)) + [k] for k in range(3, 15)]
    return shapes


# Each command's fewest arguments and how it's used: a short command line
# says how, not "list index out of range".
_USAGE = {
    "set": (1, "set ADDRESS=VALUE ..., like set b0.hlit=260 gzip.os=3"),
    "release": (1, "release ADDRESS ..., like release b0.hlit or release b0.tokens (pN: "
                   "a patch, patches: all of them)"),
    "freeze": (1, "freeze bN or bN.tokens / .header / .ops / .clc / .litlen / .dist"),
    "fill": (1, "fill bN.litlen / bN.dist / bN.clc ... [off]"),
    "cut": (1, "cut OUTPUT-POSITION (a new block starts there; at a block edge, an "
               "empty one)"),
    "end": (1, "end OUTPUT-POSITION (the output ends there: what's after goes, that block "
               "is the last, a file.truncate goes)"),
    "merge": (1, "merge bN (with the block after it)"),
    "bits": (3, "bits ANCHOR[+OFFSET] overwrite|insert 0bBITS, or bits ANCHOR[+OFFSET] "
                "delete N, like bits b0.hlit+2 overwrite 0b1"),
    "type": (2, "type OUTPUT-POSITION BYTE [insert] [text]"),
    "bytes": (2, "bytes OUTPUT-POSITION HEX... [insert] [text], like bytes 0 ff 00"),
    "token": (2, "token OUTPUT-POSITION TOKEN [overwrite], like token 6 3,4 or token 0 "
                 "literal \"ab\" (inserted; overwrite writes it over the bytes it makes)"),
    "delete": (1, "delete OUTPUT-POSITION"),
    "kind": (2, "kind bN stored|fixed|dynamic"),
    "literals": (1, "literals bN"),
    "matches": (1, "matches bN"),
    "align": (2, "align bN BIT: bN's data starts on that bit of a byte (0..7; 0 is a byte "
                 "boundary), only its header changed, like align b0 0"),
}


_TOK_ADDR = re.compile(r"^b(\d+)\.tok@(\d+)$")
_BLOCK_ADDR = re.compile(r"^b(\d+)\.(.+)$")


def _follow_patches(doc: Doc, old: Build, at: int | None) -> None:
    """Keep each patch on the field it was put on (T7.7). A patch is
    anchored by address, and b0.tok@1 is the token at output 1: a byte
    typed before it moved the patch onto the token before, silently; a cut
    or merge renumbered the blocks under b1.hlit the same way.

    Output positions are mapped through what the edit changed (a common
    head and tail; `at`, where the edit was, caps the head so a repeated
    byte doesn't confuse it), blocks by where they start."""
    from .assemble import patch_text
    if not doc.p.patches:
        return
    new = doc.build()
    a, b = old.intended, new.intended
    n = min(len(a), len(b))
    pre = 0
    while pre < n and a[pre] == b[pre]:
        pre += 1
    if at is not None:
        pre = min(pre, at)
    suf = 0
    while suf < n - pre and a[len(a) - 1 - suf] == b[len(b) - 1 - suf]:
        suf += 1
    delta = len(b) - len(a)

    def moved(p: int) -> int | None:
        if p < pre:
            return p
        if p >= len(a) - suf:
            return p + delta
        return None

    tokens = {}
    labels = set()
    for it in new.items:
        m = _TOK_ADDR.match(it.label)
        if m:
            tokens.setdefault(int(m.group(2)), it.label)
            labels.add(it.label)

    def block(k: int) -> int | None:
        if k >= len(old.blocks):
            return None
        ob = old.blocks[k]
        s = moved(ob.out_start)
        if s is None:
            return None
        same = [i for i, nb in enumerate(new.blocks) if nb.out_start == s]
        empty = ob.out_end == ob.out_start
        # A cut at a block edge puts an empty block where one starts: the
        # old block is the one of its own kind and emptiness.

        def alike(blocks, i):
            return blocks[i].kind == ob.kind and \
                (blocks[i].out_end == blocks[i].out_start) == empty
        best = [i for i in same if alike(new.blocks, i)]
        # Several such blocks start there (empty ones): the one in the same
        # place among them (H4.22: a `set` moved p0 from b1 to b0, both empty
        # at 0, and the file changed).
        if len(best) > 1:
            olds = [i for i, x in enumerate(old.blocks)
                    if x.out_start == ob.out_start and alike(old.blocks, i)]
            return best[min(olds.index(k), len(best) - 1)]
        return (best or same or [None])[0]

    there = {sp.label for sp in old.spans}
    gone = []
    for k, pt in enumerate(doc.p.patches):
        if pt.address not in there:
            continue                            # dangling already: leave it be
        m = _TOK_ADDR.match(pt.address)
        if m:
            p = moved(int(m.group(2)))
            # Its own block's token there first: a block's end-of-block code
            # is at the same output position as the next block's first token
            # (H5.24: any `set` moved p0 from b2.tok@4 to b1.tok@4, b1's end).
            nb = block(int(m.group(1))) if p is not None else None
            own = f"b{nb}.tok@{p}" if nb is not None else None
            to = own if own in labels else tokens.get(p) if p is not None else None
            if to is None or to == pt.address:
                continue
        else:
            m = _BLOCK_ADDR.match(pt.address)
            if not m:
                continue                        # a container field: nothing moves it
            nb = block(int(m.group(1)))
            if nb is None:
                gone.append(k)
                continue
            to = f"b{nb}.{m.group(2)}"
            if to == pt.address:
                continue
        i = pt.line - 1
        words = doc.lines[i].split(" ")
        j = next(x for x, w in enumerate(words) if w.startswith(pt.address))
        words[j] = to + words[j][len(pt.address):]
        doc.lines[i] = " ".join(words)
        doc.changes.append(f"p{k} follows its field: {pt.address} is {to} now")
    for k in reversed(gone):
        pt = doc.p.patches[k]
        del doc.lines[pt.line - 1]
        doc.changes.append(f"removed p{k} ({patch_text(pt)}): its field went with "
                           f"b{_BLOCK_ADDR.match(pt.address).group(1)}")
    doc.reparse()


def apply(text: str, path: str, command: str, args: list[str]) -> tuple[str, list[str]]:
    """Run one command on a project's text. Returns (new text, what changed)."""
    need, usage = _USAGE.get(command, (0, ""))
    if len([a for a in args if a.strip()]) < need:
        raise EditError(f"usage: {usage}")
    doc = Doc(text, path)
    _refuse_flush(doc, command, args)
    old = None
    if doc.p.patches and command != "bits":
        try:
            old = doc.build()
        except EditError:
            old = None
    try:
        if command == "set":
            fits: dict = {}                     # tables set, in order (E4.4)
            for arg in args:
                address, eq, value = arg.partition("=")
                if not eq:
                    raise EditError(f"set takes ADDRESS=VALUE, got {arg!r}")
                set_field(doc, address.strip(), value.strip(), fits)
            for bi, name in fits:
                note = _fit_note(doc, bi, name)
                if note:
                    doc.changes.append(note)
        elif command == "release":
            pn = [int(a[1:]) for a in args if re.match(r"^p\d+$", a)]
            if pn:                              # all at once: p0 going renumbers p1
                release_patches(doc, pn)
            for arg in args:
                if re.match(r"^p\d+$", arg):
                    continue
                if arg == "patches":
                    release_patches(doc)
                elif re.match(r"^c\d+$", arg):
                    remove_constraint(doc, [arg])
                else:
                    release(doc, arg)
        elif command == "freeze":
            for arg in args:
                freeze(doc, arg)
        elif command == "fill":                 # bN.TABLE ... [off]
            on = args[-1] != "off"
            for arg in (args if on else args[:-1]):
                fill(doc, arg, on)
        elif command == "cut":
            cut(doc, _int(args[0], 0, "an output position"))
        elif command == "end":                  # OUTPUT-POSITION
            end_output(doc, _int(args[0], 0, "an output position"))
        elif command == "merge":
            m = re.match(r"^b(\d+)$", args[0])
            if not m:
                raise EditError(f"merge takes a block like b0, got {args[0]!r}")
            merge(doc, int(m.group(1)))
        elif command == "bits":
            if len(args) != 3:
                raise EditError(f"usage: {_USAGE['bits'][1]}")
            add_patch(doc, *args)
        elif command == "type":                 # POS BYTE [insert] [text]
            type_byte(doc, _int(args[0], 0), _ranged(args[1], 0, 0, 255, "a byte"),
                      "insert" in args[2:], "text" in args[2:])
        elif command == "bytes":                # POS HEX... [insert] [text]
            flags = [a for a in args[1:] if a in ("insert", "text")]
            hexes = [a for a in args[1:] if a not in ("insert", "text")]
            type_bytes(doc, _int(args[0], 0), parse_hex(" ".join(hexes)),
                       "insert" in flags, "text" in flags)
        elif command == "op":                   # bN set|insert|delete K [OP...], bN spell
            m = re.match(r"^b(\d+)$", args[0]) if args else None
            if m and len(args) == 2 and args[1] == "spell":
                spell_ops(doc, int(m.group(1)))
            elif not m or len(args) < 3:
                raise EditError("op takes bN set|insert|delete K [OP] (insert goes after op "
                                "K, -1 before the first), like: b0 set 3 zeros 138, or bN "
                                "spell (every length its own op)")
            else:
                edit_op(doc, int(m.group(1)), args[1], _int(args[2], 0), " ".join(args[3:]))
        elif command in ("literals", "matches"):  # bN
            m = re.match(r"^b(\d+)$", args[0])
            if not m:
                raise EditError(f"{command} takes a block like b0, got {args[0]!r}")
            (spell_out if command == "literals" else find_matches)(doc, int(m.group(1)))
        elif command == "token":                # POS TOKEN... [overwrite]
            words = args[1:]
            over = len(words) > 1 and words[-1] == "overwrite"
            insert_token(doc, _int(args[0], 0), " ".join(words[:-1] if over else words),
                         overwrite=over)
        elif command == "delete":               # POS
            delete_byte(doc, _int(args[0], 0))
        elif command == "align":                # bN BIT
            m = re.match(r"^b(\d+)$", args[0])
            if not m or len(args) != 2:
                raise EditError(f"usage: {_USAGE['align'][1]}")
            want = _int(args[1], 0, "a bit of a byte")
            if not 0 <= want <= 7:
                raise EditError(f"bit {want} isn't in a byte: its bits are 0..7 (0 is a byte "
                                "boundary, the first bit DEFLATE fills)")
            align(doc, int(m.group(1)), want)
        elif command == "kind":                 # bN KIND
            m = re.match(r"^b(\d+)$", args[0])
            if not m:
                raise EditError(f"kind takes a block like b0, got {args[0]!r}")
            set_kind(doc, int(m.group(1)), args[1])
        elif command == "container":            # raw|zlib|gzip|png
            if len(args) != 1:
                raise EditError("container takes one of raw, zlib, gzip, png")
            set_container_kind(doc, args[0])
        elif command == "chunk":                # add|delete|move|restore|split ...
            chunk_command(doc, args)
        elif command == "member":               # add POS | remove N
            member_command(doc, args)
        elif command == "image":                # new | from-output | off
            image_command(doc, args)
        elif command == "constrain":            # SCOPE [FROM..TO] RULE...
            add_constraint(doc, args)
        elif command == "unconstrain":          # all | cN | SCOPE [FROM..TO] RULE...
            remove_constraint(doc, args)
        else:
            raise EditError(f"unknown command {command}")
        if any(doc.kept) or doc.left:
            doc.changes.append(_kept_words(*doc.kept, left=doc.left))
        if old is not None:
            at = None
            if command in ("type", "bytes", "token", "delete") and args and args[0].isdigit():
                at = int(args[0])
            _follow_patches(doc, old, at)
    except ParseError as e:
        raise EditError(e.message) from None
    doc.build()                     # must still build
    return doc.text(), doc.changes
