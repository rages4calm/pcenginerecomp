"""System Card return contracts and the opt-in state join for CD-load traversal (#185)."""
import json
from pathlib import Path
import tempfile
import unittest

from pcerecomp import cd_loads as cd
from tests import test_cd_load_evidence as evidence_suite
from tests.test_cd_loads import MPR

# Authored module at logical $4000 (MPR7 = $00 maps the System Card, which is
# never authenticated, so every $E0xx fetch is outside the analyzed bytes):
#   $4000 JSR $4010      local routine
#   $4003 JSR $E06C      service call
#   $4006 LDA #$22
#   $4008 BRA $4008
#   $4010 LDX #$FF       a counted loop: one state per X value without a join
#   $4012 DEX
#   $4013 BNE $4012
#   $4015 JMP $E09F      tail call: the service's RTS returns to $4003
MODULE = {0x00: '201040' '206ce0' 'a922' '80fe', 0x10: 'a2ff' 'ca' 'd0fd' '4c9fe0'}


def module_image():
    raw = bytearray(0x2000)
    for offset, text in MODULE.items():
        data = bytes.fromhex(text);raw[offset:offset+len(data)] = data
    return bytes(raw)


class FirmwareReturnTests(unittest.TestCase):
    # The evidence suite's media/history helpers, without rerunning its tests.
    _suite = evidence_suite.CdLoadEvidenceTests
    setUp, media, history, declare = _suite.setUp, _suite.media, _suite.history, _suite.declare
    found, graph = staticmethod(_suite.found), staticmethod(_suite.graph)

    def module(self):
        return self.media('module', module_image())

    def test_firmware_tail_jump_returns_through_the_callers_frame(self):
        map_path, images = self.module()
        without = self.declare('without', map_path, images)
        self.assertNotIn((0x4003, tuple(MPR)), self.found(without))
        declared = self.declare('declared', map_path, images, firmware_returns=[0xE06C, 0xE09F])
        found = self.found(declared)
        for pc in (0x4003, 0x4006, 0x4008, 0x4015):
            self.assertIn((pc, tuple(MPR)), found)
        graph = self.graph(declared)
        self.assertEqual(graph['summary']['firmware_calls'], 1)
        self.assertGreaterEqual(graph['summary']['firmware_tail_returns'], 1)  # One per loop-exit state.
        tail = next(edge for edge in graph['edges'] if edge['kind'].startswith('firmware_tail_'))
        self.assertEqual((tail['kind'], tail['target']['pc'], tail['firmware']), ('firmware_tail_return', 0x4003, dict(entry=0xE09F, rule='declared')))
        self.assertEqual(tail['target']['registers'], [None, None, None])
        call = next(edge for edge in graph['edges'] if edge['kind'] == 'firmware_return')
        self.assertEqual((call['target']['pc'], call['target']['frames']), (0x4006, []))
        self.assertFalse([row for row in graph['unresolved'] if 'E0' in json.dumps(row).upper() and row.get('reason', '').startswith('fetch')])
        stored = json.loads(declared.path.read_bytes())['analysis']
        self.assertEqual(stored['firmware_returns'], [0xE06C, 0xE09F])
        self.assertEqual(cd.load(declared.path, images).sha256, declared.sha256)

    def test_firmware_returns_from_evidence_need_an_executed_continuation(self):
        map_path, images = self.module()
        # An executed JSR $E09F (elsewhere) whose +3 ran under these MPRs, and a
        # JSR $E06C whose continuation never ran.
        rows = [(0x4100, (0x20, 0x9F, 0xE0), MPR), (0x4103, (0xEA,), MPR), (0x4003, (0x20, 0x6C, 0xE0), MPR)]
        evidence = self.history('services', rows)
        admitted = self.declare('evidenced', map_path, images, firmware_returns=[], evidence_history=evidence)
        found = self.found(admitted)
        self.assertIn((0x4003, tuple(MPR)), found)  # The tail JMP $E09F is evidenced.
        self.assertNotIn((0x4006, tuple(MPR)), found)  # JSR $E06C's return is not.
        tail = next(edge for edge in self.graph(admitted)['edges'] if edge['kind'].startswith('firmware_tail_'))
        self.assertEqual(tail['firmware'], dict(entry=0xE09F, rule='evidence'))
        # Evidence alone, without the contract, keeps the earlier traversal exactly.
        plain = self.declare('plain', map_path, images, evidence_history=evidence)
        self.assertNotIn((0x4003, tuple(MPR)), self.found(plain))
        self.assertNotIn('firmware_returns', json.loads(plain.path.read_bytes())['analysis'])

    def test_firmware_tail_without_a_frame_stops(self):
        map_path, images = self.module()
        path = Path(str(map_path).replace('module-map', 'tail-map'))
        document = json.loads(map_path.read_text(encoding='utf-8'));document['groups'][0]['roots'] = [0x4010]
        path.write_text(json.dumps(document), encoding='utf-8')
        admitted = self.declare('tail', path, images, firmware_returns=[0xE09F])
        self.assertIn('unproven_return_word', [row['reason'] for row in self.graph(admitted)['unresolved']])
        self.assertNotIn((0x4003, tuple(MPR)), self.found(admitted))

    def test_firmware_return_options_are_bounded(self):
        map_path, images = self.module()
        for label, options in (('outside the jump table', dict(firmware_returns=[0xE100])),
                               ('unsorted', dict(firmware_returns=[0xE09F, 0xE06C])),
                               ('duplicate', dict(firmware_returns=[0xE06C, 0xE06C])),
                               ('unknown join', dict(state_join='anything'))):
            with self.subTest(label), self.assertRaises(ValueError):
                self.declare(label.replace(' ', '-'), map_path, images, **options)
        for label, options in (('firmware', dict(firmware_returns=[0xE06C])), ('join', dict(state_join=cd.STATE_JOIN))):
            with self.subTest(label), self.assertRaises(ValueError):
                cd.declare(map_path, self.root/('plain-'+label), **images, analysis_policy=cd.ANALYSIS_POLICY, **options)

    def test_vdc_immediate_stores_continue_only_when_selected(self):
        # $4000 ST0 #$05 ; $4002 ST1 #$00 ; $4004 ST2 #$00 ; $4006 LDA #$01 ; $4008 BRA *
        raw = bytearray(0x2000);raw[:10] = bytes.fromhex('0305' '1300' '2300' 'a901' '80fe')
        map_path, images = self.media('vdc', bytes(raw))
        stopped = self.declare('stopped', map_path, images)
        self.assertEqual([row['reason'] for row in self.graph(stopped)['unresolved']], ['opaque_device_write'])
        selected = self.declare('selected', map_path, images, vdc_stores=cd.VDC_IMMEDIATE_STORES)
        self.assertIn((0x4008, tuple(MPR)), self.found(selected))
        self.assertEqual(json.loads(selected.path.read_bytes())['analysis']['vdc_immediate_stores'], cd.VDC_IMMEDIATE_STORES)
        self.assertEqual(cd.load(selected.path, images).sha256, selected.sha256)
        with self.assertRaises(ValueError):
            self.declare('unknown', map_path, images, vdc_stores='every-device')

    def test_state_join_collapses_counted_loops_and_keeps_the_identities(self):
        map_path, images = self.module()
        exact = self.declare('exact', map_path, images, firmware_returns=[0xE06C, 0xE09F])
        joined = self.declare('joined', map_path, images, firmware_returns=[0xE06C, 0xE09F], state_join=cd.STATE_JOIN)
        self.assertEqual(self.found(joined), self.found(exact))
        exact_states, joined_states = self.graph(exact)['summary']['states'], self.graph(joined)['summary']['states']
        self.assertGreater(exact_states, 500)  # 255 loop iterations of DEX and BNE.
        self.assertLess(joined_states, 20)
        self.assertGreater(self.graph(joined)['summary']['joined_states'], 0)
        self.assertEqual(json.loads(joined.path.read_bytes())['analysis']['state_join'], cd.STATE_JOIN)
        self.assertEqual(cd.load(joined.path, images).sha256, joined.sha256)


if __name__ == '__main__':
    unittest.main()
