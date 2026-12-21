"""irriflate as an MCP server: `irriflate mcp` (stdio).

The tools are the CLI's commands with structured results. Project files stay
the source of truth: edits go through irriflate.project.edit, on the text,
the same as on the command line and in the TUI, so whatever an agent does
shows up in the file (and in the TUI) as normal project lines.

`evaluate` is the exception that works on text, not a file: it builds a
project given as a string with quick_build, so an agent can try variants
without writing any of them down.

Hex in results is capped (HEX_CAP bytes) and says when it was cut.
"""
from __future__ import annotations

HEX_CAP = 4096

INSTRUCTIONS = """\
irriflate hand-crafts DEFLATE / zlib / gzip / PNG streams down to the bit, valid or
not. A project file (.irr, text) says what to build; anything it doesn't say is
derived the way zlib would, and every field can be hand-set to anything, lies
included: nothing is refused for being invalid, problems are reported.

Typical loop: disasm a file (or write a project), check it, edit it with `edit`
(set / release / freeze / fill / op / token / type / chunk / image / member /
constrain / ...), check again. `evaluate` builds project text without a file,
fast, for trying variants. `check` with matrix=true runs every decoder on this
machine. Field addresses (b0.hlit, b0.litlen[97], b0.tok@26, gzip.os,
png.ihdr.width, trailer.crc, ...) are the same everywhere: in problems, in
fields, and as arguments to set/release. The irriflate skill in this repo has
the project format and recipes."""


def _hex(data: bytes) -> dict:
    return {"hex": data[:HEX_CAP].hex(), "size": len(data), "cut": len(data) > HEX_CAP}


def _problems(ps) -> list[dict]:
    return [{"severity": p.severity, "message": p.message, "where": p.where or None,
             "bit": p.bit, "line": p.line} for p in ps]


def check(source: str, matrix: bool = False, with_output: bool = False,
          dictionary: str | None = None) -> dict:
    """Report on a project (.irr) or any .gz / .zlib / .png / raw DEFLATE file: what
    irriflate's read-back decoder makes of it, what real zlib says, the blocks and
    tables, every problem with its field address, byte constraints. matrix=true also
    runs every decoder on this machine (python's zlib and gzip, gzip, pigz, busybox,
    7-Zip, node, libdeflate, bsdcat, zstd, Perl, Tcl, funzip, openssl; Pillow and
    ImageMagick for a PNG) and compares what each makes; each row's `exit` is a
    command's exit code (null for a library call; `ok` false there means it raised).
    `dictionary`: a file, the preset dictionary a file's stream reads (zlib FDICT, or
    raw); a project names its own (`file.dictionary file "PATH"`)."""
    from .cli import check_report, matrix_for, read_dictionary
    d = read_dictionary(dictionary)
    r = check_report(source, with_output=with_output, dictionary=d)
    if with_output and "output_hex" in r.get("readback", {}):
        out = bytes.fromhex(r["readback"].pop("output_hex"))
        r["readback"]["output"] = _hex(out)
    if matrix:
        _kind, results = matrix_for(source, dictionary=d)
        r["decoders"] = [x.as_dict() for x in results]
    return r


def build(project: str, output: str | None = None) -> dict:
    """Build a project file into bytes. With `output`, write them there. Returns the
    bytes (hex, capped), the problems and real zlib's verdict."""
    from .cli import _zlib_input
    from .project import build as _build, load
    from .verdict import _WBITS, zlib_verdict
    p = load(project)
    b = _build(p)
    if output:
        with open(output, "wb") as f:
            f.write(b.data)
    from .project.containers import zdict_of
    z = zlib_verdict(_WBITS[p.container], _zlib_input(b), zdict_of(p))
    return {"bytes": _hex(b.data), "written_to": output, "zlib_ok": z["ok"],
            "zlib_error": z["error"], "problems": _problems(b.problems)}


def disasm(file: str, project: str | None = None, at: int | None = None,
           dictionary: str | None = None) -> dict:
    """Turn a .gz / .zlib / .png / raw DEFLATE file into a project that rebuilds it
    byte for byte (every field hand-set, except a CRC-32, size, Adler-32 or stored
    LEN/NLEN the file has right: derived, so edits keep it right). With `project`, also
    write it there. A stream inside another file (a PDF, a zip): `at` is its first
    byte, and the bytes around it become file.head / file.tail. Without `at`, such a
    file gives `streams` (each with its `at`) instead of a project. `dictionary`: a
    file, the preset dictionary the stream reads: the project names it (absolute
    path) and its matches read it."""
    from .cli import read_dictionary
    from .disasm import disassemble
    from .fileformat import detect, find_streams, raw_reads_whole
    with open(file, "rb") as f:
        data = f.read()
    if at is None and data and detect(data) == "raw" and not raw_reads_whole(data):
        found = find_streams(data)
        if found:
            return {"streams": [{"at": s.offset, "what": s.describe()} for s in found],
                    "note": "not a stream irriflate builds; call disasm again with one "
                            "`at` (at=0 reads it as raw DEFLATE from byte 0)"}
    text = disassemble(data, None, file, at=at or 0, dictionary=read_dictionary(dictionary))
    if project:
        with open(project, "w", encoding="utf-8") as f:
            f.write(text)
    return {"project_text": text, "written_to": project}


def fields(source: str, prefix: str = "") -> dict:
    """Every field of a project or file: address, value, derived or hand-set, and its
    bits (or bytes). `prefix` keeps only addresses starting with it (b0.litlen, gzip.,
    b0.tok@, ...): a big file has thousands."""
    from .cli import _is_project
    from .disasm import disassemble
    from .project import build as _build, load, parse
    from .project.edit import fields as field_rows
    if _is_project(source):
        p = load(source)
    else:
        with open(source, "rb") as f:
            p = parse(disassemble(f.read(), None, source))
    rows = [r for r in field_rows(p, _build(p)) if r["address"].startswith(prefix)]
    return {"fields": rows[:2000], "count": len(rows), "cut": len(rows) > 2000}


def edit(project: str, command: str, args: list[str], dry_run: bool = False) -> dict:
    """Run an edit command on a project file, in place (or not, with dry_run, which
    returns the new text). Commands, as on the command line: set ADDRESS=VALUE...,
    release ADDRESS..., freeze, fill, cut POS, end POS (the output ends there: a cut-off
    download made whole), merge bN, bits, token POS TOKEN [overwrite] (inserted, or
    written over the bytes it makes),
    type POS BYTE, bytes POS HEX..., delete POS, kind bN TYPE, op bN set|insert|delete
    K OP (insert: after op K, -1 before the first), op bN spell (every code length its own op), align bN BIT (bN's data starts on
    that bit of a byte, 0..7: only its header changes, every code stays), literals bN,
    matches bN, constrain RULE, unconstrain, chunk ACTION...,
    image new|from-output|off, member add POS|remove N. The edit is checked by
    building; if it doesn't build, nothing changes and the error says why."""
    from .project.edit import EditError, apply
    with open(project, encoding="utf-8") as f:
        text = f.read()
    try:
        new, changes = apply(text, project, command, list(args))
    except EditError as e:
        return {"ok": False, "error": str(e)}
    if not dry_run:
        with open(project, "w", encoding="utf-8") as f:
            f.write(new)
    r = {"ok": True, "changes": changes}
    if dry_run:
        r["text"] = new
    return r


def evaluate(project_text: str) -> dict:
    """Build project text (not a file) the fast way: the bytes, what the tokens
    make, real zlib's verdict, and the assembler's problems. For trying many
    variants. stream_vs_output says where the built bytes and the output first
    differ (all equal: the stream inflates to itself)."""
    from .project import parse, quick_build
    q = quick_build(parse(project_text))
    n = min(len(q.data), len(q.output))
    first = next((i for i in range(n) if q.data[i] != q.output[i]), n)
    return {"bytes": _hex(q.data), "output": _hex(q.output), "zlib_ok": q.zlib_ok,
            "zlib_error": q.zlib_error, "problems": _problems(q.problems),
            "stream_vs_output": {"equal_prefix": first,
                                 "same": q.data == q.output}}


def explain_bytes(source: str, start: int, end: int | None = None) -> dict:
    """Which fields' bits land in file bytes start..end (inclusive): for each byte its
    value and the fields, with which of its bits (0 = least significant, the first
    DEFLATE fills) each one owns."""
    from .cli import _is_project
    from .disasm import disassemble
    from .project import build as _build, load, parse
    from .project.constraints import fields_in_file_byte
    if _is_project(source):
        b = _build(load(source))
    else:
        with open(source, "rb") as f:
            b = _build(parse(disassemble(f.read(), None, source)))
    end = start if end is None else end
    out = []
    for off in range(max(0, start), min(len(b.data), end + 1, start + 256)):
        out.append({"offset": off, "byte": b.data[off],
                    "fields": fields_in_file_byte(b, off)})
    return {"bytes": out, "file_size": len(b.data)}


def side_by_side(source: str, start: int = 0, end: int | None = None) -> dict:
    """The DEFLATE stream next to what it inflates to, one text line per byte:
    offset, stream byte, output byte, `=` or `x`, the token that made the output
    byte (and the stream byte:bit where that token starts), and the fields whose
    bits are in the stream byte. The view for quine work (stream == output); at
    most 512 lines per call, use start/end for more."""
    from .project.constraints import side_by_side as sbs
    return sbs(_build_source(source), start, end)


def tokens_at(source: str, bit: int, count: int = 40, hex: str | None = None,
              block: int = 0, until_in_step: bool = False) -> dict:
    """Decode tokens starting at any bit, with a dynamic or fixed block's tables:
    what these bits mean if a decoder starts there instead (another bit offset
    in a run of literals reads as different tokens). Over the built stream, or
    over `hex` bytes if given (bit counted from their first byte). One text line
    per token: its bits as stream byte:bit, what it is. Stops at an end-of-block,
    a bad code (the last line says which table and symbol), the end of the
    bytes, or `count` tokens. until_in_step=true (the built stream only) also
    stops where the read is back in step with the block's own read: a token
    starting where one of the block's does, or a match's distance code where
    one of its distance codes does (from there it reads what the block says);
    `in_step` says where, at which token, after how many tokens, or why not."""
    from .core.tokenbits import decode_at
    b = _build_source(source)
    info = b.readback.blocks[block]
    if info.litlen is None:
        return {"ok": False, "error": f"block {block} has no Huffman tables"}
    if until_in_step and hex:
        return {"ok": False, "error": "until_in_step compares with the block's own read "
                "in the built stream: leave out hex"}
    data = bytes.fromhex(hex) if hex else b.deflate
    starts = dstarts = None
    if until_in_step:
        syms = [s for s in b.readback.symbols if s.block == block]
        starts = {s.bit_start: f"b{block}.tok@{s.out_pos}" for s in syms}
        dstarts = {f.start: f"b{block}.tok@{s.out_pos}" for s in syms if s.kind == "match"
                   for f in s.fields if f.label == "dist code"}
    toks, why = decode_at(data, bit, info.litlen, info.dist, count,
                          stop_at=starts, stop_at_dist=dstarts)
    lines = []
    for t in toks:
        s, e = t["bits"]
        where = f"{s // 8}:{s % 8}..{e // 8}:{e % 8}"
        if t["kind"] == "literal":
            v = t["literal"]
            what = f"literal 0x{v:02x}" + (f" {chr(v)!r}" if 32 <= v < 127 else "")
        elif t["kind"] == "match":
            what = f"match {t['length']},{t['distance']}  (sym {t['sym']}, dist {t['dist_sym']})"
        elif t["kind"] == "length":
            what = (f"length {t['length']}  (sym {t['sym']}); its distance code is "
                    f"{dstarts[e]}'s, in step")
        elif t["kind"] == "error":
            alpha = "literal/length" if t["table"] == "litlen" else "distance"
            what = (f"no {alpha} code starts here" if t["symbol"] is None else
                    f"{alpha} symbol {t['symbol']}, which means nothing")
            if "length" in t:
                what += f" (after length {t['length']}, sym {t['sym']})"
        else:
            what = "end"
        lines.append(f"{where:<14} {e - s:2} bits  {what}")
    good = [t for t in toks if t["kind"] != "error"]
    r = {"tokens": "\n".join(lines), "count": len(good), "stopped": why,
         "next_bit": good[-1]["bits"][1] if good else bit}
    if until_in_step:
        r["in_step"], r["in_step_bit"] = _in_step(toks, why, bit, starts, dstarts, block)
    return r


def _in_step(toks: list, why: str, bit: int, starts: dict, dstarts: dict,
             block: int) -> tuple[str, int | None]:
    """tokens_at's until_in_step, in words."""
    n = sum(1 for t in toks if t["kind"] in ("literal", "match"))
    tok = f"{n} token{'' if n == 1 else 's'}"
    if why == "stop":
        if not toks:
            return f"in step from the start: bit {bit} is {starts[bit]}'s start", bit
        at = toks[-1]["bits"][1]
        if toks[-1]["kind"] == "length":
            return (f"back in step at bit {at} ({dstarts[at]}'s distance code) after "
                    + (f"{tok} and a length" if n else "a length"), at)
        return f"back in step at bit {at} ({starts[at]}) after {tok}", at
    after = f", after {tok}" if n else ""
    if why == "end":
        return (f"not back in step: it reads an end-of-block at bit {toks[-1]['bits'][0]} "
                f"(a false end){after}", None)
    if why in ("bad-code", "bad-symbol"):
        t = toks[-1]
        alpha = "literal/length" if t["table"] == "litlen" else "distance"
        what = (f"bits at bit {t['at']} that are no {alpha} code" if t["symbol"] is None else
                f"{alpha} symbol {t['symbol']} at bit {t['at']}, which means nothing")
        return f"not back in step: it reads {what}{after}", None
    end = toks[-1]["bits"][1] if toks else bit
    if why == "eof":
        return f"not back in step: the bits run out at bit {end}{after}", None
    return f"not back in step in {tok}: call again with bit={end} or a larger count", None


def _build_source(source: str):
    from .cli import _is_project
    from .disasm import disassemble
    from .project import build as _build, load, parse
    if _is_project(source):
        return _build(load(source))
    with open(source, "rb") as f:
        return _build(parse(disassemble(f.read(), None, source)))


TOOLS = [check, build, disasm, fields, edit, evaluate, explain_bytes, side_by_side,
         tokens_at]


def serve() -> None:
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        raise SystemExit("irriflate mcp needs the mcp package: "
                         "uv pip install -e '.[mcp]'") from None
    from . import __version__
    server = MCPServer("irriflate", instructions=INSTRUCTIONS, version=__version__)
    for fn in TOOLS:
        server.tool(name=fn.__name__)(_safe(fn))
    server.run("stdio")


def _safe(fn):
    """Errors come back as results an agent can read, not as a dead tool."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        from .fileformat import FormatError
        from .project import BuildError, ParseError
        try:
            return fn(*a, **kw)
        except (ParseError, BuildError, FormatError, OSError, ValueError) as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return wrapper


if __name__ == "__main__":
    serve()
