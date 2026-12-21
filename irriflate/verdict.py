"""Verdicts: what our read-back says, what zlib says, and where they part.

A report is a plain dict, so the same thing prints as text for a person and as
JSON for a script or an agent.
"""
from __future__ import annotations

import re
import zlib as _zlib

from .core.events import Item, Problem, Trace
from .core.huffman import HuffmanTable
from .core.policy import ZLIB
from .core.inflate import inflate
from .core.words import char_word, nof

_WBITS = {"raw": -15, "zlib": 15, "gzip": 31, "png": 15, "session": -15}


# ---- zlib ----------------------------------------------------------------------

def _inflater(wbits: int, zdict: bytes | None):
    # A preset dictionary is for raw and zlib streams; gzip has no way to say
    # one. None is no dictionary; b"" an empty one, handed over (E3.6).
    return _zlib.decompressobj(wbits, zdict=zdict) if zdict is not None and wbits != 31 \
        else _zlib.decompressobj(wbits)


def zlib_verdict(wbits: int, data: bytes, zdict: bytes | None = None) -> dict:
    """Run real zlib over the bytes (with a preset dictionary, if given). On
    failure, find how far it got."""
    d = _inflater(wbits, zdict)
    try:
        out = d.decompress(data) + d.flush()
    except _zlib.error as e:
        # Feed it a byte at a time to find where it gave up and what it had
        # produced by then.
        d = _inflater(wbits, zdict)
        out = bytearray()
        at = 0
        for at in range(len(data)):
            try:
                out += d.decompress(data[at:at + 1])
            except _zlib.error:
                break
        # E5.3: python's binding drops what inflate() made in the call that
        # failed, so that count was short (a match into a lone distance code's
        # hole: "ok: hell", where zlib made "ok: hello", as pigz shows). zlib
        # itself, called as a C program calls it, says all of it.
        whole = _c_inflate(wbits, data, zdict)
        if whole is not None and whole.startswith(out):
            out = bytearray(whole)
        return {"ok": False, "error": _message(e), "stopped_at_byte": at,
                "output_size": len(out), "output": bytes(out)}
    if not d.eof:
        return {"ok": False, "error": _ran_out(wbits, data, zdict),
                "stopped_at_byte": len(data), "output_size": len(out), "output": out}
    rest = d.unused_data
    if wbits == 31 and rest[:2] == b"\x1f\x8b":
        # Another gzip member: gzip -d carries on into it, and so does this.
        more = zlib_verdict(31, rest)
        done = len(data) - len(rest)
        if not more["ok"]:
            more["stopped_at_byte"] += done
            more["member"] = 1 + more.get("member", 0)
            more.setdefault("raw_error", more["error"])
            more["error"] = f"member {more['member']}: {more['raw_error']}"
        more["output"] = out + more["output"]
        more["output_size"] = len(more["output"])
        more["members"] = more.get("members", 1) + 1
        return more
    return {"ok": True, "error": None, "output_size": len(out), "output": out,
            "unused_bytes": len(rest)}


_LIBZ: list = []        # [the C library], or [None] when it can't be had


def _libz():
    """The zlib python's module runs, loaded as a C library: the same version
    only (python may have it built in, the system its own copy), else None."""
    if not _LIBZ:
        lib = None
        try:
            import ctypes
            import ctypes.util
            c = ctypes.CDLL(ctypes.util.find_library("z") or "libz.so.1")
            c.zlibVersion.restype = ctypes.c_char_p
            if c.zlibVersion().decode() == _zlib.ZLIB_RUNTIME_VERSION:
                lib = c
        except (OSError, AttributeError, UnicodeDecodeError):
            pass
        _LIBZ.append(lib)
    return _LIBZ[0]


def _c_inflate(wbits: int, data: bytes, zdict: bytes | None,
               cap: int = 64 << 20) -> bytes | None:
    """Everything zlib's inflate() makes of `data` before it stops, nothing
    dropped (E5.3); None when the C library isn't there."""
    lib = _libz()
    if lib is None:
        return None
    import ctypes

    class ZStream(ctypes.Structure):
        _fields_ = [("next_in", ctypes.c_void_p), ("avail_in", ctypes.c_uint),
                    ("total_in", ctypes.c_ulong), ("next_out", ctypes.c_void_p),
                    ("avail_out", ctypes.c_uint), ("total_out", ctypes.c_ulong),
                    ("msg", ctypes.c_char_p), ("state", ctypes.c_void_p),
                    ("zalloc", ctypes.c_void_p), ("zfree", ctypes.c_void_p),
                    ("opaque", ctypes.c_void_p), ("data_type", ctypes.c_int),
                    ("adler", ctypes.c_ulong), ("reserved", ctypes.c_ulong)]

    s = ZStream()
    if lib.inflateInit2_(ctypes.byref(s), wbits, lib.zlibVersion(), ctypes.sizeof(s)) != 0:
        return None
    inp = ctypes.create_string_buffer(data, len(data))
    s.next_in, s.avail_in = ctypes.cast(inp, ctypes.c_void_p), len(data)
    chunk = ctypes.create_string_buffer(1 << 16)
    zd = None if zdict is None else ctypes.create_string_buffer(zdict, len(zdict))
    out = bytearray()
    given = False
    try:
        if zd is not None and wbits < 0:                 # raw: the dictionary goes first
            given = lib.inflateSetDictionary(ctypes.byref(s), zd, len(zdict)) == 0
        while len(out) < cap:
            s.next_out, s.avail_out = ctypes.cast(chunk, ctypes.c_void_p), len(chunk)
            ret = lib.inflate(ctypes.byref(s), 0)        # Z_NO_FLUSH
            out += ctypes.string_at(chunk, len(chunk) - s.avail_out)
            if ret == 2 and zd is not None and not given:   # Z_NEED_DICT: zlib asks for it
                given = True
                if lib.inflateSetDictionary(ctypes.byref(s), zd, len(zdict)) != 0:
                    break
                continue
            if ret != 0 or s.avail_out:                  # the end, an error, or out of input
                break
    finally:
        lib.inflateEnd(ctypes.byref(s))
    return bytes(out)


def _ran_out(wbits: int, data: bytes, zdict: bytes | None) -> str:
    """Where input that zlib wanted more of stopped. T9.7: a file cut inside
    the gzip name, or inside the trailer after a stream that ended, was
    "stream ends before the last block does" too."""
    stream = "stream ends before the last block does"
    if wbits == 31:
        from .fileformat import FormatError, _gzip
        try:
            u = _gzip(data)
        except FormatError:
            return "the file ends inside the gzip header"
        if u.header_cut:
            return "the file ends inside the gzip header"
        start, size, what = u.deflate_offset, 8, "gzip trailer (CRC-32, size)"
    elif wbits == 15:
        start = 6 if len(data) > 1 and data[1] & 0x20 else 2
        if len(data) < start:
            return "the file ends inside the zlib header"
        size, what = 4, "Adler-32"
    else:
        return stream
    d = _zlib.decompressobj(-15, zdict=zdict) if zdict is not None else _zlib.decompressobj(-15)
    try:
        d.decompress(data[start:])
    except _zlib.error:
        return stream
    if not d.eof:
        return stream
    return (f"the stream ends, then the file ends inside the {what}: "
            f"{len(d.unused_data)} of its {size} bytes")


def _message(e: Exception) -> str:
    s = str(e)
    # Python's words for zlib's two dictionary refusals (E3.4): Z_NEED_DICT
    # comes back as a bare "Error 2 while decompressing data", a DICTID that
    # isn't the dictionary's Adler-32 as "Error -3 while setting zdict".
    if s.startswith("Error 2 while"):
        return ("need dictionary: FDICT is set, and zlib was given no preset "
                "dictionary (file.dictionary)")
    if "while setting zdict" in s:
        return ("incorrect dictionary: the preset dictionary's Adler-32 isn't the "
                "DICTID (zlib.dictid), so zlib refuses it")
    return s.split("decompressing data: ", 1)[-1]


# ---- built vs read back ------------------------------------------------------------

def _show(it: Item | None) -> dict | None:
    if it is None:
        return None
    return {"label": it.label, "bits": [it.start, it.end], "meaning": describe(it.key)}


def describe(key: tuple) -> str:
    k = key[0]
    if k == "literal":
        v = key[1]
        return f"literal {char_word(v)}"
    if k == "match":
        from .core.tokenbits import match_text
        return match_text(*key[1:5])
    if k == "eob":
        return "end"
    if k == "op":
        sym, n = key[1], key[2]
        if sym < 16:
            return f"lens {n}"
        return {16: "repeat", 17: "zeros17", 18: "zeros18"}[sym] + f" {n}"
    if k == "clc":
        return f"clc {key[1]}:{key[2]}"
    if k == "raw":
        return f"bits 0b{key[1]}"
    return " ".join(str(x) for x in key)


def first_divergence(built: list[Item], read: list[Item], trace: Trace) -> dict | None:
    """The first place the read-back doesn't see what the assembler wrote.

    Raw bits written on purpose have no meaning to compare, so whatever the
    read-back made of them is skipped, and the walk picks up after them.
    """
    j = 0
    for it in built:
        if it.end == it.start:
            continue
        if it.key[0] == "raw":
            while j < len(read) and read[j].start < it.end:
                j += 1
            continue
        if j >= len(read):
            return {"bit": it.start, "built": _show(it), "read": None,
                    "why": f"the read-back stopped at bit {trace.bit_end} ({trace.status})"}
        r = read[j]
        if (r.start, r.end, r.key) != (it.start, it.end, it.key):
            return {"bit": min(r.start, it.start), "built": _show(it), "read": _show(r),
                    "why": "different bits" if (r.start, r.end) != (it.start, it.end)
                    else "same bits, different meaning"}
        j += 1
    if j < len(read):
        return {"bit": read[j].start, "built": None, "read": _show(read[j]),
                "why": "the read-back kept going past what was built"}
    return None


# ---- tables -------------------------------------------------------------------------

def table_info(t: HuffmanTable | None) -> dict | None:
    if t is None:
        return None
    n, d = t.kraft()
    if t.empty:
        state = "empty"
    elif t.oversubscribed:
        state = "oversubscribed"
    elif t.incomplete:
        state = "incomplete"
    else:
        state = "complete"
    return {"state": state, "kraft": f"{n}/{d}", "codes": t.n_codes,
            "max_bits": t.max_bits, "wrapped": list(t.wrapped)}


def blocks_info(trace: Trace) -> list[dict]:
    out = []
    for b in trace.blocks:
        info = {"index": b.index, "type": b.btype_name, "bfinal": b.bfinal,
                "bits": [b.bit_start, b.bit_end], "out": [b.out_start, b.out_end],
                "status": b.status}
        if b.btype == 0:
            info["len"] = b.stored_len
        if b.btype == 2 and b.codelen is not None:
            info.update({"hlit": b.hlit, "hdist": b.hdist, "hclen": b.hclen,
                         "tables": {"codelen": table_info(b.codelen),
                                    "litlen": table_info(b.litlen),
                                    "dist": table_info(b.dist)}})
        if b.btype in (1, 2):
            info["literals"], info["matches"] = b.n_literals, b.n_matches
        out.append(info)
    return out


# ---- the report -------------------------------------------------------------------

def _gzip_header_end(buf: bytes, at: int) -> int | None:
    """Where the DEFLATE stream starts after a gzip header at `at`, read as
    zlib reads it (FLG says what follows; FHCRC is checked); None where zlib
    stops: not 1f 8b, a method other than 8, reserved flags, a header CRC
    that's wrong, or a header the input ends inside."""
    if buf[at:at + 2] != b"\x1f\x8b" or len(buf) < at + 10 or buf[at + 2] != 8:
        return None
    flg = buf[at + 3]
    if flg & 0xE0:
        return None
    i = at + 10
    if flg & 4:                                     # FEXTRA
        if len(buf) < i + 2:
            return None
        i += 2 + int.from_bytes(buf[i:i + 2], "little")
    for bit in (8, 16):                             # FNAME, FCOMMENT
        if flg & bit:
            nul = buf.find(b"\x00", i)
            if nul < 0:
                return None
            i = nul + 1
    if flg & 2:                                     # FHCRC
        if len(buf) < i + 2 or \
                int.from_bytes(buf[i:i + 2], "little") != _zlib.crc32(buf[at:i]) & 0xFFFF:
            return None
        i += 2
    return i if i <= len(buf) else None


def _zlib_reads(container: str, buf: bytes, policy, zdict: bytes | None) -> tuple[bool, bytes]:
    """What irriflate predicts real zlib makes of `buf` (what zlib is handed):
    the container read with zlib's rules, the DEFLATE stream with irriflate's
    own decoder under the zlib preset, from where the header ends to the end
    of its final block, and the trailer from the next byte. The trailer zlib
    reads is the one built only when the stream ends where it was built to:
    a final block before the last ends it early, and zlib's CRC-32 and size
    are the bits of what follows (H4.1)."""
    if container in ("raw", "session"):
        t = inflate(buf, policy)
        return t.ok, t.output
    if container in ("zlib", "png"):
        if len(buf) < 2:
            return False, b""
        cmf, flg = buf[0], buf[1]
        if (cmf * 256 + flg) % 31 or cmf & 15 != 8 or cmf >> 4 > 7:
            return False, b""
        at = 2
        if flg & 0x20:                              # FDICT: zlib needs that dictionary
            if zdict is None or buf[2:6] != _zlib.adler32(zdict).to_bytes(4, "big"):
                return False, b""
            at = 6
        elif policy.too_far == "dictionary":
            # zlib takes a preset dictionary only when FDICT asks for one: a
            # dictionary it's handed otherwise goes unused (E3.3)
            policy = policy.with_(too_far="error", dictionary=b"")
        t = inflate(buf[at:], policy)
        end = at + (t.bit_end + 7) // 8
        return (t.ok and buf[end:end + 4] == _zlib.adler32(t.output).to_bytes(4, "big"),
                t.output)
    out, at = bytearray(), 0                        # gzip: member after member
    while True:
        start = _gzip_header_end(buf, at)
        if start is None:
            return False, bytes(out)
        t = inflate(buf[start:], policy)
        out += t.output
        end = start + (t.bit_end + 7) // 8
        if not t.ok or buf[end:end + 8] != (_zlib.crc32(t.output).to_bytes(4, "little") +
                                            (len(t.output) & 0xFFFFFFFF).to_bytes(4, "little")):
            return False, bytes(out)
        at = end + 8
        if buf[at:at + 2] != b"\x1f\x8b":           # gzip -d goes on only into a member
            return True, bytes(out)


def report(*, source: str, kind: str, container: str, data: bytes, deflate: bytes,
           deflate_offset: int, trace: Trace, zlib_input: bytes,
           problems: list[Problem], built: list[Item] | None = None,
           with_output: bool = False, with_hex: bool = False,
           constraints: list[dict] | None = None, member_cuts: list | None = None,
           zdict: bytes | None = None, tail: bytes = b"") -> dict:
    z = zlib_verdict(_WBITS[container], zlib_input, zdict)
    zout = z.pop("output")

    # Our own prediction of zlib's verdict: what zlib is handed, its framing
    # read with zlib's rules, each stream with our decoder under the zlib
    # preset (a preset dictionary as zlib is given it).
    policy = ZLIB.with_(too_far="dictionary", dictionary=zdict) \
        if zdict is not None and container != "gzip" else ZLIB
    predicted_ok, predicted_out = _zlib_reads(container, zlib_input, policy, zdict)
    agrees = predicted_ok == z["ok"] and (not z["ok"] or predicted_out == zout)
    z["predicted_ok"] = predicted_ok
    z["agrees"] = agrees
    z["same_output_as_readback"] = zout == trace.output

    r = {
        "source": source,
        "kind": kind,
        "container": container,
        "size": len(data),
        # E2.4: one piece a gzip member (they're not one run of file bytes).
        "deflate": {"offset": deflate_offset, "size": (trace.bit_end + 7) // 8,
                    "pieces": max(1, len(member_cuts or []))},
        "readback": {
            "ok": trace.ok, "status": trace.status, "error": trace.error,
            "bits": [trace.bit_start, trace.bit_end],
            "output_size": len(trace.output),
            "output_preview": _preview(trace.output),
            "blocks": blocks_info(trace),
        },
        "zlib": z,
        "problems": [_problem(p) for p in problems],
        # E2.8: a gzip file.tail, as a reader that reads on takes it (zeros,
        # members): 2b's held a whole member, and nothing in check said so.
        "tail": _tail_info(tail) if tail and container == "gzip" else None,
    }
    if built is not None:
        r["divergence"] = first_divergence(built, trace.items, trace)
    if constraints:
        r["constraints"] = constraints
    if with_output:
        r["readback"]["output_hex"] = trace.output.hex()
    if with_hex:
        r["hex"] = data.hex()
    if not agrees:
        r["problems"].append(_problem(Problem(
            "note", "irriflate's zlib preset and real zlib disagree about this stream: "
            f"predicted {'ok' if predicted_ok else 'a failure'}, zlib says "
            f"{'ok' if z['ok'] else z['error']}. A bug in irriflate, or a zlib quirk "
            "worth knowing about.")))
    return r


def _grouped(problems: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Collapse problems that differ only in their numbers, in first-seen order.
    Text only; JSON keeps every one."""
    groups: dict[tuple, tuple[dict, list[dict]]] = {}
    for p in problems:
        k = (p["severity"], p["where"] and re.sub(r"\d+", "#", p["where"]),
             re.sub(r"\d+", "#", p["message"]))
        if k in groups:
            groups[k][1].append(p)
        else:
            groups[k] = (p, [])
    return list(groups.values())


def _problem(p: Problem) -> dict:
    return {"severity": p.severity, "message": p.message, "where": p.where or None,
            "bit": p.bit, "line": p.line}


def _preview(out: bytes, n: int = 64) -> str:
    s = "".join(chr(c) if 0x20 <= c < 0x7F else f"\\x{c:02x}" for c in out[:n])
    return s + ("…" if len(out) > n else "")


def _tail_info(tail: bytes) -> dict:
    from .decoders import tail_words
    words, out = tail_words(tail)
    return {"size": len(tail), "words": words, "members_output_size": len(out)}


# ---- text -----------------------------------------------------------------------------

def render_text(r: dict) -> str:
    lines = []
    lines.append(f"{r['source']}: {r['container']}, {r['size']} bytes "
                 f"(deflate {r['deflate']['size']} bytes at offset {r['deflate']['offset']}"
                 + (f", in {r['deflate']['pieces']} pieces, one per member"
                    if r["deflate"].get("pieces", 1) > 1 else "") + ")")
    rb = r["readback"]
    state = "ok" if rb["ok"] else f"{rb['status']}: {rb['error']}"
    lines.append(f"read-back  {state}; {nof(rb['output_size'], 'byte')} out")
    z = r["zlib"]
    if z["ok"]:
        zs = f"ok; {nof(z['output_size'], 'byte')} out" + (
            f" from {z['members']} gzip members" if z.get("members") else "")
        if z.get("unused_bytes"):
            zs += f", {nof(z['unused_bytes'], 'byte')} after the stream"
    else:
        zs = f"{z['error']} (after {nof(z['stopped_at_byte'], 'byte')} in, {z['output_size']} out)"
    lines.append(f"zlib       {zs}")
    t = r.get("tail")
    if t:
        lines.append(f"tail       {nof(t['size'], 'byte')} after the stream (file.tail)"
                     + (f": {t['words']}" if t["words"] else ""))
    if rb["output_size"]:
        lines.append(f"output     {rb['output_preview']}")
    for b in rb["blocks"]:
        (b0, b1), (o0, o1) = b["bits"], b["out"]
        out = f"out {o0}..{o1 - 1}" if o1 > o0 else "no output"
        head = (f"block {b['index']}  {b['type']}{' final' if b['bfinal'] else ''}  "
                f"bits {b0}..{b1 - 1}  {out}")
        if b["status"] not in ("eob", "end"):
            head += f"  [{b['status']}]"
        lines.append(head)
        if "tables" in b:
            t = b["tables"]
            lines.append(f"  hlit {b['hlit']} hdist {b['hdist']} hclen {b['hclen']}  " +
                         "  ".join(f"{name} {v['kraft']} {v['state']}"
                                   for name, v in t.items() if v))
    d = r.get("divergence")
    if d:
        lines.append(f"diverges at bit {d['bit']}: {d['why']}")
        if d["built"]:
            lines.append(f"  built  {d['built']['label']}: {d['built']['meaning']} "
                         f"(bits {d['built']['bits'][0]}..{d['built']['bits'][1] - 1})")
        if d["read"]:
            lines.append(f"  read   {d['read']['label']}: {d['read']['meaning']} "
                         f"(bits {d['read']['bits'][0]}..{d['read']['bits'][1] - 1})")
    elif "divergence" in r:
        lines.append("read-back matches what was built")
    for c in r.get("constraints", []):
        from .project.constraints import summary
        lines.append(f"{c['id']} {c['constraint']}: {summary(c, label=False)}")
        for b in c["bad"][:_SHOW_BAD]:
            lines.append("  " + _bad_line(c, b))
        if len(c["bad"]) > _SHOW_BAD:
            lines.append(f"  (and {len(c['bad']) - _SHOW_BAD} more; --json lists them all)")
    if r["problems"]:
        lines.append("problems:")
        for p, more in _grouped(r["problems"]):
            loc = [x for x in (p["line"] and f"line {p['line']}", p["where"],
                               p["bit"] is not None and f"bit {p['bit']}") if x]
            text = f"  {p['severity']}: " + (", ".join(loc) + ": " if loc else "") + p["message"]
            if more:
                bits = [q["bit"] for q in more if q["bit"] is not None]
                text += f"\n      (and {len(more)} more like it" + (
                    f", up to bit {max(bits)})" if bits else ")")
            lines.append(text)
    return "\n".join(lines)


_SHOW_BAD = 12


def _bad_line(c: dict, b: dict) -> str:
    where = f"{c['scope']} {b['offset']}"
    if b["file_offset"] is not None and c["scope"] != "file":
        where += f" (file {b['file_offset']})"
    text = f"{where}: 0x{b['byte']:02x}"
    if "want" in b:
        text += " want " + (f"0x{b['want']:02x}" if b["want"] is not None else "nothing (too short)")
    fields = b.get("fields") or []
    if fields:
        def one(f):
            if "bits" in f:
                lo, hi = f["bits"]
                return f"{f['address']} (bit{'s' if hi > lo else ''} {lo}{'-' + str(hi) if hi > lo else ''})"
            return f["address"]
        text += "  <- " + ", ".join(one(f) for f in fields)
    return text
