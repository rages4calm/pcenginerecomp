"""Operand-live declarations: self-modified operands run natively under an opcode guard."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from pcerecomp import cd_loads as cd
from pcerecomp.declarations import load_compilation
from pcerecomp.emitter import emit_declarations, OPERAND_LIVE_PROTOCOL
from pcerecomp.native_catalog import load_native_catalog
from pcerecomp.toc import Toc
from pcerecomp import project
from scripts.build_config import consumer_compiler

ROOT = Path(__file__).resolve().parents[1]
MPR = [255, 248, 128, 129, 130, 131, 132, 0]
# Authored program at logical $4000 (physical $100000):
#   $4000 LDA $3000,Y   (operand-live: a patched table base)
#   $4003 LDA #$42      (operand-live: a patched immediate)
#   $4005 ST1 #$07      (operand-live: a patched VDC data byte)
#   $4007 BRA $4007     (ordinary exact site)
PROGRAM = bytes.fromhex('b90030' 'a942' '1307' '80fe')
LIVE = [dict(pc=0x4000, opcode=0xB9), dict(pc=0x4003, opcode=0xA9), dict(pc=0x4005, opcode=0x13)]


def authored(directory, live=LIVE, roots=(0x4000, 0x4003, 0x4005, 0x4007)):
    disc = directory/'disc.iso'
    disc.write_bytes(bytes(2048) + PROGRAM + bytes(2048 - len(PROGRAM)))
    toc = directory/'toc.txt';toc.write_text(Toc.from_image(disc).text(), encoding='ascii', newline='\n')
    group = dict(id='resident', mpr=MPR, roots=list(roots),
                 loads=[dict(id='program', lba=1, byte_offset=0, sectors=1, length=len(PROGRAM),
                             destination=0x100000, sha256=hashlib.sha256(PROGRAM).hexdigest())])
    if live is not None:
        group['operand_live'] = copy.deepcopy(live)
    document = dict(format=cd.MAP_FORMAT, schema=1, coordinate=cd.COORDINATE, policy=cd.POLICY,
                    media=dict(format='iso', image_sha256=Toc.from_image(disc).image_sha256, toc_sha256=project.sha256(toc)),
                    groups=[group])
    path = directory/'map.json';path.write_text(json.dumps(document), encoding='utf-8')
    return path, dict(disc=disc, toc=toc), document


class OperandLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.map, self.images, self.document = authored(self.root)
        self.declared = cd.declare(self.map, self.root/'declared', **self.images)

    def test_declared_sites_are_marked_and_refusals_hold(self):
        marked = {(row['pc'], row['data'][0]) for row in self.declared.instructions if row.get('operand_live')}
        self.assertEqual(marked, {(0x4000, 0xB9), (0x4003, 0xA9), (0x4005, 0x13)})
        compilation = load_compilation(self.declared.path, source_images=self.images)
        sites = compilation.selection()['operand_live_sites']
        self.assertEqual([(site['pc'], site['opcode'], site['physical'][0]) for site in sites],
                         [(0x4000, 0xB9, 0x100000), (0x4003, 0xA9, 0x100003), (0x4005, 0x13, 0x100005)])
        cases = {
            'opcode disagrees with disc': [dict(pc=0x4003, opcode=0xA2)],
            'site is not a root': [dict(pc=0x4001, opcode=0x00)],
            'unsorted': [dict(pc=0x4003, opcode=0xA9), dict(pc=0x4000, opcode=0xB9)],
            'bytes field': [dict(pc=0x4003, opcode=0xA9, data=[0x42])],
            'empty': [],
        }
        for label, live in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as other:
                path, images, _ = authored(Path(other), live=live)
                with self.assertRaises(ValueError):
                    cd.declare(path, Path(other)/'declared', **images)

    def test_emission_records_sites_and_the_catalogue_rederives_them(self):
        output = self.root/'module'
        manifest = emit_declarations(self.declared.path, None, output, source_images=self.images)
        self.assertEqual(manifest['operand_live']['protocol'], OPERAND_LIVE_PROTOCOL)
        self.assertEqual(len(manifest['operand_live']['sites']), 3)
        text = (output/'module.cpp').read_text(encoding='utf-8')
        self.assertIn('unsigned(*operand_0)|(unsigned(*operand_1)<<8)', text)  # Live table base.
        load_native_catalog(output/'module.json', self.declared.path, source_images=self.images,
                            producer_contract='declared-cd-loads-abi29-v1')
        original = (output/'module.json').read_bytes()
        for tamper in (lambda m: m['operand_live']['sites'].pop(), lambda m: m.pop('operand_live'),
                       lambda m: m['operand_live'].update(protocol='anything-goes')):
            with self.subTest(tamper=tamper):
                value = json.loads(original);tamper(value)
                (output/'module.json').write_text(json.dumps(value, indent=2)+'\n', encoding='utf-8', newline='\n')
                with self.assertRaises(ValueError):
                    load_native_catalog(output/'module.json', self.declared.path, source_images=self.images,
                                        producer_contract='declared-cd-loads-abi29-v1')
        (output/'module.json').write_bytes(original)

    def test_maps_without_sites_emit_exactly_as_before(self):
        with tempfile.TemporaryDirectory() as other:
            path, images, _ = authored(Path(other), live=None)
            declared = cd.declare(path, Path(other)/'declared', **images)
            manifest = emit_declarations(declared.path, None, Path(other)/'module', source_images=images)
            self.assertNotIn('operand_live', manifest)
            self.assertNotIn('operand_0)|', (Path(other)/'module/module.cpp').read_text(encoding='utf-8'))

    def two_contexts(self, directory, live):
        """The same load and roots in two contexts that differ only in MPR6; one declares the site live."""
        path, images, document = authored(directory, live=None)
        other = copy.deepcopy(document['groups'][0]);other['id'] = 'other';other['mpr'] = MPR[:6]+[133, 0]
        if live:
            document['groups'][0]['operand_live'] = [dict(pc=0x4003, opcode=0xA9)]
        document['groups'].append(other)
        path.write_text(json.dumps(document), encoding='utf-8')
        return cd.declare(path, directory/'declared', **images), images

    def test_shared_layout_never_reuses_a_non_live_chunk_for_a_live_context(self):
        with tempfile.TemporaryDirectory() as other:
            directory = Path(other)
            declared, images = self.two_contexts(directory, live=True)
            manifest = emit_declarations(declared.path, None, directory/'module', source_images=images,
                                         partition_layout='shared', operand_sharing=True)
            self.assertEqual(len(manifest['operand_live']['sites']), 1)
            self.assertEqual(manifest['shared_part_count'], manifest['unshared_partition_count'])  # Not merged (#102).
            load_native_catalog(directory/'module/module.json', declared.path, source_images=images,
                                producer_contract='declared-cd-loads-abi29-v1')
        with tempfile.TemporaryDirectory() as other:
            directory = Path(other)
            declared, images = self.two_contexts(directory, live=False)
            manifest = emit_declarations(declared.path, None, directory/'module', source_images=images,
                                         partition_layout='shared', operand_sharing=True)
            self.assertLess(manifest['shared_part_count'], manifest['unshared_partition_count'])  # Ordinary reuse kept.

    @unittest.skipUnless(consumer_compiler() and shutil.which('cmake') and shutil.which('ninja'), 'CMake/Ninja/C++ required')
    def test_compiled_sites_follow_rewritten_operands_and_miss_rewritten_opcodes(self):
        emit_declarations(self.declared.path, None, self.root/'module', source_images=self.images)
        (self.root/'probe.cpp').write_text(r'''#include "pce/runtime.hpp"
#include <iostream>
#include <stdexcept>
int main(){try{
pce::Bus bus;bus.kind[0x80]=pce::BankKind::ram;bus.kind[0xF8]=pce::BankKind::ram;
auto& m=*bus.bytes;const unsigned char program[]={0xB9,0x00,0x30,0xA9,0x42,0x13,0x07,0x80,0xFE};
for(unsigned i=0;i<sizeof program;++i)m[0x100000+i]=program[i];
m[0x1F1002]=0x77;m[0x1F1102]=0x55;
auto step=[&](unsigned pc,unsigned y){pce::Cpu s;s.mpr={255,248,128,129,130,131,132,0};s.pc=pc;s.y=y;
  auto exit=pce::generated_step(bus,s,1000000);return std::make_pair(exit,s);};
auto need=[](bool ok,const char* why){if(!ok)throw std::runtime_error(why);};
auto [e1,s1]=step(0x4000,2);need(e1==pce::Exit::executed&&s1.a==0x77&&s1.pc==0x4003&&s1.cycles==5&&s1.native_steps==1,"disc table base");
m[0x100002]=0x31;
auto [e2,s2]=step(0x4000,2);need(e2==pce::Exit::executed&&s2.a==0x55&&s2.pc==0x4003&&s2.cycles==5&&s2.native_steps==1,"patched table base not read live");
auto [e3,s3]=step(0x4003,0);need(e3==pce::Exit::executed&&s3.a==0x42&&s3.cycles==2,"disc immediate");
m[0x100004]=0x99;
auto [e4,s4]=step(0x4003,0);need(e4==pce::Exit::executed&&s4.a==0x99&&(s4.p&0x80)&&s4.cycles==2&&s4.native_steps==1,"patched immediate not read live");
m[0x100004]=0x00;
auto [e5,s5]=step(0x4003,0);need(e5==pce::Exit::executed&&s5.a==0&&(s5.p&0x02),"patched zero immediate flags");
m[0x100003]=0xA2;
auto [e6,s6]=step(0x4003,0);need(e6==pce::Exit::miss&&s6.native_steps==0&&s6.ticks==0,"rewritten opcode executed natively");
m[0x100008]=0xFD;
auto [e7,s7]=step(0x4007,0);need(e7==pce::Exit::miss&&s7.native_steps==0,"ordinary site accepted a new operand");
std::cout<<"operand-live sites: patched base and immediate read live, opcode and ordinary-site rewrites miss\n";
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}}
''', encoding='utf-8')
        (self.root/'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.20)
project(OperandLive LANGUAGES CXX)
set(PCE_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(PCE_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
add_subdirectory("{ROOT.as_posix()}" tool)
pce_add_native_module(objects MODULE module/module.cpp MANIFEST module/module.json)
add_executable(live-probe probe.cpp)
target_link_libraries(live-probe PRIVATE pce-runtime ${{objects}})
''', encoding='utf-8')
        for command in (['cmake', '-S', str(self.root), '-B', str(self.root/'build'), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
                         '-DCMAKE_CXX_COMPILER='+consumer_compiler()],
                        ['cmake', '--build', str(self.root/'build'), '--target', 'live-probe', '--parallel', '2'],
                        [str(self.root/'build'/('live-probe.exe' if os.name == 'nt' else 'live-probe'))]):
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


# Control flow (#177 follow-up): live jumps and branches at logical $4000:
#   $4000 JMP $4010     4C 10 40   live
#   $4003 JSR $4020     20 20 40   live
#   $4006 BNE +2        D0 02      live
#   $4008 BBR0 $10,+2   0F 10 02   live
#   $400B BSR +2        44 02      live
#   $400D BRA $400D     80 FE      ordinary
#   $400F RTS           60         (refused as a live site: no operand target)
FLOW = bytes.fromhex('4c1040' '202040' 'd002' '0f1002' '4402' '80fe' '60')
FLOW_LIVE = [dict(pc=0x4000, opcode=0x4C), dict(pc=0x4003, opcode=0x20), dict(pc=0x4006, opcode=0xD0),
             dict(pc=0x4008, opcode=0x0F), dict(pc=0x400B, opcode=0x44)]


class ControlFlowLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def declare(self, directory, live):
        global PROGRAM
        saved, PROGRAM = PROGRAM, FLOW
        try:
            path, images, _ = authored(directory, live=live, roots=(0x4000, 0x4003, 0x4006, 0x4008, 0x400B, 0x400D, 0x400F))
        finally:
            PROGRAM = saved
        return cd.declare(path, directory/'declared', **images), images

    def test_direct_control_flow_is_live_capable_and_returns_refuse(self):
        declared, _ = self.declare(self.root, FLOW_LIVE)
        marked = sorted((row['pc'], row['data'][0]) for row in declared.instructions if row.get('operand_live'))
        self.assertEqual(marked, [(0x4000, 0x4C), (0x4003, 0x20), (0x4006, 0xD0), (0x4008, 0x0F), (0x400B, 0x44)])
        with tempfile.TemporaryDirectory() as other, self.assertRaises(ValueError):
            self.declare(Path(other), FLOW_LIVE + [dict(pc=0x400F, opcode=0x60)])

    def test_compiled_jumps_and_branches_follow_rewritten_operands(self):
        declared, images = self.declare(self.root, FLOW_LIVE)
        emit_declarations(declared.path, None, self.root/'module', source_images=images)
        (self.root/'probe.cpp').write_text(r'''#include "pce/runtime.hpp"
#include <iostream>
#include <stdexcept>
int main(){try{
pce::Bus bus;bus.kind[0x80]=pce::BankKind::ram;bus.kind[0xF8]=pce::BankKind::ram;
auto& m=*bus.bytes;const unsigned char program[]={0x4C,0x10,0x40,0x20,0x20,0x40,0xD0,0x02,0x0F,0x10,0x02,0x44,0x02,0x80,0xFE,0x60};
for(unsigned i=0;i<sizeof program;++i)m[0x100000+i]=program[i];
auto step=[&](unsigned pc,std::uint8_t p=0){pce::Cpu s;s.mpr={255,248,128,129,130,131,132,0};s.pc=pc;s.p=p;s.sp=0xFF;
  auto exit=pce::generated_step(bus,s,1000000);return std::make_pair(exit,s);};
auto need=[](bool ok,const char* why){if(!ok)throw std::runtime_error(why);};
auto [e1,s1]=step(0x4000);need(e1==pce::Exit::executed&&s1.pc==0x4010&&s1.native_steps==1,"JMP disc target");
m[0x100001]=0x30;m[0x100002]=0x41;
auto [e2,s2]=step(0x4000);need(e2==pce::Exit::executed&&s2.pc==0x4130&&s2.native_steps==1&&s2.cycles==4,"JMP live target");
m[0x100004]=0x00;m[0x100005]=0x50;
auto [e3,s3]=step(0x4003);need(e3==pce::Exit::executed&&s3.pc==0x5000&&s3.sp==0xFD&&m[0x1F01FF]==0x40&&m[0x1F01FE]==0x05,"JSR live target and return");
m[0x100007]=0x10;
auto [e4,s4]=step(0x4006,0);need(e4==pce::Exit::executed&&s4.pc==0x4018&&s4.native_steps==1,"BNE live offset taken");
m[0x100007]=0xF0;
auto [e5,s5]=step(0x4006,0);need(e5==pce::Exit::executed&&s5.pc==0x3FF8,"BNE live negative offset");
auto [e6,s6]=step(0x4006,0x02);need(e6==pce::Exit::executed&&s6.pc==0x4008,"BNE not taken");
m[0x1F0010]=0x00;m[0x10000A]=0x20;
auto [e7,s7]=step(0x4008);need(e7==pce::Exit::executed&&s7.pc==0x402B&&s7.native_steps==1,"BBR0 live offset taken");
m[0x1F0011]=0x01;m[0x100009]=0x11;
auto [e8,s8]=step(0x4008);need(e8==pce::Exit::executed&&s8.pc==0x400B,"BBR0 live zero-page byte not taken");
m[0x10000C]=0x40;
auto [e9,s9]=step(0x400B);need(e9==pce::Exit::executed&&s9.pc==0x404D&&s9.sp==0xFD,"BSR live offset");
m[0x10000E]=0xFD;
auto [ea,sa]=step(0x400D);need(ea==pce::Exit::miss&&sa.native_steps==0,"ordinary branch accepted a new offset");
m[0x100000]=0x6C;
auto [eb,sb]=step(0x4000);need(eb==pce::Exit::miss&&sb.native_steps==0,"rewritten opcode executed natively");
std::cout<<"control-flow operand-live sites follow rewritten targets\n";
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}}
''', encoding='utf-8')
        (self.root/'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.20)
project(ControlFlowLive LANGUAGES CXX)
set(PCE_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(PCE_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
add_subdirectory("{ROOT.as_posix()}" tool)
pce_add_native_module(objects MODULE module/module.cpp MANIFEST module/module.json)
add_executable(flow-probe probe.cpp)
target_link_libraries(flow-probe PRIVATE pce-runtime ${{objects}})
''', encoding='utf-8')
        for command in (['cmake', '-S', str(self.root), '-B', str(self.root/'build'), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
                         '-DCMAKE_CXX_COMPILER='+consumer_compiler()],
                        ['cmake', '--build', str(self.root/'build'), '--target', 'flow-probe', '--parallel', '2'],
                        [str(self.root/'build'/('flow-probe.exe' if os.name == 'nt' else 'flow-probe'))]):
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


# Authored bit tests at logical $4000:
#   $4000 TST #$80,$3000,X  B3 80 00 30   live (mask and address)
#   $4004 BIT $3000         2C 00 30      live
#   $4007 TSB $10           04 10         live
#   $4009 BRA $4009         80 FE         ordinary
TESTS = bytes.fromhex('b3800030' '2c0030' '0410' '80fe')
TESTS_LIVE = [dict(pc=0x4000, opcode=0xB3), dict(pc=0x4004, opcode=0x2C), dict(pc=0x4007, opcode=0x04)]


class BitTestLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def declare(self, directory, live):
        global PROGRAM
        saved, PROGRAM = PROGRAM, TESTS
        try:
            path, images, _ = authored(directory, live=live, roots=(0x4000, 0x4004, 0x4007, 0x4009))
        finally:
            PROGRAM = saved
        return cd.declare(path, directory/'declared', **images), images

    def test_bit_tests_are_live_capable(self):
        declared, _ = self.declare(self.root, TESTS_LIVE)
        marked = sorted((row['pc'], row['data'][0]) for row in declared.instructions if row.get('operand_live'))
        self.assertEqual(marked, [(0x4000, 0xB3), (0x4004, 0x2C), (0x4007, 0x04)])

    @unittest.skipUnless(consumer_compiler() and shutil.which('cmake') and shutil.which('ninja'), 'CMake/Ninja/C++ required')
    def test_compiled_bit_tests_follow_rewritten_masks_and_addresses(self):
        declared, images = self.declare(self.root, TESTS_LIVE)
        emit_declarations(declared.path, None, self.root/'module', source_images=images)
        (self.root/'probe.cpp').write_text(r'''#include "pce/runtime.hpp"
#include <iostream>
#include <stdexcept>
int main(){try{
pce::Bus bus;bus.kind[0x80]=pce::BankKind::ram;bus.kind[0xF8]=pce::BankKind::ram;
auto& m=*bus.bytes;const unsigned char program[]={0xB3,0x80,0x00,0x30,0x2C,0x00,0x30,0x04,0x10,0x80,0xFE};
for(unsigned i=0;i<sizeof program;++i)m[0x100000+i]=program[i];
auto step=[&](unsigned pc,unsigned a,unsigned x){pce::Cpu s;s.mpr={255,248,128,129,130,131,132,0};s.pc=pc;s.a=a;s.x=x;s.p=0;
  auto exit=pce::generated_step(bus,s,1000000);return std::make_pair(exit,s);};
auto need=[](bool ok,const char* why){if(!ok)throw std::runtime_error(why);};
m[0x1F1002]=0xC0;m[0x1F1102]=0x01;
auto [e1,s1]=step(0x4000,0,2);need(e1==pce::Exit::executed&&s1.pc==0x4004&&s1.p==0xC0&&s1.cycles==8&&s1.native_steps==1,"TST disc mask and address");
m[0x100001]=0x01;
auto [e2,s2]=step(0x4000,0,2);need(e2==pce::Exit::executed&&s2.p==0xC2&&s2.native_steps==1,"TST live mask");
m[0x100003]=0x31;
auto [e3,s3]=step(0x4000,0,2);need(e3==pce::Exit::executed&&s3.p==0x00&&s3.native_steps==1,"TST live address");
m[0x1F1000]=0x40;
auto [e4,s4]=step(0x4004,0x01,0);need(e4==pce::Exit::executed&&s4.pc==0x4007&&s4.p==0x42,"BIT disc address");
m[0x100005]=0x02;
auto [e5,s5]=step(0x4004,0x80,0);need(e5==pce::Exit::executed&&s5.p==0xC0&&s5.native_steps==1,"BIT live address");
m[0x1F0010]=0x30;
auto [e6,s6]=step(0x4007,0x0F,0);need(e6==pce::Exit::executed&&s6.pc==0x4009&&m[0x1F0010]==0x3F&&s6.p==0x00,"TSB disc zero page");  // HuC6280: Z from the result.
m[0x100008]=0x20;m[0x1F0020]=0x80;
auto [e7,s7]=step(0x4007,0x01,0);need(e7==pce::Exit::executed&&m[0x1F0020]==0x81&&m[0x1F0010]==0x3F&&s7.native_steps==1,"TSB live zero page");
m[0x100000]=0x93;
auto [e8,s8]=step(0x4000,0,2);need(e8==pce::Exit::miss&&s8.native_steps==0,"rewritten opcode executed natively");
std::cout<<"bit-test operand-live sites follow rewritten masks and addresses\n";
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}}
''', encoding='utf-8')
        (self.root/'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.20)
project(BitTestLive LANGUAGES CXX)
set(PCE_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(PCE_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
add_subdirectory("{ROOT.as_posix()}" tool)
pce_add_native_module(objects MODULE module/module.cpp MANIFEST module/module.json)
add_executable(test-probe probe.cpp)
target_link_libraries(test-probe PRIVATE pce-runtime ${{objects}})
''', encoding='utf-8')
        for command in (['cmake', '-S', str(self.root), '-B', str(self.root/'build'), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
                         '-DCMAKE_CXX_COMPILER='+consumer_compiler()],
                        ['cmake', '--build', str(self.root/'build'), '--target', 'test-probe', '--parallel', '2'],
                        [str(self.root/'build'/('test-probe.exe' if os.name == 'nt' else 'test-probe'))]):
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


if __name__ == '__main__':
    unittest.main()
