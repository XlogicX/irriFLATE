# Huffman tables

## Stored, fixed, dynamic

![Huffman statistics, live while typing](shots/huffman/01-stats-live.svg)

This is ctrl+u (Huffman statistics) on a new project, where we typed `hello,
hello, hello world` with find matches on and switched the block to dynamic with
f6. Then we typed `!` while ctrl+u was still open. The line under the text says
what that one key did: `typed '!': b0 237 → 239 bits (+2) · '!' none→4 · 'r'
3→4`.

```
stored     248 bits   ; the 26 bytes as they are, behind a byte-aligned LEN and NLEN
fixed      144 bits   ; the codes RFC 1951 gives everybody, 8 or 9 bits a literal
dynamic    239 bits   ; 177 of them are the block's own tables, in its header
```

Those are the bars on the right, for the same 15 literals, 1 match and end of
block. The dynamic tables take 177 bits to get the data down from 141 bits in
fixed codes to 62, so the screen says `fixed is cheapest` and zlib would
have picked fixed.

`'l'` is the most used symbol, 3 of the 17 uses (17.6%). In the table on the
left that share is worth 2.50 bits if a code could be a fraction of a bit
(-log2 of the share), and its real code `010` is 3 bits.

## How a dynamic header is laid out

![Walk mode on a length op](shots/huffman/02-walk-op.svg)

```
BFINAL       1 bit      ; 1 on the last block
BTYPE        2 bits     ; 0 stored, 1 fixed, 2 dynamic
HLIT         5 bits     ; literal/length code lengths sent, minus 257
HDIST        5 bits     ; distance code lengths sent, minus 1
HCLEN        4 bits     ; code-length code lengths sent, minus 4
             3 bits each; the code-length code, in the order
                        ;   16 17 18 0 8 7 9 6 10 5 11 4 12 3 13 2 14 1 15
ops                     ; every literal/length length, then every distance length,
                        ;   in that code; a run can cross from one table into the other
```

```
0-15         ; one code length
16           ; the previous length 3-6 more times (2 extra bits)
17           ; 3-10 zeros (3 extra bits)
18           ; 11-138 zeros (7 extra bits)
```

Ozymandias's HCLEN is 14, so it sends the first 14 in that order, up to the
one for length 3, and leaves off the ones for 13, 2, 14, 1 and 15, since none
of its codes are that long or that short.

The screenshot is walk mode (f8) on Ozymandias's third op, field 22 of 113 at bits 69..81:
`zeros18 21`, sent as `1111110101000`. That's symbol 18's code `111111` and
then 7 extra bits that say 10 (11 + 10 = 21), so litlen 11 through 31 get no
code at all.

The biggest header zlib will take is 2,286 bits. Put a 15-bit end-of-block
after it and you get a 2,301-bit, 288-byte block that decodes to nothing (the
Long Nothing in the [gallery](gallery.md)).

## The table editor (f7)

![The literal/length table](shots/huffman/03-tables.svg)

f7 opens the tables, one tab each: literal/length, distance, the code-length
code and the length ops. The screenshot is Ozymandias's literal/length table,
which says `complete: 56 codes use exactly all of the code space`, with codes
from 3 to 9 bits. Each row is one symbol. The newline (`10 0x0a`) is used 12
times and has the 5-bit code `01100`, so it costs 60 bits in all, and it's
`derived` because irriflate picked that length (`set` and `pinned` are the
other two).

The strip along the top is the code space, all 0s on the left to all 1s on
the right. The space character's 4-bit code gets 1/16 of it and `!` with 9
bits gets 1/512, and in this table all 56 add up to exactly 1. zlib wants
that, apart from two odd cases further down. Codes that no token uses still
count, and that's where a covert table hides its bits: a symbol can have a
code and a count of 0. `a` lists those too.

```
0-15, enter   ; set the symbol's length
?, enter      ; give it a code, and let fill pick the length
c             ; pin the symbol's exact code
+             ; add symbols: 'A'..'Z' 6, or 'A'..'Z' ?
r / R         ; release one / all (derived again)
f             ; fill or keep
z             ; freeze
a             ; show every symbol, unused ones too
tab           ; the next table
```

## Keep, fill and freeze

The editor's top line says which mode a table is in. Keep is the default:
the derived lengths are the best ones for their counts, whatever you did to
the hand-set ones, so one length set by hand can leave the table incomplete or
oversubscribed. Fill makes the derived lengths take whatever code space the
hand-set ones left over. They're still derived, so they keep moving as you
edit.

Here's the example from [project files](projects.md) with its `fill` line
taken out. `'e'` is hand-set to 9 bits and the rest is derived as if `'e'`
wasn't there, which leaves the table at 449/512 and zlib won't read it. After
`fill`, the 9 derived codes take the 511/512 that `'e'` leaves, 8 lengths
change, and zlib gets all 27 bytes out.

```
$ irriflate check keep.irr | tail -2
problems:
  error: b0.litlen, bit 173: literal/length table is incomplete (449/512 of the code space): zlib, gzip, busybox, libdeflate, funzip stop here; 7-Zip reads it
$ irriflate fill keep.irr b0.litlen
b0.litlen is in fill mode: its 9 derived codes (1 to 9 bits) take the 511/512 of the code space the hand-set ones leave (8 lengths changed)
$ irriflate check keep.irr | sed -n 3p
zlib       ok; 27 bytes out
```

Freeze writes what's derived as hand-set, the tokens first and then the
header. After that the table can't change when you add tokens, which is how a
covert table stays the way you made it.

## Exact codes

![Codes pinned in the table editor](shots/huffman/04-pins.svg)

c in the table editor, or a line like `litlen 'o' 0b0` in the project, pins
the exact bits of a symbol's code, and the rest of the table gets solved
around the pins. The screenshot is `examples/codebook.irr`: `'o'` is
pinned to the 1-bit code `0`, `'l'` to `100`, `'e'` to `1101`, and 78 codes
that no token uses (`'0'` to `'4'` at 14 bits, and so on) fill out the space,
`complete: 90 codes`. It's two gzip members that share their data bytes, each
with its own table, so the same bits spell two messages:
`gzip -dc examples/codebook.gz` prints `Hello, world!` and then
`Goodbye, moon.` (experiment 1b, which pinning was built for).

```
litlen 'o' 0b0              ; pin 'o' to the 1-bit code 0
set b0.litlen[0..285]=?     ; with every used symbol pinned or set, the ? ones
                            ;   are spares: the fewest get codes, just enough
                            ;   to complete the table
```

If the pins can't all be met, the problem says why. Pinning `'l'` to
`01` in codebook gets `can't pin litlen codes: pins clash: canonical order
puts symbol 111 (1 bit) before symbol 108 (2 bits), so 108's code must come
after 111's`.

## Length ops

![The length ops tab](shots/huffman/05-ops.svg)

The ops tab lists every op with what it writes, which entries, and its code
and extra bits. Ozymandias has 94 of them, and the screen says they `write 262
literal/length lengths, then 19 distance lengths`. The first one is `zeros
10` for litlen 0 to 9, coded `1110 + 7 in 3 bits` (17 means 3 zeros plus the
extra bits, 3 + 7 = 10), and the second, `lens 5`, is the newline's length.

If you edit one op it gets anchored at its entry (`@98 zeros 138` in the
project) and the ops around it stay derived. s spells every length out as its
own op with no repeat codes, the same lengths in a longer header. From the
command line that's `irriflate op FILE b0 spell`; on Ozymandias it goes from
94 ops to 281 and the block from 3,315 bits to 3,455. `op b0 set|insert|delete
K OP` edits one op.

## Tables that don't add up

![An oversubscribed code-length code](shots/huffman/06-overfull.svg)

A table can be complete (the codes fill the space), incomplete (space left
over, bits a decoder could read that mean nothing) or oversubscribed (more
codes than fit, so some of them collide). zlib only takes complete ones, with
two exceptions that experiment 5a found by trying every case: a table with no
codes at all, and a table whose only code is 1 bit long.

The screenshot is `examples/clc-oversubscribed.irr`, where every code-length
symbol got 2 bits. Only 4 two-bit codes fit, so the screen says `the codes
need 18/4 of the code space` and marks the ones that collide with ⚠. zlib
gives up with `invalid code lengths set` after 8 bytes, before writing
anything.

The other readers differ (experiment 5a again). Nobody decodes an
oversubscribed table. 7-Zip reads every incomplete one, funzip reads
incomplete distance codes, and libdeflate reads the empty half of a lone 1-bit
code as that code. More in [breaking it](breaking.md).

## Lining the data up on a bit

ctrl+k "align" (`align` on the command line) moves where a dynamic block's
data starts inside its byte. It only touches the header, so every code the
data uses stays the same:

```
$ irriflate disasm examples/manpage.gz -o manpage.irr
$ irriflate align manpage.irr b0 0
b0's data already starts at bit 456, a byte boundary: nothing to change
$ irriflate align manpage.irr b0 4
b0's data: bit 456→468, bit 4 of a byte: hclen 14→18 (4 more zero lengths sent); 12 header bits more
```

The man page's data already starts on a byte boundary at bit 456, so bit 0
has nothing to do. For bit 4 it sends HCLEN 18 instead of 14, four more
code-length lengths that are all zero, and the data moves to bit 468 for 12
more header bits. The other ways it can find bits are two code-length symbols
trading lengths, spelling ops out, or a distance table that no match uses. A
fixed block's header has no choices to make and a stored block's data is
always on a byte boundary, so align says that and stops. Experiments 1b and 1c
are why it exists: two readings there had to share data bytes.
