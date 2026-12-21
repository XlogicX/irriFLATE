# Breaking it on purpose

## Nothing is refused

![An oversubscribed table and its problems](shots/breaking/01-problems.svg)

```
$ irriflate build examples/clc-oversubscribed.irr -o clc.raw
error: b0.clc, bit 71: code-length code table is oversubscribed (18/4 of the code space): every reader stops here (zlib, gzip, busybox, 7-Zip, libdeflate, funzip); irriflate's permissive read lets the first code win
error: bit 103: ran out of bits before the last block ended
$ echo $?
0
```

That's the old README's "code lengths code is oversubscribed" stream, made
again as `examples/clc-oversubscribed.irr`. Read the first line: the field is
`b0.clc`, it's at bit 71, and the six readers that stop there are named. The
file got written anyway and the exit code is 0.

```
error        ; at least one decoder stops here
odd          ; it decodes, but no encoder would write it
note         ; for your information
tab          ; in the TUI: the next problem, in full in the right pane
             ;   (the screenshot); the count is in the status line
```

The only edits irriflate refuses are the ones it can't write down at all, like
an address that doesn't exist (`there's no block 9 (blocks are b0..b0)`) or a
value too big for its bits (`hlit 300 doesn't fit: it holds 257..288`).

## Lies

A field that describes something else (HLIT, a CRC, ISIZE, a stored block's
LEN and NLEN) can be hand-set like any other. The README has a wrong gzip
CRC: gzip prints the text and then fails, and bsdcat and Perl's
IO::Uncompress never check it.

Here HLIT is set to 270 in a copy of `examples/ozymandias.irr`. Only its 5
bits change, from `10100` to `10110`, and the length ops still send 262, so
the decoder reads 8 more lengths out of the bits that come after them and
every table is wrong from there on. The first problem says how to make it
true if that's what you wanted:

```
$ irriflate set ozymandias.irr b0.hlit=270
set b0.hlit 270
$ irriflate check ozymandias.irr
ozymandias.irr: gzip, 448 bytes (deflate 95 bytes at offset 25)
read-back  bad-code: 1111 is in the free space of b0's incomplete distance table: 7-Zip and funzip stop here (the other readers refused the table); 119 bytes out
zlib       invalid bit length repeat (after 75 bytes in, 0 out)
output     bl:h\x00\x00\x00\x00\x00\x00sNldf:h\x00\x00\x00\x00\x00\x00sNldfN e e ee ON e e ee ON esNldf:h\x00\x00\x00\x00\x00\x00…
block 0  dynamic final  bits 0..753  out 0..118  [bad-code]
  hlit 270 hdist 19 hclen 14  codelen 64/64 complete  litlen 552/512 oversubscribed  dist 59/64 incomplete
diverges at bit 398: same bits, different meaning
  built  b0.tok@0: literal 'O' (bits 398..404)
  read   b0.ops[94]: zeros17 9 (bits 398..404)
problems:
  odd: line 7, b0.hlit, bit 3: the header says 270 + 19 = 289 code lengths, the length ops send 262 + 19 = 281: a decoder reads 8 more from the bits after them (to really send 270, give litlen 269 a length, or send 8 zero lengths after litlen 261: insert `lens 0*8` after op 77, the op that writes it)
  error: b0.ops[94], bit 398: length run of 9 at entry 281 runs past the 289 entries: every reader here stops at it
  error: b0.litlen, bit 405: literal/length table is oversubscribed (552/512 of the code space): every reader stops here (zlib, gzip, busybox, 7-Zip, libdeflate, funzip); irriflate's permissive read lets the first code win
  error: b0.dist, bit 405: distance table is incomplete (59/64 of the code space): zlib, gzip, busybox, libdeflate stop here; 7-Zip and funzip read it
  error: bit 430: distance 14 reaches 10 bytes before the start of the data; copied as zeros
  error: b0.dist, bit 754: 1111 is in the free space of b0's incomplete distance table: 7-Zip and funzip stop here (the other readers refused the table)
```

The first literal, the `O` at bit 398, now gets read as a run of 9 zero
lengths, and the 666-byte poem comes out as 119 bytes of junk.

## Flipping, inserting, deleting bits

![One bit flipped in a man page](shots/breaking/02-patch.svg)

```
$ irriflate disasm examples/manpage.gz -o man.irr
$ irriflate bits man.irr b0.tok@0 overwrite 0b0
added p0: b0.tok@0 overwrite 0b0: a decoder reads literal ' ' at bit 456 where you built literal '.', then 5 more codes you didn't build, and is back in step at bit 487 (b0.tok@5): from there it makes what you built, 1 byte later
```

That's one bit of gzip's man page flipped, the first bit of its first literal.
The decoder reads a space where the `.` was, then 5 codes nobody built (the
`Yifr` in magenta in the screenshot), and it's back in step at bit 487, with
the rest of the man page coming out the same, just 1 byte later. This is
`examples/manpage-flip.irr`.

```
ctrl+f, x                     ; flip a bit of the byte under the cursor
ctrl+k "add a raw bit patch"  ; a field, how many bits in, and the bits:
                              ;   overwrite, insert or delete
p0, p1, ...                   ; the patches, in the left pane; f3 removes one;
                              ;   applied after the build, they move with their field
0b10                          ; BTYPE 1: bits go in stream order, and a header
                              ;   field's lowest bit goes first
ctrl+k "read from another bit"  ; a shifted reading with no patch at all (the TUI page)
```

## Distance too far back

![A match from before the start](shots/breaking/03-too-far-back.svg)

The screenshot is `examples/too-far-back.irr`: `XYZ` and then `match 3 6`,
which reaches 3 bytes before the start of the data. It's the same 6 bytes as
the old README's example, `8b888c029200`. zlib stops with `invalid distance
too far back`, busybox and old versions of gzip copy zeros, and irriflate's
read-back copies zeros too (the red `␀␀␀`) and says so in the problems.

`examples/lol.irr` makes an older stunt again, `lol.gz`: an ELF file whose
zero bytes come from distances before the start. It's 249 bytes that the
read-back turns into 4,272, and zlib gives up after 8 (`invalid distance too
far back`). Newer gzip refuses it too.

## Symbols that mean nothing

![Symbol 286 on the tape](shots/breaking/04-sym286.svg)

```
match 258 1 sym 286        ; length symbol 286, read the way libdeflate reads it
match 16 24577 dsym 30     ; distance symbol 30
258,1 sym 286              ; the same with ctrl+t
```

Literal/length symbols 286 and 287 and distance symbols 30 and 31 have codes
in the fixed table and can have codes in a dynamic one, but RFC 1951 never
says what they mean. The screenshot is `examples/sym286.irr`: `ok: `, then
`hello` where the run of `o` is one match coded as symbol 286, then `!`. The
right pane says `sym 286 length base 258 (no meaning: libdeflate's
reading)`, because irriflate reads these the way libdeflate does (286 and
287 as length 258, 30 and 31 as distance 29, which is 24,577 plus 13 extra
bits), and the derived gzip trailer goes with that reading.

![The matrix on symbol 286](shots/breaking/05-sym286-matrix.svg)

The matrix says `1 of 13 accept it`, and that one is libdeflate with all 268
bytes. Four commands, four different outputs:

```
$ gzip -dc examples/sym286.gz                ; nothing, "invalid compressed data--format violated", exit 1
$ pigz -dc examples/sym286.gz                ; "ok: hello", then "invalid literal/length code", exit 1
$ 7z x -so examples/sym286.gz                ; "ok: helloooo!" (286 as length 3), "CRC Failed", exit 2
$ libdeflate-gunzip -c examples/sym286.gz    ; "ok: hello", 258 o's and "!", exit 0
```

## A table with a hole

![The free half of a lone 1-bit code](shots/breaking/06-lone.svg)

The screenshot is `examples/lone-code.irr`, a dynamic block whose distance
table has a single code, 1 bit long, so half the code space has nothing in
it. zlib allows that table, but reading a code from the empty half is an
error. The right pane says `1 is the free half of b1's lone 1-bit distance
code: zlib, gzip, busybox, 7-Zip, funzip stop here; libdeflate reads it as
distance symbol 4 (a lone 1-bit code gets both halves)`. In the matrix
libdeflate is the only one that takes it, 21 bytes out, and `gzip -dc
examples/lone-code.gz` prints nothing before `invalid compressed
data--format violated`.

## Who reads what

Three experiments ran sets of crafted files through every reader here (13 of
them, plus infgen and irriflate's own two read-backs) and charted the
results.

![Incomplete and oversubscribed tables, by reader](images/tables-atlas.png)

```
5a: tables that don't add up, 22 cases
oversubscribed             ; nobody decodes it
incomplete                 ; 7-Zip reads every one; funzip reads incomplete distance codes
lone 1-bit code            ; libdeflate reads the empty half as that code
```

![Forbidden header values, by reader](images/header-atlas.png)

```
6a: forbidden header values, 20 cases
BTYPE 11                   ; nobody
HLIT 287-288               ; 7-Zip, libdeflate, funzip
HDIST 31-32                ; libdeflate, funzip (RFC 1951 allows it)
16 as the first length     ; gzip, busybox, funzip read it as a repeat of 0
a run into the distances   ; everyone (the RFC allows it)
a run past the last length ; nobody
no end-of-block code       ; every reader not built on zlib reads until the bits
                           ;   run out; gzip and 7-Zip print the gzip trailer as text
```

![Forbidden data, by reader](images/data-atlas.png)

```
6b: forbidden data, 22 cases
286/287, distance 30/31    ; as above
258 as 284 + 31 extra bits ; everyone
set padding bits           ; everyone ignores them
NLEN not ~LEN              ; nobody
LEN past the end of input  ; libdeflate refuses; the rest copy what's there,
                           ;   gzip trailer included
gzip trailer               ; bsdcat and Perl's IO::Uncompress don't check it
```

## irriflate's own decoder

```
$ irriflate check examples/too-far-back.irr | sed -n 2,4p
read-back  ok; 6 bytes out
zlib       invalid distance too far back (after 4 bytes in, 3 out)
output     XYZ\x00\x00\x00
$ irriflate check --policy zlib examples/too-far-back.irr | sed -n 2,4p
read-back  bad-distance: distance 6 reaches 3 bytes before the start of the data; 3 bytes out
zlib       invalid distance too far back (after 4 bytes in, 3 out)
output     XYZ
```

The tape, `check` and the problems all come from irriflate's read-back, its
own decoder reading the bytes it built bit by bit and keeping track of which
field every bit belongs to. By default it keeps going where real decoders
stop, so it can show you what's past the first error: here it copies 3 zeros
and finishes. With `--policy zlib` it stops where zlib does. When the
read-back and the real zlib disagree, `check` says so, and the tests hold the
two to each other.
