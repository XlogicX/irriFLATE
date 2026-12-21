# Containers

## Changing the format

```
$ irriflate container ozymandias.irr zlib
now zlib (was gzip); dropped gzip.name
```

This is what it looks like when you switch Ozymandias from gzip to zlib. You
get the same deflate stream with a smaller wrapper around it (421 bytes instead
of 448), and the gzip file name gets dropped since zlib has nowhere to put
it. You can do the same thing in the TUI with ctrl+k "change the format", or
by changing the `container` line in the project to raw, zlib, gzip, png or
session. A new project starts out as raw.

All of the wrapper's fields show up in the left pane as derived, and f2 sets
any of them to whatever you want. Setting the zlib Ozymandias's
`trailer.adler` to 0 gets `set to 0x00000000, but the data says 0xf4f1e88d;
zlib checks it`, and zlib does: it puts out all 666 bytes and then says
`incorrect data check`. `irriflate check` decides what a file is from its
first bytes, and `--container` overrides it; read the same file with
`--container raw` and its `78 01` header turns into a stored block that claims
11,521 bytes.

## zlib

```
zlib.cmf        ; compression method and window size: 0x78 is deflate, a 32 KiB window
zlib.flg        ; the level, FDICT, and check bits that make CMF*256+FLG a multiple of 31
zlib.dictid     ; the preset dictionary's Adler-32, when FDICT is set
trailer.adler   ; Adler-32 of the output
```

Ozymandias as zlib starts with `78 01` and ends in `f4 f1 e8 8d`, its
Adler-32. All four fields can be set by hand. A preset dictionary sets FDICT
and writes the dictionary's Adler-32 as DICTID (more on that below).

## gzip

![A gzip file with four members](shots/containers/01-members.svg)

```
gzip.id1 .. gzip.os      ; the 10-byte header
gzip.name, gzip.comment  ; the optional fields, plus the extra field and a header CRC
trailer.crc              ; CRC-32 of the output
trailer.isize            ; its size, mod 2^32
+ add                    ; the left pane row that gives a member a name, comment or extra bytes
gzip.flg                 ; set it yourself to claim fields that aren't there, or reserved bits
```

```
ctrl+k "a new gzip member starts here"           ; split the file at the cursor
ctrl+k "join this gzip member to the one before"  ; put it back
gzip[1].os, trailer[1].crc                        ; the second member's fields, and so on
gzip[N].before                                    ; bytes between member N-1's trailer and N's header
```

The screenshot is `examples/stairs.irr`, four members of one line each, each
with its own row on the tape (`m1`, `m2`, ...). Member 2's FLG is `0x20`, a
reserved bit, and there are 8 zero bytes before member 3 (`╌╌ 8 zero bytes
before m3 ╌╌`). Each line says which readers stop after it, and gzip is one
of them:

```
$ gzip -dc examples/stairs.gz
1: zlib, Perl, Tcl, funzip and Chrome stop after this line
2: pigz and bsdcat stop after this line (gzip, 7-Zip, zstd, libdeflate: with an error)
gzip: examples/stairs.gz is encrypted -- not supported
$ echo $?
1
```

The matrix's python zlib row stops after line 1 because a program that calls
zlib once only reads the first member.

## Cut-off downloads

![A gzip cut off at 383 bytes](shots/containers/02-cutoff.svg)

`file.truncate N` ends the file after N bytes, like a download that got
interrupted. In the TUI that's ctrl+f, then t on the last byte you want to
keep. The screenshot is `examples/ozymandias-cut.gz`, the poem cut off at 383
bytes: the left pane says `cut at 383 bytes (file.truncate)`, the CRC and
size are marked `cut off`, and the tape stops in the middle of the poem's
third-to-last line. 562 of the 666 bytes still decode, and `gzip -dc` prints all of them,
down to "Nothing beside remains.", before it says `unexpected end of file`.

`check` (and the right pane) says where the input ran out and how much still
decodes. `irriflate end` at the end of what decodes (ctrl+k "end the output
here" in the TUI) turns it back into a whole file that's just shorter: the
block ends there, the cut goes away, and the file gets its end-of-block and
trailer back. After `irriflate end cut.irr 562` it's a 392-byte gzip that
every reader takes, 562 bytes out.

```
$ irriflate check examples/ozymandias-cut.gz
examples/ozymandias-cut.gz: gzip, 383 bytes (deflate 358 bytes at offset 25)
read-back  truncated: ran out of bits before the last block ended; 562 bytes out
zlib       stream ends before the last block does (after 383 bytes in, 562 out)
output     OZYMANDIAS\x0aPercy Bysshe Shelley, 1818\x0a\x0aI met a traveller from an…
block 0  dynamic final  bits 0..2860  out 0..561  [truncated]
  hlit 262 hdist 19 hclen 14  codelen 64/64 complete  litlen 512/512 complete  dist 64/64 complete
problems:
  error: bit 2861: ran out of bits before the last block ended
  error: trailer.crc: no room for the CRC-32 and length
$ irriflate disasm examples/ozymandias-cut.gz -o cut.irr
$ irriflate end cut.irr 562
ended the output at 562: b0 ends there and is the last block; dropped 3 raw bits (a code the cut ended); the file isn't cut now (it was at 383 bytes)
$ irriflate check cut.irr | head -3
cut.irr: gzip, 392 bytes (deflate 359 bytes at offset 25)
read-back  ok; 562 bytes out
zlib       ok; 562 bytes out
```

## Preset dictionaries

![A zlib stream made only of matches into its dictionary](shots/containers/03-dictionary.svg)

The screenshot is `examples/copyright.irr`: 28 bytes of zlib, six matches and
not one literal, and 48 bytes out. Every byte of it is copied from a 1,499-byte
BSD license that the decoder is supposed to have before it starts, the preset
dictionary. The first match, `13,1499`, goes back to the license's first byte
for `Copyright (c)`. The license sits in grey at negative positions (`-1499`)
and whatever no match reads gets folded into one line, like `··· 173 bytes
before the start that no match reads (-1419..-1247) ···`.

```
file.dictionary "..."         ; the dictionary, in the project
file.dictionary file PATH     ; or from a file
ctrl+k "dictionary"           ; the same, in the TUI
--dictionary FILE             ; for check, matrix and disasm
```

In zlib it sets FDICT and puts the dictionary's Adler-32 in DICTID
(`0xff1ed7cd` here). Without the dictionary there's nothing to copy from:

```
$ irriflate build examples/copyright.irr -o copyright.zz
$ python3 -c 'import zlib; zlib.decompress(open("copyright.zz","rb").read())'
...
zlib.error: Error 2 while decompressing data
```

```
python zlib, node, Perl, Tcl  ; read it, given the dictionary (the matrix hands it to them)
pigz, libdeflate              ; refuse the header
the rest                      ; say they need a dictionary
```

## Sessions: one window, many messages

![Three messages sharing one window](shots/containers/04-session.svg)

```
message 1   {"method":"subscribe","channel":"BTC-USD"}   ; 39 literals, 1 match
message 2   {"method":"subscribe","channel":"ETH-USD"}   ; 32,42: 32 bytes of message 1
message 3   {"method":"subscribe","channel":"BTC-USD"}   ; 1 literal, then 41,84
```

That's `examples/session.irr`, 71 bytes for 126 bytes of WebSocket messages.
`container session` keeps one window for the whole conversation, like
permessage-deflate with context takeover, so message 3 copies all of message
1 but its first byte. You write `message` where you'd write `block`, and each
one gets a sync flush after it (an empty stored block):

```
$ irriflate build examples/session.irr -o s.raw
$ xxd s.raw | tail -3
00000020: 3a85 38eb 8606 bb28 d502 0000 00ff ffaa  :.8....(........
00000030: 26a4 d235 c403 a212 0000 00ff ffaa 26da  &..5..........&.
00000040: 4c40 0000 00ff ff                        L@.....
```

## PNG

![A PNG's scanlines on the tape](shots/containers/05-png-tape.svg)

```
smile.png          ; 518 bytes, 24x24, palette
chunks             ; IHDR, PLTE, tRNS, IDAT, IEND (left pane)
IDAT               ; a 215-byte zlib stream, 600 bytes out: 24 rows of 1 + 24
y0                 ; filter byte 0 (a literal), then 33,1: 33 zeros, into y1
3:y4               ; how a row is labelled in Adam7 pass 3
amber / red        ; the filter byte at the start of a row; red when it's over 4
chunk rules        ; IHDR first and once, IDATs together, PLTE before them, IEND,
                   ;   CRCs: a broken one is a problem saying what libpng and Pillow do
```

```
ctrl+f, c                     ; add, move or delete a chunk
ctrl+f, s                     ; split the IDAT at the byte (png.idat.split, png.idat.size)
ctrl+k "image as pixels"      ; rows of pixels, filter bytes derived:
                              ;   row ff0000 00ff00, filter paeth
```

A byte typed on the tape is a hand-set filtered byte, and it wins over the
pixels.

## A PNG that two readers draw differently

![Pillow's picture](shots/containers/06-pillow.svg)

![ImageMagick's picture](shots/containers/07-imagemagick.svg)

```
$ irriflate matrix examples/names.irr | tail -2
  Pillow                       accepts              429 px  differs in 429 of 429 pixels; the first at 0,0: Pillow #f8f8f8ff, irriflate #303030ff; it's the picture in the fdAT at byte 71: an fdAT before the IDATs, which Pillow reads as the image (APNG frame data) and libpng skips
  ImageMagick                  accepts  exit 0      429 px  same as irriflate's pixels
```

```
Pillow                          ; draws the fdAT: PILLOW
libpng, ImageMagick, netpbm,    ; skip the fcTL and fdAT, draw the IDAT: LIBPNG
  Firefox
Chrome, GdkPixbuf               ; won't open it
stream names-frame.irr          ; under the fdAT: that project's zlib stream goes in
```

The screenshots are enter on each of those two rows in ctrl+d.

## Streams inside other files

```
$ irriflate disasm --streams examples/sample.pdf
--at 63  PDF object 1 0: zlib at bytes 63..257 (195 bytes), 78 bytes out
$ irriflate disasm --streams examples/sample.zip
--at 40  zip entry readme.txt: raw at bytes 40..73 (34 bytes), 920 bytes out
--at 118  zip entry data/notes.txt: raw at bytes 118..176 (59 bytes), 1350 bytes out
```

```
disasm FILE --at 118     ; open that stream; the 118 bytes before it are file.head,
                         ;   the rest file.tail, so build writes the whole zip back
/Length, CRC, sizes      ; not updated; a note says when they stop matching
```
