---
name: irriflate
description: Craft, inspect and tamper with DEFLATE, zlib, gzip and PNG streams with irriflate (this repo): the .irr project format, field addresses, the CLI and MCP tools, byte constraints, the decoder matrix, and quick_build search loops. Use whenever building, disassembling, editing, explaining or searching over compressed streams with irriflate, or when driving its CLI, MCP server or Python API.
---

# irriflate for agents

irriflate builds compressed streams from a text project file (`.irr`) in which
every field is **derived** (the way zlib would) unless the project **hand-sets**
it. Anything can be hand-set to anything, lies included. It never refuses to
build something invalid: it reports problems, each with a field address.

Two rules to keep:
- Edit projects with irriflate's own edit commands (CLI, MCP `edit`, or
  `irriflate.project.edit.apply`), not by regenerating the file: they change
  only the lines they touch and check the result builds.
- Hand-setting a descriptor (HLIT, a CRC, a length) changes only its own bits.
  It's a lie and is reported as one; that's often the point.

Deeper docs: the manual in `docs/manual/` (`projects.md` has every statement,
`commands.md` every command); `examples/` has the files it uses.

## Running it

```
.venv/bin/irriflate check FILE_OR_PROJECT [--json] [--with-output]
.venv/bin/irriflate build P.irr -o out.gz [--json]
.venv/bin/irriflate disasm FILE -o P.irr        # project that rebuilds FILE byte for byte
.venv/bin/irriflate disasm --streams FILE       # a PDF / zip / any file: its streams and --at
.venv/bin/irriflate disasm FILE --at N -o P.irr # the stream at byte N, the rest as file.head/tail
.venv/bin/irriflate fields SOURCE [--json]      # every field: address, value, set/derived, bits
.venv/bin/irriflate matrix SOURCE [--json]      # every decoder on this machine, compared
.venv/bin/irriflate COMMAND P.irr ARGS...       # edits, in place; --dry-run, --json
```

Edit commands: `set ADDR=VALUE...`, `release ADDR...`, `freeze`, `fill`, `cut POS` (at a
block edge, or the start or end, a new empty block of that type), `end POS` (the output
ends there: what's after goes, that block is the last, a `file.truncate` goes; at the
end of what a cut-off download decodes, the file made whole), `merge bN` (an
empty block of another type merges away), `bits ANCHOR[+N] overwrite|insert 0bBITS` / `delete N`
(a patch: N counts bits from the field's first, BITS in stream order, a header
field's lowest bit first, so btype 1 is `0b10`; `release p0` removes one, `release
patches` all), `token POS TOKEN [overwrite]` (`3,4`, `258,1 sym 284`, `258,1 sym 286` or a token
statement; inserted, or with `overwrite` written over the bytes it makes: one match
over another that makes the same bytes splits it),
`type POS BYTE`, `bytes POS HEX...`, `delete POS` (these and `token` change only
the bytes at POS: a later hand-written match that copied across the edit is
re-aimed, its distance moved by the bytes added or removed, or split, in codes
the block's table has, so the rest of the output stays as it was), `kind bN TYPE`,
`op bN set|insert|delete K OP` (insert: after op K, -1 before the first), `op bN spell` (every code length its own op, no
repeat codes: the same lengths, a longer header; the biggest header, 2,286 bits, also takes
HCLEN 19, a code-length code giving every value 7 bits, and zero ops up to HLIT 286 / HDIST
30; once the ops are hand-set, `set bN.litlen[S]=L`
writes L into the op that sends S), `align bN BIT` (bN's data starts on that bit of
a byte, 0..7, 0 a byte boundary: only its header changes, every code the data uses
stays: hclen, two code-length symbols trading lengths, the length ops spelled
out, or a distance table no match uses, the least that lands, each built and
checked; it says what, "b0's data: bit 572→576, a byte boundary: ..."; a fixed
block's header has no choices, a stored block's data is on a byte boundary
already), `literals bN`, `matches bN`, `constrain RULE`,
`unconstrain`, `chunk ...`, `image new|from-output|off`, `member add POS|remove N` (at a
member's start, 0 or the end: a new empty member, `03 00`),
`container raw|zlib|gzip|png` (change the format; the old format's fields go).
`irriflate COMMAND --help` has each one's syntax and an example.

MCP (`.mcp.json` registers `irriflate mcp`): tools `check` (matrix=true adds the
decoder matrix), `build`, `disasm`, `fields` (prefix filter), `edit` (any command
above, dry_run), `evaluate` (project *text*, fast, no file), `explain_bytes`
(which fields' bits are in file bytes a..b), `side_by_side` (a text line per
byte: stream byte, output byte, `=`/`x`, the token that made the output byte,
the fields in the stream byte), `tokens_at` (decode
tokens from any bit with a block's tables, over the stream or given hex: what
the same bytes mean read from another bit offset; `until_in_step=true` stops
where that read is back in step with the block's own and says where: "back in
step at bit 487 (b0.tok@5) after 5 tokens", or why it never is).

## The project format

```
irriflate 3
container gzip                  # raw | zlib | gzip | png
gzip.name "a.txt"               # container fields by address; unset = derived

block dynamic final             # stored | fixed | dynamic | reserved
  text "hello hello hello"      # plaintext: tokens derived by LZ77
  literal "ab"                  # hand-written tokens, exactly as given
  match 258 1 sym 284           # length distance [sym S] [dsym S]: force the symbols
  match 258 1 sym 286           # a symbol with no meaning: 286/287 as 258, dsym 30/31 as 29
  end                           # end-of-block (derived after text if absent)
  code 0b0110                   # a token as raw code bits
  bits 0b101                    # raw bits, no meaning
  hlit 270                      # header counts (hlit 257..288, hdist 1..32, hclen 4..19)
  litlen 'e' 9                  # a code length; 'A'..'Z' 6 a range, 48,50,'H' 6 a list
  litlen 'Q' ?                  # give it a code; fill picks the length
  fill litlen                   # derived lengths fill the space hand-set ones leave
  dist 3 5                      # a distance code length
  clc 18:2                      # a code-length code length
  @98 zeros 138                 # a length op anchored at entry 98, the rest derived
  btype 1                       # a header bit lie: says fixed (`final` above is bfinal 1)
block stored
  data hex 00ff00               # stored data; len / nlen / pad can be hand-set
patch b0.hlit+2 overwrite 0b1   # raw bit edit after everything is built (p0)
# also: litlen 'e' 0b111010 pins an exact code, the rest of the table is solved around it
# (one statement per line, one value per symbol)
file.truncate 40                # the file ends after 40 bytes (a cut download)
file.dictionary "abc"           # preset dictionary: what's before the start for matches
                                # (zlib: FDICT + DICTID derived; check/matrix pass it on;
                                # `text` matches into it, raw and zlib, as zlib's deflate)
file.dictionary file "/usr/share/common-licenses/BSD"   # its bytes from a file (P9)
constrain deflate printable     # a byte rule: reported, never enforced
```

Byte lists mix `"text"` (Python escapes, `\xNN`), numbers, `'c'` and `hex 00ff`;
any of them `*N` repeats it (`hex 00*31329`, `0*16`, `"ab"*3`).
gzip: `member` starts a new member; its fields are `gzip[1].os`, `trailer[1].crc`.
`gzip[1].before hex 00*8` puts bytes between member 0's trailer and member 1's header
(zero padding: python's gzip module reads past it, no other reader here does).
session (`container session`, P11): a sequence of messages that share one LZ77
window (WebSocket permessage-deflate with context takeover, ssh). Write `message`
(not `block`), each one block (default fixed; `message dynamic|stored`) plus a derived
sync flush (an empty stored block ending `00 00 ff ff`). A later message's `text`
matches into the earlier messages' output -- the window is what was decoded before,
no preset dictionary. The last block is final, so the whole conversation is one
complete stream (`matrix`: 12 of 12); the tape draws a later match reaching into an
earlier message. `examples/session.irr` is three WebSocket messages this way.
Its blocks alternate: message k is `b2k`, its derived sync flush `b2k+1`, which has no
line to set (edits on it are refused; a `bits` patch changes its bits). In a session
`cut POS` splits a message in two and `merge bN` joins message N//2 to the next.
A length an anchored op makes over the derived one shows as `from op @N` in `fields`.
Setting a name / comment / extra / hcrc a member lacks releases a `gzip.flg` that was
hand-set to just the fields there were (disassembly's), so the new one gets its bit.
PNG: `chunk tEXt "k\x00v"`, an indented `stream FILE` under a `chunk` appends
another project's zlib stream to it (P8: `chunk fdAT hex 00000001` then `  stream a.irr`
puts a.irr's picture in an APNG frame, no pasted bytes; also zTXt, iCCP, a `chunk IDAT`),
`ihdr` / `idat` / `iend` placement (`iend omit`),
`png.idat.split 100 200` or `png.idat.size 8192`, and an `image` group of pixel
rows whose filter bytes are derived (`row ff0000 00ff00`, `filter paeth`,
`filter 3 up`, `byte 17 0x41`), taken by `image` in a block (`image N` takes N
bytes; `cut` / `end` inside one write `image N` lines, `merge` joins them).
Disassembly leaves chunk lengths and CRCs that are right derived; a length
that lies is read as written (the chunk runs to where its CRC fits) and kept as
`png.idat.length 1`. Chunk rules
are problems, each saying what libpng (via ImageMagick) and Pillow do: IHDR first
and once, IDATs together, PLTE before the IDATs of a palette image, no index past
it, tRNS that fits, IEND, chunk types readers accept. Also: APNG's fcTL and
fdAT before the IDATs (Pillow takes an fdAT there as the image, libpng skips both,
Rust's png crate in Chrome and GdkPixbuf refuses: examples/names.png draws
two pictures), a zlib window (CINFO) smaller than a distance (libpng reads a row at
a time with the header's window and stops), a hand-set Adler-32 after the image's
last byte (Pillow never reads it, libpng warns), a chunk between IDATs after the
whole stream (odd, not an error), an ancillary chunk's CRC (libpng warns and skips).

Preset dictionaries: only zlib's own inflate handed the same bytes
reads a stream with FDICT (python's zlib, node, Perl's Compress::Raw::Zlib, Tcl's
`zlib stream -dictionary`: the matrix hands it to all four); pigz and libdeflate refuse
the header, the rest say "need dictionary". A file's dictionary: `check`, `matrix`,
`disasm` take `--dictionary FILE` (MCP `check` and `disasm`: `dictionary`). Every zlib checks the DICTID against all of the dictionary it is handed,
and uses one only when FDICT asks. The reach is the dictionary's first byte or 32,768
back; node sizes its window from CINFO, so a small CINFO cuts the dictionary
(an `odd` says so). examples/copyright.zz: 28 bytes of matches, 48 bytes out.

## Field addresses

`b0.bfinal b0.btype b0.hlit b0.hdist b0.hclen`, `b0.clc[18]`, `b0.ops[3]` (an op),
`b0.litlen[97]` / `b0.litlen['a']`, `b0.dist[4]`, `b0.tok@26` (the token at
output position 26), `b0.data[i]`, `b0.len b0.nlen b0.pad`; groups for
release/freeze/fill: `b0.litlen b0.dist b0.clc b0.ops b0.header b0.tokens b0`.
Containers: `gzip.*`, `zlib.cmf zlib.flg zlib.dictid`, `trailer.crc trailer.isize
trailer.adler`, `png.ihdr.width ...`, `png.idat[1].crc`, `png.chunk[0].data`,
`file.head file.tail file.truncate file.dictionary`, `image.pixel[x,y] image.row[y] image.filter[3]
image.byte[17]`, constraints `c0`, patches `p0` (the first `patch` line).

## Recipes

Inspect a file: `disasm` it (every field comes out hand-set, so it rebuilds
exactly, except a CRC-32, ISIZE, Adler-32 or stored LEN / NLEN the file has right:
derived, so edits keep it right; a wrong one is written, hand-set). A stream inside
a PDF or zip: `disasm --streams` lists them, `disasm --at N` (MCP `disasm(at=N)`)
opens one with the rest of the file as `file.head` / `file.tail`, so `build` writes
the whole file back; a note says when the PDF's /Length or the zip's CRC-32 and
sizes no longer fit (irriflate doesn't keep them). `check --json` (problems carry
`where` addresses and `bit` positions), `explain_bytes` / `fields` for what a
byte is made of.

Edit a real file: `type` / `delete` / `token` in the middle keep the rest of the
output and the file's own table (hand-set length ops): re-aimed matches use only
lengths and distances that table codes, `text` typed there gets matches it can
code; a match whose bytes the table can't keep (a literal it has no code for) is
left as it was, copying what's there now, and the message says where. A byte you
type that the table has no code for is an error ("... release them: f3
b0.header"). `freeze bN` writes what's derived as hand-set without changing
bytes (tokens first, then the header), so later tokens can't grow the table (a
covert table stays as crafted); `bN.header` or a table alone can change the
parse of a block's text (it says "the bytes changed"); a table with a `?` is always filled, and `fill`
on or off says so. Re-derive the header: `release b0.header` (zlib's derivation; for a
zlib-made stream the bytes don't change), `release b0` (header, and the tokens
back to `text`).

Tell a lie: `set b0.hlit=288`, `set trailer.crc=0`, `op b0 set 3 zeros 138`
(anchors that one op), `bits b0.btype overwrite 0b11`. Then `check` says what a
decoder makes of it, and `matrix` which decoders accept it. A patch's own problem
(where `p0`) says what a decoder reads at it, where it's back in step and how far
the output moved ("... and is back in step at bit 487 (b0.tok@5): from there it
makes what you built, 1 byte later"); the fields it touches keep their names.
A patch moves with its field when other edits shift the output or renumber
blocks (a merge that takes its block's header away removes it, and says so). In a
multi-member gzip a patch stays in its member (the members after it keep
their bytes). A set hlit/hdist that
doesn't match what the length ops send is an `odd` problem saying what a decoder
reads instead; a set field's row in `fields` has `derived`, what it would be.

Decoder differentials: `matrix` runs every reader this machine has (P5): python's
zlib and gzip module, gzip, pigz, busybox, 7-Zip, node, libdeflate, bsdcat
(libarchive), zstd, Perl's IO::Uncompress, Tcl's zlib, funzip (.gz), openssl (zlib),
each kept only if it reads a plain stream here; the gzip-only ones get a raw or
zlib stream's DEFLATE in a plain member ("as .gz"). Each row says how it ended:
`exit` (JSON) is a command's exit code, null for a library call (`ended()`: "exit 2",
or "error" when the call raised), `killed` "timed out" / "cut off" / a signal. A
reader that made member 0's output only says "it stopped after one gzip member"
(Perl, Tcl, funzip always), or after N members ("it stopped after 2 gzip members":
pigz and bsdcat at a member with a reserved FLG bit); one that copied its input
through says so (bsdcat on a reserved FLG bit); one that read on into `file.tail`
says what it read there ("8 zero bytes, then 1 gzip member": python's gzip module
skips zeros after a member and reads on, every other reader stops at them). `check`
has a `tail` line for a gzip `file.tail` saying what it holds. For a PNG, Pillow and ImageMagick too: each row gives the
picture's size, and a difference in pixels, the first one and both colours; a
16-bit image within 1 a channel is the same, rounding. Pillow clips 16-bit grey samples to 255 where libpng
scales them, so a 16-bit grey PNG with a 0x00ff background draws differently in
each, both accepting it (tests/fixtures/10-schrodinger.png). Known splits: a distance before the start
(busybox accepts, copying zeros), trailing bytes, reserved FLG bits, tables that don't add up
(docs/manual/images/tables-atlas.png: nobody decodes an oversubscribed table; 7-Zip reads every
incomplete one, the code-length code too, and stops at a code in the free space; funzip reads incomplete
distance codes; libdeflate reads a lone 1-bit code's free half as that code where zlib stops,
examples/lone-code.gz; zlib takes no code-length codes at all and reads every length as 0 from one bit;
`check` says all this in the problem, at the table's address `b1.litlen` / `b1.dist` / `b1.clc`: P14),
forbidden headers (docs/manual/images/header-atlas.png: BTYPE 11 nobody; HLIT 287-288 7-Zip, libdeflate,
funzip; HDIST 31-32 libdeflate, funzip; a repeat (16) as the first length gzip, busybox, funzip, as a 0;
a run across from the literal/length into the distance lengths everyone (the RFC allows it), a run past the
last length nobody; a complete table with no end-of-block: all but zlib read on until the bits run out,
gzip and 7-Zip printing the gzip trailer decoded as text. To send HLIT 287 for real: `set b1.hlit=287`, then
`op b1 insert K lens 0*26` after the op that writes the last literal/length length, as the problem says),
forbidden data (docs/manual/images/data-atlas.png: literal/length 286-287 7-Zip as length 3,
libdeflate as 258, the rest stop; distance 30-31 libdeflate as 29 (24577 + 13 extra bits), the rest stop,
examples/sym286.gz reads three ways; length 258 as `match 258 D sym 284` everyone; a stored NLEN that
isn't ~LEN nobody; set padding bits before LEN or after the final block everyone ignores; a stored LEN past
the input: libdeflate refuses it first, the rest copy what's there, a gzip trailer included; a byte after
the final block moves the trailer: bsdcat and Perl's IO::Uncompress check no trailer and exit 0. Send 286
as `match 258 D sym 286` and distance 30 as `match L 24577..32768 dsym 30` (P15: their codes come from the
block's own table, fixed or dynamic, a dynamic one's derived table coding them; the permissive read-back
reads them as libdeflate does, so the derived gzip trailer is libdeflate's reading and libdeflate-gunzip
exits 0; the zlib preset stops; 7-Zip's length 3 is said in the problem); raw `code 0b11000110` (RFC
1951's fixed codes: 280-287 are 11000000-11000111) and `bits` read the same way. Padding after a final
block is a patch, `bits b1.tok@POS+7 overwrite 0b1111`: `token` puts raw bits before a block's
end-of-block, never after it. libdeflate's gzip call checks the trailer first: where irriflate's derived
trailer is another reading (a distance before the start, copied as zeros), read the DEFLATE alone),
and on a
multi-member .gz the python zlib row: one inflate, as `zlib.decompress(data, 31)`,
reads member 0 only (its note says how many follow unread, and what follows that
isn't a member zlib can read). A reserved FLG bit in member 0 gives four outputs
(busybox and python's gzip module A+B, bsdcat the file's own bytes, Chrome over
HTTP member 0, the rest an error); examples/stairs.gz is one gzip that five readers
read five ways. On a file cut by
`file.truncate`, `fields` gives each clipped field's whole value with `"cut": [have,
whole]`, and `check` says where the input ran out (header, stream, trailer).

Exact codes: `litlen 'e' 0b111010` pins one (one symbol a line), and the table's
derived lengths are solved around every pin. When every symbol the data uses is
pinned or hand-set, `?` symbols are spares: the fewest get codes, the rest none,
so `set b0.litlen[0..285]=?` (a range keeps the pinned codes in it) means "fill
the rest around my pins", in milliseconds (1b's tables: 12 pins, 274 spares, 78
codes). If the pins can't be met the problem names the gap ("the code space
between symbol 101's code and symbol 110's code needs a 3-bit code for a symbol
numbered 102..109, and no ? symbol is there"); a table with a used symbol left
derived still gives every `?` a code (the exact solver, slow on big tables).

Byte constraints: `constrain deflate printable` (or `alnum`, `bytes 20-7e,0a`,
`file 0..39 ...`, `output ...`, `deflate == output`); `check --json` lists every
bad byte with the fields whose bits land in it (bit ranges within the byte).

## Search loops in Python

`quick_build(project)` is the fast path: the same bytes as `build`, the output
the tokens intend, real zlib's verdict, no per-bit record (about 0.5 ms for a
300-byte stream). Use `build` when you need positions, the read-back or problems
from irriflate's own decoder.

```python
from irriflate.project import parse, quick_build, build
from irriflate.project.edit import apply, EditError

text = open("q.irr").read()
q = quick_build(parse(text))
q.data, q.output, q.zlib_ok, q.zlib_error          # bytes, intended output, verdict

# change it through the edit layer (keeps the text a normal project)
new, changes = apply(text, "q.irr", "set", ["b0.litlen['e']=7"])

```

Token bits without the assembler: `irriflate.core.tokenbits.token_bits(
("match", 40, 96), litlen, dist)` (the bits, stream order) and `decode_at(data,
bit, litlen, dist)` (tokens from any bit); tables are
`build(...).readback.blocks[0].litlen` / `.dist`. For sweeps over start bits:
`decode_at(data, bit, litlen, dist, max_tokens=None, stop_at=starts,
stop_at_dist=dstarts)` reads until it is in step with the block's own read
(why 'stop'; `starts` the block's `s.bit_start`s, `dstarts` its matches'
`f.start` where `f.label == "dist code"`); a match carries `parts` (length,
distance bits); a failure ends in an `error` token (table, symbol, `at`);
`end_bit` cuts at that bit. Both readings side by side, the window included:
`irriflate.project.shifted.read_shifted(b, sym, n)` (a read-back symbol, n bits
after its first; `.own_text`, `.other_text`, `.meet`, `.outcome` in words); the
TUI draws it (ctrl+k "read from another bit": the bits, each reading's tokens
over them, ← → move the start; nothing changes). A block's first data bit:
`irriflate.project.edit.data_start(b, bi)`.

For fully positional detail on a candidate: `b = build(parse(text))`, then
`irriflate.project.constraints.fields_in_file_byte(b, offset)`, `b.items`
(every written field with its bit span), `b.readback` (the decoder's trace).

## Gotchas

- Bits go in least significant first; Huffman codes most significant bit first.
  An 8-bit code read from a byte boundary shows up bit-reversed in the byte.
- Raw DEFLATE: `container raw`. The first byte of a dynamic final block is
  `0x05 | (HLIT-257) << 3`.
- A project needs at least one block. A dynamic block's derived header is
  zlib's for its tokens; hand-set lengths replace their own entries only.
- `end` is derived only after `text`: `block fixed final` alone is 3 bits, and
  hand-written literals with no `end` get none either (check notes "b0 has no
  end-of-block"). An empty block is `block fixed` / `end`. An edit that takes
  a block's last `text` away (`type`, `bytes`, `delete`, `token ... overwrite`
  over `text "h"`) writes `end` where the derived one was (E4.9).
- `type` on the tape makes a literal; `text` lets LZ77 pick matches (`type POS
  BYTE text` inside a hand-written literal splits it around a `text` run).
- Editing a literal raw in the project text (f9) is the one way to change what
  later matches copy: they keep their distances, so their bytes follow.
- Edits refuse only what can't be written down (a bad address, a value that
  doesn't fit its field on the wire), never invalidity.
