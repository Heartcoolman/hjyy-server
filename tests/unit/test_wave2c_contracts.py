"""TW 63.1.1.79 server-only draft. No realm cap or live client overrides."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_b1_equip_combat as member
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import beginner_treasury as treasury, diamonds, equip_gems as gems
from hjyy.services import equip_upgrade, p12_growth_trade_gaps as trade
from hjyy.services.task_items import item_entries, NORMAL_BAG
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b1_skills_wuxue as skills
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.p12_growth_trade import XINDE
from tests.unit import test_b1_equip_combat as gear, test_trade_auction_p6b as support


def amount(state, root, no):
    return sum(v['wrap_count'] for _, v in item_entries(state[root]) if v.get('No') == no)


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = gear.arm.data()

    def test_client_compound_catalog_and_seller_gap(self):
        names = json.loads((EXPORT / 'rpc_names_compat.json').read_text())['names']
        from hjyy.config import ROOT
        self.assertEqual(names, json.loads((ROOT / 'data/rpc_names.json').read_text())['names'])
        full = json.loads((EXPORT / 'rpc_catalog_full.json').read_text())
        # ArtifactShopService:27,263,402,827. SaleServiceBase:74–81,
        # 177–179,217–221 appends suffixes to MODULE_NAME at runtime.
        self.assertEqual({n for n in names if n.startswith('shenbing_sale_')},
                         {'shenbing_sale_try_buy', 'shenbing_sale_set_favor', 'shenbing_sale_reset_favors'})
        for suffix in ('sell', 'unsell', 'draw_money'):
            name = 'shenbing_sale_' + suffix
            self.assertNotIn(name, full['by_name'])
            self.assertNotIn(str(calculate_rpc_index(name)), full['by_index'])

    def test_all_smith_recipes_price_only_real_bound_and_unbound_notes(self):
        items = gear.NormalItems.load(self.tw)
        recipes = self.tw.rows['stuff_exchange_money']
        self.assertEqual(len(recipes), 200)
        state = gear.fresh(self.tw, level=120)
        for (no, shop, bind), row in recipes.items():
            with self.subTest(no=no, bind=bind):
                items.grant(state, no, row['single_num'], bind=bind)
                key, = (k for k, _ in item_entries(state[XINDE]))
                balance = state['base'].get('weapon_coins', 0)
                result = trade.recycle(state, self.tw, (shop, key, row['single_num']), False)
                self.assertEqual(result['money'], row['coin_num'])
                self.assertEqual(state['base']['weapon_coins'], balance + row['coin_num'])
                self.assertNotIn(key, state[XINDE])

    def test_all_jinwu_templates_match_slot_and_cost(self):
        links = self.tw.rows['equip_auto_level_up_data']
        self.assertEqual(len(links), 286)
        for source, row in links.items():
            target, money, parts = gear.b.gold_recipe(self.tw, source)
            self.assertEqual(target, row['gold_id'])
            self.assertEqual((3, money), self.tw.get('equip_auto_level_up_config', 1)['token'])
            level = self.tw.get('equips', source)['level_require']
            base = self.tw.get('equip_auto_level_up_upgrade_stuff', level)['item']
            self.assertEqual(parts[:len(base)], base)
            self.assertEqual(self.tw.get('equips', target)['level_require'], level)

    def test_handbook_old_fetch_repaired_once_and_prefix_verified(self):
        state = gear.fresh(self.tw, level=109)
        state['beginner_treasury'] = {'tasks': {27: 1}}
        self.assertEqual(treasury.fetch_task(state, self.tw, 27)[0], 0)
        self.assertEqual(treasury.fetch_task(state, self.tw, 27)[0], treasury.ERR_TASK_HAS_BEEN_FETCH)
        self.assertFalse(treasury.story_view(state, self.tw)['tasks_data'])
        state['tasks_finish_map'][31340] = True
        with self.assertRaises(FieldError):
            treasury.story_view(state, self.tw)

    def test_acupoint_no_avatar_root_in_export(self):
        schema = json.loads((EXPORT / 'tw_property_schema_full.json').read_text())
        modules = schema['modules']
        module = modules['hexm/common/property_define/avatar/acupoint.py']
        props = next(c for c in module['classes'] if c['name'] == 'AcupointItem')['properties']
        self.assertEqual({p['name']: p['flag_mask'] for p in props}, {'is_unlocked': 10, 'level': 10})
        self.assertFalse(any(p['name'] == 'acupoint_data' for m in modules.values()
                             for c in m['classes'] for p in c['properties']))
        self.assertEqual(CATALOG.children[skills.ACU].flags, skills.LOCAL)

    def test_all_protection_quotes_and_level_gates(self):
        tw = self.tw
        recipes = [r for r in tw.rows['stuff_items'].values() if r.get('must_use_jewel_harmer')]
        self.assertEqual(len(recipes), 54)
        for row in recipes:
            with self.subTest(no=row['no']):
                state = gear.fresh(tw)
                args = row['no'], 1, row['syn_material']
                self.assertEqual(gems.combine(state, tw, *args, protected=True, now=gear.NOW)[0],
                                 gems.LEVEL_HIGH)
                state['base'].update(level=160, rebirth_level=1)
                self.assertEqual(gems.combine(state, tw, *args, now=gear.NOW)[0], gems.MUST_PROTECT)
                due = gems._protectors(tw, row['no']) - 2 * gems._protectors(tw, row['syn_material'])
                self.assertEqual(due, row['use_jewel_harmer_num'])
                self.assertEqual(gems.combine(state, tw, *args, protected=True, now=gear.NOW)[0],
                                 gems.NOT_ENOUGH)

    def test_fast_protection_charges_intermediate_grades_once(self):
        tw = self.tw
        state = gear.fresh(tw)
        state['base'].update(level=160, rebirth_level=1)
        items = gear.NormalItems.load(tw)
        items.grant(state, 303141, 2)
        items.grant(state, 303161, 1)
        items.grant(state, 301010, 5)
        args = (303181, 1, {303141: 2, 303161: 1}, {})
        before = deepcopy(state)
        self.assertEqual(gems.combine(state, tw, *args, quick=True, protected=True, now=gear.NOW)[0],
                         gems.PROTECTOR_NUM)
        self.assertEqual(state, before)
        items.grant(state, 301010, 1)
        result = gems.combine(state, tw, *args, quick=True, protected=True, now=gear.NOW,
                              rng=SimpleNamespace(random=lambda: 0.0))
        self.assertEqual(result, (0, {'des_No': 303181, 'des_count': 1}))
        self.assertEqual(amount(state, NORMAL_BAG, 301010), 0)
        self.assertEqual(amount(state, diamonds.BAG, 303181), 1)
        self.assertEqual(len(list(item_entries(state[diamonds.BAG]))), 1)


class ProtectedSQLite(unittest.IsolatedAsyncioTestCase):
    """Isolated 160/rebirth character for the late recipe, no changes to the 129 realm."""
    setUpClass = classmethod(support.TradeCase.setUpClass.__func__)
    asyncSetUp = support.TradeCase.asyncSetUp
    tearDown = support.TradeCase.tearDown
    load = support.TradeCase.load
    edit = support.TradeCase.edit
    state = support.TradeCase.state
    give = support.TradeCase.give

    def connect(self, char, document):
        player = support.TradeCase.connect(self, char, document)
        player.combat = SimpleNamespace(in_battle=False, dead=False)
        return player

    async def test_failed_roll_is_committed_and_reloaded(self):
        p = await support.TradeCase.player(self, level=160)
        await self.edit(p, lambda s: s['base'].update(rebirth_level=1))
        original = await self.give(p, 10303141, 2)
        await self.give(p, 301010, 2)
        name = 'rpc_sym_diamond_protected'
        method = member.ROUTES[name]
        args, kw = decode_args(encode_args([303161, 1, 303141], {}))
        method.match_keywords(len(args), kw)
        with patch.object(gems.RNG, 'random', return_value=0.5):
            await method.handler(p.session, name, args)
        self.assertEqual(p.session.sent[-1], ('rpc_sym_diamond_back', [
            equip_upgrade.FAILED, gems.RAND_FAIL, {'des_No': 303161, 'des_count': 0}]))
        after = self.state(p)
        self.assertEqual(amount(after, NORMAL_BAG, 301010), 0)
        self.assertEqual(amount(after, diamonds.BAG, 303141), 1)
        self.assertEqual(after[diamonds.BAG][original]['bind'], 1)
        self.assertEqual(amount(after, diamonds.BAG, 303161), 0)
        restored = await support.TradeCase.relogin(self, p)
        for key in (diamonds.BAG, NORMAL_BAG):
            self.assertEqual(self.state(restored)[key], after[key])
