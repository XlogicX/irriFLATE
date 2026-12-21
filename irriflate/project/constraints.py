"""Byte constraints: rules the built bytes should meet, and where they don't.

    constrain deflate printable              every byte of the DEFLATE stream
    constrain file 0..39 alnum               the first 40 bytes of the whole file
    constrain deflate bytes 20-7e,0a         a set of byte values, in hex
    constrain deflate == output              byte i of the stream is byte i of
                                             what it inflates to: a quine

A constraint is never enforced. Building checks it and reports each byte that
breaks it, along with the fields whose bits land in that byte, so you can see
what to change. Nothing is a Problem: a stream full of unprintable bytes
decodes fine.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING

from .model import Constraint
from ..core.words import nof

if TYPE_CHECKING:
    from .assemble import Build

SCOPES = {
    "deflate": "the DEFLATE stream",
    "file": "the whole built file",
    "output": "what the stream inflates to",
}


def _span(lo: int, hi: int) -> frozenset[int]:
    return frozenset(range(lo, hi + 1))


CLASSES: dict[str, tuple[frozenset[int], str]] = {
    "printable": (_span(0x20, 0x7E), "printable ASCII, 0x20-0x7e"),
    "text": (_span(0x20, 0x7E) | {0x09, 0x0A, 0x0D}, "printable ASCII plus tab, LF, CR"),
    "alnum": (_span(0x30, 0x39) | _span(0x41, 0x5A) | _span(0x61, 0x7A),
              "letters and digits"),
    "ascii": (_span(0x00, 0x7F), "7-bit, 0x00-0x7f"),
    "nonul": (_span(0x01, 0xFF), "anything but 0x00"),
}


class ConstraintError(ValueError):
    pass


def parse_set(text: str) -> frozenset[int]:
    """`20-7e,0a,0d`: hex bytes and inclusive ranges, comma separated."""
    out: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        lo, _, hi = part.partition("-")
        try:
            a = int(lo, 16)
            b = int(hi, 16) if hi else a
        except ValueError:
            raise ConstraintError(f"{part!r} isn't a hex byte or range like 20-7e") from None
        if not 0 <= a <= b <= 0xFF:
            raise ConstraintError(f"{part!r} is outside 00-ff, or backwards")
        out.update(range(a, b + 1))
    if not out:
        raise ConstraintError("an empty byte set allows nothing; give bytes like 20-7e,0a")
    return frozenset(out)


USAGE = ("constrain deflate|file|output [FROM..TO] printable|text|alnum|ascii|nonul, "
         "or ... bytes 20-7e,0a, or ... == output|deflate|file")


def parse_constraint(words: list[str], line: int) -> Constraint:
    """`words` is everything after `constrain`."""
    if not words or words[0] not in SCOPES:
        raise ConstraintError(f"usage: {USAGE}")
    scope, rest = words[0], words[1:]
    lo = hi = None
    if rest and ".." in rest[0]:
        a, _, b = rest[0].partition("..")
        try:
            lo, hi = int(a, 0), int(b, 0)
        except ValueError:
            raise ConstraintError(f"a range is FROM..TO in bytes, like 0..39; got {rest[0]!r}")
        if not 0 <= lo <= hi:
            raise ConstraintError(f"range {rest[0]} is backwards or negative")
        rest = rest[1:]
    if not rest:
        raise ConstraintError(f"usage: {USAGE}")
    head = rest[0]
    if head in CLASSES and len(rest) == 1:
        return Constraint(scope, head, line, lo, hi, allowed=CLASSES[head][0])
    if head == "bytes" and len(rest) >= 2:
        spec = ",".join(rest[1:]).replace(",,", ",")
        allowed = parse_set(spec)
        return Constraint(scope, f"bytes {spec}", line, lo, hi, allowed=allowed)
    if head == "==" and len(rest) == 2 and rest[1] in SCOPES:
        if rest[1] == scope:
            raise ConstraintError(f"{scope} == {scope} is always true")
        return Constraint(scope, f"== {rest[1]}", line, lo, hi, other=rest[1])
    raise ConstraintError(f"usage: {USAGE}")


def short(c: Constraint) -> str:
    """For a status line: `printable`, `deflate == output`, `file 0..39 alnum`."""
    rng = f" {c.lo}..{c.hi}" if c.lo is not None else ""
    if c.other:
        return f"{c.scope}{rng} {c.rule}"
    return (f"{c.scope}{rng} " if c.scope != "deflate" or rng else "") + c.rule


# ---- checking ------------------------------------------------------------------------

def scope_bytes(build: "Build", scope: str) -> bytes:
    if scope == "deflate":
        return build.deflate
    if scope == "file":
        return build.data
    return build.readback.output


def file_offset(build: "Build", scope: str, i: int) -> int | None:
    """Where scope byte i is in the built file (None for output bytes)."""
    if scope == "deflate":
        return build.file_offset(i)
    if scope == "file":
        return i
    return None


def fields_in_file_byte(build: "Build", offset: int) -> list[dict]:
    """The fields that have bits (or bytes) in file byte `offset`.

    For a byte of the DEFLATE stream, each entry says which bits of the byte
    are the field's: `bits` is [first, last] counted from the byte's least
    significant bit, the order DEFLATE fills it in.
    """
    out: list[dict] = []
    k = build.stream_index(offset)
    if k is not None and k < len(build.deflate):
        lo, hi = 8 * k, 8 * k + 8
        covered = 0
        for it in _items_over(build, lo, hi):
            a, b = max(it.start, lo), min(it.end, hi)
            covered += b - a
            out.append({"address": it.label, "value": _value(it.key),
                        "bits": [a - lo, b - 1 - lo], "field_bits": [it.start, it.end]})
        if covered < 8:
            used = {n for f in out for n in range(f["bits"][0], f["bits"][1] + 1)}
            free = [n for n in range(8) if n not in used]
            if free:
                out.append({"address": "(padding)", "bits": [free[0], free[-1]],
                            "field_bits": None})
        out.sort(key=lambda f: f["bits"][0])
        return out
    for part in build.parts:
        if part.start <= offset < part.end and part.label != "deflate":
            out.append({"address": part.label, "bytes": [part.start, part.end]})
    return out


def _value(key: tuple) -> str:
    """A field's value, short: `275`, `3` (a clc length), `repeat 6`, `literal 'A'`."""
    from ..verdict import describe
    if key[0] == "clc":
        return str(key[2])
    if key[0] in ("op", "literal", "match", "eob", "raw"):
        return describe(key)
    return " ".join(str(x) for x in key[1:])


def _items_over(build: "Build", lo: int, hi: int) -> list:
    """Written items with bits in [lo, hi). Items are short and nearly in bit
    order (a patch can move some), so index them once by start and look back
    as far as the longest one."""
    idx = getattr(build, "_constraint_index", None)
    if idx is None:
        items = sorted((it for it in build.items if it.end > it.start), key=lambda it: it.start)
        idx = ([it.start for it in items], items,
               max((it.end - it.start for it in items), default=0))
        build._constraint_index = idx
    starts, items, longest = idx
    i = bisect_left(starts, lo - longest)
    out = []
    while i < len(items) and items[i].start < hi:
        if items[i].end > lo:
            out.append(items[i])
        i += 1
    return out


def fields_in_output_byte(build: "Build", pos: int) -> list[dict]:
    """The token that produced output byte `pos`."""
    syms = build.readback.symbols
    i = bisect_right([s.out_pos for s in syms], pos) - 1
    while i >= 0 and not (syms[i].out_len and syms[i].out_pos <= pos <
                          syms[i].out_pos + syms[i].out_len):
        i -= 1
        if i >= 0 and syms[i].out_pos + 258 < pos:
            return []
    if i < 0:
        return []
    s = syms[i]
    label = next((it.label for it in _items_over(build, s.bit_start, s.bit_start + 1)
                  if it.start == s.bit_start), "(not what was built)")
    return [{"address": label, "field_bits": [s.bit_start, s.bit_end]}]


def fields_at(build: "Build", scope: str, i: int) -> list[dict]:
    if scope == "output":
        return fields_in_output_byte(build, i)
    return fields_in_file_byte(build, file_offset(build, scope, i))


def check(project, build: "Build", with_fields: bool = True) -> list[dict]:
    """One result per constraint: how many bytes were checked, and the bad ones."""
    results = []
    for n, c in enumerate(project.constraints):
        data = scope_bytes(build, c.scope)
        lo = c.lo if c.lo is not None else 0
        hi = min(c.hi if c.hi is not None else len(data) - 1, len(data) - 1)
        other = scope_bytes(build, c.other) if c.other else None
        bad = []
        for i in range(lo, hi + 1):
            v = data[i]
            if other is not None:
                want = other[i] if i < len(other) else None
                ok = v == want
            else:
                want = None
                ok = v in c.allowed
            if ok:
                continue
            entry = {"offset": i, "file_offset": file_offset(build, c.scope, i), "byte": v}
            if other is not None:
                entry["want"] = want
            if with_fields:
                entry["fields"] = fields_at(build, c.scope, i)
            bad.append(entry)
        r = {"id": f"c{n}", "constraint": c.text(), "short": short(c), "line": c.line,
             "scope": c.scope, "checked": max(0, hi - lo + 1), "bad": bad}
        if other is not None:
            r["other"] = c.other
            r["sizes"] = {c.scope: len(data), c.other: len(other)}
        results.append(r)
    return results


def bad_file_offsets(results: list[dict]) -> dict[int, list[str]]:
    """File offset -> the constraints it breaks (ids), for drawing."""
    out: dict[int, list[str]] = {}
    for r in results:
        for b in r["bad"]:
            if b["file_offset"] is not None:
                out.setdefault(b["file_offset"], []).append(r["id"])
    return out


def bad_output_positions(results: list[dict]) -> set[int]:
    return {b["offset"] for r in results if r["scope"] == "output" for b in r["bad"]}


def summary(r: dict, label: bool = True) -> str:
    """`printable: 3 bad of 40`; without the label just `3 bad of 40`."""
    n = len(r["bad"])
    text = (f"{r['short']}: " if label else "") + (f"{n} bad of {r['checked']}" if n else "ok")
    sizes = r.get("sizes")
    if sizes and len(set(sizes.values())) > 1:
        a, b = sizes.items()
        text += f" ({a[0]} is {nof(a[1], 'byte')}, {b[0]} {b[1]})"
    return text


# ---- side by side --------------------------------------------------------------------

def _bits(lo: int, hi: int) -> str:
    return str(lo) if lo == hi else f"{lo}-{hi}"


def _maker(build: "Build", pos: int, starts: list[int]) -> str:
    """Which token made output byte `pos`, as `tok@P lit 0x41 <12:2` (the
    token starts at stream byte 12, bit 2) or `tok@P+3 match 10,4 <...`."""
    syms = build.readback.symbols
    i = bisect_right(starts, pos) - 1
    while i >= 0 and syms[i].out_len == 0:
        i -= 1
    if i < 0:
        return ""
    s = syms[i]
    if not (s.out_pos <= pos < s.out_pos + s.out_len):
        return ""
    k = pos - s.out_pos
    if s.kind == "literal":
        what = f"lit {s.literal:#04x}"
    else:
        what = f"match {s.length},{s.distance}"
    where = f"<{s.bit_start // 8}:{s.bit_start % 8}"
    return f"tok@{s.out_pos}{f'+{k}' if k else ''} {what} {where}"


def side_by_side(build: "Build", start: int = 0, end: int | None = None,
                 limit: int = 512) -> dict:
    """The DEFLATE stream next to what it inflates to, a line per byte: the
    two bytes, `=` or `x`, the token that made the output byte (and where in
    the stream that token starts), and the fields whose bits are in the stream
    byte (bit ranges, 0 = least significant). What a quine is checked with."""
    data, out = build.deflate, build.readback.output
    n = max(len(data), len(out))
    first = next((i for i in range(min(len(data), len(out))) if data[i] != out[i]),
                 min(len(data), len(out)))
    differ = sum(1 for i in range(n)
                 if i >= len(data) or i >= len(out) or data[i] != out[i])
    end = n - 1 if end is None else min(end, n - 1)
    stop = min(end + 1, start + limit)
    starts = [s.out_pos for s in build.readback.symbols]
    lines = []
    for i in range(max(0, start), stop):
        a = f"{data[i]:02x}" if i < len(data) else "--"
        b = f"{out[i]:02x}" if i < len(out) else "--"
        same = "=" if a == b and a != "--" else "x"
        made = _maker(build, i, starts) if i < len(out) else ""
        if i < len(data):
            fs = fields_in_file_byte(build, build.file_offset(i))
            bits = "  ".join(
                f"{f['address']}" + (f"={f['value']}" if f.get("value") else "")
                + f" [{_bits(*f['bits'])}]" for f in fs)
        else:
            bits = ""
        lines.append(f"{i:5}  {a} {b} {same}  {made:<30}| {bits}")
    head = (f"stream {len(data)} B, output {len(out)} B; same for the first {first}; "
            f"{differ} differ. Line: offset, stream byte, output byte, = or x, "
            f"token that made the output byte (<B:b = it starts at stream byte B "
            f"bit b) | fields in the stream byte: address=value [its bits in the "
            f"byte, 0 = lsb]")
    return {"summary": {"stream": len(data), "output": len(out), "equal_prefix": first,
                        "differ": differ, "same": data == out},
            "table": "\n".join([head] + lines),
            "cut": stop <= end}
