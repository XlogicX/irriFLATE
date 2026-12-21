<p align="center">
  <img src="docs/manual/shots/tui/01-main.svg" alt="irriflate's main screen: Ozymandias in a gzip, tokens over the bytes they make" width="900">
</p>

<h1 align="center">irriflate</h1>
<p align="center"><em>Hand-crafts DEFLATE, zlib, gzip and PNG streams down to the bit, valid or not.</em></p>

---

## What?

This is a tool for hand-crafting your own deflate data and supports a few file type packaging types (zlib, gzip, and png). It supports scripted recipe files (.irr). It supports your terrible and bad decisions; you can make many invalid variations of deflate, which is most of the point of this tool. When you make something weird, it can explain how other deflate decoders would interpret your ignorance. There are three modes of use; GUI (TUI), CLI, and MCP (for an agent). You can also import a valid .gz, .zlib, or .png file and then manipulate from there. This is a massive overhaul of the previous irriflate (now in `legacy`) which was based on an even older project called YouFLATE.

## A Preview

This is a look at supplying irriflate a .irr project/script file to build from and then manipulating a little bit from there. In this case we just falsify the CRC for the gzip file and then see how gzip responds, and then see how bsdcat sees it (It doesn't complain). We then do the full 'matrix' of decoders to see how any of them would respond.

```
$ cat hello.irr
irriflate 3
container gzip

block fixed final
  text "hello, hello, hello world\n"
$ irriflate build hello.irr -o hello.gz
$ gzip -dc hello.gz
hello, hello, hello world
$ irriflate set hello.irr trailer.crc=0xdeadbeef
set trailer.crc 0xdeadbeef
$ irriflate build hello.irr -o hello.gz
error: line 7, trailer.crc: set to 0xdeadbeef, but the data says 0x2b465d87; gzip checks it
$ gzip -dc hello.gz
hello, hello, hello world

gzip: hello.gz: invalid compressed data--crc error
$ bsdcat hello.gz
hello, hello, hello world
$ irriflate matrix hello.irr
hello.irr: gzip; 2 of 13 decoders accept it
  python zlib 1.3.1    rejects  error         26 B  stops: incorrect data check
  python gzip module   rejects  error            -  stops: CRC check failed
  gzip                 rejects  exit 1        26 B  stops: gzip: stdin: invalid compressed data--crc error
  pigz                 rejects  exit 1        26 B  stops: pigz: skipping: <stdin>: corrupted -- crc32 mismatch
  busybox gunzip       rejects  exit 1        26 B  stops: gunzip: crc error
  7-Zip                rejects  exit 2        26 B  stops: ERROR: CRC Failed : ~
  node zlib            rejects  error            -  stops: incorrect data check
  libdeflate           rejects  error          0 B  stops: bad data
  bsdcat (libarchive)  accepts  exit 0        26 B  same as the read-back
  zstd                 rejects  exit 1         0 B  stops: zstd: /*stdin*\: inflate error -3
  funzip               rejects  exit 4        26 B  stops: funzip error: invalid compressed data--crc error
  Perl IO::Uncompress  accepts                26 B  same as the read-back
  Tcl zlib             rejects  error            -  stops: data error
```

## Interesting Uses

- Educational: you can live type (uncompressed) text on the 'tape' and watch how LZ77 might encode the patterns of length/distance pairs. If the block is in dynamic mode (which you can manually set), you can see all kinds of illustrative statistics on how the huffman table is encoded too. More documentation on the GUI here: ([the TUI](docs/manual/tui.md)).
- Huffman table manipulation: encoders have an algorithm to encode the most efficient huffman table, but the format allows for so much more. You can mess with the lengths, codes, header ops, and intentionally craft tables that are invalid. Before I released the DeepFlate tool, I was hand-crafting hidden embedded messages in huffman tables with irriflate. More docs here: ([Huffman tables](docs/manual/huffman.md)).
- You obviously might want to package up your nonsense deflate streams, the tool supports outputs of zlib, gzip, and png. ([containers](docs/manual/containers.md)).
- Really anything creatively invalid or weird (designer compression): ([breaking it](docs/manual/breaking.md)).
- Scriptable with .irr files for the tedious work to make it repeatable and then do small experiments around it. For the less deterministic driving, MCP. ([commands](docs/manual/commands.md)).
- Check the 'gallery' for some interesting designer compression experiments I've done so far: ([gallery](docs/manual/gallery.md)).

## Install

```
$ git clone https://github.com/XlogicX/irriflate
$ cd irriflate
$ uv venv && uv pip install -e .
$ .venv/bin/irriflate
```

```
$ uv pip install -e '.[mcp]'      ; add the MCP server, for agents
$ uv pip install -e '.[dev]'      ; add pytest (and mcp), to run the tests
```

This requires Python 3.10 or later and there's the GUI dependency of Textual (TUI). If you want (optional) mcp support for agents, this will come with a little more baggage of 27 packages including pydantic, starlette, uvicorn, and others. The matrix option that shows what each decoder does to your designer compression would require those applications on your system. By default, it just uses whatever you have and ignores the rest; it's not required. See [building and testing](docs/manual/building.md) for the list.

## The TUI

Just running irriflate opens a new empty project, if you supply a filename after it (`irriflate FILE`) it opens that project (`.irr`) or 'disassembles' the file if it's a .gz, .zlib, .png or raw deflate. The 'tape' in the middle pane shows the output and its corresponding LZ77 tokens above it. The left pane has all of the fields including the Huffman table if your block is in dynamic mode. And the right pane shows all the details about the current token you've selected from the middle pane, down to its gory binary details. There are many ctrl commands listed at the bottom. There are typically way more though, and ctrl+k can show you the full functionality. You can use f8 to be walked through the headers, which could be especially educational for a Huffman Table, and ctrl+u shows the table in a statistical data heavy way that can also help educate. The screenshot below is showing a cool abuse that shows one bitstream that would read `x86 trick` but if you were to start reading the stream 4 bits in, it would read `in DEFLATE`. You can inspect this example by opening up `examples/x86-trick.irr`, pressing ctrl+k to open the menu, type 'read from', select 'View: read from another bit offset...' and press enter. You can then use the arrow keys to shift starting points around (press the right-arrow key 3 times to see what is showing in the screenshot).

<p align="center">
  <img src="docs/manual/shots/tui/06-shifted.svg" alt="the same bits read two ways: x86 trick above, in DEFLATE below" width="760">
</p>

## The command line

```
build        ; a project into bytes
check        ; what irriflate's decoder, zlib and the problem list say
matrix       ; every decoder on this machine, compared
disasm       ; any file into a project that rebuilds it exactly
fields       ; every field: address, value, set or derived, its bits
set          ; hand-set fields, lies included
release      ; make fields derived again
freeze       ; write what's derived as hand-set
fill         ; derived code lengths fill the space hand-set ones leave
cut, end, merge                ; split, end and join blocks
bits         ; overwrite, insert or delete raw bits anywhere
token, type, bytes, delete     ; edit the output; the rest of it stays put
kind, op, align                ; block type, length ops, line data up on a bit
literals, matches              ; a block's tokens as hand-written lines
constrain, unconstrain         ; rules on the file's bytes (printable, equals its output)
chunk, image                   ; PNG chunks and pixels
member, container              ; gzip members; switch the format
mcp          ; an MCP server for agents
```

Everything you do in the TUI/GUI uses a form of these commands; so it's all scriptable.

## Formats

```
raw DEFLATE       ; RFC 1951
zlib              ; RFC 1950, preset dictionaries too
gzip              ; RFC 1952, many members, bytes between them, cut-off files
PNG               ; chunks, IDAT splits, scanlines and filters, APNG frames
session           ; messages sharing one LZ77 window (WebSocket, ssh)
```

You can use `disasm --streams` to walk deflate streams in a PDF or zip `--at N` and modify that one stream keeping the rest of the file intact.

## For agents

`irriflate mcp` is MCP access for an LLM agent that has tools like `check`, `build`, `disasm`, `fields`,
  `edit`, `evaluate`, `explain_bytes`, `side_by_side` and `tokens_at`. SKILL.md explains the project format, fields, and recipes.

## irriflate 2

This was my second attempt at a deflate manipulation tool (YouFLATE was my first attempt and it only did fixed block and not even multiblock). Irriflate 2 can be found in `legacy/irriflate.py` in its original form with its old recipe format.

## Tested on

- Ubuntu 26.04 (GNOME, Wayland), Python 3.12, Textual 8.2.
- 1,164 tests (`pytest`).

## Documentation

- [The TUI](docs/manual/tui.md): A walk through the GUI, many features, and screenshots
- [Project files](docs/manual/projects.md): the `.irr` format and field addresses
- [Huffman tables](docs/manual/huffman.md): hand-crafting dynamic blocks
- [Containers](docs/manual/containers.md): zlib, gzip, PNG, and sessions
- [Breaking it](docs/manual/breaking.md): a bunch of invalid nonsense
- [Commands](docs/manual/commands.md): the command line, JSON, MCP, Python
- [Gallery](docs/manual/gallery.md): interesting designer deflate experiments
- [Building and testing](docs/manual/building.md): install, decoders, tests, examples

## License

- MIT ([LICENSE](LICENSE)).
