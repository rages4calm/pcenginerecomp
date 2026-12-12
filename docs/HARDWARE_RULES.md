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

## Test ROM

`scripts/hardware_rules_rom.py` generates an authored 8 KiB HuCARD that measures
these rules on whatever runs it. Every byte comes from the script: a small
assembler over `pcerecomp.isa`'s opcode table, an authored 5x7 font and the test
program. Nothing is taken from a System Card, a game or another project.

```sh
python scripts/hardware_rules_rom.py build hardware-rules.pce
python scripts/hardware_rules_rom.py decode CAPTURE.png
python scripts/hardware_rules_rom.py run --headless BUILD/pce-headless --gear .deps/geargrafx-1.8.10-oracle/Geargrafx.exe --out .local/hw-rules
```

Run the `.pce` on a console (a flash cartridge is enough); the results
appear within a second. Photograph the screen, or capture it with a capture
device. One screen holds every result:

| Line | Measurement | Reading |
| --- | --- | --- |
| `VRAM HI WRITE` | `$BEEF` written at word `$A000`, then word `$2000` read back | `1111` ignored, `BEEF` mirrored |
| `VRAM HI READ` | Word `$A000` read just after words `$2001` and `$2002` | `3333` open bus, `1111` mirror, `0000` zero |
| `DMA LINE 100` | VDC status when a 16-word VRAM DMA, started on line 100 with the display on, first reports an event, then the polling passes | `10` ended first, `20` VBlank came first |
| `DMA LONG` | VBlanks until an 8,192-word DMA started at VBlank ends (`1E` = not within 30), then its first and last destination words | `0001 2000` = complete copy |
| `FRAME LINES` | Polling passes in five VBlank-to-VBlank windows; the VCE 262/263-line bit is written on line 100 of windows 1 and 2 and cleared in window 3 | longer windows 2-3: applies at once; windows 3-4: from the next field |
| `MULTITAP 1-8` | Ports 1-8 through a multitap, directions then buttons, with nothing pressed | ports 6-8: `00` or `FF` |
| `4 COLOUR INDEX` band | The whole frame in two-plane mode with CG1; tile planes 2-3 hold colours 0-3 | green: colours 0/4/8/12 (manual); red: 0-3; blue: mode not implemented |
| `4 COLOUR LATCH` band | An RCR switches to CG0 for this band only | grey: the choice applies per line; same colour as the index band: per frame |

The multitap line only means something with a multitap attached; without
one, every port reads the first pad. PSG levels and ADPCM need audio
measurement or a CD unit and are not part of this ROM.

Results so far (no real console has been measured yet):

| Rule | This runtime | Geargrafx 1.8.10 |
| --- | --- | --- |
| Writes above `$7FFF` | ignored | ignored |
| Reads above `$7FFF` | `3333`, open bus | `3333`, open bus |
| VRAM DMA on line 100 | ended before VBlank | ended before VBlank |
| Long VRAM DMA | complete within the first frame | complete within the first frame |
| VCE 262/263-line bit | applies at once | applies at once |
| Four-colour index | colours 0/4/8/12 | mode not implemented |
| Four-colour latch | per frame | not measurable |

`tests/test_hardware_rules_rom.py` checks the assembler encodings, the ROM's
determinism and decodability, the decoder on drawn pictures (including a crop
through the title row), and that this runtime's results stay as documented.
Geargrafx's master branch after 1.8.10 latches the 262/263-line bit at the
start of a field; this ROM shows that as longer windows 3 and 4.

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
