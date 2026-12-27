"""TW 63.1.1.79, server-only draft. Disposable SQLite, no live characters."""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import b1_equip_combat, b1_skills_wuxue as wuxue, equipment, growth, item_routing
from hjyy.services import battle_hits, battle_math, draft_policy
from hjyy.services import p8_renwuzhi as cards, p8_ziwei as ziwei, p10_shenbing as artifact, secret_book
from hjyy.services.attribute_panel import ATTR_REQUEST, AttributePanel
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync import b1_skills_wuxue as skills, p10_shenbing, p12_growth_trade
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.unit.test_wave6d_growth_stats import DRAFT, NOW, PURE, character, suit


class Progression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def setUp(self):
        self.state = character(self.tw)
        self.base = self.state['attr'].copy()
        self.assertEqual((self.base['HP_MAX'], self.base['M_ATK_MAX'], self.base['XIUWEI']),
                         (26124, 813.4, 3994))

    def sheet(self, *, pure=None):
        """Same character and tables. Recompute both modes and rule out carry-over."""
        growth.recalculate(self.state, self.tw, config=PURE)
        self.assertEqual(self.state['attr'], self.base if pure is None else pure)
        growth.recalculate(self.state, self.tw, config=DRAFT)
        return self.state['attr'].copy()

    def restart(self, *, legacy=False):
        tw, pid = self.tw, new_id()
        expected = self.state['attr'].copy()
        inputs = growth.formula_inputs(self.state, tw, config=DRAFT)
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'character.sqlite'
            with Checkpoints(path) as db:
                props = db.load(pid, 1, CATALOG, LIVE_VERSION, self.state)

                def save(draft):
                    if legacy:
                        draft[cards.CARDS_ROOT]['current_plan'] = 0
                    else:
                        growth.recalculate(draft, tw, config=DRAFT)
                        self.assertEqual(draft['attr'], expected)
                    return b'growth'

                db.execute(pid, props, 'save', save)
            with Checkpoints(path) as db:
                props = db.load(pid, 2, CATALOG, LIVE_VERSION, {},
                                post_restore=lambda s: growth.initialize(s, tw, config=DRAFT))
                restored = props.snapshot(View.STORE)
                self.assertEqual(restored['attr'], expected)
                self.assertEqual(growth.formula_inputs(restored, tw, config=DRAFT), inputs)
                keys = 'HP_MAX M_ATK_MAX P_ATK_MAX CRI HIT P_DEF M_DEF PRO_ATK_D PVP_DMG_UP'.split()
                _, panel = AttributePanel(config=DRAFT).query(
                    props, tw, ATTR_REQUEST, [b'XIUWEI'] + [k.encode() for k in keys]
                    + [('STEADY_' + k).encode() for k in keys])
                self.assertEqual(panel['XIUWEI'], expected['XIUWEI'])
                for key in keys:
                    self.assertEqual(panel[key], expected[key])
                    steady = panel['STEADY_' + key]
                    self.assertAlmostEqual(int(steady + 1) if key == 'HP_MAX' else steady, expected[key])
                return restored

    def test_ten_card_draw_first_save_switch_empty_and_legacy_restore(self):
        state, tw = self.state, self.tw
        row = tw.get('renwuzhi_draw_card', 1)
        for no in row['stuff']:
            self.items.grant(state, no, row['consume'][1])
        reply, informs = cards.draw_ten_times(state, tw, self.items, 1, {}, NOW, Random(1))
        self.assertEqual((reply['e_c'], len(informs)), (0, 10))
        ids = [cid for cid, _ in cards._iter_cards(state[cards.CARDS_ROOT])]
        collected = self.sheet()
        self.assertEqual((collected['HP_MAX'], collected['M_ATK_MAX'], collected['XIUWEI']),
                         (26692, 819.4, 4010))
        self.assertEqual(cards.card_plan_save(state, tw, 1, dict(zip(ids[:5], range(1, 6))), 0), 0)
        first = self.sheet()
        self.assertEqual((first['HP_MAX'], first['M_ATK_MAX'], first['XIUWEI']), (27881, 849.4, 4056))
        self.assertEqual(self.restart(legacy=True)[cards.CARDS_ROOT]['current_plan'], 1)
        self.assertEqual(cards.card_plan_save(state, tw, 2, dict(zip(ids[-3:], range(1, 4))), 0), 0)
        self.assertEqual(self.sheet(), first)
        self.assertEqual(cards.card_plan_switch(state, tw, 2, NOW), 0)
        second = self.sheet()
        self.assertEqual((second['HP_MAX'], second['XIUWEI']), (27249, 4028))
        self.assertEqual(self.restart()[cards.CARDS_ROOT]['current_plan'], 2)
        cooldown = tw.get('renwuzhi_card_misc', 1)['plan_switch_cd']
        self.assertEqual(cards.card_plan_switch(state, tw, 1, NOW + cooldown), 0)
        self.assertEqual(self.sheet(), first)
        self.assertEqual(cards.card_plan_save(state, tw, 1, {}, 0), 0)
        self.assertEqual(self.sheet(), collected)

    def test_ziwei_full_boards_breaks_keep_then_extend_current_level(self):
        state, tw = self.state, self.tw
        fees = tw.get('ziwei_upgrade_cost', 1)
        for node, expected in [('1_1_0', 4035), ('1_2_0', 4127), ('1_3_0', 4356), ('1_1_1', 4436)]:
            root = ziwei.ensure(state)
            row = tw.get('ziwei_upgrade_base', node)
            # zwds_peiyang:109-110 grants each dose to one eligible chart.
            # Fund every active chart so the result is independent of draw order.
            times = 0
            for key, entry in root['level'].items():
                chart = tw.get('ziwei_upgrade_base', key)
                costs = tw.get('ziwei_upgrade_exp_cost', chart['level_up_exp'])
                levels = range(entry['level'] + 1, chart['level'] + 1)
                times += sum(costs[f'level_{i}'] for i in levels) // fees['item_exp']
            qty, state['base']['gold'] = ziwei.lvup_cost(tw, root['upgrade_daily_times'], times)
            self.items.grant(state, fees['level_up_item'][0], qty)
            result = ziwei.upgrade(state, tw, times, NOW)
            self.assertEqual((result['errcode'], result['data']['count']), (0, times))
            self.assertEqual([v['level'] for v in state[ziwei.ROOT]['level'].values()],
                             [row['level']] * len(ziwei.DIRECTIONS))
            trained = self.sheet()
            self.assertEqual(trained['XIUWEI'], expected)
            if row['level'] == 25:
                break
            outer = row['level'] == 20
            rule = tw.get('ziwei_break_limit', 1) if outer else tw.get('ziwei_break_inner_limit', row['level'])
            state['base']['gold'] = rule['level_up_bronze']
            self.items.grant(state, rule['level_up_item'][0], rule['level_up_item_num'][0])
            event = ziwei.break_piece(state, tw, NOW)
            self.assertEqual((event['errcode'], event['data']['inner_break']), (0, not outer))
            self.assertEqual(self.sheet(), trained)
        self.assertEqual((trained['M_ATK_MAX'], trained['RATE_UP_FINAL']), (1098.4, .02))
        self.restart()

    def test_weapon_and_socket_in_bag_do_not_grant_anything(self):
        state, tw = self.state, self.tw
        p10_shenbing.restore(state)
        gem = tw.get('dragon_diamond_forge', 1)
        for no, qty in ((3167001, 1), (gem['book_id'], 1), (gem['stone_id'], gem['stone_num'])):
            artifact.grant(state, tw, no, qty)
        rng = Random(1)

        def act(method, *args):
            return artifact.operate(state, tw, method, args, rng=rng, now=NOW)

        shop = artifact.Workshop
        key = act(shop.build, 3167001, 1, 0)['ID']
        jade = act(shop.forge_gem, gem['book_id'], gem['stone_id'])['ID']
        act(shop.take_on_gem, key, 1, jade)
        self.assertEqual(self.sheet(), self.base)
        act(shop.equip, key)
        worn = self.sheet()
        self.assertEqual((worn['M_ATK_MAX'], worn['PVP_DMG_UP'], worn['XIUWEI']), (880.4, 9, 4047))
        self.assertEqual(growth.source_totals(state, tw)['shenbing_score'], 43)
        self.assertNotIn(gem['score_prop'], growth.panel_bonuses(state, tw, config=DRAFT))
        self.restart()
        act(shop.take_off)
        self.assertEqual(self.sheet(), self.base)

    def test_weapon_atlas_counts_only_active_point_for_wudang(self):
        state, tw = self.state, self.tw
        p12_growth_trade.restore(state)
        state['bqk_data'] = {}
        atlas = tw.get('bingqiku_weapons', 1001)
        self.items.grant(state, *atlas['unlock_cost1'])
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_jianpu', (10, 1001, 0))
        self.assertEqual(self.sheet(), self.base)
        point = atlas['c1_points_data'][0]
        item_routing.grant_stacks(state, tw, tw.get('bingqiku_points', point)['cost'], bind=1)
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_point', (10, 1001, 1, point))
        trained = self.sheet()
        self.assertEqual((trained['M_ATK_MAX'], trained['PVP_DMG_UP'], trained['XIUWEI']), (821.4, 2, 3997))
        self.restart()
        state['bqk_data'][10][1001][1]['point_data'][point]['unlocked'] = 0
        self.assertEqual(self.sheet(), self.base)

    def test_weapon_atlas_school_modifier_is_pvp_draft_only(self):
        state, tw = self.state, self.tw
        p12_growth_trade.restore(state)
        state['bqk_data'] = {}
        book = tw.get('bingqiku_weapons', 101)
        self.items.grant(state, *book['unlock_cost1'])
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_jianpu', (1, 101, 0))
        for point in book['c1_points_data']:
            item_routing.grant_stacks(state, tw, tw.get('bingqiku_points', point)['cost'], bind=1)
            b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_point', (1, 101, 1, point))
        self.sheet()
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        actor = SimpleNamespace(properties=props, body=SimpleNamespace(level=129, school=4))
        field = 'SCHOOL_1_DMG_UP'
        _, sheet = AttributePanel(config=DRAFT).query(props, tw, ATTR_REQUEST, [field.encode()])
        self.assertEqual(sheet[field], .002)
        self.assertNotIn(field, battle_hits._combat_attrs(actor, tw, config=DRAFT))
        ordinary = battle_hits._combat_attrs(actor, tw, pvp=True, config=PURE)
        self.assertNotIn(field, ordinary)
        disabled = {'growth_panel_aggregation': {'enabled': False}}
        with patch.object(draft_policy, 'load', return_value=disabled):
            self.assertEqual(battle_hits._combat_attrs(actor, tw, pvp=True, config=DRAFT), ordinary)
        duel = battle_hits._combat_attrs(actor, tw, pvp=True, config=DRAFT)
        self.assertEqual(duel, {**ordinary, **sheet})
        target = character(tw, school=1)
        foe = dict(target['attr'], level=129, m_school=1)

        def hit(attacker):
            return battle_math.calculate(tw, 'player', attacker, foe, tw.get('skill', '401_1'),
                                         tw.get('skill_dmg', '401_1'), tw.get('hit_points', '401_1_40101'),
                                         pvp=True, random_float=lambda: .5).amount

        self.assertEqual((hit(ordinary), hit(duel)), (304, 305))

    def test_lost_martial_art_and_resonance_are_memory_not_wuji(self):
        state, tw = self.state, self.tw
        skills.restore(state)
        step = tw.get('memory_wuxue_cost', '0_1_1')
        self.items.grant(state, step['cost_stuff_no'], step['cost_stuff_num'])
        state['base']['gold'] = step['cost_gold']
        wuxue.memory(state, tw, 'rpc_memory_wuxue_shengduan', (0, 1))
        trained = self.sheet()
        self.assertEqual((trained['M_ATK_MAX'], trained['XIUWEI']), (820.4, 3997))
        for hole, score in enumerate((4029, 4056, 4079, 4090), 1):
            row = tw.get('memory_wuxue_hole', f'4_{hole}_1')
            self.items.grant(state, row['cost_stuff_no'], row['cost_stuff_num'])
            wuxue.memory(state, tw, 'rpc_memory_wuxue_inlay', (hole,))
            self.assertEqual(self.sheet()['XIUWEI'], score)
        self.assertEqual(state['attr']['PRO_ATK_D'], 18)
        inputs = growth.formula_inputs(state, tw, config=DRAFT)
        self.assertFalse(any(k.startswith(('WUJI_', 'BOOK_')) for k in inputs))
        self.restart()
        state[skills.MEMORY]['slots'].clear()
        self.assertEqual(self.sheet(), trained)
        state[skills.MEMORY]['wuxue_level'].clear()
        self.assertEqual(self.sheet(), self.base)

    def test_dunwu_collection_plus_equip_without_duplicate_book_or_preview(self):
        state, tw = self.state, self.tw
        book = tw.get('secret_book', 320016)
        rule = tw.get('secret_book_dunwu', '320016_1')
        self.items.grant(state, 320016, 1)
        self.assertEqual(secret_book.activate(state, tw, 320016), 0)
        key, = secret_book._book_items(state[secret_book.BOOK_ROOT])
        level = book['enhanced_secret_level'][rule['enhanced_level'] - 1]
        state[secret_book.BOOK_ROOT][key].update(level=level, enhance_level=level)
        self.assertEqual(secret_book.plan_save(state, tw, 1, {key: 1}), 0)
        before = state['attr'].copy()
        ordinary = secret_book.bonuses(state, tw)
        state['base']['gold'] = rule['upgrade_money'][1]
        item_routing.grant_stacks(state, tw, zip(rule['upgrade_stuff_no'], rule['upgrade_stuff_num']), bind=1)
        item = state[secret_book.BOOK_ROOT][key]
        wuxue.enlighten(state, tw, item, revert=False)
        lit = self.sheet(pure=before)
        self.assertEqual((before['M_ATK_MAX'], before['XIUWEI']), (893.4, 4102))
        self.assertEqual((lit['M_ATK_MAX'], lit['XIUWEI']), (913.4, 4114))
        self.assertEqual(secret_book.bonuses(state, tw), ordinary)
        self.restart()
        self.assertEqual(secret_book.plan_save(state, tw, 1, {}), 0)
        self.assertEqual(growth.panel_bonuses(state, tw, config=DRAFT)['M_ATK_MAX'], rule['M_ATK_MAX'])
        self.assertEqual(secret_book.plan_save(state, tw, 1, {key: 1}), 0)
        self.assertEqual(self.sheet(pure=before), lit)
        wuxue.enlighten(state, tw, item, revert=True)
        self.assertEqual(self.sheet(pure=before), before)

    def test_equipment_skills_are_native_reversible_and_durable(self):
        state, tw = self.state, self.tw
        worn = suit(tw, state)
        growth.recalculate(state, tw)
        before = state['attr'].copy()
        key = next(iter(worn))
        worn[key].update(passive_skill=1, own_skills={0: {'passive_skill': 2}})
        equipment.validate(state, tw)
        native = dict(before, XIUWEI=before['XIUWEI'] + 230)
        self.assertEqual(self.sheet(pure=native), native)
        self.assertEqual(growth.formula_inputs(state, tw)['EQUIP_OWN_SKILL_SCORE'], 230)
        saved = self.restart()
        self.assertEqual(equipment.suit_passives(saved[equipment.WORN], tw, 4),
                         {'M_DMG_RATE_UP': .24, 'PVP_DMG_RATE_UP': .18})
        equipment.move(state, tw, key, remove=True)
        self.assertNotIn('EQUIP_OWN_SKILL_SCORE', growth.formula_inputs(state, tw))
        self.assertNotIn('M_DMG_RATE_UP', equipment.suit_passives(worn, tw, 4))
        equipment.move(state, tw, key, remove=False)
        self.assertEqual(self.sheet(pure=native), native)
        worn[key]['durability'] = 0
        self.assertNotIn('EQUIP_OWN_SKILL_SCORE', growth.formula_inputs(state, tw))
