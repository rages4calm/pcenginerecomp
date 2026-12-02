"""Build John Brandwood's HuC hardware-test HuCARDs and compare their screens.

The test programs in pce-devel/huc (examples/asm/elmer, Boost Software License
1.0) were written to compare emulators with real PC Engine consoles: each runs
a timing measurement and prints the result. This script builds PCEAS from a
pinned HuC checkout, assembles the tests, then runs each ROM in this runtime and
in an unmodified Geargrafx oracle and records both screens side by side.

It is an optional private reference workflow, not hardware qualification and
not a public test: the outputs live under .local/, and agreement with Geargrafx
is independent-emulator evidence only. Hardware numbers need a real console.
Nothing from HuC is vendored; the checkout path is supplied by the caller.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.reference_geargrafx import Mcp

PINNED_HUC = '0230c17'  # pce-devel/huc, 2026-11-03.
# HuCARD tests that need only the base HuCARD profile (no CD unit or ADPCM).
TESTS = ('dmatest', 'mwrtest', 'tiatest', 'rcrtest', 'buftest')
PCEAS_SOURCES = ('main.c input.c assemble.c expr.c code.c command.c macro.c func.c proc.c symbol.c '
                 'pcx.c output.c crc.c pce.c map.c mml.c nes.c atari.c xgetopt.c').split()
AFLAGS = ['--newproc', '--strip', '-m', '-l', '2', '-S', '-gA', '--raw']
TICKS_PER_FRAME = 1364 * 262


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(value, message):
    if not value:
        raise SystemExit(message)


def build(args):
    huc = args.huc.resolve()
    elmer = huc/'examples/asm/elmer'
    require((elmer/'LICENSE_1_0.txt').is_file(), 'Not a HuC checkout with the Boost-licensed elmer examples')
    commit = subprocess.run(['git', '-C', str(huc), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    if not commit.startswith(PINNED_HUC) and not args.any_commit:
        raise SystemExit(f'HuC checkout is {commit[:7]}, pinned {PINNED_HUC} (use --any-commit to override)')
    out = args.out.resolve();out.mkdir(parents=True, exist_ok=True)
    source = huc/'src/mkit/as'
    pceas = out/('pceas.exe' if os.name == 'nt' else 'pceas')
    command = [args.cc, '-O2', '-w', '-D_CRT_SECURE_NO_WARNINGS', '-DPNG_USER_CONFIG', '-DNO_GZCOMPRESS', '-DZ_SOLO',
               '-DNO_GZIP', f'-DGIT_VERSION="{commit[:7]}"', '-DGIT_DATE="pinned"', '-Ipngreadwrite', '-Isalvador',
               *PCEAS_SOURCES, *sorted(str(p.relative_to(source)) for p in (source/'pngreadwrite').glob('*.c')),
               *sorted(str(p.relative_to(source)) for p in (source/'salvador').glob('*.c')), '-o', str(pceas)]
    subprocess.run(command, cwd=source, check=True)
    include = os.pathsep.join(str(elmer/name) for name in ('include', 'font', 'data')) + os.pathsep + str(huc/'include/hucc')
    roms = {}
    for test in TESTS:
        folder = elmer/f'rom-bare-{test}'
        result = subprocess.run([str(pceas), *AFLAGS, f'{test}.asm'], cwd=folder, capture_output=True, text=True,
                                env=dict(os.environ, PCE_INCLUDE=include))
        require(result.returncode == 0, f'{test} failed to assemble:\n{result.stdout[-2000:]}{result.stderr[-2000:]}')
        rom = out/f'{test}.pce';shutil.copyfile(folder/f'{test}.pce', rom)
        roms[test] = dict(path=rom.name, sha256=sha256(rom), source_sha256=sha256(folder/f'{test}.asm'))
    manifest = dict(schema=1, huc_commit=commit, pceas_sha256=sha256(pceas), roms=roms,
                    license='Boost Software License 1.0 (examples/asm/elmer); built from source, not redistributed')
    (out/'manifest.json').write_text(json.dumps(manifest, indent=1)+'\n', encoding='utf-8')
    print(json.dumps(manifest, indent=1))


def read_ppm(path):
    data = Path(path).read_bytes()
    parts = data.split(maxsplit=4)
    require(parts[0] == b'P6' and parts[3] == b'255', 'Unexpected frame format')
    width, height = int(parts[1]), int(parts[2])
    return width, height, parts[4][:width*height*3]


def write_png(path, width, height, rgb):
    import struct, zlib
    rows = b''.join(b'\0' + rgb[y*width*3:(y+1)*width*3] for y in range(height))
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def text_mask(width, height, rgb):
    """Foreground bitmap: bright pixels (the tests print light text on a dark
    background), so borders, crops and small palette differences do not matter."""
    return [[sum(rgb[(y*width+x)*3:(y*width+x)*3+3]) > 3*112 for x in range(width)] for y in range(height)]


def align(ours, gear):
    """Best placement of the reference picture over ours (crops differ by
    emulator and resolution), then the 8-line text rows whose bright pixels
    disagree anywhere in the overlap."""
    def score(dx, dy):
        wrong = total = 0
        for y in range(max(0, -dy), min(len(ours), len(gear)-dy), 2):
            a, b = ours[y], gear[y+dy]
            for x in range(max(0, -dx), min(len(a), len(b)-dx), 2):
                total += 1;wrong += a[x] != b[x+dx]
        return wrong/total if total else 1.0
    def first(mask):
        rows = [y for y, row in enumerate(mask) if any(row)]
        return (min(row.index(True) for row in mask if any(row)), rows[0]) if rows else (0, 0)
    # Start from the first bright pixel on each side (the title line), then refine.
    (ox, oy), (gx, gy) = first(ours), first(gear)
    best = min(((gx-ox+i, gy-oy+j) for i in range(-8, 9) for j in range(-8, 9)), key=lambda o: (score(*o), abs(o[0]-gx+ox)+abs(o[1]-gy+oy)))
    dx, dy = best
    rows = set();area = 0
    for y in range(max(0, -dy), min(len(ours), len(gear)-dy)):
        for x in range(max(0, -dx), min(len(ours[y]), len(gear[y+dy])-dx)):
            area += 1
            if ours[y][x] != gear[y+dy][x+dx]:rows.add(y//8)
    return best, sorted(rows), area


# Joypad cases per test, each run from reset: a list of buttons pressed in turn.
# The tests read newly pressed buttons once per VBlank.
CASES = {
    'dmatest': {'default': [], 'test2': ['right'], 'test3': ['right', 'right'], 'last': ['left'],
                'mode2': ['down'], 'mode3': ['down', 'down']},
    'mwrtest': {'default': [], 'test2': ['right'], 'test3': ['right', 'right'], 'last': ['left'],
                'mode2': ['down'], 'mode3': ['down', 'down']},
    'tiatest': {'default': [], 'delay+1': ['up'], 'size+1': ['right'], 'mode': ['select'], 'sprites': ['run']},
    'rcrtest': {'default': [], 'delay+1': ['up'], 'delay-1': ['down'], 'resolution': ['select']},
    'buftest': {'default': []},
}
BUTTON_BITS = {'I': 0, 'II': 1, 'select': 2, 'run': 3, 'up': 4, 'right': 5, 'down': 6, 'left': 7}
FIRST_PRESS, HOLD, GAP = 120, 4, 40  # Frames.


def schedule(presses, frames):
    """(press frame, release frame) per button, and the total frames to run."""
    events = [(FIRST_PRESS+GAP*index, FIRST_PRESS+GAP*index+HOLD, button) for index, button in enumerate(presses)]
    return events, (events[-1][1]+frames if events else frames)


def run_case(client, args, rom, row, folder, presses):
    from scripts.scanline_reference import decode_png
    folder.mkdir(parents=True, exist_ok=True)
    events, total = schedule(presses, args.frames)
    if events:
        lines = ['PCE_INPUT 1', '0 0 0 0 0 0']
        for press, release, button in events:
            lines += [f'{press*TICKS_PER_FRAME} {1 << BUTTON_BITS[button]} 0 0 0 0', f'{release*TICKS_PER_FRAME} 0 0 0 0 0']
        (folder/'input.txt').write_text('\n'.join(lines)+'\n', encoding='ascii', newline='\n')
    client.call('load_media', file_path=str(rom))
    frame = 0
    for press, release, button in events:
        client.call('debug_step_frame', frames=press-frame, mode='sync')
        client.call('controller_button', player=1, button=button, action='press')
        client.call('debug_step_frame', frames=release-press, mode='sync')
        client.call('controller_button', player=1, button=button, action='release')
        frame = release
    client.call('debug_step_frame', frames=total-frame, mode='sync')
    captured = client.rpc('tools/call', {'name': 'get_screenshot', 'arguments': {}})
    blocks = [b for b in captured.get('content', []) if b.get('type') == 'image']
    require(len(blocks) == 1, f'{folder.name}: Geargrafx screenshot missing')
    (folder/'gear.png').write_bytes(base64.b64decode(blocks[0]['data'], validate=True))
    gear_width, gear_height, gear_rgb = decode_png((folder/'gear.png').read_bytes())
    gear_mask = text_mask(gear_width, gear_height, bytes(gear_rgb))
    # This runtime stops on a master-tick budget and exports the last completed
    # frame, Geargrafx on a frame count, so the two captures can be a frame or
    # two apart. Tests that alternate measurements per frame then show a
    # different phase, so accept the first of three consecutive frames that
    # agrees and record how many extra frames it took.
    for extra in range(3):
        ours = folder/'ours.ppm'
        if ours.exists():ours.unlink()
        command = [str(args.headless), '--hucard-reset', 'base', str(rom), '4000000000', str((total+extra)*TICKS_PER_FRAME),
                   'hybrid', '--video-output', 'continuous', '--frame-out', str(ours)]
        if events:command += ['--input-script', str(folder/'input.txt')]
        result = subprocess.run(command, capture_output=True, text=True)
        require(result.returncode == 0 and ours.exists(), f'{folder.name}: runtime failed\n{result.stderr[-2000:]}')
        width, height, rgb = read_ppm(ours)
        offset, rows, overlap = align(text_mask(width, height, rgb), gear_mask)
        if not rows:break
    write_png(folder/'ours.png', width, height, rgb)
    return dict(rom_sha256=row['sha256'], presses=presses, frames=total, ours_extra_frames=extra, ours=[width, height],
                gear=[gear_width, gear_height], gear_offset=list(offset), compared_area=overlap, differing_text_rows=rows)


def compare(args):
    manifest = json.loads((args.roms/'manifest.json').read_text(encoding='utf-8'))
    out = args.out.resolve();out.mkdir(parents=True, exist_ok=True)
    host = out/'gear-host';host.mkdir(exist_ok=True)
    for name in ('Geargrafx.exe', 'SDL3.dll', 'gamecontrollerdb.txt'):
        shutil.copyfile(args.gear.parent/name, host/name)
    (host/'portable.ini').write_text('', encoding='ascii')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0));port = sock.getsockname()[1]
    environment = dict(os.environ, SDL_VIDEODRIVER='dummy', SDL_RENDER_DRIVER='software', SDL_AUDIODRIVER='dummy')
    log = (out/'gear-process.log').open('wb')
    process = subprocess.Popen([str(host/'Geargrafx.exe'), '--headless', '--portable', '--mcp-http', '--mcp-http-port', str(port)],
                               cwd=host, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    client = Mcp(port);report = dict(schema=1, huc_commit=manifest['huc_commit'], frames=args.frames,
                                     gear_sha256=sha256(args.gear), headless_sha256=sha256(args.headless), tests={})
    try:
        for _ in range(200):
            if process.poll() is not None:raise SystemExit('Geargrafx exited')
            try:
                client.rpc('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                                          'clientInfo': {'name': 'huc-hardware-tests', 'version': '1'}});break
            except OSError:time.sleep(.05)
        else:raise SystemExit('Geargrafx startup deadline')
        client.rpc('notifications/initialized')
        for test, row in manifest['roms'].items():
            rom = (args.roms/row['path']).resolve()
            require(sha256(rom) == row['sha256'], f'{test} ROM differs from its manifest')
            for case, presses in CASES[test].items():
                report['tests'][f'{test}/{case}'] = run_case(client, args, rom, row, out/test/case, presses)
                outcome = report['tests'][f'{test}/{case}']
                print(f'{test}/{case}', f"offset {outcome['gear_offset']}",
                      'identical' if not outcome['differing_text_rows'] else f"differ at {outcome['differing_text_rows']}")
    finally:
        process.terminate();process.wait(10);log.close()
    (out/'report.json').write_text(json.dumps(report, indent=1)+'\n', encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    b = commands.add_parser('build', help='Build PCEAS from a pinned HuC checkout and assemble the tests')
    b.add_argument('--huc', type=Path, required=True)
    b.add_argument('--out', type=Path, required=True)
    b.add_argument('--cc', default=shutil.which('clang') or shutil.which('cc') or 'cc')
    b.add_argument('--any-commit', action='store_true')
    c = commands.add_parser('compare', help='Run each ROM here and in Geargrafx and record both screens')
    c.add_argument('--roms', type=Path, required=True)
    c.add_argument('--headless', type=Path, required=True)
    c.add_argument('--gear', type=Path, required=True)
    c.add_argument('--out', type=Path, required=True)
    c.add_argument('--frames', type=int, default=180)
    args = parser.parse_args(argv)
    build(args) if args.command == 'build' else compare(args)


if __name__ == '__main__':
    main()
