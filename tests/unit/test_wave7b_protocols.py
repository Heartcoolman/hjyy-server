"""TW 63.1.1.79 server-only draft. Use the locked tables and RPC declarations."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b1_bag_daily as bag_rpc, imp_dungeon_live as guide
from hjyy.entities.avatar_members import imp_p13_panel_queries as panels, imp_team
from hjyy.entities.avatar_members.registry import reviewed_indirect
from hjyy.services import b1_bag_daily as bag, dungeon, item_routing, life_skills, p8_mentor
from hjyy.services import p13_panel_queries as queries, shop
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from tests.unit.test_trade_auction_p6b import MORNING


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = RpcCatalog.load(EXPORT)

    def test_members_match_client_calls_and_declared_replies(self):
        self.assertEqual(imp_team.ROUTES['team_invite'].arity, (2, 3))
        self.assertEqual(set(self.catalog.get('team_invite').sampled_arities), {(2, 0), (3, 0)})
        kinds = {dict: 'Dict', list: 'List', str: 'Str', int: 'Int', bytes: 'Str'}
        for name, method in panels.ROUTES.items():
            with self.subTest(name=name):
                if name == 'rpc_couple_jump_set_auto_forbid':
                    self.assertTrue(reviewed_indirect('imp_p13_panel_queries', name, method))
                    self.assertEqual(method.arity, (1,))
                else:
                    self.assertEqual(method.signatures, set(self.catalog.get(name).sampled_arities))
                if name in ('get_tianji_equips', 'arena_get_result'):
                    continue
                # Untrusted selectors must still yield the exact callback types.
                reply, *values = queries.response(None, None, name, ([],) * method.arity[0])
                expected = [d.arg_types for d in self.catalog.get(reply).s2c_decls]
                self.assertIn(tuple(kinds[type(v)] for v in values), expected)
        self.assertIsNone(self.catalog.get('rpc_shangzong_animation_play_back'))

    def test_guide_only_lists_formal_instances_for_the_selected_tab(self):
        for difficulty in (2, 3):
            found = guide.guide_instances(self.tw, difficulty)
            self.assertTrue(found)
            self.assertEqual(set(found), {n for n in dungeon.formal_scenes(self.tw)
                                          if self.tw.get('instance_guide', n)['hard_level'] == difficulty})
            for no in found:
                row = self.tw.get('instance_guide', no)
                self.assertEqual(row['instance_id'], no)
                self.assertFalse(row.get('show_time'))
                self.assertLessEqual(row['level_limit'], 129)
                self.assertIn(no, self.tw.get('play_index', 37)['instance_no'])

    def test_shop_error_first_and_no_untrusted_ldata_on_failure(self):
        for name, back, args in (('rpc_shop_buy_ex', 'rpc_shop_buy', (13, [1, 1])),
                                 ('rpc_shop_try_refresh', 'rpc_shop_refresh', (16,))):
            decl, = self.catalog.get(back).s2c_decls
            self.assertEqual(decl.arg_names, ('err', 'shop_no', 'ldata'))
            self.assertEqual(bag_rpc._reply(name, args, 0, {}), (back, 0, args[0], list(args[1:])))
            self.assertEqual(bag_rpc._reply(name, args, shop.INVALID, {}), (back, 3, args[0], []))

    def test_all_cold_screen_offers_have_the_same_timed_reward(self):
        ids = {n for n, row in self.tw.rows['tlshop_items'].items() if row['stuff_no'] == 500669}
        self.assertEqual(ids, {20004, 30004, 40004, 50004})
        self.assertEqual(self.tw.get('stuff_items', 500669)['item_box'], 5407)
        contents = self.tw.get('rewards', 5407)['fixed_stuff']
        self.assertEqual(contents, ((10201152, 1, 1), (10202152, 1, 1)))
        for number in (201152, 202152):
            self.assertEqual(self.tw.get('stuff_items', number)['add_time_num'], 30)

    def test_sparse_vectors_and_learned_recipe_costs_come_from_typed_bags(self):
        for number, count in ((10001, 4), (6002, 3), (7429, 1)):
            recipe = self.tw.get('com_formula', number)
            costs = bag._formula_costs(recipe)
            self.assertEqual(len(costs), count)
            self.assertNotIn(0, costs)
            self.assertGreater(min(costs.values()), 0)
        self.assertEqual(item_routing.destination(self.tw, 341146), 'homeworld_stuffs_data')
        self.assertEqual(item_routing.destination(self.tw, 341018), 'identity_stuffs_data')

    def test_one_key_rejects_unlearned_missing_and_locked_material_without_charging(self):
        tw = self.tw
        doc = {'base': {'school': 3}, 'interactcom_skill': {}, bag.LOCAL: {}}
        no = tw.get('recipe_to_stuff_no', 10001)['stuff_no']
        item_routing.grant_stacks(doc, tw, [(no, 2)], bind=0)
        scroll, = dict(item_entries(doc[NORMAL_BAG]))
        with self.assertRaises(bag.Refused):
            bag.one_key(doc, tw, scroll, MORNING)
        self.assertEqual(life_skills.learn_formula(doc, tw, scroll), 0)
        recipe = tw.get('com_formula', 10001)
        needs = list(bag._formula_costs(recipe).items())
        item_routing.grant_stacks(doc, tw, needs[:-1], bind=0)
        for locked in (False, True):
            if locked:
                item_routing.grant_stacks(doc, tw, needs[-1:], bind=0)
                last = next(v for _, v in item_entries(doc['homeworld_stuffs_data'])
                            if v['No'] == needs[-1][0])
                last['locked'] = 1
            before = deepcopy(doc)
            with self.assertRaises(bag.Refused) as refusal:
                bag.one_key(doc, tw, scroll, MORNING)
            self.assertEqual(refusal.exception.code, life_skills.LACK_STUFF)
            with self.assertRaises(bag.Refused):
                bag.formula(doc, tw, 27, 10001, '-1', MORNING)
            self.assertEqual(doc, before)

    def test_selected_effect_id_never_falls_back_to_a_different_stack(self):
        doc = {}
        item_routing.grant_stacks(doc, self.tw, [(204017, 2)], bind=0)
        doc['mentor_stuffs_data'] = {}
        props = SimpleNamespace(snapshot_root=lambda root, view: doc[root])
        player = SimpleNamespace(actor=SimpleNamespace(properties=props))
        first, second = dict(item_entries(doc[NORMAL_BAG]))
        doc[NORMAL_BAG][first]['is_lock'] = 1
        self.assertEqual(p8_mentor._effect_source(player, first.encode()), (None, None))
        self.assertEqual(p8_mentor._effect_source(player, 204017), (204017, (NORMAL_BAG, second)))
        del doc[NORMAL_BAG][first]
        self.assertEqual(p8_mentor._effect_source(player, first), (None, None))
        self.assertEqual(p8_mentor._effect_source(player, second.encode()), (204017, (NORMAL_BAG, second)))
