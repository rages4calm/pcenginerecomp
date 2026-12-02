"""Player-side CD-load setup: numbers-only profiles, player media, no discovery."""
from contextlib import contextmanager
import copy
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from pcerecomp import cd_loads as cd, port_setup, prepare, project
from tests import test_project
from tests.test_cd_loads import fixture


class CdLoadPortSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.consumer = test_project.ConsumerProjectTests();self.consumer.setUp();self.addCleanup(self.consumer.doCleanups)
        # A kit's SDK is an exported Git-free snapshot carrying its own pin.
        identity = project.source_identity(self.consumer.tool)
        if identity['revision'] is None:
            (self.consumer.tool/'pce-sdk.json').write_text(json.dumps(dict(
                format='pce-exported-sdk-1', schema=1, revision='0'*40, source_sha256=identity['source_sha256'],
                source_files=identity['source_files'])), encoding='utf-8')
        _, self.images, self.map = fixture(self.root)
        self.images['payload'] = self.consumer.root/'program.bin'
        config = tomllib.loads(self.consumer.text)
        payload = {key: value for key, value in config['payload'].items() if key not in ('path', 'sha256')}
        recipe = dict(schema=1, format=prepare.FORMAT, name='offline-cd', module=dict(port_setup.CD_LOADS_MODULE),
                      payload=dict(path='$payload', **payload), runtime=config['runtime'], limits=config['limits'],
                      disc=dict(path='$disc'), toc=dict(path='$toc'))
        self.profile = dict(format=port_setup.FORMAT, schema=1, recipe=recipe, cd_loads=dict(map=self.map),
                            assets=dict(disc=[self.map['media']['image_sha256']], toc=[self.map['media']['toc_sha256']],
                                        payload=[project.sha256(self.images['payload'])]))

    def write_profile(self, value=None):
        path = self.root/'profile.json'
        path.write_text(json.dumps(self.profile if value is None else value), encoding='utf-8')
        return path

    def test_numeric_profile_is_admitted_and_byte_fields_refuse(self):
        self.assertEqual(port_setup.profile(self.profile), self.profile)
        cases = []
        bad = copy.deepcopy(self.profile);bad['cd_loads']['map']['media']['toc_sha256'] = '0'*64;cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['assets'].pop('toc');bad['recipe'].pop('toc');cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['cd_loads']['analysis'] = {};cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['cd_loads']['map']['groups'][0]['data'] = [169, 66];cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['assets']['libchdr'] = ['1'*64];bad['recipe']['libchdr'] = dict(path='$libchdr');cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['recipe']['module'] = dict(kind='cd-loads', path='elsewhere.json');cases.append(bad)
        bad = copy.deepcopy(self.profile);bad['route'] = [dict(frames=1, buttons=0)];cases.append(bad)
        for value in cases:
            with self.subTest(value=json.dumps(value)[-160:]), self.assertRaises(ValueError):
                port_setup.profile(value)
        for value in ({'thunks': [{'body': 'a942'}]}, {'x': {'identities': [[0, [0]*8, [1]]]}}, {'raw': 'AA=='}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                port_setup._numbers_only(value)
        port_setup._numbers_only({'limits': {'instructions': 10000}})  # A count is not bytes.

    @contextmanager
    def no_compiler(self):
        built = []
        @contextmanager
        def environment(root):yield []
        def build(descriptor, build_dir, **options):
            built.append(Path(descriptor));return dict(schema=1, built=False)
        with patch.object(port_setup, 'compiler_environment', environment), patch.object(project, 'build', build), \
                patch.object(prepare, 'TOOL_ROOT', self.consumer.tool), \
                patch.object(port_setup, 'sweep', side_effect=AssertionError('CD-load setup ran discovery')), \
                patch.object(port_setup, 'consumer_session', side_effect=AssertionError('CD-load setup ran the guest')):
            yield built

    def setup(self, name):
        return port_setup.setup_port(self.write_profile(), dict(self.images), self.root/name, self.root/'toolchain')

    def test_setup_declares_from_player_media_without_discovery_and_is_deterministic(self):
        with self.no_compiler() as built:
            first = self.setup('first')
            second = self.setup('second')
        self.assertTrue(first['passed'] and first['compiled']);self.assertFalse(first['discovery_executed'])
        self.assertEqual(first['module'], second['module'])
        self.assertEqual(first['declarations_sha256'], second['declarations_sha256'])
        self.assertEqual(built, [self.root/'first/native/project.toml', self.root/'second/native/project.toml'])
        self.assertEqual((self.root/'first'/port_setup.CD_LOAD_MAP).read_bytes(), port_setup.canonical_map(self.map))
        self.assertEqual(json.loads((self.root/'first/setup.json').read_bytes())['module'], first['module'])
        # A developer build from the same canonical map bytes publishes the same digests.
        developer = self.root/'developer';developer.mkdir()
        (developer/'map.json').write_bytes(port_setup.canonical_map(self.map))
        admitted = cd.declare(developer/'map.json', developer/'declared', disc=self.images['disc'], toc=self.images['toc'])
        self.assertEqual(admitted.sha256, first['declarations_sha256'])
        recipe = copy.deepcopy(self.profile['recipe'])
        recipe['module'] = dict(kind='cd-loads', path=str(admitted.path))
        for key in ('payload', 'disc', 'toc'):
            recipe[key]['path'] = str(self.images[key])
        (developer/'consumer.toml').write_text(prepare._toml(recipe), encoding='utf-8', newline='\n')
        with patch.object(prepare, 'TOOL_ROOT', self.consumer.tool):
            prepare.prepare_project(developer/'consumer.toml', developer/'consumer')
        self.assertEqual({name: project.sha256(developer/'consumer/module'/name) for name in ('module.cpp', 'module.json')},
                         first['module'])
        self.assertNotIn(b'\r\n', (self.root/'first/native/module/module.json').read_bytes())

    def combined(self):
        """System Card boot roots for 300 authored one-byte instructions, beyond the old 256-root bound."""
        bios = self.root/'bios.pce';bios.write_bytes(bytes([0xEA])*300+bytes(262144-300))
        self.images['bios'] = bios;self.images.pop('payload')
        profile = copy.deepcopy(self.profile)
        recipe = profile['recipe'];recipe.pop('payload')
        recipe.update(module=dict(port_setup.SOURCE_SET_MODULE), boot=dict(mode='system-card-reset', profile='super'),
                      bios=dict(path='$bios'))
        profile['assets'].pop('payload');profile['assets']['bios'] = [project.sha256(bios)]
        profile['bootstrap'] = dict(format='pce-declared-boot-roots-1', schema=1, kind='declared', execution_evidence=False,
            image=dict(kind='system-card', profile='super', sha256=project.sha256(bios)),
            roots=[dict(pc=0xE000+i, mpr=[255, 248, 0, 0, 0, 0, 0, 0], selector=0, source_offsets=[i]) for i in range(300)])
        return profile

    def test_combined_profile_composes_player_bios_roots_with_the_disc_map(self):
        self.profile = self.combined()
        self.assertEqual(port_setup.profile(self.profile), self.profile)
        for mutate in (lambda p: p['bootstrap']['image'].update(profile='standard'),
                       lambda p: p['bootstrap']['image'].update(sha256='0'*64),
                       lambda p: p['recipe'].update(module=dict(port_setup.CD_LOADS_MODULE)),
                       lambda p: p['bootstrap']['roots'][0].update(data=[0xEA])):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                bad = copy.deepcopy(self.profile);mutate(bad);port_setup.profile(bad)
        with self.no_compiler():
            first = self.setup('first')
            second = self.setup('second')
        self.assertTrue(first['boot_roots']);self.assertFalse(first['discovery_executed'])
        self.assertEqual(first['module'], second['module'])
        manifest = json.loads((self.root/'first/native/module/module.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['declared_roots_format'], 'pce-declared-source-set-1')
        self.assertEqual(manifest['declared_instructions'], 300+4)

    def card_boot(self):
        """#177: card-data boot with the consumer's authored renderer and title adapter."""
        profile = self.combined()
        bios_sha = profile['assets']['bios'][0]
        capture = dict(bootstrap=profile.pop('bootstrap'), route=[dict(frames=120, buttons=0), dict(frames=2, buttons=8)])
        recipe = profile['recipe'];recipe.pop('bios')
        recipe.update(module=dict(port_setup.CD_LOADS_MODULE), boot=dict(mode='card-data-boot', profile='super'),
                      boot_state=dict(path='$boot_state'), card_data=dict(path='$card_data'),
                      firmware_services=dict(card='super-3.0', services=['ex_getver']),
                      port_renderer=dict(source='consumer/renderer/render.cpp', headers=['consumer/renderer/view.hpp'],
                                         settings=dict(hd=dict(min=0, max=1, default=1, label='HD frame', choices=['Off', 'On'])),
                                         files=['hd_pack']),
                      title_adapter=dict(source='consumer/adapter/adapter.cpp', manifest='consumer/adapter/adapter.json'))
        profile['boot_capture'] = capture
        self.assertEqual(profile['assets']['bios'], [bios_sha])
        for relative, text in (('renderer/render.cpp', '// authored renderer\n'), ('renderer/view.hpp', '#pragma once\n'),
                               ('adapter/adapter.cpp', '// authored adapter\n'), ('adapter/adapter.json', '{}\n')):
            path = self.root/'consumer'/relative;path.parent.mkdir(parents=True, exist_ok=True);path.write_text(text, encoding='utf-8')
        return profile

    def test_card_data_profile_carries_consumer_sources_and_a_boot_capture(self):
        profile = self.card_boot()
        self.assertEqual(port_setup.profile(profile), profile)
        for mutate in (lambda p: p['recipe']['port_renderer'].update(source='renderer/render.cpp'),
                       lambda p: p['recipe']['port_renderer'].update(source='consumer/../x.cpp'),
                       lambda p: p['recipe']['port_renderer'].update(source='consumer/renderer/render.bin'),
                       lambda p: p['recipe']['title_adapter'].pop('manifest'),
                       lambda p: p['recipe']['port_renderer']['settings']['hd'].update(default=3),
                       lambda p: p['recipe'].update(bios=dict(path='$bios')),
                       lambda p: p['recipe'].update(boot_state=dict(path='mine.bin')),
                       lambda p: p['recipe'].pop('card_data'),
                       lambda p: p['recipe'].pop('firmware_services'),
                       lambda p: p.pop('boot_capture'),
                       lambda p: p['boot_capture']['route'][0].update(frames=0),
                       lambda p: p['boot_capture']['route'][0].update(writes=[]),
                       lambda p: p['boot_capture']['bootstrap']['image'].update(profile='standard'),
                       lambda p: p['boot_capture'].update(bootstrap=dict(p['boot_capture']['bootstrap'], image=dict(
                           p['boot_capture']['bootstrap']['image'], sha256='0'*64)))):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                bad = copy.deepcopy(profile);mutate(bad);port_setup.profile(bad)
        # A boot capture belongs only to card-data boot.
        other = copy.deepcopy(self.profile);other['boot_capture'] = profile['boot_capture']
        with self.assertRaises(ValueError):
            port_setup.profile(other)

    def test_export_ships_consumer_sources_and_setup_derives_the_boot_inputs(self):
        profile = self.card_boot();path = self.write_profile(profile)
        kit = self.root/'.local'/'kit';kit.parent.mkdir()
        with patch.object(port_setup, '_path', lambda p: Path(p).absolute()), \
                patch.object(project, 'source_identity', return_value=dict(revision='0'*40, source_sha256='1'*64, source_files=1)), \
                patch.object(port_setup, 'verify_kit', return_value=dict(passed=True)):
            port_setup.export_kit(path, kit)
        self.assertEqual((kit/'consumer/renderer/render.cpp').read_text(encoding='utf-8'), '// authored renderer\n')
        self.assertTrue((kit/'consumer/adapter/adapter.json').is_file())
        manifest = json.loads((kit/'KIT.json').read_text(encoding='utf-8'))
        self.assertIn('consumer/renderer/view.hpp', manifest['files'])
        # Setup: card data from the player's System Card, the boot state from a run
        # of it, consumer sources read from the kit, and a desktop build with SDL3.
        seen = {}
        def capture(options, recipe, assets, output, args):
            seen['args'] = list(args);state = output/'boot-state.bin';state.write_bytes(b'state');return state
        def prepared(spec, out):
            seen['recipe'] = tomllib.loads(Path(spec).read_text(encoding='utf-8'))
            (Path(out)/'module').mkdir(parents=True)
            for name in ('module.cpp', 'module.json'):(Path(out)/'module'/name).write_text('{}', encoding='utf-8')
            return dict(prepared=True)
        def build(descriptor, build_dir, **options):
            seen['desktop'] = options.get('desktop');seen['build'] = options;return dict(built=False)
        @contextmanager
        def environment(root):yield ['-DCMAKE_CXX_COMPILER=c']
        images = {key: self.images[key] for key in ('bios', 'disc', 'toc')}
        with patch.object(port_setup, 'compiler_environment', environment), patch.object(project, 'build', build), \
                patch.object(prepare, 'prepare_project', prepared), patch.object(port_setup, '_boot_capture', capture), \
                patch.dict('pcerecomp.card_data.VERIFIED_CARDS', {'super-3.0': profile['assets']['bios'][0]}):
            with self.assertRaisesRegex(ValueError, 'SDL3'):
                port_setup.setup_port(kit/'profile.json', images, self.root/'no-sdl', self.root/'toolchain')
            with self.assertRaisesRegex(ValueError, 'SDL3Config'):
                port_setup.setup_port(kit/'profile.json', images, self.root/'no-package', self.root/'toolchain',
                                      sdl3_dir=self.root/'sdl3')
            package = self.root/'sdl3'/'lib'/'cmake'/'SDL3';package.mkdir(parents=True);(package/'SDL3Config.cmake').write_text('')
            result = port_setup.setup_port(kit/'profile.json', images, self.root/'player', self.root/'toolchain',
                                           sdl3_dir=self.root/'sdl3')
        recipe = seen['recipe']
        self.assertTrue(result['card_data_boot'] and result['boot_capture_executed'] and result['desktop'])
        self.assertTrue(seen['desktop'])
        self.assertIn('-DSDL3_DIR='+str((self.root/'sdl3'/'lib'/'cmake'/'SDL3').absolute()), seen['args'])
        # The title adapter goes through the audited recoverable producer.
        self.assertTrue(seen['build']['recoverable'])
        self.assertEqual(seen['build']['recovery_toolchain_root'], (self.root/'toolchain').absolute())
        self.assertEqual(seen['build']['recovery_dependency_roots'], ((self.root/'sdl3').absolute(),))
        self.assertEqual(Path(recipe['boot_state']['path']), self.root/'player'/'boot-state.bin')
        self.assertEqual(Path(recipe['card_data']['path']).read_bytes()[:300], bytes([0xEA])*300)
        self.assertEqual(Path(recipe['port_renderer']['source']), (kit/'consumer/renderer/render.cpp').absolute())
        self.assertEqual(Path(recipe['title_adapter']['manifest']), (kit/'consumer/adapter/adapter.json').absolute())
        self.assertNotIn('bios', recipe)

    def test_unrecognized_player_media_writes_nothing(self):
        other = self.root/'other.iso';other.write_bytes(self.images['disc'].read_bytes()+bytes(2048))
        with self.no_compiler(), self.assertRaisesRegex(ValueError, 'Unrecognized disc'):
            port_setup.setup_port(self.write_profile(), dict(self.images, disc=other), self.root/'refused', self.root/'toolchain')
        self.assertFalse((self.root/'refused').exists())


if __name__ == '__main__':
    unittest.main()
