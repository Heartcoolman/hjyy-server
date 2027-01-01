"""TW 63.1.1.79 server-only draft. Locked tables and local projections only."""
import ast
import inspect
import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from hjyy.entities.avatar_members import imp_playtest_r2c as gifts
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import b1_bag_daily as bag, client_hotfix, consumables, day_play, mall, stacks, title
from hjyy.services.tw_data import TwData
from hjyy.sync import live, p10_scene, phone_cleanup
from hjyy.sync.schema import Flag, View
from hjyy.sync.store import _dump, _unpack
from tests.unit import test_wave1e_offline as offline
from tests.unit.test_playtest_r2c_items_forces_gifts import NOW


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_title_stacks_have_one_owner_even_when_the_target_is_unavailable(self):
        results = Counter()
        for item in self.tw.rows['stuff_items'].values():
            if (item.get('type'), item.get('subtype')) != (3, 39):
                continue
            self.assertTrue(title.is_title_item(item))
            self.assertIsNone(consumables.playtest_kind(item))
            self.assertFalse(consumables.is_box(item))
            state = dict(base=dict(level=1), title={})
            code, event, data, reason = title._apply_item(state, self.tw, item, NOW)
            results[reason] += 1
            if reason:
                self.assertEqual((code, event, data), (stacks.BAD_ITEM, None, None))
                self.assertFalse(state['title'].get('title'))
            else:
                tid = str(item['tittle_id'])
                self.assertEqual((code, event, data), (stacks.OK, title.ADD_TITLE, {'tid': tid}))
                self.assertIn(tid, state['title']['title'])
        self.assertEqual(results.total(), 3291)
        self.assertEqual(results, {None: 1535, 'unknown_title': 1712, 'unknown_duration': 24,
                                   'missing_tittle_id': 10, 'unsupported_title_action': 10})
        for number, kind in ((371097, 'emotion'), (3105167, 'chat_custom'), (830400, 'book')):
            item = self.tw.get('stuff_items', number)
            self.assertFalse(title.is_title_item(item))
            self.assertEqual(consumables.playtest_kind(item), kind)

    def test_small_gift_requires_both_levels_and_exact_window(self):
        conf = self.tw.get('small_gift_conf', 1)
        self.assertEqual((len(conf), conf['free_reward'], conf['open_level'], conf['lv_server1']),
                         (19, 507093, 40, 160))
        state = dict(base=dict(level=conf['open_level'], server_level=conf['lv_server1']))
        start, end = map(gifts._parse_timestamp, conf['time_limit'])
        for when, code in ((start - 1, 800606), (start, 0), (end - 1, 0), (end, 800606)):
            self.assertEqual(gifts.small_gift_status(self.tw, state, when), code)
        for level in (None, False, str(conf['lv_server1']), conf['lv_server1'] - 1):
            state['base']['server_level'] = level
            self.assertEqual(gifts.small_gift_status(self.tw, state, NOW), 106041)

    def test_shop_filters_every_body_and_removes_stale_map_entries(self):
        tw = self.tw
        cfg = tw.get('tlshop_settings', 1)
        rejected = {str(k) for k, row in tw.rows['tlshop_items'].items() if row['stuff_no'] == 500669}
        self.assertTrue(rejected)
        for school, row in tw.rows['school_show'].items():
            for body in row['bodytype']:
                state = dict(base=dict(school=school, body_type=body, level=109),
                             normal_stuffs_data={}, equip_views={})
                bag.fields.restore(state)
                bag.open_shop(state, tw, '20004', NOW)
                window = state[bag.fields.LIMITED]
                keys = window['item_sort_list']
                self.assertEqual(len(keys), cfg['recommend_sum'])
                self.assertEqual({k for k in window if k.isdecimal()}, set(keys))
                self.assertTrue(rejected.isdisjoint(window))
                if body == 1:
                    self.assertNotIn('20001', keys)
                for key in keys:
                    real, _ = day_play.split_bound(window[key]['No'], tw)
                    self.assertEqual(mall.check_purchase(state, tw, real, 1, NOW), 0)
                stale = tw.get('tlshop_items', 20004)
                window['20004'] = dict(No=stale['stuff_no'], price=stale['real_price'],
                                       currency_type=stale['currency_type'], count=0)
                keys.append('20004')
                before = deepcopy(state)
                with self.assertRaises(bag.Refused):
                    bag.buy_limited(state, tw, '20004', 1, NOW)
                self.assertEqual(state, before)
                bag.open_shop(state, tw, '20004', NOW)
                self.assertTrue(rejected.isdisjoint(window))
                self.assertTrue(rejected.isdisjoint(window['item_sort_list']))

    def test_new_window_omits_items_still_on_cooldown(self):
        state = dict(base=dict(school=3, body_type=0, level=109),
                     normal_stuffs_data={}, equip_views={})
        bag.fields.restore(state)
        row = self.tw.get('tlshop_items', 20001)
        state[bag.LOCAL]['shop_last'] = {row['id']: NOW}
        window = self.tw.get('tlshop_settings', 1)['last_time']
        self.assertLess(2 * window, row['purchase_cd'])
        bag.open_shop(state, self.tw, '20001', NOW + window)
        self.assertNotIn('20001', state[bag.fields.LIMITED])
        bag.open_shop(state, self.tw, '20001', NOW + row['purchase_cd'])
        self.assertIn('20001', state[bag.fields.LIMITED])

    def test_single_base_and_transient_chair_map_round_trip(self):
        tree = ast.parse(inspect.getsource(live))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                names = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                self.assertEqual(names, list(dict.fromkeys(names)), node.lineno)
        self.assertFalse(phone_cleanup.ROOTS['interactcom'].children.keys()
                         & p10_scene.INTERACTCOM_CHILDREN.keys())
        rule = live.CATALOG.children['interactcom'].children['chair_info']
        self.assertIs(rule, p10_scene.INTERACTCOM_CHILDREN['chair_info'])
        self.assertEqual(rule.flags, Flag.ALL_CLIENTS | Flag.SOUL_NEED)
        serial = 200001
        point = self.tw.get('spaces.s5.interactPointStuff', serial)
        value = str((*point['position'], 0))
        codec, eid = IdCodec('base64'), new_id()
        for key in (serial, codec.wire(eid), codec.text(eid)):
            data = {'interactcom': {'chair_info': {key: value}, 'boat_use_ts': {15504: NOW}}}
            self.assertEqual(live.CATALOG.project(data, View.OWNER), data)
            self.assertNotIn('interactcom', live.CATALOG.project(data, View.OBSERVER))
            saved = live.CATALOG.project(data, View.STORE)
            self.assertNotIn('chair_info', saved['interactcom'])
            restored = _unpack(json.loads(_dump(saved)))
            p10_scene.restore(restored)
            self.assertFalse(restored['interactcom']['chair_info'])
            self.assertEqual(restored['interactcom']['boat_use_ts'], {15504: NOW})

    def test_v7_query_and_native_guards_upgrade_once(self):
        for old in (2, 3, 4):
            harness = offline.LoginV3()
            harness.setUp()
            http = type(harness.handle)
            http._hjyy_offline_v2 = True
            if old >= 3:
                http._hjyy_cloth_v3 = True
                type(harness.service)._hjyy_team_lookup_v3 = True
            if old >= 4:
                type(harness.service)._hjyy_player_lookup_v4 = True
            item, = client_hotfix.entries(SimpleNamespace(catalog_items=True))
            self.assertEqual(item['version'], 7)
            harness.content = item['content']
            harness.apply_patch()
            harness.install.reset_mock()
            harness.apply_patch()
            harness.install.assert_not_called()
            callback = Mock()
            harness.service.query_player_info(b'valid', callback, hostnum=0)
            harness.net.call_server.assert_called_once_with(
                'query_player_info', pid=b'valid', hostnum=harness.merged.hefu_dest.return_value,
                callback=harness.checked_callback(callback))
            harness.original.assert_not_called()
