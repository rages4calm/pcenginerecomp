"""Authored HuCARD that measures the disputed hardware rules (docs/HARDWARE_RULES.md).

Every byte is generated here: a small assembler over pcerecomp.isa's opcode
table, an authored 5x7 font, and the test program. Nothing comes from a
System Card, a game or another project.

The ROM prints raw measurements and draws two colour bands, so one screen
from a real console (or an emulator) records what that machine does:

    python scripts/hardware_rules_rom.py build OUT.pce
    python scripts/hardware_rules_rom.py decode FRAME.ppm|png
    python scripts/hardware_rules_rom.py run --headless BUILD/pce-headless [--gear GEARGRAFX.exe] --out DIR

`decode` reads the printed text back with the same font and classifies the
bands, so captures from different machines can be compared as data.
"""
import argparse
import base64
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pcerecomp.isa import _LENGTH, _ROWS  # noqa: E402

TITLE = 'PCE HARDWARE RULES TEST 1'
TICKS_PER_FRAME = 1364*262
FRAMES = 240

# ---------------------------------------------------------------- assembler

OPCODES = {}
for code, row in enumerate(_ROWS):
    mnemonic, mode = row.split('.')
    if mnemonic != 'ILL':
        OPCODES[(mnemonic, mode)] = code
# Mnemonics whose operand byte is a zero-page address.
BIT_ZP = {f'{op}{n}' for op in ('RMB', 'SMB') for n in range(8)}
BIT_BRANCH = {f'{op}{n}' for op in ('BBR', 'BBS') for n in range(8)}
RELATIVE = {'BPL', 'BMI', 'BVC', 'BVS', 'BCC', 'BCS', 'BNE', 'BEQ', 'BRA', 'BSR'}


class Assembler:
    """Two-pass assembler for authored HuC6280 code.

    Syntax: `#e` immediate, `<e` zero page, `<e,x`, `(<e),y`, `(<e)`, `e`
    absolute, `e,x`, `e,y`, `(e)` for JMP. Expressions are Python, evaluated
    in pass two with labels plus lo()/hi(); instruction length depends only on
    syntax, so forward references are safe.
    """

    def __init__(self, origin):
        self.origin, self.items, self.labels = origin, [], {}
        self.size = 0

    def label(self, name):
        if name in self.labels:
            raise ValueError(f'duplicate label {name}')
        self.labels[name] = self.origin+self.size

    def data(self, values):
        values = bytes(values)
        self.items.append(('data', values));self.size += len(values)

    def __call__(self, source):
        for line in source.strip().splitlines():
            line = line.split(';')[0].strip()
            while line and ':' in line.split()[0]:
                name, line = line.split(':', 1)
                self.label(name.strip());line = line.strip()
            if line:
                self.instruction(line)

    def instruction(self, line):
        parts = line.split(None, 1)
        mnemonic, operand = parts[0].upper(), (parts[1].strip() if len(parts) > 1 else '')
        if mnemonic in BIT_BRANCH:
            zp, target = operand.split(',')
            mode, operands = 'zrl', [('byte', zp.strip().lstrip('<')), ('rel3', target.strip())]
        elif mnemonic in RELATIVE:
            mode, operands = 'rel', [('rel', operand)]
        elif mnemonic in ('TII', 'TDD', 'TIN', 'TIA', 'TAI'):
            mode, operands = 'blk', [('word', e) for e in operand.split(',')]
        elif mnemonic in ('TAM', 'TMA', 'ST0', 'ST1', 'ST2'):
            mode, operands = 'imm', [('byte', operand.lstrip('#'))]
        elif mnemonic in BIT_ZP:
            mode, operands = 'zpg', [('byte', operand.lstrip('<'))]
        elif not operand or operand.lower() == 'a':
            mode = 'acc' if (mnemonic, 'acc') in OPCODES else 'imp'
            operands = []
        elif operand.startswith('#'):
            mode, operands = 'imm', [('byte', operand[1:])]
        elif operand.startswith('(<') and operand.endswith('),y'):
            mode, operands = 'idy', [('byte', operand[2:-3])]
        elif operand.startswith('(<') and operand.endswith(')'):
            mode, operands = 'zpi', [('byte', operand[2:-1])]
        elif operand.startswith('(') and operand.endswith(')'):
            mode, operands = 'ind', [('word', operand[1:-1])]
        elif operand.startswith('<'):
            body = operand[1:]
            mode = 'zpx' if body.endswith(',x') else 'zpy' if body.endswith(',y') else 'zpg'
            operands = [('byte', body[:-2] if mode != 'zpg' else body)]
        else:
            mode = 'abx' if operand.endswith(',x') else 'aby' if operand.endswith(',y') else 'abs'
            operands = [('word', operand[:-2] if mode != 'abs' else operand)]
        if (mnemonic, mode) not in OPCODES:
            raise ValueError(f'no {mnemonic} {mode}: {line}')
        self.items.append(('op', OPCODES[(mnemonic, mode)], operands, self.origin+self.size, line))
        self.size += _LENGTH[mode]

    def value(self, expression):
        names = dict(self.labels, lo=lambda v: v & 255, hi=lambda v: (v >> 8) & 255)
        expression = re.sub(r'\$([0-9a-fA-F]+)', r'0x\1', expression)
        return int(eval(expression, {'__builtins__': {}}, names))

    def assemble(self):
        out = bytearray()
        for item in self.items:
            if item[0] == 'data':
                out += item[1];continue
            _, code, operands, pc, line = item
            out.append(code)
            for kind, expression in operands:
                value = self.value(expression)
                if kind in ('rel', 'rel3'):
                    displacement = value-(pc+(2 if kind == 'rel' else 3))
                    if not -128 <= displacement <= 127:
                        raise ValueError(f'branch out of range: {line}')
                    out.append(displacement & 255)
                elif kind == 'byte':
                    if not 0 <= value <= 255:
                        raise ValueError(f'byte operand out of range: {line}')
                    out.append(value)
                else:
                    if not 0 <= value <= 65535:
                        raise ValueError(f'word operand out of range: {line}')
                    out += value.to_bytes(2, 'little')
        return bytes(out)


# --------------------------------------------------------------------- font

CHARS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ :-.=/?()+'
SPACE = CHARS.index(' ')
# Authored 5x7 glyphs, one string per row ('#' = lit).
GLYPHS = '''
.###. ..#.. .###. .###. ...#. ##### .###. ##### .###. .###.
#...# .##.. #...# #...# ..##. #.... #.... ....# #...# #...#
#..## ..#.. ....# ....# .#.#. ####. #.... ...#. #...# #...#
#.#.# ..#.. ..##. ..##. #..#. ....# ####. ..#.. .###. .####
##..# ..#.. .#... ....# ##### ....# #...# .#... #...# ....#
#...# ..#.. #.... #...# ...#. #...# #...# .#... #...# ....#
.###. .###. ##### .###. ...#. .###. .###. .#... .###. .###.

.###. ####. .###. ####. ##### ##### .###. #...# .###. ..###
#...# #...# #...# #...# #.... #.... #...# #...# ..#.. ...#.
#...# #...# #.... #...# #.... #.... #.... #...# ..#.. ...#.
##### ####. #.... #...# ####. ####. #.### ##### ..#.. ...#.
#...# #...# #.... #...# #.... #.... #...# #...# ..#.. ...#.
#...# #...# #...# #...# #.... #.... #...# #...# ..#.. #..#.
#...# ####. .###. ####. ##### #.... .###. #...# .###. .##..

#...# #.... #...# #...# .###. ####. .###. ####. .###. #####
#..#. #.... ##.## ##..# #...# #...# #...# #...# #...# ..#..
#.#.. #.... #.#.# #.#.# #...# #...# #...# #...# #.... ..#..
##... #.... #.#.# #..## #...# ####. #...# ####. .###. ..#..
#.#.. #.... #...# #...# #...# #.... #.#.# #.#.. ....# ..#..
#..#. #.... #...# #...# #...# #.... #..#. #..#. #...# ..#..
#...# ##### #...# #...# .###. #.... .##.# #...# .###. ..#..

#...# #...# #...# #...# #...# ##### ..... ..... ..... .....
#...# #...# #...# #...# #...# ....# ..... ..#.. ..... .....
#...# #...# #...# .#.#. .#.#. ...#. ..... ..... ..... .....
#...# #...# #.#.# ..#.. ..#.. ..#.. ..... ..... ##### .....
#...# #...# #.#.# .#.#. ..#.. .#... ..... ..... ..... .....
#...# .#.#. ##.## #...# ..#.. #.... ..... ..#.. ..... ..##.
.###. ..#.. #...# #...# ..#.. ##### ..... ..... ..... ..##.

..... ....# .###. ...#. .#... .....
..... ...#. #...# ..#.. ..#.. ..#..
##### ...#. ....# .#... ...#. ..#..
..... ..#.. ...#. .#... ...#. #####
##### .#... ..#.. .#... ...#. ..#..
..... .#... ..... ..#.. ..#.. ..#..
..... #.... ..#.. ...#. .#... .....
'''


def font_rows():
    """Each glyph as eight row bytes (bit 7 = leftmost pixel)."""
    blocks = [block.split('\n') for block in GLYPHS.strip().split('\n\n')]
    glyphs = []
    for block in blocks:
        columns = [row.split() for row in block]
        for index in range(len(columns[0])):
            rows = []
            for row in columns:
                bits = 0
                for x, pixel in enumerate(row[index]):
                    if pixel == '#':
                        bits |= 0x40 >> x  # Column 1..5 of the 8-pixel cell.
                rows.append(bits)
            glyphs.append(rows+[0])
    if len(glyphs) != len(CHARS):
        raise ValueError(f'{len(glyphs)} glyphs for {len(CHARS)} characters')
    if len({tuple(g) for g in glyphs}) != len(glyphs):
        raise ValueError('two glyphs share a bitmap')
    return glyphs


def encode(text):
    return bytes(CHARS.index(c) for c in text.upper())+b'\xff'


# ------------------------------------------------------------------ program

# Zero page (logical $20xx with MPR1 = $F8).
ZP = dict(ptr=0x00, cnt=0x02, tmp=0x04, frames=0x05, vce=0x06, phase=0x07, word=0x08,
          hiwrite=0x10, hiread=0x12, dma_status=0x14, dma_count=0x15, long_frames=0x17,
          long_head=0x18, long_tail=0x1A, lines=0x20, tap=0x30)
BAND_INDEX_ROWS = (16, 17)   # Whole-frame two-plane CG1: colour index mapping.
BAND_LATCH_ROWS = (20, 21)   # CG0 inside the band only: per-line vs per-frame latch.
BAND_TILE = 0x300            # VRAM $3000.
FONT_TILE = 0x100            # VRAM $1000.
RCR_BASE = 64

# VCE colours are GRB 3:3:3.
def grb(g, r, b):
    return (g << 6) | (r << 3) | b


WHITE, BLACK = grb(7, 7, 7), 0
GREY, RED, GREEN, BLUE, MAGENTA = grb(4, 4, 4), grb(0, 7, 0), grb(7, 0, 0), grb(0, 0, 7), grb(0, 7, 7)


def program():
    a = Assembler(0xE000)
    a.labels.update({k: v for k, v in ZP.items()})
    glyphs = font_rows()
    reg = lambda r, v: f'st0 #{r}\nst1 #{v & 255}\nst2 #{v >> 8}\n'

    def vram_write(address):
        return reg(0, address)+'st0 #2\n'

    def vram_read(address, low, high):
        # MARR, a settle delay, then the buffered word.
        return reg(1, address)+f'''nop
nop
nop
nop
st0 #2
lda $0002
sta <{low}
lda $0003
sta <{high}
'''

    def text(row, col, label):
        return vram_write(row*32+col)+f'''lda #lo({label})
sta <ptr
lda #hi({label})
sta <ptr+1
jsr puts
'''

    def hex_at(row, col, *cells):
        return vram_write(row*32+col)+''.join(
            (f'lda <{c}\njsr puthex\n' if c != ' ' else f'lda #{SPACE}\njsr putc\n') for c in cells)

    strings = {}
    def string(value):
        name = f's{len(strings)}'
        strings[name] = value
        return name

    a(f'''
reset:  sei
        csh
        cld
        ldx #$ff
        txs
        lda #$ff
        tam #1
        lda #$f8
        tam #2
        lda #$07
        sta $1402        ; All interrupt sources masked.
        stz $0c01        ; Timer off.
        stz $0400        ; VCE: 5.37 MHz dots, 262 lines, colour.
        cla
        tax
zeroz:  stz <0,x
        inx
        bne zeroz
''')
    # VDC: display off while VRAM is prepared; 256 x 240, 32 x 32 map.
    for r, v in ((5, 0), (6, 0), (7, 0), (8, 0), (9, 0), (10, 0x0202), (11, 0x041F),
                 (12, 0x0F02), (13, 0x00EF), (14, 0x0003), (15, 0)):
        a(reg(r, v))
    # Clear VRAM; the map gets the space glyph.
    a(vram_write(0)+f'''
        ldy #4
        clx
bat:    st1 #{FONT_TILE+SPACE & 255}
        st2 #{FONT_TILE+SPACE >> 8}
        inx
        bne bat
        dey
        bne bat
        ldy #124
clear:  st1 #0
        st2 #0
        inx
        bne clear
        dey
        bne clear
''')
    # Font: planes 0 and 2 both carry the glyph, so the text reads the same
    # in four-plane mode and either two-plane selection.
    a(vram_write(FONT_TILE*16)+'''
        lda #lo(font)
        sta <ptr
        lda #hi(font)
        sta <ptr+1
        ldx #{n}
glyph:  cly
gl1:    lda (<ptr),y
        sta $0002
        st2 #0
        iny
        cpy #8
        bne gl1
        cly
gl2:    lda (<ptr),y
        sta $0002
        st2 #0
        iny
        cpy #8
        bne gl2
        lda <ptr
        clc
        adc #8
        sta <ptr
        bcc gl3
        inc <ptr+1
gl3:    dex
        bne glyph
'''.replace('{n}', str(len(glyphs))))
    # Band tile: planes 0-1 give colour 1 everywhere; planes 2-3 give
    # 0,0,1,1,2,2,3,3 across each row.
    a(vram_write(BAND_TILE*16)+'''
        ldx #8
bt1:    st1 #$ff
        st2 #$00
        dex
        bne bt1
        ldx #8
bt2:    st1 #$33
        st2 #$0f
        dex
        bne bt2
''')
    # Palettes. 0: text white in colours 1, 4 and 5. 1: band colours.
    palette = [BLACK]*32
    for i in (1, 4, 5):
        palette[i] = WHITE
    band = [MAGENTA]*16
    band[0], band[1], band[2], band[3] = BLACK, GREY, RED, RED
    for i in (4, 8, 12):
        band[i] = GREEN
    for i in (5, 9, 13):
        band[i] = BLUE
    palette[16:32] = band
    a('stz $0402\nstz $0403\n')
    for colour in palette:
        a(f'lda #{colour & 255}\nsta $0404\nlda #{colour >> 8}\nsta $0405\n')
    # Sprite colour 0 ($100) is the overscan border on some machines.
    a('stz $0402\nlda #1\nsta $0403\nstz $0404\nstz $0405\n')

    # ---- Test 1: VRAM above word $7FFF (display off).
    a(vram_write(0x2000)+'st1 #$11\nst2 #$11\nst1 #$22\nst2 #$22\nst1 #$33\nst2 #$33\n')
    a(vram_write(0xA000)+'st1 #$ef\nst2 #$be\n')
    a(vram_read(0x2000, 'hiwrite', 'hiwrite+1'))
    a(vram_read(0x2001, 'tmp', 'tmp'))      # Leaves $2002 prefetched: the last word read.
    a(vram_read(0xA000, 'hiread', 'hiread+1'))

    # DMA source $4000-$5FFF holds 1..$2000.
    a(vram_write(0x4000)+'''
        lda #1
        sta <word
        stz <word+1
fill:   lda <word
        sta $0002
        lda <word+1
        sta $0003
        inc <word
        bne fill2
        inc <word+1
fill2:  lda <word
        cmp #1
        bne fill
        lda <word+1
        cmp #$20
        bne fill
''')
    # Display on (background only), status flags for RCR, VBlank and VRAM DMA
    # end; the CPU interrupt stays masked, so the program polls.
    a(reg(15, 0x0002)+reg(6, RCR_BASE+100)+reg(5, 0x008C)+'lda $0000\n')

    # ---- Test 2: 16-word VRAM DMA started on line 100 with the display on.
    a(f'''
        lda #$20
        jsr wait
        lda #$04
        jsr wait
{reg(0x10, 0x4000)}{reg(0x11, 0x6000)}{reg(0x12, 0x000F)}
        stz <cnt
        stz <cnt+1
dma1:   lda $0000
        and #$30
        bne dma1e
        inc <cnt
        bne dma1
        inc <cnt+1
        bne dma1
dma1e:  sta <dma_status
        lda <cnt
        sta <dma_count
        lda <cnt+1
        sta <dma_count+1
''')
    # ---- Test 3: 8,192-word DMA started at VBlank: frames until it ends.
    a(f'''
        lda #$20
        jsr wait
{reg(0x10, 0x4000)}{reg(0x11, 0x6000)}{reg(0x12, 0x1FFF)}
        stz <frames
dma2:   lda $0000
        tax
        and #$10
        bne dma2e
        txa
        and #$20
        beq dma2
        inc <frames
        lda <frames
        cmp #30
        bne dma2
dma2e:  lda <frames
        sta <long_frames
''')
    a(vram_read(0x6000, 'long_head', 'long_head+1'))
    a(vram_read(0x7FFF, 'long_tail', 'long_tail+1'))

    # ---- Test 4: VCE 262/263-line bit written on line 100 of frames 1-2,
    # cleared on frame 3. Five frames, counted in polling-loop passes.
    a('lda #$20\njsr wait\n')
    for frame, value in enumerate((0, 4, 4, 0, 0)):
        a(f'''
        lda #{value}
        sta <vce
        jsr frame
        lda <cnt
        sta <lines+{2*frame}
        lda <cnt+1
        sta <lines+{2*frame+1}
''')
    a('stz $0400\n')

    # ---- Test 5: multitap ports 1-8, directions in the high nibble.
    a('lda #$01\nsta $1000\nlda #$03\nsta $1000\njsr pad\n')
    for port in range(8):
        a(f'''
        lda #$01
        sta $1000
        jsr pad
        lda $1000
        and #$0f
        asl a
        asl a
        asl a
        asl a
        sta <tmp
        stz $1000
        jsr pad
        lda $1000
        and #$0f
        ora <tmp
        sta <tap+{port}
''')

    # ---- Results. Display off while printing, so no access-slot limits apply.
    a(reg(5, 0))
    rows = [(1, 1, TITLE), (3, 1, 'VRAM HI WRITE'), (4, 1, 'VRAM HI READ'),
            (6, 1, 'DMA LINE 100'), (7, 1, 'DMA LONG'), (9, 1, 'FRAME LINES 0 4 4 0 0'),
            (12, 1, 'MULTITAP 1-8'), (15, 1, '4 COLOUR INDEX'), (19, 1, '4 COLOUR LATCH'),
            (24, 1, 'INDEX GREEN=MANUAL RED=LOW'), (25, 1, 'BLUE=NO TWO-PLANE MODE'),
            (26, 1, 'LATCH GREY=PER LINE')]
    for row, col, value in rows:
        a(text(row, col, string(value)))
    a(hex_at(3, 15, 'hiwrite+1', 'hiwrite'))
    a(hex_at(4, 15, 'hiread+1', 'hiread'))
    a(hex_at(6, 15, 'dma_status', ' ', 'dma_count+1', 'dma_count'))
    a(hex_at(7, 15, 'long_frames', ' ', 'long_head+1', 'long_head', ' ', 'long_tail+1', 'long_tail'))
    a(hex_at(10, 1, *sum((([f'lines+{2*i+1}', f'lines+{2*i}'] + ([' '] if i < 4 else [])) for i in range(5)), [])))
    a(hex_at(13, 1, *sum((([f'tap+{i}'] + ([' '] if i < 7 else [])) for i in range(8)), [])))
    for row in BAND_INDEX_ROWS+BAND_LATCH_ROWS:
        a(vram_write(row*32)+f'''
        ldx #32
band{row}: st1 #{BAND_TILE & 255}
        st2 #{(BAND_TILE >> 8) | 0x10}
        dex
        bne band{row}
''')
    # Whole frame two-plane CG1; the RCR handler switches to CG0 for the
    # latch band and back to CG1 after it.
    a(reg(9, 0x0083)+reg(6, RCR_BASE+8*BAND_LATCH_ROWS[0]-1)+reg(5, 0x0084)+'''
        stz <phase
        lda $0000
        lda #$05
        sta $1402        ; VDC interrupt only.
        cli
idle:   bra idle

irq1:   pha
        lda $0000
        and #$04
        beq irqe
        lda <phase
        bne late
''' + reg(9, 0x0003) + reg(6, RCR_BASE+8*(BAND_LATCH_ROWS[1]+1)-1) + '''
        lda #1
        sta <phase
        pla
        rti
late:
''' + reg(9, 0x0083) + reg(6, RCR_BASE+8*BAND_LATCH_ROWS[0]-1) + '''
        stz <phase
irqe:   pla
        rti

; wait: poll VDC status until a bit of A is set.
wait:   sta <tmp
wait1:  lda $0000
        and <tmp
        beq wait1
        rts

; frame: count polling passes up to the next VBlank, writing <vce to the
; VCE control register when the RCR on line 100 arrives.
frame:  stz <cnt
        stz <cnt+1
fr1:    lda $0000
        tax
        and #$20
        bne fr3
        txa
        and #$04
        beq fr2
        lda <vce
        sta $0400
fr2:    inc <cnt
        bne fr1
        inc <cnt+1
        bra fr1
fr3:    rts

; pad: let the joypad port settle after a write.
pad:    pha
        pla
        nop
        nop
        rts

puthex: pha
        lsr a
        lsr a
        lsr a
        lsr a
        jsr putc
        pla
        and #$0f
putc:   sta $0002
        lda #1
        sta $0003
        rts

puts:   cly
puts1:  lda (<ptr),y
        cmp #$ff
        beq puts2
        sta $0002
        lda #1
        sta $0003
        iny
        bra puts1
puts2:  rts

nothing: rti
''')
    a.label('font')
    for rows_ in glyphs:
        a.data(rows_)
    for name, value in strings.items():
        a.label(name)
        a.data(encode(value))
    code = a.assemble()
    if len(code) > 8192-10:
        raise ValueError('program does not fit in one bank')
    rom = bytearray(b'\xff'*8192)
    rom[:len(code)] = code
    vectors = [a.labels['nothing'], a.labels['irq1'], a.labels['nothing'], a.labels['nothing'], a.labels['reset']]
    for index, target in enumerate(vectors):  # IRQ2, IRQ1, timer, NMI, reset.
        rom[0x1FF6+2*index:0x1FF8+2*index] = target.to_bytes(2, 'little')
    return bytes(rom)


# ------------------------------------------------------------------ decoder

def read_picture(path):
    data = Path(path).read_bytes()
    if data[:2] == b'P6':
        parts = data.split(maxsplit=4)
        width, height = int(parts[1]), int(parts[2])
        return width, height, parts[4][:width*height*3]
    from scripts.scanline_reference import decode_png
    width, height, rgb = decode_png(data)
    return width, height, bytes(rgb)


def colour_name(r, g, b):
    if r > 200 and g > 200 and b > 200:
        return 'white'
    if max(r, g, b) < 60:
        return 'black'
    if abs(r-g) < 40 and abs(g-b) < 40:
        return 'grey'
    if g > 150 and r < 110 and b < 110:
        return 'green'
    if r > 150 and g < 110 and b < 110:
        return 'red'
    if b > 150 and r < 110 and g < 110:
        return 'blue'
    if r > 150 and b > 150 and g < 110:
        return 'magenta'
    return 'other'


def decode(width, height, rgb):
    """Read the result text and classify both bands."""
    lit = [[sum(rgb[(y*width+x)*3:(y*width+x)*3+3]) > 600 for x in range(width)] for y in range(height)]
    glyphs = {tuple(rows): c for c, rows in zip(CHARS, font_rows())}

    def cell(ox, oy):
        # Pixels outside the picture (a capture cropped through a text row)
        # are left out of the comparison; the visible ones must pick one glyph.
        rows, masks = [], []
        for y in range(8):
            bits = mask = 0
            for x in range(8):
                px, py = ox+x, oy+y
                if 0 <= px < width and 0 <= py < height:
                    mask |= 0x80 >> x
                    if lit[py][px]:
                        bits |= 0x80 >> x
            rows.append(bits);masks.append(mask)
        if all(m == 255 for m in masks):
            return glyphs.get(tuple(rows), '#')
        matches = [c for g, c in glyphs.items() if all((gr & m) == r for gr, m, r in zip(g, masks, rows))]
        return matches[0] if len(matches) == 1 else '#'

    shapes = dict(zip(CHARS, font_rows()))

    def shows(ox, oy, char):
        # The known glyph agrees with every visible pixel of the cell.
        for y, bits in enumerate(shapes[char]):
            for x in range(8):
                px, py = ox+x, oy+y
                if 0 <= px < width and 0 <= py < height and lit[py][px] != bool(bits & (0x80 >> x)):
                    return False
        return True

    def line(ox, oy, row, length=31):
        return ''.join(cell(ox+8*col, oy+8*row) for col in range(1, 1+length)).rstrip()

    # The display can sit anywhere in a capture (crops and borders differ by
    # machine): find the title's first glyph, then confirm the whole title.
    origin = None
    # At least five of the title's seven glyph rows (and columns from the
    # second glyph on) must be inside the picture, so blank margins can't match.
    for oy in range(-10, min(height, 48)):
        for ox in range(-10, min(width, 48)):
            if all(shows(ox+8*(1+i), oy+8, c) for i, c in enumerate(TITLE)):
                origin = (ox, oy);break
        if origin:
            break
    if not origin:
        raise ValueError('title row not found')
    ox, oy = origin
    text = {row: line(ox, oy, row) for row in range(30)}

    def band(rows):
        seen = {}
        for row in rows:
            for y in range(oy+8*row+2, oy+8*row+6):
                for x in range(ox+8, ox+8*31):
                    if 0 <= x < width and 0 <= y < height:
                        name = colour_name(*rgb[(y*width+x)*3:(y*width+x)*3+3])
                        seen[name] = seen.get(name, 0)+1
        return seen

    def words(row, start):
        return text[row][start:].split()

    result = dict(origin=list(origin), lines={k: v for k, v in text.items() if v})
    try:
        result['vram_high_write_readback'] = words(3, 14)[0]
        result['vram_high_read'] = words(4, 14)[0]
        status, count = words(6, 14)
        result['dma_line100'] = dict(status=status, polls=count)
        frames, head, tail = words(7, 14)
        result['dma_long'] = dict(frames=frames, head=head, tail=tail)
        result['frame_polls'] = words(10, 0)
        result['multitap'] = words(13, 0)
    except (IndexError, ValueError) as error:
        raise ValueError(f'unreadable result text: {error}') from error
    result['band_index'] = band(BAND_INDEX_ROWS)
    result['band_latch'] = band(BAND_LATCH_ROWS)
    return result


def interpret(result):
    """Plain-language reading of the decoded values."""
    notes = {}
    write = result['vram_high_write_readback']
    notes['vram_high_write'] = {'1111': 'ignored', 'BEEF': 'mirrored to the low half'}.get(write, f'unexpected {write}')
    read = result['vram_high_read']
    notes['vram_high_read'] = {'3333': 'open bus (last word read)', '2222': 'last word returned',
                               '1111': 'mirror of $2000', '0000': 'zero'}.get(read, f'other {read}')
    status = int(result['dma_line100']['status'], 16)
    notes['dma_start'] = ('ran during active display (ended before VBlank)' if status & 0x10 and not status & 0x20 else
                          'waited (VBlank came first)' if status & 0x20 and not status & 0x10 else 'ambiguous')
    frames = int(result['dma_long']['frames'], 16)
    complete = result['dma_long']['tail'] == '2000' and result['dma_long']['head'] == '0001'
    notes['dma_display_start'] = ('never ended within 30 frames (cancelled)' if frames >= 30 else
                                  f'ended after {frames} VBlank(s) ({"complete" if complete else "incomplete copy"})')
    polls = [int(v, 16) for v in result['frame_polls']]
    base = polls[0] or 1
    longer = [round(p/base, 4) > 1.002 for p in polls]
    # Each count spans VBlank to VBlank, so a write on line 100 of window k
    # can only change where frame k ends, which falls in window k+1.
    notes['vce_263'] = {(False, False, True, True, False): 'applies at once (frame being drawn)',
                        (False, False, False, True, True): 'applies from the next field'}.get(
                            tuple(longer), f'pattern {longer}')
    notes['multitap_after_five'] = result['multitap'][5:]  # Without a tap every port reads pad 1.
    def band(seen):
        lit = {k: v for k, v in seen.items() if k not in ('black',)}
        for name, meaning in (('green', 'planes 2-3 in bits 2-3 (manual)'), ('red', 'planes 2-3 in bits 0-1'),
                              ('blue', 'four planes (mode not implemented)')):
            if lit.get(name, 0) > sum(lit.values())//4:
                return meaning
        if set(lit) == {'grey'}:
            return 'planes 0-1 (CG0)'
        return f'unclassified {seen}'
    notes['four_colour_index'] = band(result['band_index'])
    latch = band(result['band_latch'])
    notes['four_colour_latch'] = ('not measurable (no two-plane mode)' if notes['four_colour_index'].startswith('four planes') else
                                  'per line' if latch == 'planes 0-1 (CG0)' else
                                  'per frame' if latch == notes['four_colour_index'] else latch)
    return notes


# ---------------------------------------------------------------------- run

def run_ours(headless, rom, out, frames=FRAMES):
    picture = out/'ours.ppm'
    if picture.exists():
        picture.unlink()
    command = [str(headless), '--hucard-reset', 'base', str(rom), '4000000000', str(frames*TICKS_PER_FRAME),
               'hybrid', '--video-output', 'continuous', '--frame-out', str(picture)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not picture.exists():
        raise RuntimeError(f'runtime failed\n{result.stderr[-2000:]}')
    return picture


def run_gear(gear, rom, out, frames=FRAMES):
    from scripts.reference_geargrafx import Mcp
    host = out/'gear-host';host.mkdir(parents=True, exist_ok=True)
    for name in ('Geargrafx.exe', 'SDL3.dll', 'gamecontrollerdb.txt'):
        shutil.copyfile(Path(gear).parent/name, host/name)
    (host/'portable.ini').write_text('', encoding='ascii')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0));port = sock.getsockname()[1]
    environment = dict(os.environ, SDL_VIDEODRIVER='dummy', SDL_RENDER_DRIVER='software', SDL_AUDIODRIVER='dummy')
    log = (out/'gear-process.log').open('wb')
    process = subprocess.Popen([str(host/'Geargrafx.exe'), '--headless', '--portable', '--mcp-http', '--mcp-http-port', str(port)],
                               cwd=host, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    client = Mcp(port)
    try:
        for _ in range(200):
            if process.poll() is not None:
                raise RuntimeError('Geargrafx exited')
            try:
                client.rpc('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                                          'clientInfo': {'name': 'hardware-rules-rom', 'version': '1'}});break
            except OSError:
                time.sleep(.05)
        else:
            raise RuntimeError('Geargrafx startup deadline')
        client.rpc('notifications/initialized')
        client.call('load_media', file_path=str(Path(rom).resolve()))
        client.call('debug_step_frame', frames=frames, mode='sync')
        captured = client.rpc('tools/call', {'name': 'get_screenshot', 'arguments': {}})
        blocks = [b for b in captured.get('content', []) if b.get('type') == 'image']
        if len(blocks) != 1:
            raise RuntimeError('Geargrafx screenshot missing')
        picture = out/'gear.png'
        picture.write_bytes(base64.b64decode(blocks[0]['data'], validate=True))
        return picture
    finally:
        process.terminate();process.wait(10);log.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    b = commands.add_parser('build');b.add_argument('out', type=Path)
    d = commands.add_parser('decode');d.add_argument('picture', type=Path)
    r = commands.add_parser('run')
    r.add_argument('--headless', type=Path, required=True)
    r.add_argument('--gear', type=Path)
    r.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'build':
        args.out.write_bytes(program());print(args.out)
    elif args.command == 'decode':
        result = decode(*read_picture(args.picture))
        print(json.dumps(dict(result, interpretation=interpret(result)), indent=1))
    else:
        out = args.out.resolve();out.mkdir(parents=True, exist_ok=True)
        rom = out/'hardware-rules.pce';rom.write_bytes(program())
        report = {}
        pictures = {'ours': run_ours(args.headless, rom, out)}
        if args.gear:
            pictures['geargrafx'] = run_gear(args.gear, rom, out)
        for name, picture in pictures.items():
            result = decode(*read_picture(picture))
            report[name] = dict(result, interpretation=interpret(result))
        (out/'report.json').write_text(json.dumps(report, indent=1)+'\n', encoding='utf-8')
        for name, row in report.items():
            print(name)
            for key, value in row['interpretation'].items():
                print(f'  {key}: {value}')


if __name__ == '__main__':
    main()
