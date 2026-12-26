"""Regression tests for TW 63.1.1.79 live playtest round 1 fixes (items 1-7)."""
import asyncio
from collections import ChainMap
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equipment, guides, money_exchange
from hjyy.services.runtime import fast_use_events
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.sync.gifts import BANK
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.e2e import test_wave_p4
from tests.e2e.world_case import WorldCase
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import apply_area_updates, read_prop


class MoneyExchangeUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_table_locked_and_exchange_rules(self):
        self.assertEqual(set(self.tw.rows['money_exchange_rate']), {0, 1, 2, 3, 101, 2000})
        state = {'base': {'diamond': 10, 'free_diamond': 5, 'silver': 50, 'gold': 100}}
        # to_type=2 (silver), from_type=0 (diamond), from_num=7 -> free(5)+diamond(2), +700 silver.
        err, data = money_exchange.exchange(state, self.tw, 2, 0, 7)
        self.assertEqual((err, data), (0, {'to_type': 2, 'from_type': 0, 'from_num': 7, 'to_num': 700}))
        self.assertEqual(state['base'], {'diamond': 8, 'free_diamond': 0, 'silver': 750, 'gold': 100})
        # to_type=3 (gold), from_type=0 (diamond), from_num=2 -> +20000 gold.
        err, data = money_exchange.exchange(state, self.tw, 3, 0, 2)
        self.assertEqual((err, data), (0, {'to_type': 3, 'from_type': 0, 'from_num': 2, 'to_num': 20000}))
        self.assertEqual((state['base']['diamond'], state['base']['gold']), (6, 20100))
        # to_type=2000 (free_diamond), from_type=0 (diamond), from_num=3 -> -3 diamond, +3 free_diamond.
        err, data = money_exchange.exchange(state, self.tw, 2000, 0, 3)
        self.assertEqual((err, data), (0, {'to_type': 2000, 'from_type': 0, 'from_num': 3, 'to_num': 3}))
        self.assertEqual((state['base']['diamond'], state['base']['free_diamond']), (3, 3))
        # to_type=3 (gold), from_type=2 (silver), from_num=5 -> +500 gold.
        err, data = money_exchange.exchange(state, self.tw, 3, 2, 5)
        self.assertEqual((err, data), (0, {'to_type': 3, 'from_type': 2, 'from_num': 5, 'to_num': 500}))
        self.assertEqual((state['base']['silver'], state['base']['gold']), (745, 20600))
        # Insufficient balance leaves state untouched and returns TW get_lack_err codes.
        before = dict(state['base'])
        for to_t, from_t, num, expected_err in ((2, 0, 100, 21), (3, 2, 9999, 23), (0, 2001, 1, 32001)):
            gaps = []
            err, data = money_exchange.exchange(state, self.tw, to_t, from_t, num, gaps=gaps)
            self.assertEqual((err, data), (expected_err, {}))
            self.assertEqual(state['base'], before)
        # Unsupported pairs / invalid types leave state untouched.
        for args in ((1, 0, 1), (101, 0, 1), (3, 21, 1)):
            self.assertEqual(money_exchange.exchange(state, self.tw, *args), (32001, {}))
        for args in ((3, 3, 1), (True, 0, 1), (2, 0, 0), (2, 0, -5), (2, 0, b'1')):
            self.assertEqual(money_exchange.exchange(state, self.tw, *args), (3, {}))
        self.assertEqual(state['base'], before)


class FastUseAndMiscUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_misc_schema_permissions(self):
        verify_permissions(CATALOG)
        state = {'init_clear_up_bag': True}
        self.assertEqual(CATALOG.children['misc'].project(state, View.OWNER),
                         {'init_clear_up_bag': True})
        self.assertEqual(CATALOG.children['misc'].project(state, View.OBSERVER), {})
        self.assertEqual(CATALOG.children['misc'].project(state, View.STORE), {})

    def test_fast_use_filters_materials_and_emits_for_equips_fashion_and_boxes(self):
        prev_normal = {'old': {'No': 502005, 'wrap_count': 1, 'index': 1}}
        curr_normal = {
            'old': {'No': 502005, 'wrap_count': 3, 'index': 1},       # fast_use_flag=1, delta=2
            'mat': {'No': 315000, 'wrap_count': 10, 'index': 2},      # material -> ignored
            'gem': {'No': 309001, 'wrap_count': 5, 'index': 3},       # material -> ignored
            'fsh': {'No': 201444, 'wrap_count': 1, 'index': 4},       # fashion -> FAST_TYPE_USE
        }
        curr_equip = {
            'eq1': {'No': 101401},                                    # real equip -> FAST_TYPE_EQUIP
            'bad': {'No': 999999999},                                 # missing -> ignored
        }
        events = fast_use_events(self.tw, prev_normal, curr_normal, {}, curr_equip, {'worn1': {'No': 101401}})
        self.assertEqual(events, [
            (2, {'ID': 'eq1', 'No': 101401, 'count': 1}),
            (1, {'ID': 'old', 'No': 502005, 'count': 2}),
            (1, {'ID': 'fsh', 'No': 201444, 'count': 1}),
        ])
        # Unequipping an item from equips_data into equip_stuffs_data must not pop a new-equip notice.
        self.assertEqual(
            fast_use_events(self.tw, {}, {}, {}, {'worn1': {'No': 101401}}, {'worn1': {'No': 101401}}),
            [],
        )


class LivePlaytestR1Server(WorldCase):
    share = True
    users = 2
    request = test_wave_p4.WaveP4.request

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def call_collect(self, client, name, *args):
        await client.call(calculate_rpc_index(name), *args)
        await client.call('time_sync', time.time())
        events = []
        async with asyncio.timeout(5):
            while True:
                kind, msg = await client.receive({9: pb.AoiGuid, 10: pb.AoiProp,
                                                  11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg})
                if kind == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
                    events.append(('prop', None))
                elif kind == 11:
                    if msg.method.md5 == b'client_sync':
                        return events
                    events.append((msg.method.md5.decode(), read_prop(msg.param)))

    async def recv_sync(self, client, expected_event):
        async with asyncio.timeout(5):
            while True:
                kind, msg = await client.receive({9: pb.AoiGuid, 10: pb.AoiProp,
                                                  11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg})
                if kind == 11 and msg.method.md5 == b'client_sync':
                    fields = read_prop(msg.param)[0]
                    if fields.get('event') == expected_event:
                        return fields['data'][0]

    async def test_items_1_to_7_end_to_end(self):
        await self.start()
        async with self.client() as a:
            with patch.dict(CHARACTER, school=4, body_type=1):
                player = await self.enter(a, 1)
            # Item 1: misc.init_clear_up_bag is projected on login, and repeated refreshes stay silent.
            self.assertEqual(a.properties['misc']['init_clear_up_bag'], 1)
            self.assertEqual(await self.call_collect(a, 'silver_bank_refresh'), [])
            self.assertEqual(await self.call_collect(a, 'jieyuan_fund_refresh'), [])
            clear = await self.call_collect(a, 'rpc_clear_up_stuff', 1)
            self.assertEqual(clear, [('rpc_stuff_operation_back', [6, 0, {'stuff_type': 1}])])

            # Item 2 + 4: fund character, buy mall fashion 110 (201444 -> view 1115) & grant 502005 + equip.
            def setup(state):
                state['base'].update(diamond=10000, free_diamond=100, silver=1000, gold=500)
                self.world.normal_items.grant(state, 502005, 1)
                equipment.grant(state, self.world.tw, 101401)
                return b'seed-r1'

            await self.world.change(player.actor.guid, 'seed-r1', setup)
            buy_events = await self.call_collect(a, 'mall_buy', 3, 110, 1)
            names = [e[0] for e in buy_events]
            # Fast-use notifications must arrive strictly after the property update.
            self.assertLess(names.index('prop'), names.index('rpc_stuff_fast_use'))
            fast_payloads = [e[1] for e in buy_events if e[0] == 'rpc_stuff_fast_use']
            self.assertTrue(any(p[0] == 2 and p[1]['No'] == 101401 for p in fast_payloads))
            self.assertTrue(any(p[0] == 1 and p[1]['No'] == 502005 for p in fast_payloads))
            self.assertTrue(any(p[0] == 1 and p[1]['No'] == 201444 for p in fast_payloads))

            # Item 3: rpc_money_exchange(to_type, from_type, from_num) charges free_diamond first.
            ex = await self.call_collect(a, 'rpc_money_exchange', 3, 0, 10)
            self.assertIn(('rpc_money_exchange_back', [0, {'to_type': 3, 'from_type': 0,
                                                           'from_num': 10, 'to_num': 100000}]), ex)
            self.assertEqual(a.properties['base']['gold'], 100500)
            # mall_buy(3, 110, 1) cost 490: spent 100 free_diamond + 390 diamond.
            # rpc_money_exchange(3, 0, 10) then spent 10 diamond.
            self.assertEqual(a.properties['base']['free_diamond'], 0)
            self.assertEqual(a.properties['base']['diamond'], 9600)
            bad_ex = await self.call_collect(a, 'rpc_money_exchange', 2, 0, 999999)
            self.assertEqual(bad_ex, [('rpc_money_exchange_back', [21, {}])])

            # Item 4a: 502005 (related_box_num=(10053,)) grants 50000 gold and replies action 1, err 0.
            bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER)
            coin_key = next(k for k, v in item_entries(bag) if v['No'] == 502005)
            coin_ev = await self.call_collect(a, 'rpc_use_stuff', coin_key.encode())
            self.assertIn(('rpc_stuff_operation_back', [1, 0, {'No': 502005}]), coin_ev)
            self.assertEqual(a.properties['base']['gold'], 150500)

            # Item 4b: mall fashion 201444 (view 1115 lacks meshes/unlock_stuff_no) unlocks & dresses.
            bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER)
            hat_key = next(k for k, v in item_entries(bag) if v['No'] == 201444)
            unlock_ev = await self.call_collect(a, 'rpc_use_stuff', hat_key.encode())
            self.assertIn(('equips_do_event', [{'event': 1, 'errcode': 0,
                                                'data': {'first_active': True, 'No': 1115}}]), unlock_ev)
            dress_ev = await self.call_collect(a, 'rpc_dress_equip_view', [1115], 0)
            self.assertIn(('equips_do_event', [{'event': 2, 'errcode': 0,
                                                'data': {'type': 1, 'No': [1115], 'from_type': 0}}]), dress_ev)

            # Item 4c: rejected rpc_use_stuff returns rpc_stuff_operation_back instead of swallowing.
            def add_dup(state):
                self.world.normal_items.grant(state, 201444, 1)
                return b'dup-hat'

            await self.world.change(player.actor.guid, 'dup-hat', add_dup)
            bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER)
            dup_key = next(k for k, v in item_entries(bag) if v['No'] == 201444)
            dup_ev = await self.call_collect(a, 'rpc_use_stuff', dup_key.encode())
            self.assertIn(('rpc_stuff_operation_back', [1, 112077, {'No': 201444}]), dup_ev)

            # Item 5: rpc_guide_finish_all_guide, change_space_weather, telemetry notices.
            before_tel = self.server.counters['offline_telemetry_dropped']
            before_unk = self.server.counters['unknown_rpc']
            await self.call_collect(a, 'rpc_guide_finish_all_guide')
            self.assertTrue(any(v.get('is_finished') for k, v in a.properties.get('guides', {}).items()
                                if isinstance(v, dict)))
            await self.call_collect(a, 'change_space_weather', 2)
            await self.call_collect(a, 'sa_logger_client_common_log', b'ev', {'k': 1})
            await self.call_collect(a, 'sa_logger_cg_action', {'id': 1})
            self.assertEqual(self.server.counters['offline_telemetry_dropped'], before_tel + 2)
            self.assertEqual(self.server.counters['unknown_rpc'], before_unk)
            self.assertEqual(self.server.gaps.counts[('rpc', 'PlayerAvatar.entity.1838210173',
                                                      'change_space_weather')], 0)

            # Item 7: level < 45 rank_get_ranklist receives r=0 empty reply without leaking data.
            rank_ev = await self.call_collect(a, 'rank_get_ranklist', b'wei_total', 1)
            self.assertEqual(rank_ev, [('rank_rpc_get_ranklist', [dict(
                r=0, rank_name=b'wei_total', page=1, rank=[], my_rank=-1, my_data={})])])

            # Item 6: Emotion (32) and EmotionEnd (33) publish to actor.stream (owner=False) and reject bad payloads.
            actor = player.actor
            emo = {'graph': b'emote.graph', 'anim': b'wave', 'use_filter': False,
                   'var_data': {'speed': 1}}
            await self.request(a, 'call_other_clients', rpc_name=b'client_sync', args=[],
                               kwargs={'event': sync_event('Emotion'), 'data': [emo]})
            self.assertEqual(actor.stream.events[-1].number, sync_event('Emotion'))
            self.assertFalse(actor.stream.events[-1].owner)
            self.assertEqual(actor.stream.events[-1].data, emo)
            await self.request(a, 'call_other_clients', rpc_name=b'client_sync', args=[],
                               kwargs={'event': sync_event('EmotionEnd'), 'data': [{}]})
            self.assertEqual(actor.stream.events[-1].number, sync_event('EmotionEnd'))
            self.assertEqual(actor.stream.events[-1].data, {})
            # Unsafe attach_to_info target is rejected without publishing.
            cursor = actor.stream.cursor
            await self.request(a, 'call_other_clients', rpc_name=b'client_sync', args=[],
                               kwargs={'event': sync_event('Emotion'),
                                       'data': [{'attach_to_info': {'target_id': b'evil'}}]})
            self.assertEqual(actor.stream.cursor, cursor)
            await self.request(a, 'call_other_clients', rpc_name=b'client_sync', args=[],
                               kwargs={'event': sync_event('EmotionEnd'), 'data': [{'detach': True}]})
            self.assertEqual(actor.stream.events[-1].number, sync_event('EmotionEnd'))
            self.assertEqual(actor.stream.events[-1].data, {'detach': True})


if __name__ == '__main__':
    unittest.main()
