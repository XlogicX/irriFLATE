# Legacy goldens

What irriflate 2 (`legacy/irriflate.py`, tag `v2-final`) builds from each of
its recipes, as `NAME.bin`, and the same recipe as an irriflate 3 project, as
`NAME.irr`. `tests/test_golden_legacy.py` checks that every `.irr` rebuilds its
`.bin` byte for byte. If one ever stops matching, one of the two tools is
wrong; say which.

Run from `legacy/`:

```
python3 irriflate.py --recipe recipes/NAME.recipe --output NAME.bin [FLAGS] < STDIN
```

| File | Flags | Stdin (fields the recipe leaves out) | zlib says |
|---|---|---|---|
| `stored.bin` | | | `ABCDE` |
| `fixed.bin` | | | `ABCABC` |
| `dynamic.bin` | | | `ABCABC` |
| `gzip.bin` | `--gzip` | | gzip: CRC check failed (see below) |
| `png.bin` | `--png` | | valid 3×1 RGB PNG, all chunk CRCs good |
| `printablehuff_1.bin` | | `1` (last block), tokens `0` `H` `X` `EOB` | invalid distances set (see below) |
| `bloatedhuff.bin` | | `1` (last block), tokens `H` `i` `EOB` | `Hi` |

`printablehuff_1.recipe` and `bloatedhuff.recipe` describe only the table, so
the last-block bit and the tokens come from stdin. The tokens chosen here are
arbitrary.

## Known oddities

**gzip.bin has a bad CRC.** The recipe supplies `ck: 0xca5e9682`, but
CRC-32 of `ABCABC` is `0x82965eca`: the recipe value is byte-swapped. legacy
writes what it's given, so the trailer is wrong. Not a legacy bug as such, but
exactly the mistake a derived-by-default checksum prevents.

**printablehuff_1.bin is all printable ASCII but zlib rejects it.** The
distance table is a single code of length 7. zlib only accepts a lone
distance code if it is 1 bit long, so it reports `invalid distances set`.
infgen decodes it fine (`dist 0 7`, then `literal '0HX`). Useful later as a
"decoders disagree" fixture.

**legacy silently drops literals with no code.** Feeding `i` to the
printablehuff table (which has no code for `i`) produced no token and no
error. irriflate 3 should build it anyway (it's your stream) and flag it.
