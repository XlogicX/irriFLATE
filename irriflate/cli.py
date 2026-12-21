"""Command line: build, check, disasm, fields, and the editing commands."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .core.inflate import inflate
from .core.policy import PERMISSIVE, ZLIB
from .disasm import disassemble
from .fileformat import FormatError, check_trailer, unwrap
from .project import BuildError, ParseError, build, load, parse
from .project.edit import EditError, apply as apply_edit, fields as field_list
from .project.containers import shown_value
from .verdict import render_text, report
from .core.words import why

POLICIES = {"permissive": PERMISSIVE, "zlib": ZLIB}
COMMANDS = ("build", "check", "disasm", "fields", "set", "release", "freeze", "fill",
            "cut", "end", "merge", "bits", "token", "type", "bytes", "delete", "kind", "op", "align",
            "literals",
            "matches", "constrain", "unconstrain", "chunk", "image", "member", "container",
            "matrix", "mcp")


def _fail(msg: str) -> int:
    print(f"irriflate: {msg}", file=sys.stderr)
    return 1


def _is_project(path: str) -> bool:
    if path.endswith(".irr"):
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    for line in head.split(b"\n"):
        words = line.split(b"#", 1)[0].split()
        if words:
            return words == [b"irriflate", b"3"]
    return False


def _project_report(path: str, policy, **kw) -> dict:
    from .project.constraints import check as check_constraints
    from .project.containers import zdict_of
    project = load(path)
    b = build(project, policy)
    return report(source=path, kind="project", container=project.container,
                  data=b.data, deflate=b.deflate, deflate_offset=b.deflate_offset,
                  trace=b.readback,
                  zlib_input=_zlib_input(b), problems=b.problems, built=b.items,
                  constraints=check_constraints(project, b), member_cuts=b.member_cuts,
                  zdict=zdict_of(project), tail=_tail_of(b),
                  **kw), b


def _tail_of(b) -> bytes:
    from .decoders import tail_at
    at = tail_at(b)
    return b.data[at:] if at is not None else b""


def _zlib_input(b) -> bytes:
    return b.zlib_input


def _emit(r: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(r, indent=2))
    else:
        print(render_text(r))


def cmd_build(args) -> int:
    try:
        if args.json:
            r, b = _project_report(args.project, POLICIES[args.policy],
                                   with_output=args.with_output, with_hex=True)
        else:
            project = load(args.project)
            b = build(project, POLICIES[args.policy])
    except (ParseError, BuildError, OSError) as e:
        return _fail(why(e))
    if args.output:
        with open(args.output, "wb") as f:
            f.write(b.data)
    if args.json:
        if args.output:
            r["written_to"] = args.output
        _emit(r, True)
        return 0
    for p in b.problems:
        print(p, file=sys.stderr)
    if project.constraints:
        from .project.constraints import check as check_constraints, summary
        for c in check_constraints(project, b, with_fields=False):
            print(f"{c['id']} {c['constraint']}: {summary(c, label=False)}", file=sys.stderr)
    if args.hex or not args.output:
        print(b.data.hex())
    return 0


DICTIONARY_FOR_FILES = ("--dictionary is for a file; a project names its own: "
                        'file.dictionary file "PATH"')


def read_dictionary(path: str | None) -> tuple[str, bytes] | None:
    """`--dictionary FILE` (P9): (its absolute path, its bytes)."""
    if path is None:
        return None
    from .project.parse import MAX_FILE
    full = os.path.abspath(os.path.expanduser(path))
    with open(full, "rb") as f:
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise FormatError(f"{path} is over {MAX_FILE >> 20} MB: too big for a dictionary here")
    return full, data


def check_report(source: str, policy=PERMISSIVE, container: str | None = None,
                 binary: bool = False, with_output: bool = False,
                 with_hex: bool = False, dictionary: tuple[str, bytes] | None = None
                 ) -> dict:
    """The check report for a project or any file (what `check --json` prints).
    `dictionary`: (path, bytes) of a preset dictionary for a file (P9)."""
    kw = {"with_output": with_output, "with_hex": with_hex}
    if not binary and _is_project(source):
        if container:
            raise FormatError("--container is for files, not projects")
        if dictionary is not None:
            raise FormatError(DICTIONARY_FOR_FILES)
        return _project_report(source, policy, **kw)[0]
    with open(source, "rb") as f:
        data = f.read()
    if dictionary is not None:
        # Through its disassembly, which names the dictionary: building it
        # reads it (the read-back, zlib's verdict).
        from .project.containers import zdict_of
        project = parse(disassemble(data, container, source, dictionary=dictionary))
        b = build(project, policy)
        return report(source=source, kind="file", container=project.container, data=data,
                      deflate=b.deflate, deflate_offset=b.deflate_offset, trace=b.readback,
                      zlib_input=b.zlib_input, problems=b.problems,
                      member_cuts=b.member_cuts, zdict=zdict_of(project), tail=_tail_of(b),
                      **kw)
    u = unwrap(data, container)
    trace = inflate(u.deflate, policy)
    check_trailer(u, trace)
    if u.container == "gzip" and any("another gzip member" in p.message for p in u.problems):
        # Several members: read them all, through the disassembly (which
        # rebuilds the file exactly, so it reports on these bytes).
        b = build(parse(disassemble(data, "gzip", source)), policy)
        return report(source=source, kind="file", container="gzip", data=data,
                      deflate=b.deflate, deflate_offset=b.deflate_offset, trace=b.readback,
                      zlib_input=data, problems=b.problems, member_cuts=b.member_cuts,
                      tail=_tail_of(b), **kw)
    return report(source=source, kind="file", container=u.container, data=data,
                  deflate=u.deflate, deflate_offset=u.deflate_offset, trace=trace,
                  zlib_input=u.zlib_input, problems=trace.problems + u.problems, **kw)


def cmd_check(args) -> int:
    try:
        r = check_report(args.source, POLICIES[args.policy], args.container, args.binary,
                         args.with_output, args.hex, read_dictionary(args.dictionary))
    except (ParseError, BuildError, FormatError, OSError) as e:
        return _fail(why(e))
    _emit(r, args.json)
    return 0


def matrix_for(source: str, container: str | None = None, binary: bool = False,
               policy=PERMISSIVE, dictionary: tuple[str, bytes] | None = None
               ) -> tuple[str, list]:
    """(container, results) for a project or any file; `dictionary`: (path,
    bytes) of a preset dictionary for a file (P9)."""
    from . import decoders
    from .project.containers import zdict_of
    if not binary and _is_project(source):
        if dictionary is not None:
            raise FormatError(DICTIONARY_FOR_FILES)
        project = load(source)
    else:
        with open(source, "rb") as f:
            data = f.read()
        project = parse(disassemble(data, container, source, dictionary=dictionary))
    b = build(project, policy)
    kind = project.container
    img = decoders.image_reference(b.data, b.readback.output) if kind == "png" else None
    dictionary = zdict_of(project)
    return kind, decoders.run(kind, b.data, b.zlib_input, b.readback.output, img,
                              deflate=b.deflate, dictionary=dictionary,
                              stream_end=decoders.stream_end(b.readback),
                              tail_at=decoders.tail_at(b))


def render_matrix(source: str, kind: str, results: list) -> str:
    n_ok = sum(r.ok for r in results)
    lines = [f"{source}: {kind}; {n_ok} of {len(results)} decoders accept it"]
    width = max(len(r.name) for r in results) + 2
    for r in results:
        size = "-" if r.output is None else f"{len(r.output)} B"
        if r.kind == "image" and r.output is not None:
            size = f"{len(r.output) // 4} px"
        vs = r.words()
        note = f"  ({r.note})" if r.note else ""
        lines.append(f"  {r.name:<{width}}{'accepts' if r.ok else 'rejects':<9}"
                     f"{r.ended():<10}{size:>8}  {vs}{note}")
    return "\n".join(lines)


def cmd_matrix(args) -> int:
    try:
        kind, results = matrix_for(args.source, args.container, args.binary,
                                   dictionary=read_dictionary(args.dictionary))
    except (ParseError, BuildError, FormatError, OSError) as e:
        return _fail(why(e))
    if args.json:
        print(json.dumps({"source": args.source, "container": kind,
                          "decoders": [r.as_dict() for r in results]}, indent=2))
    else:
        print(render_matrix(args.source, kind, results))
    return 0


def cmd_disasm(args) -> int:
    from .fileformat import detect, find_streams, raw_reads_whole
    try:
        with open(args.file, "rb") as f:
            data = f.read()
        if args.streams:
            found = find_streams(data)
            for s in found:
                print(f"--at {s.offset}  {s.describe()}")
            if not found:
                print("no DEFLATE stream found inside (zip entries, PDF streams, zlib or gzip "
                      "streams anywhere)")
            return 0
        if args.at is None and args.container is None and data and detect(data) == "raw" \
                and not raw_reads_whole(data):
            found = find_streams(data)
            if found:
                # T11.4: a PDF or zip read as raw DEFLATE from byte 0 is noise.
                lines = "\n".join(f"  --at {s.offset}  {s.describe()}" for s in found)
                return _fail(f"{args.file} isn't a stream irriflate builds, but has "
                             f"{len(found)} inside; pick one (the bytes around it come "
                             f"along as file.head and file.tail):\n{lines}\n(--at 0 reads it "
                             "as raw DEFLATE from byte 0)")
        dictionary = read_dictionary(args.dictionary)
        text = disassemble(data, args.container, args.file, at=args.at or 0,
                           dictionary=dictionary)
        if dictionary is not None and not os.path.isabs(os.path.expanduser(args.dictionary)):
            # Written as the user gave it: from the project's folder with -o,
            # else from here (where a redirected project lands).
            given = args.dictionary if not args.output else os.path.relpath(
                dictionary[0], os.path.dirname(os.path.abspath(args.output)))
            from .disasm import quote
            text, _ = apply_edit(text, args.output or "", "set",
                                 [f"file.dictionary=file {quote(given.encode())}"])
    except (FormatError, OSError) as e:
        return _fail(why(e))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


EDIT_HELP = {
    "set": ("hand-set fields: ADDRESS=VALUE ...",
            "b0.hlit=260  b0.litlen['e']=9  gzip.os=3  b0.tok@6='literal \"X\"'"),
    "release": ("make fields derived again: ADDRESS ... (or pN: one patch, counted from 0; "
                "`patches`: all of them)",
                "b0.hlit  b0.litlen['e']  b0.litlen  b0.ops  b0.tokens  b0.header  b0  "
                "gzip.os  p0"),
    "freeze": ("hand-set what's currently derived: bN.litlen|dist|clc|ops|header|tokens, or bN",
               "b0.tokens  b0.header  b0"),
    "fill": ("fill mode: a table's derived lengths take the code space the hand-set ones "
             "leave (they stay derived); `off` switches back to keep",
             "b0.litlen   b0.clc   b0.litlen off"),
    "cut": ("split a block at an output position (where a block already starts, or at "
            "the start or end: a new empty block)", "120"),
    "end": ("end the output at POS: what's after it goes (the rest of its block, later "
            "blocks and members), that block ends there and is the last, and a "
            "file.truncate goes. On a cut-off download, at the end of what decodes "
            "(`check` says how much), it makes the file whole",
            "562"),
    "merge": ("join a block with the next one (an empty one of another type goes away)",
              "b0"),
    "bits": ("add a raw bit patch: ANCHOR[+OFFSET] overwrite|insert 0bBITS, or ... delete N. "
             "OFFSET counts bits from the field's first; BITS are in stream order, first "
             "written first (a header field's lowest bit first: btype 1 is 0b10). A "
             "problem says what a decoder makes of it",
             "b0.hlit+2 overwrite 0b1   b0.tok@6 insert 0b0101   b0.tok@6 delete 3"),
    "token": ("insert tokens before an output position: POS L,D (or match L D, end, ...) "
              "[overwrite]; with overwrite they're written over the bytes they make (one "
              "match over another making the same bytes splits it). The rest of the output "
              "stays as it was (as for type). sym and dsym pick the symbols: 258 as 284 + 31, "
              "or 286, 287 and distance 30, 31, which mean nothing, read as libdeflate reads "
              "them (258; 29: 24577 + 13 extra bits)",
              "12 3,4   12 'match 258 1 sym 284'   12 '258,1 sym 286'   12 end   "
              "438 26,1 overwrite"),
    "type": ("overwrite the output byte at POS with a literal: POS BYTE [insert] [text]; "
             "`text` puts it in text, where irriflate looks for matches. Nothing after it "
             "changes: a later match that copied across it is re-aimed (its distance moved) "
             "or split, in codes the block's table has",
             "5 0x41   5 \"'A'\" insert"),
    "bytes": ("type bytes given in hex at POS, as literals: POS HEX... [insert] [text]",
              "5 ff 00 1f   5 ff001f insert"),
    "delete": ("remove the output byte at POS; the rest of the output stays as it was "
               "(as for type)", "5"),
    "op": ("edit a block's length ops: bN set K OP (op K becomes OP), bN insert K OP (after "
           "op K; -1 before the first), bN delete K (on derived ops, set and insert anchor "
           "the new op at its length entry and the rest stay derived; an insert after the last "
           "literal/length length while a set hlit says more adds literal/length lengths, the "
           "ops hand-set), or "
           "bN spell: every code length its own op, no repeat codes (the same lengths, a longer "
           "header; the biggest also takes HCLEN 19, 7-bit code-length codes and HLIT 286 / "
           "HDIST 30: examples/worst-hello.irr)",
           "b0 set 3 zeros 138   b0 insert 3 lens 4   b0 delete 3   b0 spell"),
    "align": ("put a block's data on a bit of a byte: bN BIT, 0..7 (0: a byte boundary). Only "
              "its header changes, every code the data uses stays: hclen, two code-length "
              "symbols trading lengths, the length ops spelled out, or a distance table no "
              "match uses, the least that lands, written as hand-set lines (it says which). "
              "A dynamic block's: a fixed one's header has no choices",
              "b0 0   b1 4"),
    "literals": ("spell a block out as literals, no matches: bN", "b0"),
    "matches": ("let irriflate find a block's matches (its tokens become text): bN", "b0"),
    "kind": ("change a block's type, keeping its output: bN stored|fixed|dynamic",
             "b0 dynamic"),
    "constrain": ("add a byte constraint, reported by check and build, never enforced: "
                  "deflate|file|output [FROM..TO] printable|text|alnum|ascii|nonul, "
                  "or bytes HEXSET, or == deflate|output|file",
                  "deflate printable   file 0..39 alnum   deflate bytes 20-7e,0a   "
                  "deflate == output"),
    "chunk": ("PNG chunks: add TYPE [BYTES] [before|after ANCHOR], delete ANCHOR, "
              "move ANCHOR before|after ANCHOR, restore png.ihdr|png.iend, split OFFSET "
              "(cuts the zlib stream into another IDAT). ANCHOR is png.ihdr, png.idat, "
              "png.iend or png.chunk[N]",
              "add tEXt '\"Comment\\x00hi\"'   move png.chunk[0] after png.idat   "
              "delete png.iend   split 100"),
    "image": ("a PNG's image as pixels, its filter bytes derived: new (rows of zeros), "
              "from-output (the image the stream makes now; compression is derived after), "
              "off (back to text). Then set image.row[Y], image.pixel[X,Y], image.filter, "
              "image.filter[ROW], image.byte[N]",
              "from-output   new   off"),
    "member": ("gzip members: add POS starts a new member at that output position (its "
               "own header and trailer; gzip -d joins their outputs), remove N joins member "
               "N to the one before. Member N's fields are gzip[N].os, trailer[N].crc, ...",
               "add 120   remove 1"),
    "container": ("change the format the stream is written in: raw (bare DEFLATE), zlib, "
                  "gzip (.gz) or png. The blocks stay; the new format's header and trailer "
                  "fields start derived. Fields only the old format has are dropped (and "
                  "listed). Then `build P.irr -o FILE`",
                  "gzip   zlib   raw   png"),
    "unconstrain": ("remove byte constraints: all, an id (c0), or the rule as written",
                    "all   c0   deflate printable"),
}


def cmd_edit(args) -> int:
    try:
        with open(args.project, encoding="utf-8") as f:
            text = f.read()
        if args.command in ("cut", "end", "merge") and len(args.args) != 1:
            raise EditError(f"{args.command} takes one argument")
        if args.command == "bits" and len(args.args) != 3:
            raise EditError("bits takes ANCHOR[+OFFSET] overwrite|insert|delete BITS-or-COUNT")
        new, changes = apply_edit(text, args.project, args.command, args.args)
    except (EditError, OSError) as e:
        if args.json:
            print(json.dumps({"ok": False, "error": why(e)}))
            return 1
        return _fail(why(e))
    out = args.output or args.project
    if not args.dry_run:
        with open(out, "w", encoding="utf-8") as f:
            f.write(new)
    if args.json:
        r = {"ok": True, "project": args.project, "changes": changes}
        if args.dry_run:
            r["text"] = new
        else:
            r["written_to"] = out
        print(json.dumps(r, indent=2))
    else:
        for c in changes:
            print(c)
        if args.dry_run:
            print("(dry run, nothing written)")
            sys.stdout.write(new)
    return 0


def cmd_fields(args) -> int:
    try:
        if not args.binary and _is_project(args.source):
            p = load(args.source)
        else:
            with open(args.source, "rb") as f:
                p = parse(disassemble(f.read(), args.container, args.source))
        b = build(p)
    except (ParseError, BuildError, FormatError, OSError) as e:
        return _fail(why(e))
    rows = field_list(p, b)
    if args.json:
        print(json.dumps({"source": args.source, "fields": rows}, indent=2))
        return 0
    for r in rows:
        # Inclusive, as ranges are everywhere else in text (JSON keeps [a, b)).
        where = (f"bits {r['bits'][0]}..{r['bits'][1] - 1}" if "bits" in r else
                 f"bytes {r['bytes'][0]}..{r['bytes'][1] - 1}" if "bytes" in r else "")
        cut = ""
        if r.get("cut"):                     # T9.6: a file.truncate clips it
            have, whole = r["cut"]
            cut = "  (cut off)" if not have else f"  (cut: {have} of {whole} bytes in the file)"
        value = shown_value(r["address"], r["value"])      # a CRC in hex (H5.4)
        print(f"{r['address']:<22} {r['state']:<8} {value:<24} {where}{cut}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # `irriflate` alone, or `irriflate FILE`, opens the TUI.
    if not argv or (argv[0] not in COMMANDS and not argv[0].startswith("-")):
        if len(argv) > 1:
            return _fail(f"unknown command {argv[0]!r}")
        from .tui.app import run
        try:
            return run(argv[0] if argv else None)
        except (ParseError, BuildError, FormatError, OSError) as e:
            return _fail(why(e))
    ap = argparse.ArgumentParser(
        prog="irriflate",
        description="Hand-crafts DEFLATE, zlib, gzip and PNG streams, valid or not. "
                    "With no command (or just a file), opens the TUI.")
    ap.add_argument("--version", action="version", version=f"irriflate {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--json", action="store_true", help="print a JSON report")
        p.add_argument("--policy", choices=sorted(POLICIES), default="permissive",
                       help="read-back decoder policy (default: permissive, which "
                            "keeps going and reports everything)")
        p.add_argument("--with-output", action="store_true",
                       help="include the read-back output as hex in the JSON report")

    p = sub.add_parser("build", help="build a project into bytes")
    p.add_argument("project", help="project file")
    p.add_argument("-o", "--output", help="write the bytes here")
    p.add_argument("--hex", action="store_true",
                   help="print the bytes as hex too (the default with no -o)")
    common(p)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("check", help="verdicts on a project or a file: our read-back, "
                       "zlib, problems")
    p.add_argument("source", help="a project file, or any .gz/.zlib/.png/raw DEFLATE file")
    p.add_argument("--container", choices=("raw", "zlib", "gzip", "png"),
                   help="treat a file as this container instead of detecting it")
    p.add_argument("--binary", action="store_true",
                   help="treat the source as a file even if it looks like a project")
    p.add_argument("--hex", action="store_true", help="include the file bytes as hex")
    p.add_argument("--dictionary", metavar="FILE",
                   help="a preset dictionary for a file (zlib FDICT, or raw DEFLATE): the "
                        "read-back, zlib and the decoders that take one read it. A project "
                        'names its own: file.dictionary file "PATH"')
    common(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("matrix", help="run a project or file through every decoder on this "
                       "machine (python's zlib and gzip, gzip, pigz, busybox, 7-Zip, node, "
                       "libdeflate, bsdcat, zstd, Perl, Tcl, funzip, openssl, and for a PNG "
                       "Pillow and ImageMagick) and compare what each makes; each row says "
                       "how it ended: a command's exit code, or error for a library call "
                       "that raised")
    p.add_argument("source", help="a project, or any .gz/.zlib/.png/raw file")
    p.add_argument("--json", action="store_true")
    p.add_argument("--container", choices=("raw", "zlib", "gzip", "png"))
    p.add_argument("--binary", action="store_true",
                   help="treat the source as a file even if it looks like a project")
    p.add_argument("--dictionary", metavar="FILE",
                   help="a preset dictionary for a file: python's zlib, node, Perl and Tcl "
                        "are handed it")
    p.set_defaults(func=cmd_matrix)

    p = sub.add_parser("mcp", help="run as an MCP server on stdio (tools: check, build, "
                       "disasm, fields, edit, evaluate, explain_bytes); needs the mcp extra")
    p.set_defaults(func=lambda _a: __import__("irriflate.mcp_server",
                                              fromlist=["serve"]).serve() or 0)

    p = sub.add_parser("disasm", help="turn a file into a project that rebuilds it exactly")
    p.add_argument("file", help="a .gz/.zlib/.png/raw DEFLATE file")
    p.add_argument("-o", "--output", help="write the project here")
    p.add_argument("--container", choices=("raw", "zlib", "gzip", "png"),
                   help="treat the file as this container instead of detecting it")
    p.add_argument("--at", type=int, metavar="BYTE",
                   help="the stream starts at this byte of a file around it (a PDF, a "
                        "zip): what's before it is file.head, what's after it file.tail")
    p.add_argument("--streams", action="store_true",
                   help="list the DEFLATE streams inside the file (zip entries, PDF "
                        "streams, zlib or gzip streams anywhere) and their --at")
    p.add_argument("--dictionary", metavar="FILE",
                   help="the preset dictionary the stream reads: the project names it "
                        '(file.dictionary file "FILE") and its matches read it')
    p.set_defaults(func=cmd_disasm)

    p = sub.add_parser("fields", help="every field: address, value, derived or hand-set, "
                       "and its bits")
    p.add_argument("source", help="a project, or a file (disassembled first)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--container", choices=("raw", "zlib", "gzip", "png"))
    p.add_argument("--binary", action="store_true",
                   help="treat the source as a file even if it looks like a project")
    p.set_defaults(func=cmd_fields)

    for name, (summary, example) in EDIT_HELP.items():
        p = sub.add_parser(name, help=summary, description=f"{summary}. Example: {example}")
        p.add_argument("project", help="project file, edited in place unless -o")
        p.add_argument("args", nargs="+")
        p.add_argument("-o", "--output", help="write the edited project here instead")
        p.add_argument("--dry-run", action="store_true", help="show the result, write nothing")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=cmd_edit, command=name)

    args = ap.parse_args(argv)
    try:
        rc = args.func(args)
        sys.stdout.flush()              # a closed pipe shows up here, inside the try
        return rc
    except BrokenPipeError:
        # E4.3: `irriflate check big.irr | head` printed a traceback when head
        # stopped reading. Stop quietly, as cat does; Python's own recipe:
        # stdout to /dev/null so the flush at exit doesn't raise again.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
