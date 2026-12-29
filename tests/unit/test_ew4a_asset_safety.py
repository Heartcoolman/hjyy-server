"""TW 63.1.1.79 server-only draft. Historical decisions are hashed, not runtime fixtures."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hjyy.services import (asset_safety, b1_bag_daily as bag, b3_collect_look as look,
                           b3_scene_interact as scene, dyeing, mounts, outfits, replace_effects as effects)
from hjyy.services.tables import BUILD, TableError
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive


def fingerprint(values):
    # Canonical sorted IDs or tuples from the pre-migration e200d52 policy.
    return sha256(json.dumps(sorted(values), separators=(',', ':')).encode()).hexdigest()


class AssetSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_independent_pin_payload_build_and_immutable_results(self):
        raw = asset_safety.PATH.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), asset_safety.FILE_SHA256)
        data = json.loads(raw)
        self.assertEqual((data['build'], data['repository']), (BUILD, 240171))
        rules = asset_safety.read(asset_safety.PATH)
        with self.assertRaises(TypeError):
            rules['missing_paths'][1] = frozenset()
        with self.assertRaises(AttributeError):
            rules['views'].clear()
        with self.assertRaises(TypeError):
            asset_safety.lookup('actions')[4] = ()
        with TemporaryDirectory() as tmp:
            file = Path(tmp).resolve() / 'policy.json'
            data['views']['missing_model'].pop()
            file.write_text(json.dumps(data))
            with self.assertRaisesRegex(TableError, 'file_checksum'):
                asset_safety.read(file)
            for reason in ('payload_checksum', 'build'):
                if reason == 'build':
                    data.pop('build')
                    file.write_text(json.dumps(data))
                with patch.object(asset_safety, 'FILE_SHA256', sha256(file.read_bytes()).hexdigest()):
                    with self.assertRaisesRegex(TableError, reason):
                        asset_safety.read(file)

    @requires_archive
    def test_rebuild_matches_committed_bytes_without_reading_policy(self):
        from scripts import client_in_audit
        if client_in_audit.tw_archive is None:
            self.skipTest('offline archive reader unavailable')
        from scripts import prepare_tw_asset_safety as tool
        if not (Path(client_in_audit.tw_archive.DEFAULT_BACKUP_DIR) / 'resources.tar').is_file():
            self.skipTest('offline TW archive unavailable')
        with patch.object(asset_safety, 'load', side_effect=AssertionError('circular resource decision')):
            self.assertEqual(tool.generate(), asset_safety.PATH.read_bytes())

    def test_exact_legacy_views_mount_models_saddles_and_fake_activation(self):
        self.assertEqual(len(outfits.UNAVAILABLE_VIEWS), 130)
        self.assertEqual(fingerprint(outfits.UNAVAILABLE_VIEWS),
                         'a4e0e1208b32167cd96ee1c3943396791445c98258f9b7952ce63f33daf5cc6c')
        self.assertTrue(all(not outfits.view_safe(self.tw, n) for n in outfits.UNAVAILABLE_VIEWS))
        self.assertEqual(len(mounts._AUDITED_MODELS), 71)
        self.assertEqual(fingerprint(mounts._AUDITED_MODELS),
                         'e68e1d77470a564ee709a7d83655576ace67e18ecfaba7583f5eed77cde02fdf')
        self.assertEqual(mounts.UNAVAILABLE_SADDLES, {14, 17})
        self.assertEqual(mounts.UNAVAILABLE_ITEMS, {206116})
        self.assertFalse(mounts.ride_available(self.tw, self.tw.get('stuff_items', 206116)['horse_change']))
        self.assertFalse(mounts.ride_available(self.tw, 166))

    def test_every_missing_replacement_pair_is_denied(self):
        for groups, count, expected in (
            (effects.MISSING_PATHS, 62, '2fc1d65075837f43460e232a2ce8ce8b8b231e6e8f84bd9537ef3690a1c86439'),
            (effects.MISSING_MODELS, 15, '05d5bc16c4ec52ba0af051ec49c972b4036be9d3273ab6aee77a0b5a4dc88967'),
        ):
            pairs = [(school, no) for school, numbers in groups.items() for no in numbers]
            self.assertEqual((len(pairs), fingerprint(pairs)), (count, expected))
            for school, no in pairs:
                self.assertIsNone(effects._slot(self.tw, school, no))
        self.assertEqual(effects._slot(self.tw, 1, 1), 'equip_no')

    def test_special_materials_and_toy_take_graphs(self):
        self.assertEqual(dyeing.MISSING_SPECIAL, {(1657, 2, 0)})
        palette = self.tw.get('cloth_color', 1657)
        self.assertFalse(dyeing.special_color_safe(palette, 2, palette['rgb_w'][0]))
        self.assertTrue(dyeing.special_color_safe(palette, 2, palette['rgb_b'][0]))
        self.assertTrue(dyeing.special_color_safe(palette, 1, palette['rgb_w'][0]))
        self.assertEqual(asset_safety.load()['toys'], {121657, 121824})
        for key, row in self.tw.rows['components'].items():
            if row.get('model') in asset_safety.load()['toys']:
                with self.assertRaisesRegex(scene.Refused, 'missing_toy_graph'):
                    scene._placement_row(self.tw, key)

    def test_other_replaced_lookups_preserve_the_reviewed_routes(self):
        fragments = [n for n, r in self.tw.rows['stuff_items'].items() if bag._fragment_recipe(self.tw, r)]
        self.assertEqual(fingerprint(fragments), '4d510a7e29ee11ad224dc9ed790591b2c9d635c628da14a6180e91945cf1168a')
        self.assertEqual(fingerprint(asset_safety.lookup('wardrobe').items()),
                         '5dc62c177e49a352c3c853d064fd861f36f8139ffdd3780051eca8f9fce973eb')
        self.assertEqual(fingerprint(asset_safety.lookup('transitions').items()),
                         'afc01a9efcc60ef178f75eaeef6cc4e562cf8d42e80f6e21b08757340e27c7ce')
        books = asset_safety.lookup('books')
        self.assertEqual(fingerprint((n, links[:2]) for n, links in books.items()),
                         '9676a1c4c074bf509a0e2e250326c2b8133b4f70af816563fa439dd11f6117f4')
        self.assertEqual(len({no for _, _, members in books.values() for no in members}), 137)
        actions = asset_safety.lookup('actions')
        self.assertEqual(fingerprint((n, *links[:3]) for n, links in actions.items()),
                         'ab0546d8b82af431df1339a5573448238be7d456bdfe2442672add34dc65a54b')

    def test_every_face_and_hair_matches_its_body_including_account_preview(self):
        for table, groups, expected in (
            ('player_face_data', look.HEADS, 'd0ec93a70f23816d4bd31f269e9dbc2d5123ad5f9ffae8eeecdbb06e559e2d4e'),
            ('player_hair_data', look.HAIR, 'c56ca17674566c0c0935e7465f312efdbd623572c8c132f0747eb381a04fa592'),
        ):
            entries = [(n, row['body_type']) for n, row in self.tw.rows[table].items()]
            self.assertEqual(fingerprint(entries), expected)
            self.assertEqual(sorted(entries), sorted((n, b) for b, ids in enumerate(groups) for n in ids))
            for no, body in entries:
                head = no if table == 'player_face_data' else look.HEADS[body][0]
                hair = no if table == 'player_hair_data' else look.HAIR[body][0]
                parts = [b'', b'', str(head).encode(), str(hair).encode(), str(body).encode(), b'0', b'\1'*3]
                data = dict(face_info_version=2, face_info=b'\xff\x02' + b'\0'.join(parts))
                self.assertEqual(look.face_preview(data, body), look.face_preview(data, body, tw=self.tw))
                wrong = (body + 1) % 4
                parts[4] = str(wrong).encode()
                data['face_info'] = b'\xff\x02' + b'\0'.join(parts)
                with self.assertRaises(look.Refused):
                    look.face_preview(data, wrong, tw=self.tw)

    def test_every_hair_price_and_missing_scheme(self):
        prices = []
        for no, row in self.tw.rows['hair_color'].items():
            for key, price in row.items():
                if not key.startswith('item_id_num_'):
                    continue
                scheme = int(key.rsplit('_', 1)[1])
                costs = (price,) if type(price[0]) is int else price
                prices.append((no, scheme, costs))
                if outfits.view_safe(self.tw, no):
                    paid = []
                    state = dict(base={}, equip_views=dict(has_views={no: -1}, dress_views={}))
                    with patch.object(look, 'consume', lambda s, tw, n, amount: paid.append((n, amount))):
                        look.wardrobe(state, self.tw, 'rpc_hair_dyeing_unlock', (no, scheme, True), 0)
                    self.assertEqual(tuple(paid), costs)
        self.assertEqual((len(look._DYES_7), len(look._DYES_10), len(prices)), (48, 63, 966))
        self.assertEqual(fingerprint(prices), 'd084e2e5ca77b1387fec71af1ce8bb3b656167242692953507b45ae41f0204b8')
        no = next(n for n in look._DYES_7 if outfits.view_safe(self.tw, n))
        state = dict(base={}, equip_views=dict(has_views={no: -1}, dress_views={}))
        with self.assertRaises(look.Refused):
            look.wardrobe(state, self.tw, 'rpc_hair_dyeing_unlock', (no, 8, True), 0)
        self.assertNotIn('hair_dyeing', state['equip_views'])

    def test_plan_limits_fee_and_name_follow_the_switch(self):
        cfg = self.tw.get('numerical_plan_switch', 1)
        currency, fee = cfg['new_fee']
        limit = cfg['plan_maxnum']
        state = dict(base=dict(gold=fee))
        with patch.object(bag, '_pay', wraps=bag._pay) as charge:
            bag.plan(state, self.tw, 'numerical_plan_unlock_one', (2,), 0)
            charge.assert_called_once_with(state, self.tw, currency, fee)
        self.assertEqual(state['base']['gold'], 0)
        for no in (2, limit, limit + 1):
            with self.assertRaises(bag.Refused):
                bag.plan(state, self.tw, 'numerical_plan_unlock_one', (no,), 0)
        label = '江' * cfg['planname_max']
        bag.plan(state, self.tw, 'rpc_numerical_plan_set_name', (2, label), 0)
        with self.assertRaises(bag.Refused):
            bag.plan(state, self.tw, 'rpc_numerical_plan_set_name', (2, label + '湖'), 0)
        self.assertEqual(state['numerical_plan'][2]['name'], label)
