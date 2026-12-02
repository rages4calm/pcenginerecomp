"""The HuC hardware-test comparison aligns differently cropped screens and finds real differences."""
import unittest

from scripts.huc_hardware_tests import align, schedule, text_mask, FIRST_PRESS, GAP, HOLD


def screen(width, height, glyphs, left, top):
    """An authored dark screen with bright 8x8 glyph blocks at (column, row) cells."""
    rgb = bytearray(bytes((0, 0, 64))*width*height)
    for column, row, pattern in glyphs:
        for y in range(8):
            for x in range(8):
                if pattern >> ((y*8+x) % 61) & 1:
                    at = ((top+row*8+y)*width+left+column*8+x)*3
                    rgb[at:at+3] = b'\xff\xff\x40'
    return text_mask(width, height, bytes(rgb))


GLYPHS = [(0, 0, 0x1F2E3D4C5B6A79), (3, 0, 0x0123456789ABCDE), (1, 2, 0x13579BDF02468AC), (5, 3, 0x7777000077770000)]


class HucHardwareTestTests(unittest.TestCase):
    def test_crops_align_and_identical_text_reports_nothing(self):
        ours = screen(256, 222, GLYPHS, 8, 16)
        gear = screen(256, 242, GLYPHS, 16, 27)  # Another emulator's crop: shifted by (8, 11).
        offset, rows, area = align(ours, gear)
        self.assertEqual((offset, rows), ((8, 11), []))
        self.assertGreater(area, 0)

    def test_a_changed_glyph_is_reported_on_its_text_row(self):
        ours = screen(256, 222, GLYPHS, 8, 16)
        changed = GLYPHS[:3] + [(5, 3, 0x0000777700007777)]
        offset, rows, _ = align(ours, screen(256, 242, changed, 16, 27))
        self.assertEqual(offset, (8, 11))
        self.assertEqual(rows, [(16+3*8)//8])

    def test_presses_are_spaced_and_held(self):
        events, total = schedule(['right', 'down'], 60)
        self.assertEqual(events, [(FIRST_PRESS, FIRST_PRESS+HOLD, 'right'), (FIRST_PRESS+GAP, FIRST_PRESS+GAP+HOLD, 'down')])
        self.assertEqual(total, FIRST_PRESS+GAP+HOLD+60)
        self.assertEqual(schedule([], 60), ([], 60))


if __name__ == '__main__':
    unittest.main()
