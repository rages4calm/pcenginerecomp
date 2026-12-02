"""Quick save/load host actions (#148) through the development port; authored sandbox only."""
import json
from pathlib import Path
import tempfile
import unittest

from scripts.dev_client import DevError
from test_dev_server_cli import HEADLESS, RunningSandbox


@unittest.skipUnless(HEADLESS.is_file(), 'pce-headless is not built')
class QuickStateTests(unittest.TestCase):
    def start(self, tmp, *extra):
        app = RunningSandbox(HEADLESS, Path(tmp), memory_write=True, bios=True, extra_options=list(extra))
        self.addCleanup(app.close)
        return app.client

    def test_quick_load_returns_ram_to_the_quick_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            states = Path(tmp)/'states'; states.mkdir()
            client = self.start(tmp, '--quick-state-dir', str(states))
            client.write_memory(0x100100, b'\x11', b'\x00')
            saved_frame = client.call('status')['frame']
            client.call('hotkey', action='quick_save')
            client.advance(2)  # Actions run between dispatch calls, before the frames.
            self.assertTrue((states/'quick.pcec').is_file())
            self.assertFalse((states/'quick-new.pcec').exists())
            client.write_memory(0x100100, b'\x22', b'\x11')
            client.call('hotkey', action='quick_load')
            client.advance(1)
            # One frame past the saved one: the pending step counts from the restored
            # frame, not toward the absolute target it had before the load.
            self.assertEqual(client.call('status')['frame'], saved_frame + 1)
            self.assertEqual(client.read_memory(0x100100, 1), b'\x11')
            actions = client.call('status')['host']['host_actions']
            self.assertEqual((actions['quick_saves'], actions['quick_loads'], actions['pending'], actions['last_error']),
                             (1, 1, 0, ''))
            client.call('hotkey', action='quick_save')  # The slot is replaced, never duplicated.
            client.advance(1)
            self.assertEqual(sorted(p.name for p in states.iterdir()), ['quick.pcec'])

    def test_a_quick_state_loads_in_a_later_session_and_keeps_its_memory_card(self):
        # A save session's --bram seed changes every launch, so quick states
        # are not bound to it; and a load keeps the current BRAM (the card).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); states = root/'states'; states.mkdir()
            first, second = root/'first.bram', root/'second.bram'
            first.write_bytes(b'HUBM' + bytes(2044)); second.write_bytes(b'HUBM' + bytes(range(256))*7 + bytes(252))
            app = RunningSandbox(HEADLESS, root, memory_write=True, bios=True,
                                 extra_options=['--quick-state-dir', str(states), '--bram', str(first)])
            try:
                app.client.write_memory(0x100100, b'\x33', b'\x00')
                app.client.call('hotkey', action='quick_save'); app.client.advance(1)
            finally:
                app.close()
            out = root/'out.bram'
            app = RunningSandbox(HEADLESS, root, memory_write=True, bios=True,
                                 extra_options=['--quick-state-dir', str(states), '--bram', str(second), '--bram-out', str(out)])
            try:
                app.client.call('hotkey', action='quick_load'); app.client.advance(1)
                self.assertEqual(app.client.read_memory(0x100100, 1), b'\x33')
                self.assertEqual(app.client.call('status')['host']['host_actions']['last_error'], '')
                app.client.call('quit')
                app.process.wait(timeout=30)
            finally:
                app.close()
            self.assertEqual(out.read_bytes(), second.read_bytes())

    def test_marks_are_numbered_states_with_a_log_line_and_load_as_quick_states(self):
        # #197: a mark saves mark-N.pcec and a marks.jsonl line without pausing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); marks = root/'marks'; marks.mkdir(); states = root/'states'; states.mkdir()
            app = RunningSandbox(HEADLESS, root, memory_write=True, bios=True,
                                 extra_options=['--marks-dir', str(marks), '--mark-watch', '1F0100',
                                                '--quick-state-dir', str(states)])
            try:
                app.client.write_memory(0x1F0100, b'\x5A', b'\x00')
                app.client.call('hotkey', action='mark'); app.client.advance(1)
                app.client.write_memory(0x1F0100, b'\x6B', b'\x5A')
                app.client.call('hotkey', action='mark'); app.client.advance(1)
                actions = app.client.call('status')['host']['host_actions']
                self.assertEqual((actions['marks'], actions['last_error']), (2, ''))
                self.assertTrue((marks/'mark-1.pcec').is_file() and (marks/'mark-2.pcec').is_file())
                lines = [json.loads(line) for line in (marks/'marks.jsonl').read_text().splitlines()]
                self.assertEqual([(line['mark'], line['wram']['1F0100']) for line in lines], [(1, 0x5A), (2, 0x6B)])
                self.assertEqual(len(lines[0]['mpr']), 8)
                # A mark uses the quick-state identity: copied into the slot, it loads.
                (states/'quick.pcec').write_bytes((marks/'mark-1.pcec').read_bytes())
                app.client.call('hotkey', action='quick_load'); app.client.advance(1)
                self.assertEqual(app.client.call('status')['host']['host_actions']['last_error'], '')
                self.assertEqual(app.client.read_memory(0x1F0100, 1), b'\x5A')
            finally:
                app.close()
            # A later session continues the numbering.
            app = RunningSandbox(HEADLESS, root, memory_write=True, bios=True, extra_options=['--marks-dir', str(marks)])
            try:
                app.client.call('hotkey', action='mark'); app.client.advance(1)
                self.assertTrue((marks/'mark-3.pcec').is_file())
            finally:
                app.close()

    def test_residual_log_holds_interpreted_identities_while_running(self):
        # #197: the log exists after a clean exit and composes like an extended capture.
        from pcerecomp.capture import load_capture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); residual = root/'residual.jsonl'
            app = RunningSandbox(HEADLESS, root, bios=True, extra_options=['--residual-log', str(residual)])
            try:
                app.client.advance(2)
                app.client.call('quit')
                app.process.wait(timeout=30)
            finally:
                app.close()
            capture, _ = load_capture(residual)
            self.assertGreater(len(capture['observations']), 0)
            self.assertTrue(all(row['native_hits'] == 0 and row['interpreted_hits'] > 0 for row in capture['observations']))

    def test_misconfigured_or_unknown_actions_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.start(tmp)
            for action in ('quick_save', 'quick_load', 'screenshot', 'mark', 'rewind'):
                with self.subTest(action=action), self.assertRaises(DevError):
                    client.call('hotkey', action=action)
        with tempfile.TemporaryDirectory() as tmp:
            states = Path(tmp)/'states'; states.mkdir()
            client = self.start(tmp, '--quick-state-dir', str(states))
            client.call('hotkey', action='quick_load')  # Nothing saved yet: reported, not fatal.
            client.advance(1)
            self.assertIn('no quick state', client.call('status')['host']['host_actions']['last_error'])


if __name__ == '__main__':
    unittest.main()
