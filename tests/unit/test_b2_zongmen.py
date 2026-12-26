"""Real TW tables, detached character checkpoints. server-only draft."""
from copy import deepcopy
from datetime import datetime
import random
import unittest

from hjyy.entities.avatar_members import imp_b2_zongmen
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.services import b2_zongmen as svc, item_routing, zongmen, zongmen_draw
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b2_zongmen as fields, live
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from hjyy.sync.zongmen import OBJ, ROOT
from hjyy.sync.zongmen_draw import BAG, CARDS
from tests.unit import test_zongmen_full_p6d as fixtures


class SectTests(unittest.TestCase):
    def setUp(self):
        self.tw = fixtures.TW
        self.now = int(datetime(2026, 12, 26, 12, 30, tzinfo=zongmen.TW_ZONE).timestamp())
        self.state = fixtures.Case().founded()
        obj = self.obj = self.state[OBJ]
        obj['buildings'].update({1: {'level': 6}, 2: {'level': 1}, 3: {'level': 6}})
        obj['stock'].update(svc.bd.stock_limits(self.tw, obj))
        obj['disciples'] = {n: dict(level=20) for n in (1001, 1002, svc.LEADER)}
        self.sect = svc.Sect(self.state, self.tw, self.now, random.Random(0))
        self.shop = svc.bd.misc(self.tw)['shop_id']
        self.book = 3171001
        self.goods = self.tw.rows['zongmen_npc_shop_items_stuff_id'][self.book]
        self.schema = fields.extend(live.CATALOG)

    def tearDown(self):
        self.schema.children[OBJ].validate(self.obj)
        self.schema.children[ROOT].validate(self.state[ROOT])

    def test_contracts_and_no_observer_visibility(self):
        verify_permissions(self.schema)
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(imp_b2_zongmen.ROUTES), 28)
        for n, route in imp_b2_zongmen.ROUTES.items():
            self.assertEqual(route.signatures, set(catalog.get(n).sampled_arities))
        for n in (OBJ, ROOT):
            self.assertFalse(self.schema.children[n].allows(View.OBSERVER))
        self.assertFalse(self.schema.children[OBJ].allows(View.OWNER))

    def test_shop_all_currencies_and_full_tab_rollback(self):
        before = deepcopy(self.obj['stock'])
        self.sect.buy(self.shop, self.goods['goods_no'], 1)
        for n, cost in zip(self.goods['currency_type'], self.goods['price'], strict=True):
            self.assertEqual(self.obj['stock'][n], before[n] - cost)
        self.assertEqual(zongmen_draw.held(self.state, self.book), 1)
        self.assertEqual(item_routing.destination(self.tw, self.book), BAG)
        self.assertEqual(self.state[ROOT]['shop_buy_cnt'], {1: 1})
        self.state[BAG]['capacity'] = 1
        for goods, count in ((1, True), (1, self.goods['limit_max']), (2, 1)):
            trial = deepcopy(self.state)
            with self.assertRaises(svc.Refused):
                svc.apply(trial, self.tw, 'npcshop_buy', [self.shop, goods, count], self.now)
        self.assertEqual(self.state[ROOT]['shop_buy_cnt'], {1: 1})
        self.obj['stock'][self.goods['currency_type'][-1]] = 0
        before = deepcopy(self.obj['stock'])
        with self.assertRaises(svc.Refused):
            self.sect.buy(self.shop, 1, 1)
        self.assertEqual(self.obj['stock'], before)

    def test_exp_transfer_and_stale_task(self):
        self.sect.buy(self.shop, 1, 2)
        self.sect.study(1001, self.book, 0)
        task = self.obj['study'][0]
        with self.assertRaises(svc.Refused):
            self.sect.quick(1, {0: 1001})
        self.sect.interrupt('study', task['task_id'].encode(), 0)
        self.sect.study(1001, self.book, 0)
        with self.assertRaises(svc.Refused):
            self.sect.interrupt('study', task['task_id'], 0)
        task = self.obj['study'][0]
        self.assertEqual(self.sect.settle()['done'], [])
        self.sect.now += task['study_time']
        self.assertEqual(self.sect.settle()['done'], ['study'])
        self.assertEqual(self.sect.settle()['done'], [])
        source, target = (self.obj['disciples'][n] for n in (1001, 1002))
        self.assertEqual(source['use_book'][0], self.book)
        self.assertEqual(source['book_exp_data'][self.book], task['study_exp'])
        self.sect.transfer(1001, 1002, self.book)
        self.sect.interrupt('cg', self.obj['cg']['task_id'])
        self.assertIn(self.book, source['book_exp_data'])
        self.sect.transfer(1001, 1002, self.book)
        self.sect.now += self.obj['cg']['cg_time']
        self.assertEqual(self.sect.settle()['done'], ['cg'])
        rate = self.tw.rows['disciple_prop_misc'][1]['trans_rate']
        self.assertEqual(target['book_exp_data'][self.book], int(rate * task['study_exp']))
        self.assertFalse(source['use_book'])
        self.assertFalse(source['book_exp_data'])

    def test_training_interrupt_and_finish(self):
        self.sect.train(1001, 1, 1)
        self.sect.interrupt('yanwu', self.obj['yanwu'][1]['task_id'], 1)
        self.sect.train(1001, 3, 1)
        self.sect.now += self.obj['yanwu'][1]['study_time']
        self.assertEqual(self.sect.settle()['done'], ['yanwu'])
        self.assertGreater(self.state[ROOT]['zongmen_disciple'][1001]['level'], 20)

    def test_option_pool_and_school(self):
        self.sect.school(svc.LEADER, 2)
        self.assertEqual(self.obj['disciples'][svc.LEADER]['school'], 2)
        node = self.tw.rows['disciple_jingmai_node_num'][1001]['node']
        self.obj['disciples'][1001]['star'] = node
        self.state[CARDS] = {1001: {'No': 1001, 'star_info': {'star': node}}}
        costs = self.tw.rows['disciple_xingji_passive_skills'][2]['need_item']
        item_routing.grant_stacks(self.state, self.tw, costs, bind=1)
        self.sect.passive(True, 1001, node, 0, 2)
        with self.assertRaises(svc.Refused):
            self.sect.passive(True, 1001, node, 0, 2)
        self.sect.passive(False, 1001, node, 0, 2)
        self.assertEqual(self.obj['disciples'][1001]['passive_id'], 2)
        self.assertEqual(zongmen_draw.held(self.state, costs[0][0]), 0)

    def test_team_bond_position_heal_and_formation(self):
        self.sect.quick(1, {0: 1001, 1: 1002})
        team = self.obj['teams'][1]
        self.assertIn(self.tw.rows['zongmen_team_buff'][2]['buff'], team['buffs'][1001])
        with self.assertRaises(svc.Refused):
            self.sect.update(2, 0, 1001, 1)
        self.sect.swap(1, 0, 1)
        self.assertEqual(team['mem'][:2], [1002, 1001])
        self.sect.formation(1, 1, {0: [1, 1], 1: [0, 1]})
        with self.assertRaises(svc.Refused):
            self.sect.formation(1, 1, {0: [0, 1], 1: [0, 1]})
        cap = self.tw.rows['disciple_attrs'][1001]['HP_MAX']
        self.obj['disciples'][1001]['hp'] = cap - 1
        self.sect.heal(1, {1001: 1})
        self.assertEqual(self.obj['disciples'][1001]['hp'], cap)
        self.sect.update(1, 1, 1001, 0)
        self.assertNotIn(1001, team['buffs'])
        with self.assertRaises(svc.Refused):
            self.sect.sweep(1)

    def test_dungeon_and_monster_references_are_not_awards(self):
        for row in self.tw.rows['zongmen_map_monster'].values():
            self.assertTrue(svc.encounter(self.tw, row['link_guanka']))
        self.sect.quick(1, {0: 1001})
        before = deepcopy(self.obj)
        with self.assertRaises(svc.Refused) as caught:
            self.sect.tower([1], 1)
        self.assertEqual(caught.exception.code, 209793)
        self.assertEqual(before, self.obj)

    def test_events_time_cap_and_arrive_once(self):
        self.sect.quick(1, {0: 1001})
        self.sect.refresh([], 0)
        events = self.obj['events']
        limit = self.tw.rows['zongmen_random_events_limit'][1]['max']
        self.assertEqual(len(events), limit)
        self.assertEqual({v['e_type'] for v in events.values()}, {1})
        eid, second = list(events)[:2]
        self.sect.ignore(second)
        self.sect.refresh([second], 1)
        self.assertEqual(len(events), limit - 1)
        self.sect.event_cmd(1, 8, {'eid': eid.encode()})
        with self.assertRaises(svc.Refused):
            self.sect.event_cmd(1, 8, {'eid': eid})
        for n in self.obj['stock']:
            self.obj['stock'][n] = 0
        self.sect.now += events[eid]['march_time']
        self.assertTrue(svc.due(self.obj, self.sect.now))
        self.assertEqual(self.sect.settle()['done'], ['arrival'])
        before = dict(self.obj['stock'])
        self.assertGreater(sum(before.values()), 0)
        self.assertEqual(self.sect.settle()['done'], [])
        self.assertEqual(before, self.obj['stock'])
        self.assertEqual(self.obj['teams'][1]['state'], 0)
        with self.assertRaises(svc.Refused):
            self.sect.event_cmd(1, 8, {'eid': eid})
        self.sect.now = events[eid]['expire']
        self.sect.settle()
        self.sect.refresh([], 0)
        self.assertFalse(events)
