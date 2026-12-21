# Gallery

```
examples/       ; every file here, next to the .irr project that builds it
                ;   (the commands run from the top of the repo)
```

## The old README's examples

```
$ irriflate build examples/printable-paradox.irr -o paradox.deflate
$ cat paradox.deflate; echo
5 Ir$IPffffffffffffffnnnnffffffnnnfffffffnfnfffnnffnnnfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffnnffa-Eie.}
$ python3 -c 'import zlib,sys; print(zlib.decompress(open(sys.argv[1],"rb").read(), -15))' paradox.deflate
b'H4X0R P4R4D0X'
```

That's 146 bytes of compressed data you can type, and it inflates to
`H4X0R P4R4D0X`. Every length in its header is its own 4-bit op, and the
code-length code puts `lens 0` and `lens 4` on the nibbles 6 and E, which is
why the header's bytes come out as rows of `f` and `n`. These are the streams
from irriflate 2's README, made again in irriflate 3's TUI from a new
project:

```
long-nothing.irr        ; 288 bytes, the biggest valid block that decodes to nothing:
                        ;   every length its own 7-bit op, a 15-bit end-of-block
long-nothing-292.irr    ; a 292-byte block (in a 310-byte gzip): HLIT 288, HDIST 32,
                        ;   so zlib says "too many length or distance symbols";
                        ;   only libdeflate takes it
clc-incomplete.irr      ; code-length code incomplete, 18/128 of the code space
clc-oversubscribed.irr  ; code-length code oversubscribed, 18/4
litlen-incomplete.irr   ; literal/length code incomplete, 257/16384
too-far-back.irr        ; the same 6 bytes as before, 8b888c029200
printable.irr           ; the old 141-byte printable stream, byte for byte: H4X,
                        ;   but zlib says "invalid distances set"; only 7-Zip reads it
printable-valid.irr     ; 141 bytes again, with a distance table of no codes at all:
                        ;   every decoder reads it
printable-paradox.irr   ; the 146 bytes above
```

Long Nothing is one byte bigger than the original's 287 because its
end-of-block code is 15 bits where the old one's was 7. For the three invalid
ones, infgen reports the same faults, and irriflate's problems give the
fraction of the code space each table fills.

## codebook.gz and x86-trick.gz

![x86 trick, and 4 bits later, in DEFLATE](shots/tui/06-shifted.svg)

```
$ gzip -dc examples/codebook.gz
Hello, world!
Goodbye, moon.
$ gzip -dc examples/x86-trick.gz
x86 trick
in DEFLATE
```

```
codebook.gz     ; two gzip members sharing their data bytes, a table each
                ;   (pinned codes: the Huffman tables page)
x86-trick.gz    ; two members, one table, the same 9 data bytes: from the start
                ;   "x86 trick", from 4 bits later "in DEFLATE"
10-15 bytes     ; about what one block holds this way; longer takes a block a chunk
```

Both come from experiment 1, and x86-trick is the one in the screenshot.

## stairs.gz

![The decoder matrix on the staircase file](shots/tui/09-matrix.svg)

```
$ python3 -c 'import gzip,sys; sys.stdout.buffer.write(gzip.open(sys.argv[1]).read())' examples/stairs.gz   ; 4 lines
$ busybox gunzip -c examples/stairs.gz      ; 3 lines
$ pigz -dc examples/stairs.gz               ; 2 lines, exit 0
$ funzip examples/stairs.gz                 ; 1 line
$ node -e 'try { process.stdout.write(require("zlib").gunzipSync(require("fs").readFileSync(process.argv[1]))) } catch (e) { console.error(e.message); process.exit(1) }' examples/stairs.gz   ; nothing
```

`examples/stairs.gz` is four gzip members of one line each. Member 2 sets a
reserved FLG bit, and there are 8 zero bytes in front of member 3. Every
reader agrees on the first line and then they split up: python's gzip module
reads 4 lines, busybox 3, pigz and bsdcat 2, zlib, Perl, Tcl and funzip 1, and
node nothing. Four of those five readings exit 0 and don't complain at all.
gzip prints the same 2 lines as pigz and then errors out.

![Who reads how far](images/stairs.png)

## names.png

![Pillow's picture](shots/containers/06-pillow.svg)

```
$ display -sample 1000% examples/names.png        ; ImageMagick: LIBPNG
$ python3 -c "from PIL import Image; Image.open('examples/names.png').show()"   ; Pillow: PILLOW
```

`examples/names.png` has an APNG frame in front of its IDAT. Pillow takes the
frame as the image and draws PILLOW. libpng here skips APNG chunks and draws
the IDAT, so ImageMagick, netpbm and Firefox say LIBPNG, and Chrome shows a
broken image. The first try was PNGs that differ only in their IDATs, and
those never draw two pictures, because every reader hands the same bytes to
the same zlib.

## copyright.zz

![The dictionary on the tape](shots/containers/03-dictionary.svg)

```
$ python3 -c 'import zlib; d = zlib.decompressobj(zdict=open("/usr/share/common-licenses/BSD","rb").read()); print(d.decompress(open("examples/copyright.zz","rb").read()))'
b'Copyright (c) the decoder.\nAll rights reserved.\n'
```

`examples/copyright.zz` is 28 bytes of zlib: six matches and no literals,
and 48 bytes out. Every one of those bytes is copied out of the BSD license
given as the preset dictionary, so the stream itself doesn't carry any of the
text.

## disclosure.raw

![The shared window](images/window.png)

```
$ python3 -c 'import zlib; d = zlib.decompressobj(-15); print(d.decompress(open("examples/disclosure.raw", "rb").read()))'
b'Authorization: Bearer sk_live_DEADBEEF0000CAFE\r\nAuthorization: Bearer sk_live_DEADBEEF0000CAFE\r\n'
$ python3 -c 'import zlib; print(zlib.decompressobj(-15).decompress(open("examples/disclosure.raw", "rb").read()[53:]))'
zlib.error: Error -3 while decompressing data: invalid distance too far back
```

The second line of that first output is connection B's whole message: 4
bytes, one match back into a window that connection A filled with its
48-byte secret. It's a local model with nothing on a network, of a server
that wrongly shares one inflate state between two connections.
`examples/disclosure-a.irr` and `disclosure-b.irr` are the two messages, and
`disclosure.raw` is A then B, the stream that shared state reads. B takes 8
bytes there: its 4, plus the `00 00 ff ff` that WebSocket leaves off the
wire. Give B its own inflate state (the second command skips A's 53 bytes)
and it fails with `invalid distance too far back`.

The window sharing itself is normal. WebSocket compression with context
takeover keeps one window across a connection's messages, and in
`examples/session.irr` the third message repeats the first in 6 bytes on the
wire (`aa 26 da 4c 40 00`): the `{` and one 41-byte match from 84 bytes back
([containers](containers.md)).

## letter.gz

![A thousand empty blocks, then h](shots/gallery/01-letter.svg)

```
$ ls -l examples/letter.gz
-rw-rw-r-- 1 ... 287646 ... examples/letter.gz
$ gzip -dc examples/letter.gz
h
```

`examples/letter.gz` is 1,000 of the biggest empty dynamic blocks zlib will
take, 2,301 bits each, and then a block with `h` in it. That's 287,646 bytes
for one byte of output, and every reader takes it. In the screenshot the tape
folds the 1,000 empty blocks into one line, and the `h` is at bit 2,301,003.
Opening this file is what made the TUI fast with thousands of blocks; it took
3 minutes before and 4.4 seconds after.

```
worst-hello.gz     ; 1,466 bytes for "hello": 2,316 bits is the most one byte
                   ;   of output can cost
HDIST 31-32        ; RFC 1951 allows them; zlib, gzip, busybox and 7-Zip
                   ;   refuse them, libdeflate and funzip read them
```

![The inflation numbers](images/inflation.png)
