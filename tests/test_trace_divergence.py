"""Authored access streams: first difference, timing drift, cost ranking and bus-trace conversion."""
import json
from pathlib import Path
import tempfile
import unittest

from pcerecomp import trace_divergence as td
from tests.test_bus_trace import parsed


def stream(rows, scale=1):
    """rows: (clock, dir, pc, address, value), registers fixed except A = value."""
    lines = [f'# {td.FORMAT} ticks_per_unit={scale} source=authored']
    lines += [f'{clock}\t{direction}\t{pc:X}\t{value:X}\t0\t0\tFF\t{address}\t{value:X}' for clock, direction, pc, address, value in rows]
    return '\n'.join(lines) + '\n'


# A loop polling $2000 three times, then a store to $2001 and a VDC port write.
BASE = [(0, 'R', 0x4000, '2000', 1), (12, 'R', 0x4000, '2000', 1), (24, 'R', 0x4000, '2000', 1),
        (40, 'W', 0x4005, '2001', 7), (60, 'W', 0x4008, 'vdc0', 5)]


class TraceDivergenceTests(unittest.TestCase):
    def compare(self, ours, reference, **options):
        return td.compare(td.parse_stream(stream(ours))[1], td.parse_stream(stream(reference))[1], **options)

    def test_identical_streams_report_nothing(self):
        report = self.compare(BASE, BASE)
        self.assertEqual((report['first_difference'], report['timing']['drift'], report['cost_summary']), (None, [], []))
        self.assertEqual(report['agreeing_prefix'], 5)

    def test_first_value_difference_with_context(self):
        changed = BASE[:3] + [(40, 'W', 0x4005, '2001', 8)] + BASE[4:]
        difference = self.compare(changed, BASE, context=1)['first_difference']
        self.assertEqual((difference['index'], difference['field']), (3, 'value'))
        self.assertEqual([row['value'] for row in difference['ours']], [1, 8, 5])
        self.assertEqual(self.compare(BASE[:4], BASE)['first_difference']['field'], 'length')

    def test_drift_names_the_access_before_each_offset_change(self):
        # Ours spends 6 more ticks after the third poll, then 4 fewer after the store.
        ours = BASE[:3] + [(46, 'W', 0x4005, '2001', 7), (62, 'W', 0x4008, 'vdc0', 5)]
        timing = self.compare(ours, BASE, tolerance=4)['timing']
        self.assertEqual([(d['index'], d['offset'], d['change']) for d in timing['drift']], [(3, 6, 6), (4, 2, -4)])
        self.assertEqual(timing['drift'][0]['after']['pc'], '4000')
        self.assertEqual(timing['first_beyond_tolerance']['index'], 3)
        self.assertIsNone(self.compare(ours, BASE, tolerance=8)['timing']['first_beyond_tolerance'])

    def test_cost_summary_ranks_the_pc_whose_interval_differs(self):
        # Every poll at $4000 costs 6 ticks more; the store at $4005 costs the same.
        ours = [(0, 'R', 0x4000, '2000', 1), (18, 'R', 0x4000, '2000', 1), (36, 'R', 0x4000, '2000', 1),
                (58, 'W', 0x4005, '2001', 7), (78, 'W', 0x4008, 'vdc0', 5)]
        summary = self.compare(ours, BASE)['cost_summary']
        self.assertEqual([(row['pc'], row['observations'], row['median_ticks']) for row in summary], [('4000', 3, 6)])

    def test_unequal_occurrence_counts_are_not_paired(self):
        # Our loop polls once more: its key occurs 4 times vs 3, so it is left out.
        ours = BASE[:3] + [(36, 'R', 0x4000, '2000', 1), (52, 'W', 0x4005, '2001', 7), (72, 'W', 0x4008, 'vdc0', 5)]
        self.assertNotIn('4000', [row['pc'] for row in self.compare(ours, BASE)['cost_summary']])

    def test_filters_and_clock_scaling(self):
        ours = td.parse_stream(stream([(0, 'R', 0x4000, '2000', 1), (4, 'W', 0x4005, '2001', 7)], scale=3))[1]
        self.assertEqual([e.ticks for e in ours], [0, 12])
        extra = BASE + [(70, 'R', 0x4010, '0FFF', 0)]
        self.assertIsNone(self.compare(extra, BASE, common_only=True)['first_difference'])
        self.assertIsNone(self.compare(extra, BASE, watch=['2001', 'vdc0'])['first_difference'])

    def test_malformed_streams_refuse(self):
        for text in ('no header\n', f'# {td.FORMAT}\n0\tR\t4000\n', f'# {td.FORMAT}\n5\tR\t0\t0\t0\t0\t0\t2000\t0\n1\tR\t0\t0\t0\t0\t0\t2000\t0\n',
                     f'# {td.FORMAT}\n0\tX\t0\t0\t0\t0\t0\t2000\t0\n', f'# {td.FORMAT} ticks_per_unit=99\n'):
            with self.subTest(text=text[:30]), self.assertRaises(ValueError):
                td.parse_stream(text)

    def test_bus_trace_converts_to_a_stream(self):
        trace = parsed()
        header, accesses = td.parse_stream(td.from_bus_trace(trace))
        self.assertIn(trace.sha256, header['source'])
        self.assertEqual(len(accesses), len(trace.events))
        self.assertEqual([e.ticks for e in accesses], [row['ticks'] for row in trace.events])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'ours.tsv'
            path.write_text(td.from_bus_trace(trace), encoding='ascii', newline='\n')
            self.assertEqual(td.main(['compare', str(path), str(path), '--out', str(Path(directory)/'report.json')]), 0)
            self.assertIsNone(json.loads((Path(directory)/'report.json').read_text())['first_difference'])


if __name__ == '__main__':
    unittest.main()
