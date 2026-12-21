# Project files

## A project, line by line

```
irriflate 3
container gzip                  # raw | zlib | gzip | png | session
gzip.name "a.txt"               # a container field; what isn't set is derived

block dynamic                   # stored | fixed | dynamic | reserved, then final or not
  text "hello hello hello "     # plain text: irriflate picks the matches
  literal "ab"                  # tokens exactly as written
  match 4 6                     # length 4, distance 6
  end                           # end-of-block
  litlen 'e' 9                  # a code length set by hand; the rest stay derived
  fill litlen                   # derived lengths take the code space left over
block stored final
  data hex 00ff00               # a stored block's bytes; LEN and NLEN derived
```

```
$ irriflate check tour.irr
tour.irr: gzip, 63 bytes (deflate 39 bytes at offset 16)
read-back  ok; 27 bytes out
zlib       ok; 27 bytes out
output     hello hello hello abllo \x00\xff\x00
block 0  dynamic  bits 0..249  out 0..23
  hlit 266 hdist 5 hclen 18  codelen 32/32 complete  litlen 512/512 complete  dist 2/2 complete
block 1  stored final  bits 250..311  out 24..26
read-back matches what was built
```

That's a whole project (`.irr`), a text file that says what to build, and the
TUI, the command line and the MCP server all read and edit the same file. The
first line is the format's version, `irriflate 3`, then the container and its
fields, then the blocks, each one's contents indented under it and built in
order. `#` starts a comment. `text` is plain text that irriflate picks the
matches for, while `literal` and `match` are tokens exactly as you wrote them,
so here `match 4 6` copies `llo ` after the `ab` and the output says
`abllo`.

The `'e'` line is the one hand-set code length. Left alone it would make the
table incomplete and zlib would refuse it, so `fill litlen` lets the derived
lengths take what's left of the code space ([Huffman tables](huffman.md)).

## Derived until you set it

```
$ irriflate fields tour.irr | grep -E "gzip.name|trailer.crc|b0.hlit |b0.tok@18|b1.len"
gzip.name              set      612e74787400             bytes 10..15
trailer.crc            derived  0xe4612f60               bytes 55..58
b0.hlit                derived  266                      bits 3..7
b0.tok@18              set      literal 'a'              bits 224..227
b1.len                 derived  3                        bits 256..271
```

`fields` lists all 91 fields of this project with their address, value,
whether they're `set` or `derived`, and where their bits are. Set means a line
in the project says what it is. Derived means irriflate works it out the way
zlib would: zlib's Huffman trees (a port of its trees.c), its LZ77 matches,
its header bytes, checksums and lengths. A set field takes any value that fits
in its bits, right or wrong, and nothing gets refused for being invalid:
irriflate builds it and lists the problems ([breaking it](breaking.md)).

## What can go in a block

```
text "hello"              ; plain text; irriflate derives literals and matches
literal "ab"              ; literals exactly as given
match 258 1               ; length, distance
match 258 1 sym 284       ; ... sent with the symbol you pick (258 as 284 + 31)
match 258 1 sym 286       ; a symbol with no meaning (read as libdeflate reads it)
match 16 24577 dsym 30    ; a distance symbol with no meaning
end                       ; end-of-block (derived after text when absent)
code 0b0110               ; a token as raw code bits
bits 0b101                ; raw bits, no meaning
data hex 00ff00           ; a stored block's bytes (len, nlen, pad can be set)
image 600                 ; a PNG block: the next 600 bytes of the image
```

```
block fixed final         ; with nothing in it: 3 bits, no end-of-block at all
block fixed               ; an empty block that does end
  end
"a\nb\x00"  97  'c'  hex 00ff         ; a byte list mixes all of these
hex 00*31329   "ab"*3                 ; *N repeats any of them
```

`end` is only derived after `text`, which is why the first of those two
blocks has none. The header lines of a dynamic block (`hlit`, `litlen`,
`dist`, `clc`, the length ops, `fill`, `?` and pinned codes) are in
[Huffman tables](huffman.md).

## Outside the blocks

```
gzip.name "a.txt"                 ; any container field, by its address
member                            ; a new gzip member starts here
gzip[1].before hex 00*8           ; bytes between member 0 and member 1
file.truncate 40                  ; the file ends after 40 bytes
file.dictionary "abc"             ; a preset dictionary
file.dictionary file "/usr/share/common-licenses/BSD"
file.head hex ...                 ; bytes before the stream (a PDF around it)
patch b0.hlit+2 overwrite 0b1     ; a raw bit edit after everything is built
constrain deflate printable       ; a byte rule: reported, never enforced
```

Containers and their fields are in [containers](containers.md), and patches
and lies in [breaking it](breaking.md).

## Field addresses

```
b0.bfinal b0.btype b0.hlit b0.hdist b0.hclen      ; block 0's header
b0.clc[18]                 ; a code-length code length
b0.ops[3]                  ; a length op
b0.litlen[97]  b0.litlen['a']                     ; a literal/length code length
b0.dist[4]                 ; a distance code length
b0.tok@26                  ; the token that makes output byte 26
b0.data[i] b0.len b0.nlen b0.pad                  ; a stored block
b0.litlen b0.dist b0.clc b0.ops b0.header b0.tokens b0    ; groups
gzip.os  gzip[1].name  trailer.crc  trailer[1].isize      ; gzip, per member
zlib.cmf zlib.flg zlib.dictid trailer.adler       ; zlib
png.ihdr.width  png.idat[1].crc  png.chunk[0].data        ; PNG
image.pixel[x,y] image.row[y] image.filter[3]     ; PNG pixels
file.head file.tail file.truncate file.dictionary
p0                         ; the first patch
c0                         ; the first byte rule
```

An address means the same field everywhere you see it: in a problem, in
`fields`, as an argument to `set` and `release`, in the TUI's panes and in the
MCP tools. `b0.tok@18` above is the `a` of `ab`, named by the output byte it
makes, so it's still the same token when the bits around it move.

## Editing a project

```
$ irriflate set tour.irr b0.hlit=270
set b0.hlit 270
$ sed -n 9,12p tour.irr
  end                           # end-of-block
  litlen 'e' 9                  # a code length set by hand; the rest stay derived
  fill litlen                   # derived lengths take the code space left over
  hlit 270
```

`set` added one line, `hlit 270`, after the block's other header lines, and
every comment stayed where it was. All the edit commands work like that, and
each one checks that the result still builds. You can also edit a project in
any editor or in the TUI (f9 shows the source).

A disassembled file comes out with every field hand-set so it rebuilds byte
for byte, except a CRC-32, ISIZE, Adler-32 or stored LEN/NLEN that's right in
the file. Those stay derived, so they stay right while you edit (a wrong one
is written out, hand-set). The hello example on [the TUI](tui.md) page
disassembles to `literal "hello, h"`, `match 11 7` and
`literal " world\n"`, and `release b0` turns that back into one line,
`text "hello, hello, hello world\n"`. `release b0.header` gives a dynamic
block zlib's header for its tokens again.
