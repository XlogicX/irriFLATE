# Building and testing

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

```
Python 3.10+            ; and Textual, the TUI, the one runtime dependency
[mcp]                   ; the MCP library for irriflate mcp: 27 more packages
                        ;   (pydantic, starlette, uvicorn, cryptography, ...),
                        ;   49 MB installed against 19 MB without
[dev]                   ; pytest, pytest-asyncio and the MCP library
python -m venv .venv    ; without uv, then .venv/bin/pip install -e .
```

uv is a way to install dependencies that don't interfere with the system
python setup. (It's the `.venv` it makes that keeps them apart, so a plain
`python -m venv` works too; uv is just faster.)

```
irriflate mcp without [mcp]   ; exits 1: irriflate mcp needs the mcp package:
                              ;   uv pip install -e '.[mcp]'
```

## The decoders the matrix uses

```
python's zlib and gzip modules   ; always (the standard library)
gzip, pigz, busybox, 7-Zip       ; gzip-format command-line tools
node                             ; its built-in zlib
libdeflate                       ; libdeflate.so, through ctypes
bsdcat (libarchive), zstd        ; more gzip-format tools
Perl IO::Uncompress, Tcl zlib    ; language runtimes
funzip                           ; .gz only
openssl zlib                     ; zlib only
Pillow                           ; PNG: any python3 that can import PIL
ImageMagick                      ; PNG: magick or convert
```

```
13 / 15                     ; decoders on this machine for a gzip / a PNG
                            ;   (stairs.irr: gzip; 8 of 13 decoders accept it)
missing ones                ; left out of the table; none are required
as .gz                      ; a raw or zlib stream wrapped in a plain gzip member
                            ;   for the gzip-only tools
infgen                      ; not in the matrix; some tests compare against it
```

## Tests

```
$ .venv/bin/python -m pytest --collect-only -q | tail -1
1164 tests collected in 2.18s
$ .venv/bin/python -m pytest -q
```

The tests are just there for if anyone is making changes to the code, they
can know that all the original tests still pass (or not).

```
1,164 tests, 44 files     ; about five minutes on an idle machine; run them in
                          ;   halves when it's busy
infgen, decoders          ; their tests skip when they're not installed
tests/golden/legacy/      ; irriflate 2 still makes the same bytes
tests/golden/png/         ; small real PNGs from ImageMagick, for the image layout
```

## What's where

```
irriflate/core/           ; bits, Huffman tables, the read-back decoder, its policies
irriflate/derive/         ; what zlib would do: trees, LZ77, fill, the pin solver,
                          ;   PNG filtering
irriflate/project/        ; model, parser, assembler, containers, the edit commands,
                          ;   constraints, images, Huffman statistics
irriflate/tui/            ; the Textual app
irriflate/cli.py          ; the command line
irriflate/mcp_server.py   ; the MCP server
irriflate/decoders.py     ; the matrix
examples/                 ; every file the manual opens; its README says what each
                          ;   one is and where outside bytes came from
tests/                    ; the tests; tests/fixtures/ is files only they use,
                          ;   tests/golden/ bytes that must not change
legacy/                   ; irriflate 2, still runnable, its old screenshots in
                          ;   legacy/images/
```

## Tested on

```
Ubuntu 26.04 (GNOME, Wayland), Python 3.12, Textual 8.2   ; and the decoders above
```
