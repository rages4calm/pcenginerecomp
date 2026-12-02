"""First divergence, timing drift and per-PC cost errors between two access streams.

When a replay against a reference core desyncs at frame F, the frame comparator
(``replay_compare``) says *which frame and byte* differ. This module narrows it
to *which bus access* differs, using the method r043v/deepeel uses for its
SNES replays (rebuilt here from its description, not copied):

1. **First difference.** Walk both access streams in order and report the first
   access whose direction, address or value differs, with context on both sides.
2. **Timing.** Over the agreeing prefix, report the first access whose time
   (relative to each stream's first access) differs by more than a tolerance,
   and every point where that offset changes (``drift``): the access just before
   each change is the one whose cost differs.
3. **Cost summary.** Pair accesses by (PC, A, X, Y, SP) occurrence: the k-th
   occurrence on one side with the k-th on the other, only when the key occurs
   equally often on both (so polling loops cannot mis-pair). For consecutive
   pairs, the difference in elapsed time is charged to the earlier access's PC;
   PCs are ranked by median difference times observations.

Streams are a neutral tab-separated format, ``pce-access-stream-1``, so any core
can produce one: this toolkit's ``pce-bus-event-trace-1`` converts with
``from-bus-trace``; a BizHawk Lua producer is in ``scripts/bizhawk/``.

    # pce-access-stream-1 ticks_per_unit=1 source=<free text>
    <unit clock>\\t<R|W>\\t<pc>\\t<a>\\t<x>\\t<y>\\t<sp>\\t<address>\\t<value>

Numbers are hexadecimal except the clock (decimal). ``address`` is a logical
address or ``vdc0``/``vdc2``/``vdc3`` for ST0/ST1/ST2. Clocks are scaled to master
ticks with ``ticks_per_unit`` (1 for master ticks, 3 for 7.16 MHz CPU cycles).
Registers are those at the accessing instruction's start. This is diagnostic
evidence about two observers; it is not an electrical bus-cycle certificate.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import statistics

FORMAT = 'pce-access-stream-1'
MAX_EVENTS = 50_000_000


@dataclass(frozen=True)
class Access:
    ticks: int
    direction: str
    pc: int
    a: int
    x: int
    y: int
    sp: int
    address: str
    value: int

    def row(self):
        return dict(ticks=self.ticks, direction=self.direction, pc=f'{self.pc:04X}',
                    registers=dict(a=self.a, x=self.x, y=self.y, sp=self.sp),
                    address=self.address, value=self.value)


def _address(text):
    if text in ('vdc0', 'vdc2', 'vdc3'):
        return text
    value = int(text, 16)
    if not 0 <= value <= 0xFFFF:
        raise ValueError('Stream address out of range')
    return f'{value:04X}'


def parse_stream(text: str):
    """Header fields and accesses (clocks scaled to master ticks)."""
    lines = text.splitlines()
    if not lines or not lines[0].startswith('# ' + FORMAT):
        raise ValueError(f'Not a {FORMAT} stream')
    header = dict(field.split('=', 1) for field in lines[0][len('# ' + FORMAT):].split() if '=' in field)
    scale = int(header.get('ticks_per_unit', '1'))
    if not 1 <= scale <= 12:
        raise ValueError('ticks_per_unit must be 1..12')
    accesses, last = [], None
    for number, line in enumerate(lines[1:], 2):
        if not line or line.startswith('#'):
            continue
        fields = line.split('\t')
        if len(fields) != 9:
            raise ValueError(f'Line {number}: expected 9 fields')
        clock = int(fields[0]) * scale
        if last is not None and clock < last:
            raise ValueError(f'Line {number}: clock moved backwards')
        if fields[1] not in ('R', 'W'):
            raise ValueError(f'Line {number}: direction must be R or W')
        pc, a, x, y, sp, value = (int(fields[i], 16) for i in (2, 3, 4, 5, 6, 8))
        if not (0 <= pc <= 0xFFFF and all(0 <= v <= 255 for v in (a, x, y, sp, value))):
            raise ValueError(f'Line {number}: register or value out of range')
        accesses.append(Access(clock, fields[1], pc, a, x, y, sp, _address(fields[7]), value))
        last = clock
        if len(accesses) > MAX_EVENTS:
            raise ValueError('Stream exceeds its event bound')
    return header, accesses


def from_bus_trace(trace) -> str:
    """This toolkit's bus trace as a neutral stream (master ticks)."""
    lines = [f'# {FORMAT} ticks_per_unit=1 source=pce-bus-event-trace-1:{trace.sha256}']
    entry = None
    for record in trace.records:
        if record['type'] == 'call-begin':
            entry = record['entry']
        elif record['type'] == 'access':
            address = (f"{record['logical']:04X}" if record['space'] == 'mapped' else f"vdc{record['physical']}")
            lines.append('\t'.join((str(record['ticks']), 'R' if record['direction'] == 'read' else 'W',
                                    *(f'{entry[k]:X}' for k in ('pc', 'a', 'x', 'y', 'sp')), address, f"{record['value']:X}")))
    return '\n'.join(lines) + '\n'


def _filter(left, right, *, watch=None, common_only=False):
    if watch:
        wanted = set(watch)
        left = [e for e in left if e.address in wanted]
        right = [e for e in right if e.address in wanted]
    if common_only:
        shared = {e.address for e in left} & {e.address for e in right}
        left = [e for e in left if e.address in shared]
        right = [e for e in right if e.address in shared]
    return left, right


def first_difference(left, right, context=4):
    for index in range(min(len(left), len(right))):
        a, b = left[index], right[index]
        if (a.direction, a.address, a.value) != (b.direction, b.address, b.value):
            return dict(index=index, field=('direction' if a.direction != b.direction else
                                            'address' if a.address != b.address else 'value'),
                        ours=[e.row() for e in left[max(0, index-context):index+context+1]],
                        reference=[e.row() for e in right[max(0, index-context):index+context+1]],
                        context_start=max(0, index-context))
    if len(left) != len(right):
        index = min(len(left), len(right))
        return dict(index=index, field='length', ours_events=len(left), reference_events=len(right))
    return None


def timing(left, right, tolerance, agreeing):
    """First access beyond the tolerance, and each change of the offset."""
    if not agreeing:
        return dict(first_beyond_tolerance=None, drift=[])
    base = left[0].ticks - right[0].ticks
    first, drift, previous = None, [], 0
    for index in range(agreeing):
        offset = left[index].ticks - right[index].ticks - base
        if first is None and abs(offset) > tolerance:
            first = dict(index=index, offset=offset, ours=left[index].row(), reference=right[index].row())
        if offset != previous:
            drift.append(dict(index=index, offset=offset, change=offset - previous,
                              after=(left[index-1].row() if index else None), at=left[index].row()))
            previous = offset
    return dict(first_beyond_tolerance=first, drift=drift)


def cost_summary(left, right, limit=20):
    def occurrences(stream):
        seen, keyed = {}, []
        for event in stream:
            key = (event.pc, event.a, event.x, event.y, event.sp)
            seen[key] = seen.get(key, 0) + 1
            keyed.append((key, seen[key]))
        return keyed, seen
    left_keys, left_counts = occurrences(left)
    right_keys, right_counts = occurrences(right)
    where = {k: i for i, k in enumerate(right_keys) if left_counts.get(k[0]) == right_counts.get(k[0])}
    pairs = [(i, where[k]) for i, k in enumerate(left_keys) if k in where]
    charges = {}
    for (i, j), (i2, j2) in zip(pairs, pairs[1:]):
        if i2 <= i or j2 <= j:
            continue
        difference = (left[i2].ticks - left[i].ticks) - (right[j2].ticks - right[j].ticks)
        charges.setdefault(left[i].pc, []).append(difference)
    ranked = sorted(((pc, len(values), statistics.median(values)) for pc, values in charges.items()),
                    key=lambda row: (-abs(row[2]) * row[1], row[0]))
    return [dict(pc=f'{pc:04X}', observations=count, median_ticks=median) for pc, count, median in ranked
            if median][:limit]


def compare(left, right, *, tolerance=24, watch=None, common_only=False, context=4):
    left, right = _filter(left, right, watch=watch, common_only=common_only)
    difference = first_difference(left, right, context)
    agreeing = difference['index'] if difference else min(len(left), len(right))
    return dict(format='pce-access-divergence-1', ours_events=len(left), reference_events=len(right),
                agreeing_prefix=agreeing, first_difference=difference,
                timing=dict(tolerance_ticks=tolerance, **timing(left, right, tolerance, agreeing)),
                cost_summary=cost_summary(left[:agreeing], right[:agreeing]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    convert = commands.add_parser('from-bus-trace', help='Convert a pce-bus-event-trace-1 file to an access stream')
    convert.add_argument('trace', type=Path)
    convert.add_argument('--out', type=Path, required=True)
    diff = commands.add_parser('compare', help='Compare our stream with a reference stream')
    diff.add_argument('ours', type=Path)
    diff.add_argument('reference', type=Path)
    diff.add_argument('--tolerance', type=int, default=24, help='Master ticks (default 24: two slow CPU cycles)')
    diff.add_argument('--watch', action='append', help='Only these addresses (hex, or vdc0/vdc2/vdc3); repeatable')
    diff.add_argument('--common-only', action='store_true', help='Drop addresses only one side records')
    diff.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists():
        raise SystemExit('Refusing to overwrite an existing report')
    if args.command == 'from-bus-trace':
        from .bus_trace import load_trace
        args.out.write_text(from_bus_trace(load_trace(args.trace)), encoding='ascii', newline='\n')
        return 0
    _, ours = parse_stream(args.ours.read_text(encoding='ascii'))
    _, reference = parse_stream(args.reference.read_text(encoding='ascii'))
    report = compare(ours, reference, tolerance=args.tolerance, common_only=args.common_only,
                     watch=[_address(a) for a in args.watch] if args.watch else None)
    args.out.write_text(json.dumps(report, indent=1) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps(dict(agreeing_prefix=report['agreeing_prefix'], first_difference=bool(report['first_difference']),
                          drift_points=len(report['timing']['drift'])), indent=1))
    return 1 if report['first_difference'] or report['timing']['first_beyond_tolerance'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
