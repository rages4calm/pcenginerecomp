"""Numeric fallback sites are placed into the CD-load groups whose disc bytes hold them."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from pcerecomp import cd_loads as cd, cli
from tests.test_cd_loads import MPR, fixture

# The authored fixture: 'first' and 'second' load LDA #imm / BRA * at $4000,
# 'split' loads only the LDA at $4000 plus LDA #$0B at $2000 (MPR1 work RAM).
OTHER = MPR[:6] + [133, 0]  # Same banks for $4000 and $2000; MPR6 differs.


class PlaceSitesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.map, self.images, self.document = fixture(self.root)

    def place(self, sites, name='placed.json'):
        return cd.place_sites(self.map, sites, self.root/name, **self.images), json.loads((self.root/name).read_text(encoding='utf-8'))

    def test_sites_go_to_every_group_holding_their_bytes(self):
        report, placed = self.place([
            dict(pc=0x4002, mpr=MPR, kind='root', opcode=0x80),          # first, second; split never loads $4002.
            dict(pc=0x2000, mpr=MPR, kind='operand_live', opcode=0xA9),  # split only.
            dict(pc=0x4002, mpr=MPR, kind='root', opcode=0xEA),          # Nowhere: the disc holds BRA.
        ])
        groups = {group['id']: group for group in placed['groups']}
        self.assertEqual([row['groups'] for row in report['placed']], [['first', 'second'], ['split']])
        self.assertEqual(report['unmatched'], [dict(pc=0x4002, mpr=MPR, kind='root', opcode=0xEA)])
        self.assertEqual((report['placed_count'], report['unmatched_count'], report['created_groups']), (2, 1, []))
        self.assertEqual(groups['split']['operand_live'], [dict(pc=0x2000, opcode=0xA9)])
        self.assertEqual(groups['split']['roots'], [0x2000, 0x4000])
        self.assertNotIn('operand_live', groups['first'])
        self.assertEqual(groups['first']['loads'], self.document['groups'][0]['loads'])
        declared = cd.declare(self.root/'placed.json', self.root/'declared', **self.images)
        live = {(row['pc'], row['data'][0]) for row in declared.instructions if row.get('operand_live')}
        self.assertEqual(live, {(0x2000, 0xA9)})

    def test_a_site_under_other_mprs_gets_its_own_group_with_the_same_loads(self):
        report, placed = self.place([dict(pc=0x4002, mpr=OTHER, kind='root', opcode=0x80),
                                     dict(pc=0x4000, mpr=OTHER, kind='root', opcode=0xA9)])
        created = report['created_groups']
        self.assertEqual(len(created), 3)  # first, second and split under OTHER; one group each.
        groups = {group['id']: group for group in placed['groups']}
        for name in created:
            self.assertEqual(groups[name]['mpr'], OTHER)
        self.assertEqual(sorted(groups[name]['roots'] for name in created), [[0x4000], [0x4000, 0x4002], [0x4000, 0x4002]])
        self.assertEqual(groups['first']['roots'], self.document['groups'][0]['roots'])  # Untouched.
        cd.declare(self.root/'placed.json', self.root/'declared', **self.images)

    def test_refusals(self):
        cases = {
            'kind': [dict(pc=0x4000, mpr=MPR, kind='data', opcode=0xA9)],
            'extra field': [dict(pc=0x4000, mpr=MPR, kind='root', opcode=0xA9, physical=0x100000)],
            'short MPR': [dict(pc=0x4000, mpr=MPR[:7], kind='root', opcode=0xA9)],
            'indirect jump cannot be live': [dict(pc=0x4000, mpr=MPR, kind='operand_live', opcode=0x6C)],
            'empty': [],
        }
        for label, sites in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                cd.place_sites(self.map, sites, self.root/(label+'.json'), **self.images)
            self.assertFalse((self.root/(label+'.json')).exists())
        (self.root/'exists.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            cd.place_sites(self.map, [dict(pc=0x4000, mpr=MPR, kind='root', opcode=0xA9)], self.root/'exists.json', **self.images)

    def test_cli_prints_the_report(self):
        sites = self.root/'sites.json'
        sites.write_text(json.dumps([dict(pc=0x4002, mpr=MPR, kind='root', opcode=0x80)]), encoding='utf-8')
        output = io.StringIO()
        with redirect_stdout(output):
            cli.main(['place-cd-sites', str(self.map), str(sites), '--disc', str(self.images['disc']),
                      '--toc', str(self.images['toc']), '--out', str(self.root/'cli.json')])
        self.assertEqual(json.loads(output.getvalue())['placed_count'], 1)
        self.assertTrue((self.root/'cli.json').exists())


if __name__ == '__main__':
    unittest.main()
