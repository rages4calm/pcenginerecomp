"""Source-bound input recordings and reproducible input-only replay cohorts.
"""
from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from .capture import integer
from .coverage_atlas import _BoundFile

FORMAT = 'pce-input-recording-1'
MAX_FRAMES = 10_000_000
MAX_RUNS = 1_000_000
MAX_RECORDING_BYTES = 64 * 1024 * 1024
MAX_TICK_EVENTS = 65536
MAX_TICK_SCRIPT_BYTES = 4 * 1024 * 1024
COHORTS = ('random', 'recorded_segments', 'random_no_menu')
GENERATOR = 'sha256-counter-input-v1'
MENU_MASK = 0xC


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _fields(value, expected, label):
    _require(type(value) is dict and set(value) == set(expected), 'Invalid '+label+' fields')


def _digest(value, length=64):
    _require(type(value) is str and re.fullmatch('[0-9a-f]{'+str(length)+'}', value) is not None,
             'Expected lowercase hexadecimal digest')


def canonical_bytes(value):
    try:
        parts = []; total = 0
        encoder = json.JSONEncoder(sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
        for part in encoder.iterencode(value):
            chunk = part.encode('ascii'); total += len(chunk)
            _require(total < MAX_RECORDING_BYTES, 'Recording exceeds 64 MiB')
            parts.append(chunk)
        raw = b''.join(parts)+b'\n'
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError('Invalid recording JSON') from error
    _require(len(raw) <= MAX_RECORDING_BYTES, 'Recording exceeds 64 MiB')
    return raw


def _json(raw):
    def pairs(items):
        result = {}
        for name, value in items:
            _require(name not in result, 'Duplicate JSON field')
            result[name] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError('Invalid recording JSON') from error


def _source(path):
    pin = _BoundFile(path, 8 * 1024 * 1024 * 1024)
    h = hashlib.sha1(); md5 = hashlib.md5(); sha256 = hashlib.sha256()
    with Path(path).open('rb') as stream:
        remaining = pin.snapshot.size_bytes
        while remaining:
            chunk = stream.read(min(1024*1024, remaining))
            _require(bool(chunk), 'Source changed during hash binding')
            h.update(chunk)
            md5.update(chunk)
            sha256.update(chunk)
            remaining -= len(chunk)
        _require(not stream.read(1), 'Source changed during hash binding')
    _require(sha256.hexdigest() == pin.snapshot.sha256, 'Source changed during hash binding')
    pin.revalidate()
    return dict(sha256=pin.snapshot.sha256, sha1=h.hexdigest(), md5=md5.hexdigest(),
                size_bytes=pin.snapshot.size_bytes, normalization='none'), pin


def _source_fields(value):
    _fields(value, {'sha256', 'sha1', 'md5', 'size_bytes', 'normalization'}, 'input source')
    _digest(value['sha256']); _digest(value['sha1'], 40); _digest(value['md5'], 32)
    integer(value['size_bytes'], 8*1024*1024*1024, 'source bytes', 1)
    _require(value['normalization'] == 'none', 'Input source normalization is unsupported')


def _append(result, frames, masks):
    if not frames:
        return
    masks = list(masks)
    if result and result[-1]['masks'] == masks:
        result[-1]['frames'] += frames
    else:
        _require(len(result) < MAX_RUNS, 'Input run count exceeds bound')
        result.append(dict(frames=frames, masks=masks))


def _runs(rows, *, canonical):
    _require(type(rows) in (list, tuple) and 1 <= len(rows) <= MAX_RUNS,
             'Expected one to one million input runs')
    ports = None; total = 0; result = []
    for row in rows:
        _fields(row, {'frames', 'masks'}, 'input run')
        frames = integer(row['frames'], MAX_FRAMES, 'input run frames', 1)
        masks = row['masks']
        _require(type(masks) is list and 1 <= len(masks) <= 5, 'Input masks require one to five ports')
        if ports is None:
            ports = len(masks)
        _require(len(masks) == ports, 'Input recording port count changes')
        for mask in masks:
            integer(mask, 4095, 'input mask')
        total += frames
        _require(total <= MAX_FRAMES, 'Input frame count exceeds bound')
        if canonical and result:
            _require(result[-1]['masks'] != masks, 'Adjacent identical input runs must be merged')
        _append(result, frames, masks)
    return ports, total, result


def make_recording(source_path, runs, *, origin=None):
    """Bind explicit ordinary button runs to an exact raw source file."""
    source, pin = _source(source_path)
    ports, total, rows = _runs(runs, canonical=False)
    origin = dict(kind='scripted', metadata={}) if origin is None else deepcopy(origin)
    _require(type(origin) is dict and origin.get('kind') == 'scripted', 'Recordings carry scripted origins only')
    value = dict(format=FORMAT, schema=1, source=source, ports=ports,
                 frame_count=total, runs=rows, origin=origin)
    value = validate_recording(value)
    pin.revalidate()
    return value


def validate_recording(value, source_path=None):
    _fields(value, {'format', 'schema', 'source', 'ports', 'frame_count', 'runs', 'origin'}, 'recording')
    _require(value['format'] == FORMAT and type(value['schema']) is int and value['schema'] == 1,
             'Unsupported input recording format')
    canonical_bytes(value)
    _source_fields(value['source'])
    _require(type(value['runs']) is list, 'Recording runs require a canonical list')
    ports, total, rows = _runs(value['runs'], canonical=True)
    integer(value['ports'], 5, 'recording ports', 1)
    integer(value['frame_count'], MAX_FRAMES, 'recording frames', 1)
    _require(ports == value['ports'] and total == value['frame_count'], 'Recording extent differs from runs')
    origin = value['origin']
    _require(type(origin) is dict, 'Input origin requires an object')
    if origin.get('kind') == 'scripted':
        _fields(origin, {'kind', 'metadata'}, 'scripted origin')
        _require(type(origin['metadata']) is dict and len(canonical_bytes(origin['metadata'])) <= 1024*1024,
                 'Scripted metadata exceeds bound')
    else:
        raise ValueError('Unsupported input recording origin')
    if source_path is not None:
        actual, pin = _source(source_path)
        _require(actual == value['source'], 'Input source binding mismatch')
        pin.revalidate()
    return value


def load_recording(path, source_path=None):
    pin = _BoundFile(path, MAX_RECORDING_BYTES)
    raw = _bounded_read(path, MAX_RECORDING_BYTES)
    value = validate_recording(_json(raw), source_path)
    _require(raw == canonical_bytes(value), 'Recording requires canonical JSON and LF')
    pin.revalidate()
    return value


def write_recording(value, path):
    value = validate_recording(value)
    with Path(path).open('xb') as stream:
        stream.write(canonical_bytes(value))
    return value


def write_tick_script(recording, path, *, frame_ticks, start_ticks=0):
    """Export ordinary buttons using a caller-qualified constant frame period.

    This does not infer variable raster timing or import states. The consumer must bind the resulting file as an asset.
    """
    value=validate_recording(recording)
    integer(frame_ticks,(1<<64)-1,'frame tick period',1)
    integer(start_ticks,(1<<64)-1,'initial input tick')
    end=start_ticks+value['frame_count']*frame_ticks
    _require(end<1<<64,'Input tick timeline overflows uint64')
    release=any(value['runs'][-1]['masks'])
    count=len(value['runs'])+int(release)
    _require(count<=MAX_TICK_EVENTS,'Extended input script event capacity exceeded')
    recording_sha=hashlib.sha256(canonical_bytes(value)).hexdigest()
    lines=['PCE_INPUT 2','# source_sha256 '+value['source']['sha256'],
           '# recording_sha256 '+recording_sha,
           '# caller_declared_frame_ticks '+str(frame_ticks)]
    cursor=start_ticks
    for row in value['runs']:
        masks=row['masks']+[0]*(5-value['ports'])
        lines.append(' '.join(map(str,[cursor,*masks])))
        cursor+=row['frames']*frame_ticks
    if release:lines.append(str(end)+' 0 0 0 0 0')
    raw=('\n'.join(lines)+'\n').encode('ascii')
    _require(len(raw)<=MAX_TICK_SCRIPT_BYTES,'Extended input script byte capacity exceeded')
    with Path(path).open('xb') as stream:stream.write(raw)
    return dict(format='PCE_INPUT 2',frame_count=value['frame_count'],events=count,
                frame_ticks=frame_ticks,start_ticks=start_ticks,end_ticks=end,
                recording_sha256=recording_sha,source_sha256=value['source']['sha256'],
                sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw),
                scope='Caller-qualified constant frame period; input-only export, no synchronization claim.')


def _index(value):
    ends = []; total = 0
    for row in value['runs']:
        total += row['frames']; ends.append(total)
    return ends


def masks_at(recording, frame):
    return InputTimeline(recording).masks_at(frame)


def _slice(recording, ends, start, frames):
    result = []; index = bisect_right(ends, start)
    while frames:
        take = min(frames, ends[index]-start)
        _append(result, take, recording['runs'][index]['masks'])
        start += take; frames -= take; index += 1
    return result


@dataclass(frozen=True, slots=True, init=False)
class InputTimeline:
    """Validated, detached immutable button timeline for repeated bounded chunks.

    It does not cache file admission or source verification. Controllers retain
    their own raw recording/source checks around a trial; edits to the caller's
    dictionary cannot alter an already admitted timeline.
    """
    ports: int
    frame_count: int
    runs: tuple
    ends: tuple

    def __init__(self, recording):
        value = validate_recording(recording)
        object.__setattr__(self, 'ports', value['ports'])
        object.__setattr__(self, 'frame_count', value['frame_count'])
        object.__setattr__(self, 'runs', tuple((r['frames'], tuple(r['masks'])) for r in value['runs']))
        object.__setattr__(self, 'ends', tuple(_index(value)))

    def masks_at(self, frame):
        integer(frame, self.frame_count-1, 'recording frame')
        return self.runs[bisect_right(self.ends, frame)][1]

    def slice_runs(self, start, frames):
        integer(start, self.frame_count-1, 'recording slice start')
        integer(frames, self.frame_count-start, 'recording slice frames', 1)
        result = []; index = bisect_right(self.ends, start)
        while frames:
            take = min(frames, self.ends[index]-start)
            _append(result, take, self.runs[index][1])
            start += take; frames -= take; index += 1
        return result

    def generate_runs(self, *, cohort, seed, start_frame, frames, hold_frames=30):
        return _generate_runs(self, cohort=cohort, seed=seed, start_frame=start_frame,
                              frames=frames, hold_frames=hold_frames)


def slice_runs(recording, start, frames):
    return InputTimeline(recording).slice_runs(start, frames)


def generate_runs(recording, *, cohort, seed, start_frame, frames, hold_frames=30):
    """Generate chunk-independent ordinary input; no machine state is changed.

    SHA256(domain || little-endian-u64 seed || ASCII cohort || NUL || u64
    absolute hold index) defines each hold block. Random masks use five LE-u16
    words masked to 12 bits. Recorded blocks select a little-endian-u64 modulo
    the recording length and preserve consecutive source frames, wrapping.
    """
    return InputTimeline(recording).generate_runs(cohort=cohort, seed=seed, start_frame=start_frame,
                                                 frames=frames, hold_frames=hold_frames)


def _generate_runs(timeline, *, cohort, seed, start_frame, frames, hold_frames):
    _require(cohort in COHORTS, 'Unsupported replay cohort')
    integer(seed, (1 << 64)-1, 'random seed')
    integer(start_frame, MAX_FRAMES-1, 'generated frame start')
    integer(frames, MAX_FRAMES-start_frame, 'generated frame count', 1)
    integer(hold_frames, MAX_FRAMES, 'input hold frames', 1)
    result = []; cursor = start_frame; remaining = frames
    while remaining:
        block, within = divmod(cursor, hold_frames)
        raw = hashlib.sha256(b'pce-replay-sha256-counter-input-v1\0'+seed.to_bytes(8, 'little')+
                             cohort.encode('ascii')+b'\0'+block.to_bytes(8, 'little')).digest()
        take = min(remaining, hold_frames-within)
        if cohort == 'recorded_segments':
            source = (int.from_bytes(raw[:8], 'little')+within) % timeline.frame_count
            left = take
            while left:
                length = min(left, timeline.frame_count-source)
                for row in timeline.slice_runs(source, length):
                    _append(result, row['frames'], row['masks'])
                left -= length; source = 0
        else:
            masks = [int.from_bytes(raw[2*p:2*p+2], 'little') & 4095 for p in range(timeline.ports)]
            if cohort == 'random_no_menu':
                masks = [mask & ~MENU_MASK for mask in masks]
            _append(result, take, masks)
        cursor += take; remaining -= take
    return result


def _bounded_read(path, maximum):
    with Path(path).open('rb') as stream:
        raw = stream.read(maximum+1)
    _require(len(raw) <= maximum, 'Input file exceeds bound')
    return raw


def main(argv=None):
    parser=argparse.ArgumentParser(description='Source-bound input-only replay recordings; no foreign states.')
    commands=parser.add_subparsers(dest='command',required=True)
    checked=commands.add_parser('validate',help='Validate a canonical recording and optional exact raw source binding.')
    checked.add_argument('recording');checked.add_argument('--source')
    ticks=commands.add_parser('export-ticks',help='Export PCE_INPUT 2 with an explicitly qualified constant frame period.')
    ticks.add_argument('recording');ticks.add_argument('--source');ticks.add_argument('--output',required=True)
    ticks.add_argument('--frame-ticks',required=True,type=int);ticks.add_argument('--start-ticks',type=int,default=0)
    args=parser.parse_args(argv)
    try:
        if args.command=='export-ticks':
            value=load_recording(args.recording,args.source)
            report=write_tick_script(value,args.output,frame_ticks=args.frame_ticks,start_ticks=args.start_ticks)
            print(json.dumps(dict(ok=True,source_verified=args.source is not None,**report),sort_keys=True))
            return 0
        else:
            value=load_recording(args.recording,args.source)
        summary=dict(ok=True,format=FORMAT,ports=value['ports'],frame_count=value['frame_count'],
                     run_count=len(value['runs']),source_sha256=value['source']['sha256'],
                     recording_sha256=hashlib.sha256(canonical_bytes(value)).hexdigest(),
                     origin=value['origin']['kind'],source_verified=args.source is not None,
                     scope='Input-only timeline; no emulator-state import or synchronization/coverage qualification.')
        print(json.dumps(summary,sort_keys=True))
        return 0
    except (ValueError,OSError) as error:
        print(json.dumps(dict(ok=False,error=str(error)),sort_keys=True),file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
