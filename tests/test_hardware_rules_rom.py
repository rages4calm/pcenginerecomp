"""The authored hardware-rules HuCARD: assembler, font, decoder and a runtime run.

Expected encodings come from the HuC6280 opcode map; decoder expectations come
from synthetic pictures drawn here, not from an emulator.
"""
import os
from pathlib import Path
import tempfile
import unittest

from pcerecomp.isa import decode as decode_instruction
from scripts import hardware_rules_rom as rules

ROOT = Path(__file__).resolve().parent.parent
EXE = '.exe' if os.name == 'nt' else ''
HEADLESS = Path(os.environ.get('PCE_TEST_HEADLESS', ROOT/'build'/('pce-headless'+EXE)))


def assemble(source, origin=0x8000):
    a = rules.Assembler(origin)
    a(source)
    return a.assemble()


class AssemblerTests(unittest.TestCase):
    def test_encodings(self):
        self.assertEqual(assemble('lda #$12'), bytes((0xA9, 0x12)))
        self.assertEqual(assemble('sta $1234'), bytes((0x8D, 0x34, 0x12)))
        self.assertEqual(assemble('stz <5,x'), bytes((0x74, 5)))
        self.assertEqual(assemble('lda (<0),y'), bytes((0xB1, 0)))
        self.assertEqual(assemble('asl a\nlsr a'), bytes((0x0A, 0x4A)))
        self.assertEqual(assemble('st0 #5\ntam #2'), bytes((0x03, 5, 0x53, 2)))
        self.assertEqual(assemble('smb3 <$f3'), bytes((0xB7, 0xF3)))
        # Forward and backward relative branches, and BBR's three-byte form.
        self.assertEqual(assemble('top: bne next\nnop\nnext: bra top'), bytes((0xD0, 1, 0xEA, 0x80, 0xFB)))
        self.assertEqual(assemble('here: bbr2 <$10,here'), bytes((0x2F, 0x10, 0xFD)))
        self.assertEqual(assemble('lda #lo(data)\nldx #hi(data)\ndata:', 0xE000), bytes((0xA9, 4, 0xA2, 0xE0)))

    def test_refusals(self):
        with self.assertRaises(ValueError):
            assemble('sta #1')  # No immediate STA.
        with self.assertRaises(ValueError):
            assemble('lda #256')
        with self.assertRaises(ValueError):
            assemble('a: nop\na: nop')
        with self.assertRaises(ValueError):
            a = rules.Assembler(0x8000)
            a('bne far')
            a.data(bytes(200))
            a.label('far')
            a.assemble()


class RomTests(unittest.TestCase):
    def test_font_is_complete_and_distinct(self):
        glyphs = rules.font_rows()
        self.assertEqual(len(glyphs), len(rules.CHARS))
        self.assertEqual(len({tuple(g) for g in glyphs}), len(glyphs))
        self.assertTrue(all(len(g) == 8 and g[7] == 0 and all(not (row & 0x81) for row in g) for g in glyphs))

    def test_rom_is_deterministic_and_decodes(self):
        rom = rules.program()
        self.assertEqual(rom, rules.program())
        self.assertEqual(len(rom), 8192)
        vectors = [int.from_bytes(rom[i:i+2], 'little') for i in range(0x1FF6, 0x2000, 2)]
        self.assertEqual(vectors[-1], 0xE000)
        self.assertTrue(all(0xE000 <= v < 0xE000+0x1FF6 for v in vectors))
        # Every instruction from reset up to the font data is an assigned opcode.
        end = rom.index(bytes(rules.font_rows()[0]))
        read = lambda address: rom[address-0xE000]
        pc = 0xE000
        while pc-0xE000 < end:
            instruction = decode_instruction(read, pc, (0xFF, 0xF8, 0, 0, 0, 0, 0, 0))
            self.assertNotEqual(instruction.mnemonic, 'ILL', hex(pc))
            pc += len(instruction.data)
        self.assertEqual(pc-0xE000, end)


def picture(lines, bands, offset=(0, 0), size=(256, 240)):
    """Draw the result screen with the ROM's own font: white text, band colours."""
    width, height = size
    rgb = bytearray(width*height*3)
    ox, oy = offset
    glyphs = dict(zip(rules.CHARS, rules.font_rows()))

    def put(x, y, colour):
        if 0 <= x < width and 0 <= y < height:
            rgb[(y*width+x)*3:(y*width+x)*3+3] = bytes(colour)
    for row, value in lines.items():
        for col, char in enumerate(value, start=1):
            for y, bits in enumerate(glyphs[char]):
                for x in range(8):
                    if bits & (0x80 >> x):
                        put(ox+8*col+x, oy+8*row+y, (255, 255, 255))
    for rows, pattern in bands:
        for row in rows:
            for y in range(8):
                for x in range(256):
                    put(ox+x, oy+8*row+y, pattern[x % 8])
    return width, height, bytes(rgb)


BLACK, GREEN, RED, BLUE, GREY = (0, 0, 0), (0, 255, 0), (255, 0, 0), (0, 0, 255), (146, 146, 146)
LINES = {1: rules.TITLE, 3: 'VRAM HI WRITE 1111', 4: 'VRAM HI READ  3333', 6: 'DMA LINE 100  10 0004',
         7: 'DMA LONG      00 0001 2000', 10: '0F80 0F80 0F8E 0F8F 0F80', 13: 'FF FF FF FF FF FF FF FF'}


class DecoderTests(unittest.TestCase):
    def test_manual_index_per_frame(self):
        manual = [BLACK, BLACK, GREEN, GREEN, GREEN, GREEN, GREEN, GREEN]
        result = rules.decode(*picture(LINES, [(rules.BAND_INDEX_ROWS, manual), (rules.BAND_LATCH_ROWS, manual)]))
        notes = rules.interpret(result)
        self.assertEqual(result['dma_long'], dict(frames='00', head='0001', tail='2000'))
        self.assertEqual(notes['vram_high_write'], 'ignored')
        self.assertEqual(notes['vram_high_read'], 'open bus (last word read)')
        self.assertEqual(notes['dma_start'], 'ran during active display (ended before VBlank)')
        self.assertEqual(notes['vce_263'], 'applies at once (frame being drawn)')
        self.assertEqual(notes['four_colour_index'], 'planes 2-3 in bits 2-3 (manual)')
        self.assertEqual(notes['four_colour_latch'], 'per frame')

    def test_cropped_capture_and_other_outcomes(self):
        lines = dict(LINES)
        lines.update({3: 'VRAM HI WRITE BEEF', 4: 'VRAM HI READ  0000', 6: 'DMA LINE 100  20 0400',
                      7: 'DMA LONG      1E 0001 0000', 10: '0F80 0F80 0F80 0F8E 0F8F'})
        low = [BLACK, BLACK, GREY, GREY, RED, RED, RED, RED]
        # Shifted up and left so the title row is cut through, as some captures are.
        result = rules.decode(*picture(lines, [(rules.BAND_INDEX_ROWS, low), (rules.BAND_LATCH_ROWS, [GREY]*8)],
                                       offset=(-3, -10)))
        notes = rules.interpret(result)
        self.assertEqual(result['origin'], [-3, -10])
        self.assertEqual(notes['vram_high_write'], 'mirrored to the low half')
        self.assertEqual(notes['vram_high_read'], 'zero')
        self.assertEqual(notes['dma_start'], 'waited (VBlank came first)')
        self.assertEqual(notes['dma_display_start'], 'never ended within 30 frames (cancelled)')
        self.assertEqual(notes['vce_263'], 'applies from the next field')
        self.assertEqual(notes['four_colour_index'], 'planes 2-3 in bits 0-1')
        self.assertEqual(notes['four_colour_latch'], 'per line')

    def test_unreadable_picture_is_refused(self):
        with self.assertRaises(ValueError):
            rules.decode(256, 240, bytes(256*240*3))


@unittest.skipUnless(HEADLESS.is_file(), 'pce-headless not built')
class RuntimeTests(unittest.TestCase):
    def test_runtime_matches_its_documented_rules(self):
        # docs/HARDWARE_RULES.md: what this runtime does for each rule.
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            rom = out/'hardware-rules.pce'
            rom.write_bytes(rules.program())
            result = rules.decode(*rules.read_picture(rules.run_ours(HEADLESS, rom, out)))
        notes = rules.interpret(result)
        self.assertEqual(notes, {
            'vram_high_write': 'ignored',
            'vram_high_read': 'open bus (last word read)',
            'dma_start': 'ran during active display (ended before VBlank)',
            'dma_display_start': 'ended after 0 VBlank(s) (complete)',
            'vce_263': 'applies at once (frame being drawn)',
            'multitap_after_five': ['FF', 'FF', 'FF'],
            'four_colour_index': 'planes 2-3 in bits 2-3 (manual)',
            'four_colour_latch': 'per frame',
        })


if __name__ == '__main__':
    unittest.main()
