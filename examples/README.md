# Examples

Every file the manual opens. A `.irr` is a project: `irriflate build
FILE.irr -o OUT` makes the file, and `irriflate FILE` opens either one in the
TUI. Where both are here, the built file sits next to its project.

## The tool's pages

```
ozymandias.irr          ; Shelley's poem as a gzip project, every field derived but the name (most TUI screenshots)
ozymandias.gz           ; the same poem, gzipped, for disasm (commands.md)
ozymandias-cut.gz       ; that file cut off at 383 bytes, a broken download (containers.md)
codebook.irr / .gz      ; two gzip members, two tables, the same data bits: two messages (huffman.md, gallery)
smile.png               ; a 24x24 palette icon (tui.md, containers.md)
session.irr             ; three WebSocket messages sharing one window (containers.md)
copyright.irr / .zz     ; 28 bytes of zlib, only matches into a preset dictionary (containers.md, gallery)
names.irr / .png        ; a PNG that Pillow draws as PILLOW and libpng as LIBPNG (containers.md, gallery)
names-frame.irr         ; the APNG frame names.irr pulls in with `stream`
sample.pdf, sample.zip  ; DEFLATE streams inside other files, for disasm --streams (containers.md)
```

## Breaking it

```
clc-oversubscribed.irr  ; a code-length code that needs 18/4 of the code space (huffman.md, breaking.md)
clc-incomplete.irr      ; a code-length code that leaves space unused
litlen-incomplete.irr   ; a literal/length table that leaves space unused
manpage.gz              ; gzip's own man page, gzipped
manpage-flip.irr        ; that file disassembled, with one bit flipped (breaking.md)
too-far-back.irr        ; XYZ, then a match 6 back: 3 bytes before the start (breaking.md)
lol.irr                 ; an ELF whose zero bytes are copied from before the start; zlib refuses it
sym286.irr / .gz        ; a match sent as literal/length symbol 286, which means nothing (breaking.md)
dist30.irr / .gz        ; a match sent as distance symbol 30, which means nothing
lone-code.irr / .gz     ; a distance table with one 1-bit code and an empty half (breaking.md)
```

## The gallery

```
long-nothing.irr        ; the biggest valid block that decodes to nothing: 288 bytes
long-nothing-292.irr    ; 4 bytes bigger, with a header zlib refuses (HLIT 288, HDIST 32); libdeflate reads it
printable.irr           ; 141 printable bytes that inflate to H4X; only 7-Zip reads it
printable-valid.irr     ; the same idea, valid everywhere
printable-paradox.irr   ; 146 printable bytes that inflate to H4X0R P4R4D0X
x86-trick.irr / .gz     ; the same bits read as "x86 trick" and, 4 bits later, "in DEFLATE"
stairs.irr / .gz        ; one gzip that five readers read five ways
disclosure-a.irr        ; connection A's message, with a secret in it
disclosure-b.irr        ; connection B's message: one match into the window A left
disclosure.raw          ; A then B, the stream one shared inflate state reads
letter.irr / .gz        ; 1,000 of the biggest empty blocks, then h: 287,646 bytes
worst-hello.irr / .gz   ; "hello", each byte in one of the biggest valid blocks: 1,466 bytes
```

## Where the bytes came from

```
manpage.gz, manpage-flip.irr  ; GNU gzip's man page (gzip: GPL-3+, its docs GFDL-1.3+)
smile.png                     ; face-smile from GNOME's HighContrast theme (gnome-accessibility-themes, LGPL-2.1+)
copyright.irr, copyright.zz   ; the preset dictionary is the BSD license text
ozymandias.*                  ; "Ozymandias", Percy Bysshe Shelley, 1818: public domain
sample.pdf, sample.zip        ; DeflateDefector's test data
```

The tests' own fixtures (`tests/fixtures/`) include more of the same: the
gzip man page, two uutils man pages (MIT), and an edited copy of the
HighContrast icon (`10-frown.*`).
