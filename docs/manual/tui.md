# The TUI

## Opening irriflate

- You can just open `irriflate` without specifying a file and it opens a new project as raw deflate with one empty fixed block. You can of course change the block type and make more blocks as you go.
- `irriflate FILE.irr` opens up an existing project file to edit, manipulate, and pick back up from.
- `irriflate FILE.(gz|zlib|png)` opens up a gz, zlib, or png file for manipulating. You can also supply it a file that is just raw deflate.
- You can also open PDF, zip, or a file with streams inside it.
- If you're already in irriflate, you can use ctrl+k to select "open" or "new project"

```
$ irriflate                     ; a new project
$ irriflate hello.irr           ; a project
$ irriflate ozymandias.gz       ; any .gz, .zlib, .png or raw stream, disassembled
$ irriflate report.pdf          ; the streams inside it, to pick one
```

## The screen

![The main screen](shots/tui/01-main.svg)

- Left Pane: This is where you can see some file metadata (if it's a container file), all the gory details on the fields including the huffman table, and any problems with the deflate stream as it gets manipulated. This is where you can also set/manipulate these fields.
- Middle Pane: This is where you get to see the uncompressed form of the actual data and the LZ77 tokens above it. More detail on this pane in the next section.
- Right Pane: This is where you see each byte or token dissected to its bits with all kinds of extra context like if it was derived, the huffman code and symbol, and the extra bits (if applicable).
- Status Line: This shows the cursor position, the block (and its type), the typing mode (which you can change with ctrl+l), if zlib finds your nonsense valid, and the uncompressed vs 'compressed' sizes.
- Footer Line(s): Some contextual commands that you can run.

In this screenshot we are looking at Shelley's Ozymandias inside of a gzip file. The cursor is highlighted on the 3,3 match on the top row. On the right pane you can see the length code (symbol 257, length 3) and the distance code (symbol 2, distance 3). This 3,3 length, distance means that it is copying 3 bytes starting 3 bytes backwards from the selection. You'll see that those 3 bytes are highlighted (right before the cursor); it's copying the previous ' an'. The project example can be found here: `examples/ozymandias.irr`

## The tape

This is the middle pane. It is represented as two lines, the bottom line in the pair is the uncompressed form of the data, and the upper line of the pair is how it is being represented with LZ77. It's just a '.' if it is literally that byte. For patterns described with length,distance copy instructions, it shows those pairs. Depending on how much space there is to represent the length distance pair, it may show up formatted differently. If it's spanning enough data, it could look like `◀──11,7──▶`, with less room it might get compacted to something like `11,7`, and even less room only the distance shows, like `←7`, and even less room just `7`. As a redundant and easier way to visualize what's getting copied, you can click or move the cursor to that section and it will highlight the data previous that's getting copied (which was represented with the highlighted ' an' in the screenshot above).

Each block starts its own row with headings of `b1`, `b2` and so on. You'll see a █ at the end of the block's last byte and ▸ is the end of the output. A completely empty block (yeah, you can do that), shows as `╌╌` between rows.

- The Colors:

```
green          ; a literal irriflate derived from text
cyan           ; a match irriflate derived from text
yellow         ; a token written by hand (everything in a disassembled file)
magenta        ; a decoder reads these bits as something you didn't build
red            ; copied from before the start of the data
grey           ; before the start: zeros, or a preset dictionary
dim            ; a byte outside printable ASCII, drawn as its CP437 glyph
```

The tape decoding is irriflate's decoder, it is intentionally far looser than a real compression decoder; so you can experiment with invalid states. You'll still see the zlib verdict and problems (left pane). Ctrl+d will enumerate many other decoders (assuming they are installed on your system).

## Typing

![Typing with find matches on](shots/tui/02-typing.svg)

- Typing is in an overwrite mode by default, ctrl+o toggles this into insert mode
- ctrl+l switches between literals (you just type the bytes out without LZ77) or "find matches" mode, where it will automatically find good length,distance pairs for you. "find matches" mode can be very educational if you aren't yet familiar with LZ77. The status line shows what mode you are currently in.
- You can see the length,distance of `11,7` in the screenshot, which means to go back 7 bytes and write 11 bytes of it. This is an interesting property of deflate where if the amount of bytes to copy is longer than how much is in the buffer, it will just loop from the start until it's exhausted.
- If you want to type bytes that aren't just ASCII printable, use ctrl+b. You can type things like `ff 00 1f` or even fill like `00*16` for 16 nulls.
- If you are in 'literals' typing mode, you can use ctrl+t to manually type length,distance pairs like `3,4` `258,1 sym 284`, `match L D`, `end`, `literal ".."`, or `code 0b...`.
- Edits in the middle of data make every attempt to keep the rest of the output the same, so later matches that copy across are re-aimed or split.
- Ctrl+x cuts the block where the cursor is, and starts a new block there
- Ctrl+z and Ctrl+r are undo/redo; respectively.

## Moving around

```
← → ↑ ↓          ; the cursor
home / end       ; start / end of the row
pgup / pgdn      ; a page
ctrl+n / ctrl+p  ; next / previous match
enter            ; follow the match under the cursor to what it copies (esc: back)
tab / shift+tab  ; next / previous problem, shown in full in the right pane
ctrl+g           ; go to an output position
ctrl+←           ; the left pane (esc: back to the tape)
```

## The menu

![ctrl+k, searching for "skip bits"](shots/tui/03-menu.svg)

There are too many commands and features to list in the footer, which just has very common ones. You can use ctrl+k to list and search all of the features and commands.

In the screenshot, you can see that we used ctrl+k to search for "skip bits"

Some examples of features not in the footer that ctrl+k is needed for
- change the format
- open
- new project
- save as
- a preset dictionary
- align
- start or join a gzip member
- bytes before or after the stream
- end the output here
- find matches in a block or spell it out as literals
- image as pixels.

## Setting fields

f2 sets a field. It starts with the field under the cursor (or whichever one
you picked in the left pane), and the prompt comes up with the address and the
current value already selected, so whatever you type replaces it. A field takes
any value that fits in its bits and irriflate builds it either way. Ozymandias
sends 262 literal/length code lengths; set `b0.hlit` to 270 and the first
problem reads `the header says 270 + 19 = 289 code lengths, the length ops send
262 + 19 = 281: a decoder reads 8 more from the bits after them`, and zlib
stops with `invalid bit length repeat` before it writes a byte.

- f3 releases a field, which makes it derived again.
- f4 freezes a field. Whatever irriflate derived for it gets written in as
  hand-set, so later edits can't change it.
- f5 is fill mode for a table (more on that in [Huffman tables](huffman.md)).
- f6 changes the block type (stored, fixed or dynamic).

In any of these prompts the up arrow brings back an answer you gave it before.
If the value doesn't fit (300 for HLIT, say), the prompt comes back with
`hlit 300 doesn't fit: it holds 257..288` so you can fix it.

## Walk mode (f8)

![Walk mode on HLIT](shots/tui/04-walk.svg)

f8 walks you through a block's header one field at a time, in the order the
bits are on the wire: BFINAL, BTYPE, HLIT, HDIST, HCLEN, the code-length code
and then every length op.

In the screenshot we're on Ozymandias's HLIT, field 3 of 113 in that header
(bits 3..7). The value is 262, and it's sent as 5 (the value minus 257) in the
bits `10100`. Set it to 270 and the first 8 distance code lengths get read as
literal/length codes 262 to 269.

Enter or → goes on to the next field (hdist here) and leaves this one alone.
Typing a value sets the field and moves on to the next one (like irriflate 2's
prompts), e edits the field and stays on it, and r releases it.

## Huffman statistics (ctrl+u)

![Huffman statistics for Ozymandias](shots/tui/05-stats.svg)

ctrl+u opens a full screen of statistics for the block under the cursor. Each
symbol gets a row: `length 3` in the screenshot has 39 uses (8.8% of all of
them), so ideally it would cost 3.50 bits (-log2 of 8.8%); its code `000`
costs 3 and takes 12.5% of the code space. It also breaks down the code space
by code length and shows what the block would cost as stored, fixed and
dynamic, with the header and data counted separately, and which of those zlib
would pick. You can keep typing
while it's open. The stream changes at the cursor the same way it does on the
tape and every number follows along, with a line saying what your last key
changed.

In the screenshot Ozymandias is one dynamic block of 3,315 bits, 398 of them
header and 2,917 data. Stored, it would be 5,368 bits, and fixed would be
4,237. Its 442 uses (364 literals, 77 match lengths and an end of block)
average 5.10 bits each, and the entropy is 5.07, so no code could average
less than that. There's more on all of this in [Huffman tables](huffman.md).

## Reading from another bit

![The same bits read from two places](shots/tui/06-shifted.svg)

This one is in the ctrl+k menu as "read from another bit". It puts three lines
over the same stretch of the stream. The middle one is the bits in stream
order, with every other byte shaded. Above that, in blue, are the block's own
tokens, each sitting over the bits it came from. Below it, in orange, is the
same stretch run through the same tables from some number of bits later (the
`+4` row in the screenshot), which is what a decoder would read if it slipped
by that many bits. The ▲ under it says `back in step`, and the tokens after
that are dim blue since both rows read them the same.

← and → move the starting point by a bit, shift+← and shift+→ move it a byte,
and esc closes it. None of this changes anything in the project.

The screenshot is `examples/x86-trick.irr`. From the start, b0's bits read
`x86 trick`, and from 4 bits later they read `in DEFLATE`. The two readings
are back in step at bit 629 after 10 tokens. `gzip -dc examples/x86-trick.gz`
prints both lines.

## File bytes and byte rules (ctrl+f)

![The file's bytes with a printable rule](shots/tui/07-bytes.svg)

ctrl+f shows the built file in hex, with the container's bytes in grey. The
byte under the cursor gets taken apart bit by bit along with the field each
bit belongs to, since one byte can hold bits from several fields. Enter takes
you to that field.

This is also where the byte rules are. The rules you can add are printable,
text, letters and digits, 7-bit, no zero bytes, a set of byte values, "equals
its output" and "output printable". a adds a rule, d removes one, and n jumps
to the next byte that breaks one. A rule never stops you from building
anything; bytes that break one are red here, and tokens with bits in those
bytes get marked on the tape.

In the screenshot, Ozymandias has the rule `deflate printable` and 273 bytes
break it. The cursor is on file byte 74 (0xf4). Its bits 0-2 belong to one
length op (`b0.ops[92]`), bits 3-5 to the next (`b0.ops[93]`), and bits 6-7
are the first 2 bits of the literal `O` (`b0.tok@0`).

There are a few more keys in here. x flips a bit of the byte (a patch), t
makes the file end after this byte like a download that got cut off, and T
takes the cut away. In a PNG, c adds, moves or deletes chunks, and s splits
the IDAT at the byte.

## Pixel preview (ctrl+e)

![A PNG's pixels](shots/tui/08-preview.svg)

This only works on a PNG, so ctrl+e only shows up in the footer when you have
one open. It swaps the tape for the picture, drawn the way a reader would draw
it from what you built. The arrow keys move a pixel cursor and the right pane
follows that pixel's bytes. Enter takes you to those bytes on the tape, the +
and - keys zoom, and 0 fits it to the screen. Rows the data never got to are
dark red, and a red mark on the left of a row means it has a bad filter type.

If you've used "image as pixels" from ctrl+k, you can draw here too: e sets a
pixel and f sets a row's filter, and irriflate derives the filter bytes for
you.

The screenshot is `examples/smile.png`, a 24x24 palette image of the
face-smile icon from GNOME's HighContrast theme, opened as a file.

## The decoder matrix (ctrl+d)

![Five readings of one gzip file](shots/tui/09-matrix.svg)

ctrl+d runs your build through every decoder it can find on your machine.
Here that's 13 of them for a .gz, and for a PNG it also runs Pillow and
ImageMagick. Each row is one decoder. The gzip row in the screenshot says
`rejects  exit 1  146 B  stops: gzip: stdin is encrypted -- not supported`, so
gzip wrote 146 bytes and then quit with exit code 1. A library has no exit
code, so node's row just says `error`. busybox accepts the file, and its row
says `differs from the read-back at byte 179 (it stopped after 3 gzip
members; ...)`. On a PNG, enter on Pillow's or ImageMagick's row shows the
picture that reader drew, and r runs everything again.

The screenshot is `examples/stairs.irr`, one gzip file that five readers read
five different ways. zlib, Perl, Tcl and funzip get 59 bytes out of it. pigz
and bsdcat get 146 (gzip gets the same 146 and then errors), busybox gets 179,
python's gzip module gets 224, and node gets nothing. There's more on this in
[Breaking it](breaking.md).

## The project source (f9)

![The project source](shots/tui/10-source.svg)

f9 shows the project's text so you can read it or edit it directly, and when
you're done f9 applies it and esc throws it away. In the screenshot we pressed
f9 with the cursor on the `e` in "traveller" (out 51), so it opened on line 8,
where that part of the poem is.

The source also lets you change what later matches copy, which typing on the
tape won't do. Take "hello, hello, hello world" disassembled from a gzip: its
tokens are `literal "hello, h"`, `match 11 7` and `literal " world\n"`. Typing `a` over
the first `e` on the tape gives `hallo, hello, hello world`, and the status
line says `kept the rest as it was: 1 later match split`. Changing the same
`e` to `a` in the source gives `hallo, hallo, hallo world`, because
`match 11 7` still copies from 7 bytes back. From a shell, that tape edit is
`irriflate type hello.irr 1 "'a'"`; every edit in the TUI goes through a
command the CLI has ([commands](commands.md)).

## Saving and writing

ctrl+s saves the project (the .irr) and ctrl+w writes the file it builds. On
Ozymandias ctrl+w offers `examples/ozymandias.gz`, and since gzip's own copy
of the poem is already there, it asks first: `examples/ozymandias.gz is
already there (446 bytes). Replace it with the built file (448 bytes)?` If you
opened `examples/stairs.gz` itself, it offers `examples/stairs.out.gz`.

## Small terminals

![80x24](shots/tui/11-narrow.svg)

irriflate works at 80x24, it just gets cramped. The screenshot is that size
with the cursor on a match: the right pane shows how `match 4,25` is coded,
length symbol 258 (base 4), distance symbol 9 (base 25), and three extra bits
that add 0. A row of the tape holds 33 bytes here (the 160-column screenshots
hold 75), and the left pane is folded away since there's less than 110
columns; `^← fields` in the footer opens it and esc folds it back.

```
ctrl+k "byte glyphs"     ; CP437 / plain, for a terminal that draws CP437 two cells wide
IRRIFLATE_GLYPHS=plain   ; start with plain glyphs
0x00                     ; ␀ in both
0x0a                     ; ◙ in CP437, ␊ in plain
0x80-0xfe                ; Ç ü é ... in CP437, · in plain
0xff                     ; ¤ in CP437, · in plain
```

## Keys

```
f1          help
ctrl+k      menu: every command, searchable
f2          set a field                  f3      release it (derived again)
f4          freeze (derived to hand-set) f5      fill mode for a table
f6          block type                   f7      table editor (dynamic)
f8          walk the header              f9      the project source
ctrl+u      Huffman statistics           ctrl+d  decoder matrix
ctrl+f      file bytes and byte rules    ctrl+e  pixel preview (PNG)
ctrl+t      a token at the cursor        ctrl+b  bytes in hex
ctrl+l      typing: literals / find matches
ctrl+o      insert mode                  ctrl+x  cut the block here
ctrl+n/p    next / previous match        enter   follow a match
tab         next problem                 ctrl+g  go to a position
ctrl+←      the left pane                esc     back to the tape
ctrl+z/r    undo / redo
ctrl+s      save the project             ctrl+w  write the built file
ctrl+q      quit
```
