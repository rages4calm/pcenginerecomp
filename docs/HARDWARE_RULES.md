# Disputed hardware rules

[jeff-strutb/nativepce](https://github.com/jeff-strutb/nativepce/blob/bac5b66/docs/hardware-rules.md)
lists places where the Hudson/NEC developer manuals disagree with common
emulators. This page records, for each one, what independent sources do, which
behaviour has the best evidence, and what this runtime does. Evidence ranks:
a real-console measurement, then independent emulators that cite one, then
manual text, then a single emulator. Emulators that share code count once.

Sources (read for behaviour only; no code is copied):
[pcetech.txt](https://github.com/MiSTer-devel/TurboGrafx16_MiSTer/blob/827d45f/docs/pcetech.txt)
(Charles MacDonald),
Mednafen via [beetle-pce](https://github.com/libretro/beetle-pce-libretro/tree/974fe08),
[Mesen2](https://github.com/SourMesen/Mesen2/tree/b9fa69d/Core/PCE),
[Geargrafx](https://github.com/drhelius/Geargrafx/tree/d86e625/src) and
[MAME](https://github.com/mamedev/mame/blob/55479d2/src/devices/video/huc6270.cpp).
Nobody here has measured a real console.

| Rule | Best evidence | This runtime |
| --- | --- | --- |
| Four-colour background, colour index | 0/4/8/12 for planes 2-3 (manual, pcetech, Mednafen) | **Changed** to 0/4/8/12 |
| Four-colour background, when the plane choice applies | Split: per line (manual) vs per frame (Mednafen) | Per frame; unchanged |
| VRAM-to-VRAM DMA start | Only in vblank or burst mode (manual, pcetech, Mednafen, Mesen2) | Starts at once, like Geargrafx; unchanged, see below |
| VRAM-to-VRAM DMA at display start | Split: cancelled (manual, Mednafen) vs paused (Mesen2, pcetech's guess) | Not modelled |
| Multitap after the fifth pad | Split: 0 (pcetech, Mednafen) vs `$F` (Geargrafx, Mesen2) | `$F`; unchanged |
| PSG balance curve and silence | Split: uneven table, silent at 46.5 dB (MAME/Mednafen/Geargrafx, one lineage) vs even 3 dB, silent past 45 dB (manual, Mesen2) | Table; unchanged |
| CD ADPCM base rate | Open: 32,000, 32,087.5 and 32,100 Hz are all in use; none cites a measurement | 32,100 Hz; unchanged |
| CD ADPCM start alignment | Byte addresses in all four emulators; Mednafen and MAME restart on the high nibble at play start, Mesen2 keeps the nibble toggle; pcetech's nibble offset is marked tentative | High nibble after an ADPCM reset; the toggle carries over between plays, as in Mesen2; unchanged |
| Writes to VRAM above word `$7FFF` | Ignored, including DMA (pcetech, all emulators) | Ignored |
| Reads above word `$7FFF` | Split: open bus (Mesen2, Geargrafx; Mesen2 cites a game) vs 0 (Mednafen, MAME) vs mirror (pcetech) | Open bus |

## Four-colour background

With VRAM access width 3 (MWR bits 0-1), the VDC fetches two of the four
background bitplanes. MWR bit 7 picks planes 0-1 or planes 2-3. Planes 2-3
keep their place in the colour index, so they produce colours 0, 4, 8 and 12
of the tile's palette: the Hudson manual says so, pcetech describes planes 0-1
as read as zero, and Mednafen masks the pixel the same way. Mesen2 puts the
chosen plane pair in bits 0-1, but its plane latch never takes effect, and
neither Geargrafx nor MAME implements the mode. This runtime now follows the
manual. Sprites in two-plane mode are unchanged: no source places their planes
2-3 above bit 1.

## VRAM-to-VRAM DMA

Four sources agree that the copy waits for vblank or burst mode; Geargrafx,
which this runtime follows, starts it at once. John Brandwood's `dmatest`
HuCARD ([pce-devel/huc](https://github.com/pce-devel/huc/tree/0230c17/examples/asm/elmer/rom-bare-dmatest))
starts a VRAM DMA from an RCR on line 220 with the display on, so it would
settle the question on a real console. This runtime and Geargrafx both print a
128-word copy finishing 820 cycles after the RCR, before VBLANK at 1,008
cycles. Mesen2's 2025 DMA timing change was tuned to be close to a new test
ROM's results and defers the copy, which suggests the console does too. That
is indirect: no published real-console `dmatest` result was found. Changing
the start time would move this runtime away from its qualified Geargrafx
reference, so it waits for a hardware result.

## Multitap

pcetech's notes and Mednafen return 0 after the fifth pad. Mesen2 changed to
`$F` in 2024 because Street Fighter II with two six-button pads misbehaved,
which is evidence from a game rather than a measurement. Six-button detection
also looks for an all-zero read, so the two choices interact. Unchanged until
a console result exists.

## Upper VRAM

nativepce's note says the upper half mirrors, but its own source, pcetech,
says writes there are ignored. Every emulator agrees writes are ignored, and
this runtime does the same. Reads return the last VRAM word read (open bus),
as in Geargrafx and Mesen2.
