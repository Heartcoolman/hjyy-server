"""TW 63.1.1.79 server-only draft. Recheck the pinned resource decisions offline."""
import json
from pathlib import Path
import re
import unittest

from hjyy.services import b3_scene_interact, mounts, p10_scene
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from scripts.client_in_audit import TWResources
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
        backup = Path(__file__).resolve().parents[2] / 'runtime' / 'backups/com.hjyy.clx-20261221-2345'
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
