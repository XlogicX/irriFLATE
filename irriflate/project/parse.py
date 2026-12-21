"""Read a project file.

The syntax is the one docs/manual/projects.md describes: one statement per
line, `#` comments, blocks opened by `block` with their contents indented under
them. Anything not written is derived.

The parser checks that every value fits its field on the wire (HLIT can hold
257..288, a repeat op 3..6) and nothing else. Whether the result makes a valid
stream is the build's business, and it never refuses to build an invalid one.
"""
from __future__ import annotations

import ast
import re

from .containers import CONTAINERS, ContainerError, check_field
from .model import BLOCK_KINDS, Block, Chunk, ImageSpec, Op, Patch, Project, Token, Value


class ParseError(Exception):
    def __init__(self, line: int, message: str, path: str = ""):
        where = f"{path}:{line}" if path else f"line {line}"
        super().__init__(f"{where}: {message}")
        self.line = line
        self.message = message


# ---- words ----------------------------------------------------------------

def _split(text: str, line: int) -> list[str]:
    """Split a line into words on whitespace. Quoted strings may contain
    spaces and stay part of their word, quotes included (so `' '..'~'` is one
    word). `#` outside quotes starts a comment."""
    if '"' not in text and "'" not in text and "#" not in text:
        return text.split()                       # most lines: nothing to take care of
    words, cur, i, n = [], "", 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise ParseError(line, f"unterminated {c} string")
            cur += text[i:j + 1]
            i = j + 1
            continue
        if c.isspace() or c == "#":
            if cur:
                words.append(cur)
                cur = ""
            if c == "#":
                break
            i += 1
            continue
        cur += c
        i += 1
    if cur:
        words.append(cur)
    return words


def _range_split(word: str) -> tuple[str, str] | None:
    """Split `a..b` at the first `..` outside quotes."""
    i, q = 0, ""
    while i < len(word) - 1:
        c = word[i]
        if q:
            if c == "\\":
                i += 2
                continue
            if c == q:
                q = ""
        elif c in "\"'":
            q = c
        elif word[i:i + 2] == "..":
            return word[:i], word[i + 2:]
        i += 1
    return None


def _string(word: str, line: int) -> bytes:
    """A quoted string as bytes. Python escapes; \\xNN for any byte."""
    try:
        s = ast.literal_eval(word)
    except SyntaxError as e:
        # "(unicode error) 'unicodeescape' codec can't decode ...: truncated
        # \xXX escape": the last part is the useful one. Anything else is
        # Python's own words ("invalid syntax"): say what a string is.
        if "escape" in e.msg:
            raise ParseError(line, f"bad string {word}: {e.msg.rsplit(': ', 1)[-1]}")
        s = None
    except ValueError:
        s = None
    if not isinstance(s, str):        # "ab"+"c", "a"[0], ...: Python, not a string
        raise ParseError(line, f"bad string {word}: one quoted string, like \"ab\\x00\" "
                               f"(\"ab\"*3 repeats it)")
    try:
        return s.encode("latin-1")
    except UnicodeEncodeError:
        raise ParseError(line, f"{word}: characters above \\xff can't be one byte each")


def _int(word: str, line: int, what: str = "a number") -> int:
    """Decimal, 0x hex, 0b binary, or a quoted single character."""
    if word[:1] in "\"'":
        b = _string(word, line)
        if len(b) != 1:
            raise ParseError(line, f"{word} is not a single character")
        return b[0]
    try:
        return int(word, 0)
    except ValueError:
        raise ParseError(line, f"expected {what}, got {word!r}")


def _ranged(word: str, line: int, lo: int, hi: int, what: str) -> int:
    v = _int(word, line, what)
    if not lo <= v <= hi:
        raise ParseError(line, f"{what} {v} doesn't fit: it holds {lo}..{hi}")
    return v


def _list_split(word: str) -> list[str]:
    """Split a word at commas outside quotes (`','` is the comma symbol)."""
    parts, cur, q, i = [], "", "", 0
    while i < len(word):
        c = word[i]
        if q:
            if c == "\\" and i + 1 < len(word):
                cur += word[i:i + 2]
                i += 2
                continue
            if c == q:
                q = ""
        elif c in "\"'":
            q = c
        elif c == ",":
            parts.append(cur)
            cur = ""
            i += 1
            continue
        cur += c
        i += 1
    parts.append(cur)
    return parts


def _symbols(word: str, line: int, hi: int, what: str) -> list[int]:
    """A symbol, an inclusive range, or a comma list of those:
    65, 'A', 32..158, ' '..'~', 48,50,'H'..'J'. Sorted, each once."""
    out: set[int] = set()
    for part in _list_split(word):
        if not part:
            raise ParseError(line, f"{what}s {word}: an empty item in the list")
        parts = _range_split(part)
        if parts:
            lo, top = _int(parts[0], line, what), _int(parts[1], line, what)
        else:
            lo = top = _int(part, line, what)
        if not 0 <= lo <= top <= hi:
            raise ParseError(line, f"{what} {part} is outside 0..{hi}")
        out.update(range(lo, top + 1))
    return sorted(out)


def length_or_code(word: str, line: int, max_bits: int) -> int | str | None:
    """A code length (a number), a pinned code written in binary (0b...), or
    `?`: the symbol gets a code, and fill chooses its length.

    A 0b value is a code, not a number: `0b0110` is the 4-bit code 0110, and
    its length is how many digits it has, leading zeros included.
    """
    if word == "?":
        return None
    if word.lower().startswith("0b"):
        bits = word[2:]
        if not bits or set(bits) - {"0", "1"}:
            raise ParseError(line, f"a code is bits like 0b0110, got {word!r}")
        if len(bits) > max_bits:
            raise ParseError(line, f"code {word} is {len(bits)} bits; at most {max_bits}")
        return bits
    return _ranged(word, line, 0, max_bits, "code length")


def _bits(word: str, line: int) -> str:
    s = word[2:] if word.lower().startswith("0b") else word
    if not s or set(s) - {"0", "1"}:
        raise ParseError(line, f"expected bits like 0b0110, got {word!r}")
    return s


_REPEAT = re.compile(r"^(.*[^*])\*(\d+)$", re.S)
MAX_REPEAT = 1 << 24


def _repeat_split(word: str, line: int) -> tuple[str, int]:
    """`X*N`: X, N times (`0*31329`, hex `00*16`, `"ab"*3`), as `lens 8*232`
    is in the ops. The `*` has to be after any quotes: `"a*3"` is a string."""
    m = _REPEAT.match(word)
    if not m:
        return word, 1
    base, n = m.group(1), int(m.group(2))
    if base[:1] in "\"'" and (len(base) < 2 or base[-1] != base[0]):
        return word, 1
    if not 1 <= n <= MAX_REPEAT:
        raise ParseError(line, f"{word}: a repeat count is 1..{MAX_REPEAT}")
    return base, n


MAX_FILE = 64 << 20


def file_path(source: str, base: str) -> str:
    """Where `file "PATH"` points: ~ expanded, relative to the project's
    folder (as P8's `stream FILE`), or to here for a project with no path."""
    import os
    path = os.path.expanduser(source)
    if base and not os.path.isabs(path):
        return os.path.join(os.path.dirname(os.path.abspath(base)), path)
    return path


def _file_bytes(words: list[str], line: int, base: str) -> tuple[bytes, str, str]:
    """`file "PATH"` (P9: a preset dictionary from a file): (its bytes, the
    path as written, why it couldn't be read). Read when the project is, so
    everything downstream sees bytes; a file that can't be read is an empty
    dictionary and an error at the build, so the project still opens."""
    if len(words) != 1:
        raise ParseError(line, 'file takes one path: file.dictionary file '
                         '"/usr/share/common-licenses/BSD"')
    w = words[0]
    source = _bytes_arg([w], line, "path").decode("utf-8", "replace") if w[:1] == '"' else w
    try:
        with open(file_path(source, base), "rb") as f:
            data = f.read(MAX_FILE + 1)
    except OSError as e:
        return b"", source, f"can't read {source}: {(e.strerror or str(e)).lower()}"
    if len(data) > MAX_FILE:
        return b"", source, f"{source} is over {MAX_FILE >> 20} MB: too big for a dictionary here"
    return data, source, ""


def _bytes_arg(words: list[str], line: int, what: str) -> bytes:
    """`"text"`, `hex 00 ff00`, or numbers/characters, mixed freely; any of
    them `*N` for N times (`hex 00*31329`, `0*16`, `"ab"*3`)."""
    out = bytearray()
    i = 0
    while i < len(words):
        w = words[i]
        if w == "hex":
            i += 1
            while i < len(words) and words[i][:1] not in "\"'" and words[i] != "hex":
                h, n = _repeat_split(words[i], line)
                try:
                    out += bytes.fromhex(h) * n
                except ValueError:
                    raise ParseError(line, f"bad hex {words[i]!r} (hex digits, like 00 ff1f; "
                                           f"00*16 repeats one)")
                i += 1
            continue
        w, n = _repeat_split(w, line)
        if w[:1] == '"':
            out += _string(w, line) * n
        else:
            try:
                out += bytes([_ranged(w, line, 0, 255, f"{what} byte")]) * n
            except ParseError:
                # T10.9: "0000002a 0000000d ..." typed where a number goes.
                if all(c in "0123456789abcdefABCDEF" for c in w) and (
                        any(c in "abcdefABCDEF" for c in w) or len(w) >= 4 and w[0] == "0"):
                    raise ParseError(line, f"{w!r} isn't a byte (a number 0..255): hex "
                                           f"needs hex before it, like hex {w}") from None
                raise
        i += 1
    if not words:
        raise ParseError(line, f"{what} needs something to write")
    return bytes(out)


# ---- statements -----------------------------------------------------------

# name -> (lo, hi) for the plain numeric block fields
_BLOCK_FIELDS = {
    "bfinal": (0, 1), "btype": (0, 3),
    "hlit": (257, 288), "hdist": (1, 32), "hclen": (4, 19),
    "len": (0, 0xFFFF), "nlen": (0, 0xFFFF), "pad": (0, 127),
}

_OP_RANGES = {"repeat": (3, 6), "zeros": (3, 138), "zeros17": (3, 10), "zeros18": (11, 138)}


def _need(words: list[str], n: int, line: int, usage: str) -> None:
    if len(words) != n:
        raise ParseError(line, f"usage: {usage}")


_GROUP = {"clc": "clc", "lens": "ops", "repeat": "ops", "zeros": "ops", "zeros17": "ops",
          "zeros18": "ops", "ops": "ops", "litlen": "litlen", "dist": "dist",
          "data": "data", "literal": "tokens", "match": "tokens", "end": "tokens",
          "code": "tokens", "bits": "tokens", "text": "tokens", "lz77": "field:lz77",
          "fill": "fill", "image": "tokens"}


def _block_statement(b: Block, words: list[str], line: int) -> None:
    op = words[0]
    group = f"field:{op}" if op in _BLOCK_FIELDS else _GROUP.get(op)
    if op.startswith("@"):
        group = "ops"
    if op in ("text", "image") and b.kind == "stored":
        group = "data"
    if group:
        b.groups.setdefault(group, []).append(line)
    b.last_line = line
    _statement(b, words, line)


def _statement(b: Block, words: list[str], line: int) -> None:
    op = words[0]
    args = words[1:]

    if op in _BLOCK_FIELDS:
        _need(words, 2, line, f"{op} N")
        lo, hi = _BLOCK_FIELDS[op]
        if op in b.set:
            raise ParseError(line, f"{op} is already set on line {b.set[op].line}")
        b.set[op] = Value(_ranged(args[0], line, lo, hi, op), line)
        return

    if op == "clc":
        if b.clc is None:
            b.clc, b.clc_line = {}, line
        for a in args:
            if ":" not in a:
                raise ParseError(line, f"clc entries are symbol:length, got {a!r}")
            s, l = a.split(":", 1)
            sym = _ranged(s, line, 0, 18, "code-length symbol")
            if sym in b.clc:
                raise ParseError(line, f"clc symbol {sym} given twice")
            b.clc[sym] = length_or_code(l, line, 7)
        return

    if op == "fill":
        if not args or any(a not in ("litlen", "dist", "clc") for a in args):
            raise ParseError(line, "usage: fill litlen|dist|clc ... (derived lengths fill "
                             "the space the hand-set ones leave)")
        b.fill.update(args)
        return

    if op.startswith("@"):
        # An anchored op: hand-set at a length entry, derived ops around it.
        entry = _ranged(op[1:], line, 0, 320, "length entry")
        if b.ops_set:
            raise ParseError(line, "this block's length ops are all hand-set (lines without "
                             "@); anchored ops (@ENTRY ...) go in a block whose ops are "
                             "derived")
        tmp = Block("dynamic", line)
        if len(words) < 2 or words[1] not in ("lens", *_OP_RANGES):
            raise ParseError(line, "usage: @ENTRY lens L | repeat N | zeros N  (an op "
                             "anchored at that length entry)")
        _statement(tmp, words[1:], line)
        at = entry
        for o in tmp.ops:
            o.at = at
            at += 1 if o.kind == "lens" else o.n
        b.ops.extend(tmp.ops)
        return

    if op == "ops":
        _need(words, 1, line, "ops")
        b.ops_set = True                  # hand-set length ops follow (maybe none)
        return

    if op in ("lens", *_OP_RANGES) and any(o.at is not None for o in b.ops):
        raise ParseError(line, "this block has anchored ops (@ENTRY ...); its other ops are "
                         "derived, so a bare op line can't go with them")

    if op == "lens":
        b.ops_set = True
        if not args:
            raise ParseError(line, "usage: lens L [L*N ...]")
        for a in args:
            if "*" in a:
                v, n = a.split("*", 1)
                val = _ranged(v, line, 0, 15, "code length")
                cnt = _ranged(n, line, 1, 1 << 16, "repeat count")
            else:
                val, cnt = _ranged(a, line, 0, 15, "code length"), 1
            b.ops.extend(Op("lens", val, line) for _ in range(cnt))
        return

    if op in _OP_RANGES:
        b.ops_set = True
        _need(words, 2, line, f"{op} N")
        lo, hi = _OP_RANGES[op]
        b.ops.append(Op(op, _ranged(args[0], line, lo, hi, f"{op} count"), line))
        return

    if op in ("litlen", "dist"):
        _need(words, 3, line, f"{op} SYMBOLS LENGTH, 0bCODE or ? (SYMBOLS: 65, a range "
              "48..57, or a list 48,50,'H'..'J')")
        table = b.litlen if op == "litlen" else b.dist
        hi = 287 if op == "litlen" else 31
        length = length_or_code(args[1], line, 15)
        syms = _symbols(args[0], line, hi, f"{op} symbol")
        if isinstance(length, str) and len(syms) > 1:
            raise ParseError(line, "a pinned code is for one symbol, not a range or a list")
        for s in syms:
            if s in table:
                raise ParseError(line, f"{op} {s} is already set on line {table[s].line}")
            table[s] = Value(length, line)
        return

    if op == "lz77":
        from ..derive.lz77 import MODES
        _need(words, 2, line, "lz77 none|greedy|lazy")
        if args[0] not in MODES:
            raise ParseError(line, f"lz77 is one of {', '.join(MODES)}")
        b.lz77 = args[0]
        return

    if op == "image":
        if len(args) > 1:
            raise ParseError(line, "usage: image [N]  (the next N bytes of the PNG image "
                             "data; without N, the rest of it)")
        n = _ranged(args[0], line, 0, 1 << 31, "image byte count") if args else -1
        if b.kind == "stored":
            if b.data is not None or b.image_take is not None:
                raise ParseError(line, "a stored block's data is either data lines or one "
                                 "image line")
            b.image_take, b.data_line = n, line
        else:
            b.tokens.append(Token("image", line, length=n))
        return

    if op == "text" and b.kind == "stored":
        op = "data"                       # a stored block's text is its data
    if op == "data":
        if b.kind != "stored":
            raise ParseError(line, "data is for stored blocks; use literal in this one")
        if b.image_take is not None:
            raise ParseError(line, "this stored block's data is the image already")
        if b.tokens:
            raise ParseError(line, "data goes before any bits in a stored block")
        more = _bytes_arg(args, line, "data")
        if b.data is None:
            b.data, b.data_line = more, line
        else:
            b.data += more            # several data lines append
        return

    if op in ("literal", "match", "end", "code", "bits", "text"):
        if b.kind == "stored" and op != "bits":
            raise ParseError(line, "a stored block has no tokens; use data (or bits "
                             "for raw bits after it)")
        if op == "literal":
            b.tokens.append(Token("literal", line, data=_bytes_arg(args, line, "literal")))
        elif op == "text":
            b.tokens.append(Token("text", line, data=_bytes_arg(args, line, "text")))
        elif op == "match":
            # `sym` and `dsym` pick the symbols that carry the length and the
            # distance: 258 as 284 + 31, or a symbol with no meaning (286, 287;
            # distance 30, 31), read as libdeflate reads it (P15).
            usage = "usage: match LENGTH DISTANCE [sym SYMBOL] [dsym SYMBOL]"
            keys = words[3::2]
            if len(words) not in (3, 5, 7) or any(k not in ("sym", "dsym") for k in keys) \
                    or len(set(keys)) != len(keys):
                raise ParseError(line, usage)
            t = Token("match", line,
                      length=_ranged(args[0], line, 3, 258, "match length"),
                      distance=_ranged(args[1], line, 1, 32768, "match distance"))
            for k, v in zip(keys, words[4::2]):
                if k == "sym":
                    t.sym = _ranged(v, line, 257, 287, "length symbol")
                else:
                    t.dsym = _ranged(v, line, 0, 31, "distance symbol")
            b.tokens.append(t)
        elif op == "end":
            _need(words, 1, line, "end")
            b.tokens.append(Token("end", line))
        else:
            _need(words, 2, line, f"{op} 0bBITS")
            b.tokens.append(Token(op, line, bits=_bits(args[0], line)))
        return

    raise ParseError(line, f"unknown statement {op!r} in a {b.kind} block")


def _patch(words: list[str], line: int) -> Patch:
    usage = "usage: patch ADDRESS[+OFFSET] overwrite|insert 0bBITS, or ... delete COUNT"
    if len(words) != 4 or words[2] not in ("overwrite", "insert", "delete"):
        raise ParseError(line, usage)
    addr, _, off = words[1].partition("+")
    offset = _ranged(off, line, 0, 1 << 20, "patch offset") if off else 0
    if words[2] == "delete":
        return Patch(addr, offset, "delete", "", _ranged(words[3], line, 1, 1 << 20,
                                                         "delete count"), line)
    return Patch(addr, offset, words[2], _bits(words[3], line), 0, line)


def member_of(address: str) -> int:
    """gzip[2].os and trailer[2].crc are member 2's; everything else member 0's."""
    import re
    m = re.match(r"^(?:gzip|trailer)\[(\d+)\]\.", address)
    return int(m.group(1)) if m else 0


FILTER_NAMES = ("none", "sub", "up", "average", "paeth", "best", "auto")


def filter_value(word: str, line: int) -> str | int:
    """A filter by name, or a raw type number (0-255: over 4 is a lie)."""
    w = word.lower()
    if w in FILTER_NAMES:
        return w
    return _ranged(word, line, 0, 255, "filter type")


def _image_statement(im: ImageSpec, words: list[str], line: int) -> None:
    op, args = words[0], words[1:]
    im.last_line = line
    if op == "row":
        # Pixels read best as hex, so bare words in a row are hex: row ff0000 00ff00.
        if args and args[0][:1] not in "\"'" and args[0] != "hex":
            args = ["hex"] + args
        im.rows.append(Value(_bytes_arg(args, line, "row") if args else b"", line))
    elif op == "filter":
        if len(args) == 1:
            if im.default is not None:
                raise ParseError(line, f"the filter for every row is set on line "
                                 f"{im.default.line}")
            im.default = Value(filter_value(args[0], line), line)
        elif len(args) == 2:
            key = args[0]
            p, _, y = key.rpartition(":")
            if not y.isdigit() or (p and not p.isdigit()):
                raise ParseError(line, f"a row is a number, or PASS:ROW when interlaced "
                                 f"(3:4); got {key!r}")
            key = f"{int(p)}:{int(y)}" if p else str(int(y))
            if key in im.filters:
                raise ParseError(line, f"row {key}'s filter is set on line "
                                 f"{im.filters[key].line}")
            im.filters[key] = Value(filter_value(args[1], line), line)
        else:
            raise ParseError(line, "usage: filter NAME, or filter ROW NAME (none, sub, up, "
                             "average, paeth, best, auto, or a type number)")
    elif op == "byte":
        _need(words, 3, line, "byte OFFSET VALUE")
        off = _ranged(args[0], line, 0, 1 << 31, "byte offset")
        if off in im.bytes:
            raise ParseError(line, f"byte {off} is set on line {im.bytes[off].line}")
        im.bytes[off] = Value(_ranged(args[1], line, 0, 255, "byte"), line)
    else:
        raise ParseError(line, "in an image: row BYTES, filter [ROW] NAME, byte OFFSET VALUE")


def _chunk_type(word: str, line: int) -> bytes:
    t = _string(word, line) if word[:1] in "\"'" else word.encode("latin-1")
    if len(t) != 4:
        raise ParseError(line, f"a chunk type is 4 bytes, like tEXt or \"\\x00abc\"; "
                         f"got {word!r}")
    return t


def _chunk(p: Project, words: list[str], line: int) -> Chunk:
    head = words[0]
    if p.container != "png":
        raise ParseError(line, f"{head} is a PNG chunk statement; this is {p.container}")
    if head == "chunk":
        if len(words) < 2:
            raise ParseError(line, "usage: chunk TYPE [BYTES...], like chunk tEXt "
                             "\"Comment\\x00hi\" (more `data` lines can follow, indented)")
        data = _bytes_arg(words[2:], line, "chunk data") if len(words) > 2 else b""
        return Chunk("raw", line, _chunk_type(words[1], line), data, last_line=line)
    if head == "idat":
        _need(words, 1, line, "idat  (places the next piece of the zlib stream)")
        return Chunk("idat", line, last_line=line)
    if len(words) not in (1, 2) or (len(words) == 2 and words[1] != "omit"):
        raise ParseError(line, f"usage: {head} [omit]")
    if any(c.kind == head for c in p.chunks):
        raise ParseError(line, f"{head} is already placed; for a second {head.upper()}, "
                         f"write it as a chunk: chunk {head.upper()} ...")
    return Chunk(head, line, omit=len(words) == 2, last_line=line)


def _sync_flush(line: int) -> Block:
    """A session message's derived boundary: an empty stored block, BFINAL
    left derived (0 unless it's the last block of the stream), whose bytes end
    00 00 ff ff -- the sync flush permessage-deflate puts between messages."""
    b = Block("stored", line, last_line=line)
    b.data = b""
    return b


def parse(text: str, path: str = "") -> Project:
    p = Project(path=path)
    block: Block | None = None
    chunk: Chunk | None = None
    image: ImageSpec | None = None
    seen_header = False
    try:
        for line, raw in enumerate(text.splitlines(), 1):
            words = _split(raw, line)
            if not words:
                continue
            indented = raw[:1].isspace()

            if not seen_header:
                if words != ["irriflate", "3"]:
                    raise ParseError(line, "the first statement must be `irriflate 3`")
                seen_header = True
                continue

            if indented:
                if image is not None:
                    _image_statement(image, words, line)
                    continue
                if chunk is not None:
                    if chunk.kind != "raw" or words[0] not in ("data", "stream"):
                        raise ParseError(line, "under a chunk, only `data BYTES` or "
                                         "`stream FILE` lines (they add to its data)")
                    if words[0] == "stream":
                        if len(words) != 2:
                            raise ParseError(line, "usage: stream FILE  (another project; "
                                             "its zlib stream is appended to the chunk)")
                        chunk.streams.append((words[1], line))
                    else:
                        chunk.data += _bytes_arg(words[1:], line, "chunk data")
                    chunk.last_line = line
                    continue
                if block is None:
                    raise ParseError(line, "indented, but there's no block above it")
                _block_statement(block, words, line)
                continue

            block = None
            chunk = None
            image = None
            head = words[0]
            if head == "container":
                _need(words, 2, line, "container raw|zlib|gzip|png")
                if p.container_line:
                    raise ParseError(line, f"container already given on line {p.container_line}")
                if p.blocks or p.fields:
                    raise ParseError(line, "container goes before blocks and fields")
                if words[1] not in CONTAINERS:
                    raise ParseError(line, f"container is one of {', '.join(CONTAINERS)}")
                p.container, p.container_line = words[1], line
            elif head == "block":
                if p.container == "session":
                    raise ParseError(line, "a session is written with `message`, not `block` "
                                     "(each message is one block plus a derived sync flush)")
                if not 2 <= len(words) <= 3 or words[1] not in BLOCK_KINDS or \
                        (len(words) == 3 and words[2] != "final"):
                    raise ParseError(line, "usage: block stored|fixed|dynamic|reserved [final]")
                block = Block(words[1], line, last_line=line)
                if len(words) == 3:
                    block.set["bfinal"] = Value(1, line)
                    block.groups["field:bfinal"] = [line]
                p.blocks.append(block)
            elif head == "patch":
                p.patches.append(_patch(words, line))
            elif head == "member":
                _need(words, 1, line, "member  (a new gzip member starts here: its own "
                      "header, blocks and trailer)")
                if p.container != "gzip":
                    raise ParseError(line, f"members are gzip's; this is {p.container}")
                p.members.append(Value(len(p.blocks), line))
            elif head == "message":
                if p.container != "session":
                    raise ParseError(line, f"messages are a session's; this is {p.container} "
                                     "(use `container session`)")
                if not 1 <= len(words) <= 2 or (len(words) == 2 and
                                                words[1] not in ("fixed", "dynamic", "stored")):
                    raise ParseError(line, "usage: message [fixed|dynamic|stored]  (one "
                                     "message of the session; its sync flush is derived)")
                if p.messages:                       # close the previous message
                    p.blocks.append(_sync_flush(line))
                p.messages.append(Value(len(p.blocks), line))
                block = Block(words[1] if len(words) == 2 else "fixed", line, last_line=line)
                p.blocks.append(block)
            elif head == "image":
                _need(words, 1, line, "image  (then indented row / filter / byte lines)")
                if p.container != "png":
                    raise ParseError(line, f"image is PNG's; this is {p.container}")
                if p.image is not None:
                    raise ParseError(line, f"there's an image already, on line {p.image.line}")
                image = p.image = ImageSpec(line, line)
            elif head in ("chunk", "ihdr", "idat", "iend"):
                chunk = _chunk(p, words, line)
                p.chunks.append(chunk)
            elif head == "constrain":
                from .constraints import ConstraintError, parse_constraint
                try:
                    c = parse_constraint(words[1:], line)
                except ConstraintError as e:
                    raise ParseError(line, str(e))
                if any(o.text() == c.text() for o in p.constraints):
                    raise ParseError(line, f"{c.text()} is already given")
                p.constraints.append(c)
            elif "." in head:
                _need(words[:2], 2, line, f"{head} VALUE")
                head = head.replace("png.idat[0].", "png.idat.").replace(
                    "gzip[0].", "gzip.").replace("trailer[0].", "trailer.")
                rest = words[1:]
                if head == "png.idat.split":
                    value: int | bytes | tuple = tuple(
                        _ranged(w, line, 0, 1 << 31, "split offset") for w in rest)
                    if list(value) != sorted(value):
                        raise ParseError(line, "split offsets go in order (a repeat makes "
                                         "an empty IDAT)")
                elif head == "file.dictionary" and rest[0] == "file":
                    value, source, error = _file_bytes(rest[1:], line, path)
                elif rest[0][:1] == '"' or rest[0] == "hex":
                    value = _bytes_arg(rest, line, head)
                else:
                    _need(words, 2, line, f"{head} VALUE")
                    value = _int(rest[0], line)
                if head in p.fields:
                    raise ParseError(line, f"{head} is already set on line {p.fields[head].line}")
                v = Value(value, line)
                if head == "file.dictionary" and rest[0] == "file":
                    v.source, v.error = source, error
                check_field(p.container, head, v)
                p.fields[head] = v
            else:
                raise ParseError(line, f"unknown statement {head!r}")
        if not seen_header:
            raise ParseError(1, "empty project: the first statement must be `irriflate 3`")
        if p.container == "session":
            if not p.messages:
                raise ParseError(p.container_line or 1,
                                 "a session has at least one `message`")
            p.blocks.append(_sync_flush(p.blocks[-1].last_line))   # close the last message
        for a, v in p.fields.items():
            k = member_of(a)
            if k > len(p.members):
                raise ParseError(v.line, f"{a} is for member {k}, and there are only "
                                 f"{len(p.members) + 1} (a `member` line starts each one "
                                 "after the first)")
        for v in p.members:
            if v.value == len(p.blocks) or any(o is not v and o.value == v.value
                                               for o in p.members):
                raise ParseError(v.line, "a member needs a block of its own after it")
    except ContainerError as e:
        raise ParseError(e.line, str(e), path)
    except ParseError as e:
        if path and not str(e).startswith(path):
            raise ParseError(e.line, e.message, path) from None
        raise
    return p


def load(path: str) -> Project:
    with open(path, encoding="utf-8") as f:
        return parse(f.read(), path)
