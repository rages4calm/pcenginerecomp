# HuC hardware-test HuCARDs

John Brandwood's example programs in
[pce-devel/huc `0230c17`](https://github.com/pce-devel/huc/tree/0230c17)
(`examples/asm/elmer`, Boost Software License 1.0) include HuCARD programs
written to compare PC Engine emulators with real consoles. Each one runs a
timing measurement and prints the result on screen.
`scripts/huc_hardware_tests.py` builds them from source and compares this
runtime's screens with an unmodified Geargrafx.

This is an optional private reference workflow. Its outputs live under
`.local/`, and nothing from HuC is vendored or committed. Agreement with
Geargrafx is evidence from an independent emulator, not hardware
qualification: the programs print measurements, and nobody has recorded
real-console results for them here.

## Build and compare

```sh
git clone https://github.com/pce-devel/huc .research/huc-0230c17
git -C .research/huc-0230c17 checkout 0230c17
python scripts/huc_hardware_tests.py build --huc .research/huc-0230c17 --out .local/huc-tests/roms
python scripts/huc_hardware_tests.py compare --roms .local/huc-tests/roms --headless BUILD/pce-headless \
    --gear .deps/geargrafx-1.8.10-oracle/Geargrafx.exe --out .local/huc-tests/compare
```

`build` compiles PCEAS from the pinned checkout with the local C compiler
(`--cc`), then assembles the tests with the upstream makefile flags. It writes
`manifest.json` with the HuC commit and the PCEAS, ROM and source digests. It
refuses any other commit unless you pass `--any-commit`.

`compare` runs every case in both emulators and saves `ours.png`, `gear.png`
and `report.json`. Each case starts from a base HuCARD reset and may press
joypad buttons, delivered through `--input-script` here and MCP
`controller_button` in Geargrafx.

How the screens are compared:

- Only bright pixels count. The tests print light text on a dark background,
  so palette and border differences don't matter.
- The reference picture is aligned to ours, because the two emulators crop the
  display differently.
- Every 8-line text row with a differing pixel is reported.
- Our host stops on a master-tick budget, while Geargrafx stops on a frame
  count. Tests that alternate measurements per frame can therefore show a
  different phase, so a case may take up to two extra frames. The report
  records how many it took (`ours_extra_frames`).

## Results (runtime at `8d01696`, Geargrafx 1.8.10)

| Test | What it measures | Cases | Result |
|---|---|---|---|
| `dmatest` | SATB and VRAM DMA start and length, in cycles from an RCR on line 220 | default, next/last test, three VDC modes | identical |
| `mwrtest` | CPU VRAM access cost for each MWR access-width setting, burst mode vs active display | default, next/last test, three VDC modes | identical |
| `tiatest` | TIA-to-VDC cycle cost during active display, with and without 16 sprites on the line | default, delay, transfer size, resolution mode, sprite count | identical |
| `rcrtest` | When BYR, BXR and CR writes latch after an RCR interrupt | default, delay up and down, resolution | identical |
| `buftest` | Buffered VDC reads | default | identical |

For example, both emulators print these `dmatest` cycle counts from the RCR on
line 220: VBlank 1008, end of SATB DMA 2376, then 820, 1504 and 2870 for 128,
256 and 512 VRAM words, and 2870 for SATB plus 256 words.

`clktest` and `okitest` measure ADPCM and need a CD unit, so the base HuCARD
profile doesn't run them. `cd-core-scsitest` needs a CD image built with
HuC's `isolink`. That test would settle the open SCSI abort-profile question
(Geargrafx's eight GOOD bytes vs Mednafen's immediate COMMAND phase), and is
the next case to add.
