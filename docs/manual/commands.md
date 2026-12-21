# Commands

## The idea

```
irriflate                     ; the TUI, a new project
irriflate FILE                ; the TUI, on a project or any file
irriflate COMMAND ...         ; anything the TUI does, on the same project file
irriflate COMMAND --help      ; that command's syntax and an example
```

You can use the command line if you prefer not to use the GUI/TUI or if you're
writing a script that leverages the CLI way of doing things. Every edit in the
TUI goes through these same commands.

## Taking a file apart

```
$ irriflate disasm examples/ozymandias.gz -o ozy.irr
$ head -22 ozy.irr
# disassembled by irriflate from examples/ozymandias.gz: gzip, 446 bytes
# read-back: ok; 666 bytes out
irriflate 3
container gzip
gzip.id1 0x1f
gzip.id2 0x8b
gzip.cm 8
gzip.flg 0x08
gzip.mtime 1796385600
gzip.xfl 2
gzip.os 3
gzip.name "ozymandias.txt"

block dynamic final
  hlit 262
  hdist 19
  hclen 14
  clc 16:5 17:4 18:6 0:2 8:4 7:3 9:3 6:3 10:0 5:3 11:0 4:4 12:0 3:6 13:0 2:0 14:0 1:0 15:0
  zeros 10
  lens 5
  zeros 21
  lens 4 9 8
$ grep -m6 -A5 'literal "OZY' ozy.irr
  literal "OZYMANDIAS\nPercy Bysshe Shelley, 1818\n\nI met a t"
  literal "rav"
  match 4 25
  literal "r from an"
  match 3 3
  literal "tique land\nWho said: \"Two vas"
$ irriflate build ozy.irr -o again.gz && cmp examples/ozymandias.gz again.gz && echo same
same
$ irriflate fields ozy.irr | head -5
gzip.id1               set      0x1f                     bytes 0..0
gzip.id2               set      0x8b                     bytes 1..1
gzip.cm                set      8                        bytes 2..2
gzip.flg               set      0x08                     bytes 3..3
gzip.mtime             set      1796385600               bytes 4..7
```

gzip's own 446-byte Ozymandias, taken apart and built again: `cmp` says
`same`. Every field comes out hand-set and every token is a `literal` or
`match` line.

```
disasm --streams FILE         ; the streams inside a PDF, a zip, anything
disasm FILE --at N            ; open the one at byte N (containers page)
--dictionary FILE             ; for a zlib stream that needs a preset dictionary
```

## Building and checking

```
$ irriflate set ozy.irr trailer.crc=0
set trailer.crc 0
$ irriflate check ozy.irr | sed -n '2,3p;/problems/,$p'
read-back  ok; 666 bytes out
zlib       incorrect data check (after 441 bytes in, 666 out)
problems:
  error: line 176, trailer.crc: set to 0x00000000, but the data says 0x0386b623; gzip checks it
$ irriflate build ozy.irr -o lie.gz
error: line 176, trailer.crc: set to 0x00000000, but the data says 0x0386b623; gzip checks it
$ gzip -dc lie.gz > /dev/null
gzip: lie.gz: invalid compressed data--crc error
```

The README's preview did this to `hello.irr`; it was just a simple and quick
demo of what the tool could be used for in the context of invalid
manipulations. Here it's the CRC of the Ozymandias from above, and gzip
catches it.

## Editing

```
$ irriflate set ozy.irr gzip.os=7 --dry-run | head -2
set gzip.os 7
(dry run, nothing written)
```

```
-o FILE       ; write the edited project somewhere else
--dry-run     ; print the project it would write (gzip.os 7 is on its line 13)
--json        ; a report for scripts; check, build, fields and matrix take it too
```

```
irriflate set P.irr b0.hlit=260 b0.litlen['e']=9 gzip.os=3
irriflate set P.irr b0.tok@6='literal "X"'
irriflate release P.irr b0.header                 ; or b0.litlen['e'], b0.ops, b0.tokens, b0, gzip.os, p0
irriflate freeze P.irr b0                         ; or b0.tokens, b0.header
irriflate fill P.irr b0.litlen                    ; b0.litlen off: back to keep
irriflate kind P.irr b0 dynamic
irriflate cut P.irr 120                           ; a new block starts at output byte 120
irriflate end P.irr 562                           ; the output ends there
irriflate merge P.irr b0                          ; b0 and b1 become one block
irriflate type P.irr 5 0x41                       ; output byte 5 becomes a literal 'A'
irriflate type P.irr 5 "'A'" insert
irriflate bytes P.irr 5 ff 00 1f
irriflate delete P.irr 5
irriflate token P.irr 12 3,4
irriflate token P.irr 12 'match 258 1 sym 284'
irriflate token P.irr 12 '258,1 sym 286'
irriflate token P.irr 438 26,1 overwrite
irriflate literals P.irr b0                       ; spell b0 out as literals
irriflate matches P.irr b0                        ; let irriflate find b0's matches
irriflate op P.irr b0 set 3 zeros 138
irriflate op P.irr b0 insert 3 lens 4
irriflate op P.irr b0 delete 3
irriflate op P.irr b0 spell                       ; every length its own op
irriflate align P.irr b0 0                        ; b0's data starts on a byte boundary
irriflate bits P.irr b0.hlit+2 overwrite 0b1
irriflate bits P.irr b0.tok@6 insert 0b0101
irriflate bits P.irr b0.tok@6 delete 3
irriflate constrain P.irr deflate printable
irriflate constrain P.irr file 0..39 alnum
irriflate constrain P.irr deflate bytes 20-7e,0a
irriflate constrain P.irr deflate == output       ; each byte equals its output byte
irriflate unconstrain P.irr c0                    ; or all
irriflate chunk P.irr add tEXt '"Comment\x00hi"'
irriflate chunk P.irr move png.chunk[0] after png.idat
irriflate chunk P.irr delete png.iend
irriflate chunk P.irr split 100
irriflate image P.irr from-output                 ; or new, off
irriflate member P.irr add 120                    ; a new gzip member at output byte 120
irriflate member P.irr remove 1
irriflate container P.irr gzip                    ; or raw, zlib, png
```

```
type, bytes, delete, token   ; change only the bytes at that position; a later match
                             ;   that copied across is re-aimed or split
                             ;   (on hello: kept the rest as it was: 1 later match split)
```

```
$ irriflate check ozy.irr --json | jq -c '.problems'
[{"severity":"error","message":"set to 0x00000000, but the data says 0x0386b623; gzip checks it","where":"trailer.crc","bit":null,"line":176}]
```

## irriflate mcp

```
irriflate mcp                          ; an MCP server on stdio (the mcp extra)
.mcp.json                              ; registers it for an agent working in the repo
.claude/skills/irriflate/SKILL.md      ; teaches the agent the format, addresses, recipes
```


```
check          ; verdicts on a project or file; matrix=true adds every decoder
build          ; a project into bytes
disasm         ; a file into a project (at=N: a stream inside a bigger file)
fields         ; every field, filtered by address prefix
edit           ; any edit command, dry_run too
evaluate       ; project text in, verdicts out, no file (fast, for trying variants)
explain_bytes  ; which fields' bits are in file bytes a..b
side_by_side   ; stream byte vs output byte, a line each
tokens_at      ; decode from any bit with a block's tables
```

## quick_build

```
from irriflate.project import parse, quick_build
q = quick_build(parse(open("hello.irr").read()))
q.data, q.output, q.zlib_ok, q.zlib_error
# 36 bytes, b'hello, hello, hello world\n', False, 'incorrect data check'
```

```
quick_build                  ; the same bytes as build, the output and real zlib's
                             ;   verdict, no per-bit record: for search loops
                             ;   (0.71 ms against 1.26 for printable-paradox here,
                             ;   2.8 against 4.8 for Ozymandias)
build                        ; everything: positions, the read-back, the problems
irriflate.project.edit.apply ; any edit command, on project text
```
