Small PNGs made with ImageMagick 7 (`-strip`), for checking the image layout
(scanlines, Adam7 passes, bit depths) against real files:

- adam7_rgb16.png: 5x5 RGB 16-bit, Adam7
- adam7_pal1.png: 9x4 palette 1-bit, Adam7
- grey4.png: 7x3 grey 4-bit
- pal1.png: 3x2 palette 1-bit
- rgb8.png: 4x3 RGB 8-bit

`pillow_rgba.json`: each file's pixels as RGBA, decoded by Pillow 12.1.1
(`Image.open(p).convert("RGBA")`), for checking irriflate's own decoder.
- heart.png: 16x12 RGB 8-bit with a tEXt comment, made with Pillow 2026-11-12;
  the sample the user walked through the PNG features with (see
  docs/STATUS.md). Not made with ImageMagick, unlike the rest.
