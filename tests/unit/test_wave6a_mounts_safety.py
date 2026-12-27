"""TW 63.1.1.79 server-only draft. Recheck the pinned resource decisions offline."""
import ctypes
from ctypes.util import find_library
import json
from pathlib import Path
import re
import struct
import tarfile
import unittest
from uuid import UUID

from hjyy.services import b3_scene_interact, mounts, p10_scene
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from tests.unit import requires_archive


class MountSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows['ride_data']

    def save(self, no, slot, mode):
        return dict(attr={}, mount=dict(is_riding=True, is_flying=False, used_mount=str(no), riding_mode=mode),
                    mounts_data=dict(has_mounts={no: -1}, dress_mounts={slot: no}, dress_mount=no))

    def test_every_slot_mode_and_legacy_checkpoint(self):
        self.assertEqual(len(self.rows), 140)
        self.assertEqual(sum(not r['show'] for r in self.rows.values()), 68)
        self.assertEqual({n for n, r in self.rows.items() if r['model'] not in self.tw.rows['model']},
                         {111, 116, 147})
        self.assertEqual({n for n, r in self.rows.items() if 5 in r.get('riding_mode', ())},
                         {85, 89, 99, 135, 143, 149, 166})
        allowed = {n for n in self.rows if mounts.ride_available(self.tw, n)}
        self.assertEqual(len(allowed), 71)
        self.assertEqual({n for n in allowed if not self.rows[n]['show']}, {25, 54, 55})
        self.assertEqual({n for n in self.rows if self.rows[n]['show'] and n not in allowed},
                         {20, 85, 100, 114})
        for no, row in self.rows.items():
            for slot in row.get('riding_type', (1,)):
                for mode in row.get('riding_mode', (1,)):
                    with self.subTest(no=no, slot=slot, mode=mode):
                        s = self.save(no, slot, mode)
                        valid = no in allowed and mode not in (6, 8, 9)
                        if valid:
                            mounts.validate(s, self.tw)
                        else:
                            with self.assertRaises(FieldError):
                                mounts.validate(s, self.tw)
                        restore = valid and slot == 1
                        self.assertIs(mounts.initialize(s, self.tw, 7, 1), not restore)
                        self.assertEqual(s['mounts_data']['has_mounts'], {no: -1})
                        self.assertEqual(s['mounts_data']['dress_mounts'], {slot: no} if no in allowed else {})
                        self.assertEqual(s['mounts_data']['dress_mount'], no if no in allowed else -1)
                        self.assertEqual(s['mount'], dict(is_riding=restore, used_mount=str(no) if restore else '',
                                                         riding_mode=mode if restore else 0, is_flying=False))
                        self.assertFalse(mounts.initialize(s, self.tw, 7, 1))

    def test_bad_used_mount_or_mode_is_cleared_without_changing_valid_slots(self):
        for used, mode in (('166', 1), ('39', 5), ('39', 9)):
            s = self.save(39, 1, mode)
            s['mount']['used_mount'] = used
            s['mounts_data']['has_mounts'][166] = -1
            s['mounts_data']['dress_mounts'][2] = 166
            self.assertTrue(mounts.initialize(s, self.tw, 21, 1))
            self.assertFalse(s['mount']['is_riding'])
            self.assertEqual(s['mounts_data']['dress_mounts'], {1: 39})
            self.assertEqual(s['attr'], mounts._speeds(self.tw, {'is_riding': False}, {}))

    def test_missing_saddle_resources_detach_but_never_destroy_ownership(self):
        for saddle in (14, 17):
            s = self.save(1, 1, 1)
            data = s['mounts_data']
            data.update(has_saddles={saddle: -1}, dressed_mount_saddles={1: saddle})
            with self.assertRaises(FieldError):
                mounts.validate(s, self.tw)
            self.assertTrue(mounts.initialize(s, self.tw, 7, 1))
            self.assertEqual(data['has_saddles'], {saddle: -1})
            self.assertEqual(data['dressed_mount_saddles'], {})
            with self.assertRaises(p10_scene.Refused):
                b3_scene_interact.saddle(self.tw, s['mount'], data, 1, saddle, True, 1)


def _u16(data, at):
    return struct.unpack_from('<H', data, at)[0]


def repository(data):
    """Version 3 directory and type dictionaries, followed by GUID dependency records."""
    version, count = struct.unpack_from('<II', data)
    if version != 3:
        raise ValueError('unexpected repository version')
    end = 12 + _u16(data, 10)
    types = data[12:end].decode().split(';')
    if _u16(data, end) != 0xffff:
        raise ValueError('expected extended directory length')
    pos = end + 6 + struct.unpack_from('<I', data, end + 2)[0]
    folders = data[end+6:pos].decode().split(';')
    for _ in range(count):
        pos += 5
        guid, length = struct.unpack_from('<16sH', data, pos)
        pos += 18
        name = data[pos:pos+length].decode()
        pos += length
        folder, kind, refs = struct.unpack_from('<HHH', data, pos)
        pos += 6
        yield guid, folders[folder] + '/' + name, types[kind], struct.unpack_from('<' + '16s' * refs, data, pos)
        pos += refs * 16
    if pos != len(data):
        raise ValueError('repository record length mismatch')


def material_shaders(data):
    """MESSIAH material name followed by count and (submaterial, shader, flags, settings)."""
    if not data.startswith(b'.MESSIAH'):
        raise ValueError('unexpected material format')
    pos = 14 + _u16(data, 12)
    count = data[pos]
    pos += 1
    for _ in range(count):
        pos += 2 + _u16(data, pos)
        size = _u16(data, pos)
        pos += 2
        yield data[pos:pos+size]
        pos += size
        pos += 6 + _u16(data, pos + 4)
    if pos != len(data):
        raise ValueError('material record length mismatch')


def shader_cache(data):
    library = find_library('lzo2') or next((p for p in (
        Path('/opt/homebrew/opt/lzo/lib/liblzo2.dylib'), Path('/usr/local/opt/lzo/lib/liblzo2.dylib')
    ) if p.is_file()), None)
    if not library:
        raise unittest.SkipTest('liblzo2 is required for the offline shader audit')
    if data[:4] != b'ZZZZ':
        raise ValueError('unexpected shader cache')
    size = ctypes.c_size_t(struct.unpack_from('<I', data, 4)[0])
    buf = ctypes.create_string_buffer(size.value)
    decompress = ctypes.CDLL(library).lzo1x_decompress_safe
    decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p]
    if decompress(data[8:], len(data)-8, buf, ctypes.byref(size), None) or size.value != len(buf):
        raise ValueError('invalid LZO shader cache')
    return buf.raw


class TWResources:
    """Read-only index for physical files and virtual Messiah paths. Never extract the tar."""

    def __init__(self, backup, stream):
        self.stream = stream
        prefix = 'LocalData/Patch/'
        listed = {s.removeprefix(prefix) for s in (backup / 'resources.list').read_text().splitlines()}
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as archive:
            self.files = {m.name.removeprefix(prefix): (m.offset_data, m.size) for m in archive
                          if m.isfile() and m.size and m.name.startswith(prefix)}
        self.anims = {Path(p).stem.lower() for p in self.files if p.endswith('.anim')}
        self.assets, self.by_id = {}, {}
        for guid, path, kind, refs in repository(self.read('resource.repository')):
            uid = str(UUID(bytes=guid))
            key = uid[:2] + '/' + uid
            candidates = (key + '.4', key + '.1') if kind == 'Texture2D' else (key,)
            physical = next((k for k in candidates if k in self.files and k in listed), None)
            if physical is None:
                raise ValueError(f'{path}: missing {candidates}')
            self.assets[path] = kind, physical, refs
            self.by_id[guid] = path
        self.cache = shader_cache(self.read('ShaderCache/____.binx'))
        self.shaders = {}
        self.available = {}

    def read(self, name):
        from compression import zstd
        offset, size = self.files[name]
        self.stream.seek(offset)
        raw = self.stream.read(size).removeprefix(b'CCCC')
        if raw.startswith(b'ZSTD'):
            # resource.repository has additional bytes following the first frame.
            expected = struct.unpack_from('<I', raw, 4)[0]
            raw = zstd.ZstdDecompressor().decompress(raw[8:])
            if len(raw) != expected:
                raise ValueError(f'{name}: truncated Zstd frame')
        return raw

    def missing_shaders(self, roots):
        pending, seen = set(roots), set()
        while pending:
            path = pending.pop()
            seen.add(path)
            kind, physical, refs = self.assets[path]
            pending.update(self.by_id[g] for g in refs if self.by_id[g] not in seen)
            if kind == 'Material':
                if path not in self.shaders:
                    self.shaders[path] = tuple(material_shaders(self.read(physical)))
                for shader in self.shaders[path]:
                    if shader not in self.available:
                        self.available[shader] = struct.pack('<H', len(shader)) + shader in self.cache
                    if not self.available[shader]:
                        yield path, shader


def fields(row, keys):
    for key in keys:
        value = row.get(key, ())
        yield from (value,) if isinstance(value, str) else value


@requires_archive
class ArchiveSafety(unittest.TestCase):
    def test_client_mode_membership_fallback_and_manual_switch(self):
        if not (Path(__file__).resolve().parents[3] / 'hjyy-server-research/tools/pyc_tool.py').is_file():
            self.skipTest('offline TW module reader unavailable')
        from scripts.preflight_client import bodies, instructions, reader, standard
        if not standard.INDEX.is_file() or not standard.INDEX.with_name('.tw_tar_index.json').is_file():
            self.skipTest('offline TW module index unavailable')
        keys = json.loads(standard.INDEX.read_bytes())['path_to_key']
        with reader() as archive:
            def ops(path, name):
                module = archive.load_pyc_by_key(keys['hexm/client/' + path])
                body, = (c for c in bodies(module) if c.name.decode() == name)
                return list(instructions(body))

            mode = ops('entity_new/component/riding/ride.py', 'get_riding_mode')
            self.assertIn((744, 'LOAD_CONST', 'riding_mode'), mode)
            self.assertIn((745, 'LOAD_ATTR', 'riding_mode'), mode)
            self.assertIn((746, 'COMPARE_OP', 6), mode)  # Python 2 IN
            self.assertIn((749, 'LOAD_ATTR', 'DEFAULT_RIDE_MODE'), mode)
            change = ops('service/mount/mount_service.py', 'change_riding_mode')
            self.assertEqual([change[i+1:i+3] for i, (_, op, arg) in enumerate(change)
                              if op == 'LOAD_CONST' and arg == 'rpc_change_riding_mode'],
                             [[(262, 'LOAD_CONST', 1), (262, 'CALL_FUNCTION', 2)],
                              [(269, 'LOAD_CONST', 2), (269, 'CALL_FUNCTION', 2)]])

    def test_all_ride_resources_match_server_policy(self):
        backup = Path.home() / 'Projects/hjyy-server/runtime/backups/com.hjyy.clx-20261221-2345'
        if not (backup / 'resources.tar').is_file():
            self.skipTest('read-only TW backup unavailable')
        tw = TwData.load()
        assets = TWResources(backup, self.enterContext((backup / 'resources.tar').open('rb')))
        self.assertEqual(len(assets.assets), 240171)
        self.assertEqual(len(assets.by_id), 240171)
        self.assertEqual(len(assets.cache), 5180908)
        accepted, effects, animations, shaders = set(), {}, {}, {}
        direct, graphs = set(), set()
        # ActionNode stores node label, optional empty field, editor coordinates, then AnimName.
        action = re.compile(rb'ActionNode\x00\x00\x01[^\x00]*\x00\x00\x01(?:\x00\x00\x01)?'
                            rb'-?\d+ -?\d+\x00\x00\x01([^\x00]*)\x00')
        for no, row in tw.rows['ride_data'].items():
            model = tw.rows['model'].get(row['model'])
            if not model:
                continue
            mesh = set(fields(model, ('meshes', 'saddle_meshes', 'mane_meshes', 'meshes_ku')))
            fx = {v.split(':')[0] for v in fields(model, [k for k in model if 'effect' in k
                                                         and isinstance(model[k], (str, tuple))])}
            if fx - assets.assets.keys():
                direct.add(no)
            self.assertTrue(set(fields(model, ('skeleton', 'anim_list'))) <= assets.files.keys())
            for path in fields(model, [k for k in model if 'graph' in k]):
                graphs.add(path)
                graph = assets.read(path)
                names = action.findall(graph)
                self.assertEqual(len(names), graph.count(b'ActionNode\x00'), path)
                for name in names:
                    if name and name.decode().lower() not in assets.anims:
                        animations.setdefault(no, set()).add(name)
                fx.update(k.decode() for k in re.findall(rb'(?<![A-Za-z0-9_])E/[A-Za-z0-9_./-]+', graph))
            absent = fx - assets.assets.keys()
            if absent:
                effects[no] = absent
            for _, shader in assets.missing_shaders(mesh | (fx - absent)):
                shaders.setdefault(no, set()).add(shader)
            # stuff_func:1295-1298 routes 206116 to fake_activate_mount. Model
            # 121141 is an interact boat, without Ride:351's char_riding_graph.
            if (no in tw.rows['mount_stuffs'] and row.get('stuff_no') != 206116
                    and mesh and model.get('skeleton') and model.get('base_graph')
                    and model.get('char_riding_graph')
                    and no not in effects and no not in animations and no not in shaders):
                accepted.add(no)
        self.assertEqual(len(assets.shaders), 515)
        self.assertEqual(sum(map(len, assets.shaders.values())), 1853)
        self.assertEqual((len(graphs), len(direct)), (272, 27))
        self.assertEqual(shaders, {145: {b'PBR_Ice'}, 149: {b'PBR_Crystal'},
                                   155: {b'PBR_Ice'}, 166: {b'PBR_Billboard'}})
        self.assertEqual(assets.shaders['Z/baxia/PBR_baxia_billboard_mat'], (b'PBR_Billboard',))
        self.assertEqual((len(effects), len(animations)), (47, 50))
        self.assertEqual((len(effects[166]), len(animations[166])), (12, 19))
        baxia = tw.get('model', 31110)
        self.assertEqual(len(baxia['meshes']), 8)
        self.assertEqual(len(baxia['attach_effect_list']), 12)
        self.assertTrue(all(s.split(':')[0] not in assets.assets for s in baxia['attach_effect_list']))
        self.assertTrue(all(s.startswith(b'riding_baxia_') for s in animations[166]))
        self.assertEqual(animations[85], {b'snwz_lion_idle'})
        self.assertEqual(accepted, {n for n in tw.rows['ride_data'] if mounts.ride_available(tw, n)})
        self.assertEqual({tw.get('ride_data', n)['model'] for n in accepted}, mounts._AUDITED_MODELS)
        missing_saddles = set()
        for no, row in tw.rows['saddle_items'].items():
            if (row.get('graph_path') and row['graph_path'] not in assets.files
                    or any(x.split(':')[0] not in assets.assets for x in fields(row, ('effect_path',)))
                    or list(assets.missing_shaders(row.get('meshes', ())))):
                missing_saddles.add(no)
        self.assertEqual(missing_saddles, mounts.UNAVAILABLE_SADDLES)
