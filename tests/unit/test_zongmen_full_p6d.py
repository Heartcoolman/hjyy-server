"""P6-D sect recruitment, collection and disciple cultivation. server-only draft.

Rule tests use the locked TW tables, including the three disciple supplements.

The branch loopback adds the recruitment roots to the catalog until shared wiring lands.
"""
import copy
from dataclasses import replace
from datetime import datetime
import random
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from hjyy.entities.avatar_members import imp_zongmen, imp_zongmen_draw
from hjyy.services import (runtime, zongmen, zongmen_buildings as buildings,
                           zongmen_cultivate as cultivate, zongmen_draw as draw,
                           zongmen_tasks as tasks)
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import live, zongmen_draw as draw_props
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from hjyy.sync.zongmen import OBJ, ROOT, ROOTS as SECT_ROOTS
from hjyy.sync.zongmen_draw import BAG, CARDS, DRAW, ROOTS, SKILLS
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, read_prop


def at(*moment):
    return int(datetime(*moment, tzinfo=zongmen.TW_ZONE).timestamp())


NOW = 1_800_000_000
EGG, TOKEN, LIMIT_EGG = 3171046, 3171064, 3171053

TW = TwData.load()
ITEMS = NormalItems.load(TW)


def extended():
    return replace(live.CATALOG, children={**live.CATALOG.children, **ROOTS})


class Case(unittest.TestCase):
    tw = TW

    def founded(self, hostnum=1001):
        state = dict(base=dict(level=64, diamond=0, free_diamond=0), tasks_data={})
        ITEMS.initialize(state)
        zid, space_id = zongmen.new_ids()
        zongmen.create(state, self.tw, '大梦宗', hostnum=hostnum, owner_name='踏青', now=NOW,
                       zid=zid, space_id=space_id, normal_items=ITEMS)
        return state

    def season(self, hostnum=1001, now=NOW):
        return zongmen.active_season(self.tw, hostnum, now)

    def give(self, state, number, count):
        ITEMS.grant(state, number, count)
        draw.relocate(state, self.tw, True)

    def refused(self, code, function, *args, reason=None, state=None, **kwargs):
        before = copy.deepcopy(state)
        with self.assertRaises(buildings.Refused) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.reason)
        if reason:
            self.assertEqual(caught.exception.reason, reason)
        if state is not None:
            self.assertEqual(state.get(CARDS), before.get(CARDS))
            self.assertEqual(state.get(OBJ), before.get(OBJ))
            for bag in (BAG, NORMAL_BAG):
                self.assertEqual(state.get(bag), before.get(bag))

    def place(self, state, stuff=EGG, part=1, positions=1, free=False, select=1, *,
              season=None, now=NOW, rng=None):
        return draw.place(state, self.tw, stuff, part, [[1.0, 2.0]] * positions, free, select,
                          season=season or self.season(now=now), now=now,
                          rng=rng or random.Random(1))


class Contracts(Case):
    def test_new_routes_match_catalog_and_do_not_repeat_the_old_ten(self):
        from hjyy.diagnostics.rpc_catalog import RpcCatalog
        from hjyy.services.tw_export import EXPORT
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual((len(imp_zongmen_draw.ROUTES), len(imp_zongmen.ROUTES)), (25, 10))
        self.assertFalse(imp_zongmen_draw.ROUTES.keys() & imp_zongmen.ROUTES.keys())
        for name, method in imp_zongmen_draw.ROUTES.items():
            entry = catalog.get(name)
            self.assertIsNotNone(entry, name)
            self.assertIn('C2S', entry.directions, name)
            self.assertTrue(method.signatures.issubset(entry.sampled_arities), name)

    def test_new_roots_pass_the_tw_permission_flags(self):
        verify_permissions(extended())

    def test_p4a_disciple_records_stay_valid_next_to_full_ones(self):
        rule = SECT_ROOTS[OBJ].children['disciples']
        rule.validate({1001: {'level': 1}})
        rule.validate({1001: {'level': 10, 'exp': 0, 'star': 1, 'passive_id': 1,
                              'potential': {'STR': 1},
                              'skills': {2: {'skill_id': 1, 'level': 1}}}})


    def test_legacy_sect_bag_preserves_bind_overflow_and_receipts(self):
        state = self.founded()
        state[OBJ]['disciples'][1001] = {'level': 10}
        state[DRAW] = {'limit_reward_got': {3: 1}, 'is_first_draw': 0}
        state[BAG] = {'capacity': 1, 'a' * 24: dict(No=EGG, wrap_count=1, index=1, bind=1)}
        total = draw.held(state, EGG)
        for _ in range(2):
            draw_props.initialize(state, TW)
        self.assertEqual(draw.held(state, EGG), total)
        self.assertEqual(state[BAG]['a' * 24]['wrap_count'], 1)
        self.assertEqual(len(state[BAG]), 2)
        self.assertEqual(state[DRAW]['limit_reward_got'], {3: 1})
        self.assertEqual(state[DRAW]['is_first_draw'], 0)
        self.assertEqual(state[ROOT]['zongmen_disciple'], {1001: {'level': 10}})
        self.assertEqual(state[OBJ]['disciples'][1001]['potential'], {})
        state[BAG]['capacity'] = TW.get('stuff_config', 32)['initial_num']
        draw_props.initialize(state, TW)
        self.assertEqual(draw.held(state, EGG), total)
        self.assertEqual(state[BAG]['a' * 24]['wrap_count'], 1)
        self.assertFalse(any(item['No'] == EGG for _, item in item_entries(state[NORMAL_BAG])))
        stable = copy.deepcopy(state)
        draw_props.initialize(state, TW)
        self.assertEqual(state, stable)
        ROOTS[BAG].validate(state[BAG])


class Season(Case):
    def test_listed_window_or_draft_policy(self):
        locked = copy.deepcopy(dict(self.tw.rows['zong_men_season_data'][10]))
        draft = {'season_group': 10, 'saiji': 1, 'open_time': 1, 'source': 'server_draft'}
        self.assertEqual(self.season(1001), draft)
        self.assertEqual(self.season(10001, NOW), draft)  # past clear_time
        live_season = self.season(10001, at(2024, 3, 10, 12))
        self.assertEqual((live_season['season_group'], live_season['saiji'], live_season['source']),
                         (10, 4, 'table'))
        self.assertEqual(live_season['open_time'], 3)
        self.assertEqual(dict(self.tw.rows['zong_men_season_data'][10]), locked)

    def test_pull_stub_data_lists_disciples_and_season(self):
        state = self.founded()
        draw.obtain(state, self.tw, 1010, 2)
        codec = SimpleNamespace(wire=bytes)
        body = zongmen.pull_stub_data(self.tw, state[OBJ], codec, 'panel',
                                      skills={1: {'No': 1, 'level': 2}}, now=NOW)
        raw = body['__cc_zongmen__']
        self.assertEqual(body['__para__'], {'reason': 'panel'})
        self.assertEqual((raw['season_info']['season_group'], raw['season_info']['saiji']), (10, 1))
        self.assertEqual(raw['disciples_info']['disciple_1010']['level'], 2)
        self.assertEqual(raw['disciples_info']['skill_info'], {1: 2})


class Recruitment(Case):
    def test_free_then_paid_draw_uses_the_sect_tab_and_first_card(self):
        state = self.founded()
        draw.relocate(state, self.tw, True)
        self.assertEqual((draw.held(state, EGG), draw.held(state, TOKEN)), (10, 3))
        self.assertFalse(any(item['No'] in (EGG, TOKEN)
                             for _, item in item_entries(state[NORMAL_BAG])))
        self.assertEqual(self.place(state, free=True)['flag_ids'], [1])
        flag = state[DRAW]['season_to_part_id_to_card'][1][1][1]
        first = dict(self.tw.rows['zongmen_card_misc'][1]['first_card']).values()
        self.assertIn(flag['card_id'], first)
        self.assertEqual((flag['position'], flag['stuff_no']), ([1.0, 2.0], EGG))
        self.assertEqual(draw.held(state, EGG), 10)
        self.refused(draw.ERR_NOT_FREE, self.place, state, free=True, state=state)
        self.assertEqual(self.place(state)['flag_ids'], [2])
        self.assertEqual(draw.held(state, EGG), 9)
        # The free timer is free_time hours, after which the flag is free again.
        wait = self.tw.rows['zongmen_draw_card_stuff'][EGG]['free_time'] * 3600
        self.place(state, free=True, now=NOW + wait)
        self.assertEqual(draw.held(state, EGG), 9)

    def test_draw_refusals_leave_the_character_unchanged(self):
        state = self.founded()
        draw.relocate(state, self.tw, True)
        for code, kwargs in ((draw.ERR_SEASON_TIME, dict(select=2)),
                             (draw.ERR_NOT_STUFF, dict(stuff=1)),
                             (draw.ERR_NOT_PART, dict(part=99)),
                             (draw.ERR_STUFF_NOT_USE_FOR_THIS_KACHI, dict(stuff=LIMIT_EGG)),
                             (draw.ERR_NOT_ENOUGH_STUFF, dict(stuff=3171050))):
            with self.subTest(code=code):
                self.refused(code, self.place, state, state=state, **kwargs)
        self.place(state, positions=10)
        self.refused(draw.ERR_FULL_FLAG, self.place, state, state=state)
        self.refused(draw.ERR_PARAMS, draw.claim, state, self.tw, 1, [1, 1], 1,
                     season=self.season(), now=NOW)
        self.refused(draw.ERR_TIME_GET, draw.claim, state, self.tw, 1, [1], 1,
                     season=self.season(), now=NOW - 1)
        self.refused(draw.ERR_NOT_HAS_ZONGMEN, self.place, {OBJ: {}})

    def test_drawn_disciples_fill_the_first_stage_jobs(self):
        state = self.founded()
        draw.relocate(state, self.tw, True)
        ids = self.place(state, positions=10, rng=random.Random(3))['flag_ids']
        result = draw.claim(state, self.tw, 1, ids, 1, season=self.season(), now=NOW)
        drawn = [entry['card_id'] for entry in result['flag_id_to_data'].values()]
        owned = sorted(set(drawn))
        self.assertGreaterEqual(len(owned), 4)
        self.assertEqual(sorted(state[CARDS]), owned)
        self.assertEqual(sorted(state[OBJ]['disciples']), owned)
        self.assertEqual(sorted(state[ROOT]['zongmen_disciple']), owned)
        self.assertEqual(sum(card['namesake'] for card in state[CARDS].values()),
                         10 - len(owned))
        self.assertEqual(sum(row[3] for row in result['informs']), len(owned))
        self.assertEqual(state[DRAW]['season_to_part_id_to_card'][1][1], {})

        for no in (6, 5, 7):
            buildings.upgrade(state, self.tw, no, 1, NOW)
        buildings.finalize(state, self.tw, NOW + 6)
        for no, disciple in zip((4, 6, 5, 7), owned):
            buildings.add_work(state, self.tw, no, disciple, 4, NOW + 6)
        tasks.mark(state, self.tw)
        claimed = tasks.claim_batch(state, self.tw, [8], 1, ITEMS)['claimed']
        self.assertEqual(sorted(claimed), list(range(9300, 9307)))

    def test_pity_needs_the_miss_count_and_gives_a_rare_card(self):
        state = self.founded()
        season = self.season()
        data = draw.draw_data(state, season)
        data['season_to_not_get_count'][1] = 29
        self.refused(draw.ERR_NOT_ENOUGH_COUNT_NORMAL, draw.pity, state, self.tw, 1, 1,
                     season=season, now=NOW)
        data['season_to_not_get_count'][1] = 30
        result = draw.pity(state, self.tw, 1, 1, season=season, now=NOW, rng=random.Random(2))
        self.assertIn(self.tw.rows['zongmen_card'][result['card_id']]['card_level'], (4, 5))
        self.assertIn(result['card_id'], state[OBJ]['disciples'])
        self.assertEqual(data['season_to_not_get_count'][1], 0)

    def test_cumulative_reward_is_claimed_once_and_restarts_each_season(self):
        state = self.founded(10001)
        now = at(2024, 3, 10)
        season = self.season(10001, now)
        claim = lambda limit: draw.accumulative_reward(state, self.tw, limit, season=season,
                                                       normal_items=ITEMS)
        self.refused(draw.ERR_NOT_HAS_REWARD, claim, 51)
        self.refused(draw.ERR_NOT_ENOUGH_DRAW_COUNT, claim, 50)
        state[DRAW]['accumulative_draw_count'] = 50
        claim(50)
        draw.relocate(state, self.tw, True)
        self.assertEqual((draw.held(state, TOKEN), draw.held(state, 3171056)), (4, 20))
        self.refused(draw.ERR_REWARD_HAS_GET, claim, 50, state=state)
        later = draw.draw_data(state, {**season, 'saiji': 3})
        self.assertEqual((later['accumulative_draw_count'], later['accumulative_reward']), (0, {}))

    def test_limited_pool_window_count_and_miss_reward(self):
        state = self.founded(10001)
        now = at(2024, 3, 10)
        season = self.season(10001, now)
        self.give(state, LIMIT_EGG, 30)
        place = lambda count, stuff=LIMIT_EGG, when=now: draw.place_limit(
            state, self.tw, 3, [[0.0, 0.0]] * count, stuff, season=season, now=when,
            rng=random.Random(4))
        self.refused(draw.ERR_NOT_LIMIT_OPEN, place, 1, when=at(2024, 3, 23), state=state)
        self.refused(draw.ERR_STUFF_NOT_USE_FOR_THIS_KACHI, place, 1, EGG, state=state)
        ids = place(10)['flag_ids']
        self.assertEqual(draw.held(state, LIMIT_EGG), 20)
        claimed = draw.claim_limit(state, self.tw, 3, ids, season=season, now=now)
        pool = {card for key, row in self.tw.rows['zongmen_draw_limit_card'].items()
                if key.startswith('3_') for card in row['id_list']}
        self.assertLessEqual({row['card_id'] for row in claimed['flag_id_to_data'].values()}, pool)
        place(10)
        self.refused(draw.ERR_DRAW_COUNT_FULL, place, 1, state=state)

        record = state[DRAW]['limit_kachi_id_to_data'][3]
        reward = lambda: draw.limit_reward(state, self.tw, 3, season=season, now=now,
                                           normal_items=ITEMS)
        record['not_get_count'] = 19
        self.refused(draw.ERR_NOT_ENOUGH_COUNT, reward)
        record['not_get_count'] = 20
        reward()
        self.assertEqual((draw.held(state, 510617), record['not_get_count']), (1, 0))
        self.refused(draw.ERR_HAS_GET_REWARD, reward, state=state)


class Cultivation(Case):
    def cultivator(self, *cards, level=10):
        state = self.founded()
        for card in cards:
            draw.obtain(state, self.tw, card, level)
        return state

    def test_card_levels_and_dismantling_spend_namesakes(self):
        state = self.cultivator(1001)
        upgrade = lambda no=1001: cultivate.card_upgrade(state, self.tw, no)
        self.refused(cultivate.ERR_CARD_NOT_EXIST, upgrade, 1002)
        self.refused(cultivate.ERR_CARD_UPDATE_INSUFFICIENT_STUFF, upgrade, state=state)
        state[CARDS][1001]['namesake'] = 3
        upgrade()
        self.assertEqual((state[CARDS][1001]['level'], state[CARDS][1001]['namesake']), (1, 2))
        state[CARDS][1001]['level'] = 5
        self.refused(cultivate.ERR_CARD_CAN_NOT_UPGRADE, upgrade, state=state)

        resolve = lambda request: cultivate.card_resolve(state, self.tw, request, ITEMS)
        self.refused(cultivate.ERR_INSUFFICIENT_NAMESAKE, resolve, {1001: 3}, state=state)
        resolve({1001: 2})
        self.assertEqual((state[CARDS][1001]['namesake'], draw.held(state, 3171038)), (0, 2))
        draw.obtain(state, self.tw, cultivate.LEADER, 1)
        state[CARDS][cultivate.LEADER]['namesake'] = 1
        self.refused(cultivate.ERR_CARD_CAN_NOT_RESOLVE, resolve, {cultivate.LEADER: 1})

    def test_sect_skill_unlock_upgrade_and_reset(self):
        state = self.cultivator(1001)
        unlock = lambda card=1001: cultivate.skill_unlock(state, self.tw, 1, card)
        self.refused(cultivate.ERR_SKILL_OPTIONAL_STUFF_INVALID, unlock, 1010)
        self.refused(cultivate.ERR_INSUFFICIENT_NAMESAKE, unlock)
        state[CARDS][1001]['namesake'] = 2
        self.refused(cultivate.ERR_SKILL_UNLOCK_INSUFFICIENT_STUFF, unlock, state=state)
        materials = dict(zip(range(3171038, 3171043), (3, 20, 45, 80, 80)))
        for number, count in materials.items():
            self.give(state, number, count * 2)
        unlock()
        self.assertEqual(state[SKILLS], {1: {'No': 1, 'level': 0}})
        self.refused(cultivate.ERR_SKILL_ALREADY_UNLOCKED, unlock, state=state)
        self.refused(cultivate.ERR_SKILL_NOT_RESET, cultivate.skill_reset, state, self.tw, 1)
        cultivate.skill_upgrade(state, self.tw, 1, 1001)
        self.assertEqual((state[SKILLS][1]['level'], state[CARDS][1001]['namesake']), (1, 0))
        self.assertEqual([draw.held(state, number) for number in materials], [0] * 5)
        number, count = self.tw.rows['zongmen_card_misc'][1]['revert_state_num']
        self.refused(cultivate.ERR_SKILL_UPGRADE_INSUFFICIENT_STUFF, cultivate.skill_reset,
                     state, self.tw, 1)
        self.give(state, number, count)
        cultivate.skill_reset(state, self.tw, 1)
        self.assertEqual((state[SKILLS][1]['level'], draw.held(state, number)), (0, 0))

    def test_boxes_add_cards_and_disciples(self):
        state = self.cultivator()
        season = self.season()
        optional = lambda stuff, card: cultivate.open_optional_box(
            state, self.tw, stuff, card, season=season, now=NOW)
        random_box = lambda stuff, num: cultivate.open_random_box(
            state, self.tw, stuff, num, season=season, now=NOW, rng=random.Random(5))
        ITEMS.grant(state, 505499, 1)
        ITEMS.grant(state, 510028, 2)
        self.refused(cultivate.ERR_BOX_CHOOSE_INVALID, optional, 505499, 1001, state=state)
        self.refused(cultivate.ERR_BOX_STUFF_INVALID, optional, EGG, 1080, state=state)
        self.refused(cultivate.ERR_BOX_STUFF_INVALID, random_box, 510028, 3, state=state)
        result = optional(505499, 1080)
        self.assertEqual((result['card_no'], result['card_zhuan_hua']), (1080, [False]))
        self.assertIn(1080, state[OBJ]['disciples'])
        self.assertEqual(draw.held(state, 505499), 0)
        result = random_box(510028, 2)
        self.assertEqual((len(result['card_list']), draw.held(state, 510028)), (2, 0))
        self.assertLessEqual(set(result['card_list']), set(state[ROOT]['zongmen_disciple']))

    def test_potential_uses_locked_tables_and_stays_within_points(self):
        state = self.cultivator(1001)
        allocate = lambda attrs: cultivate.allocate_potential(state, self.tw, 1001, attrs)
        self.refused(cultivate.ERR_HAS_NO_CARD, cultivate.reset_potential, state, self.tw, 1002)
        for table in ('disciple_prop_misc', 'disciple_transfer_rule'):
            partial = SimpleNamespace(rows={k: v for k, v in TW.rows.items() if k != table})
            self.refused(None, cultivate.allocate_potential, state, partial, 1001,
                         {'STR': 1}, reason='table_not_locked', state=state)
        self.refused(draw.ERR_PARAMS, allocate, {b'\xff': 1}, reason='invalid_potential', state=state)
        self.refused(None, allocate, {'STR': 1, b'STR': 2}, reason='invalid_potential', state=state)
        allocate({'STR': 6})
        self.refused(cultivate.ERR_POTENTIAL_POINT_EXCEED, allocate, {'END': 5}, state=state)
        self.refused(None, allocate, {'ABC': 1}, reason='invalid_potential')
        allocate({b'VQI': 4})
        self.assertEqual(state[OBJ]['disciples'][1001]['potential'], {'STR': 6, 'VQI': 4})
        entry = zongmen.disciples_info(self.tw, state[OBJ])['disciple_1001']
        self.assertEqual((entry['total_potential_point'], entry['attrs']['POWER'],
                          entry['skills']), (0, 150, {0: [56, 1], 1: [201, 1]}))
        cultivate.reset_potential(state, self.tw, 1001)
        self.assertEqual(state[OBJ]['disciples'][1001]['potential'], {})

    def test_star_up_passive_and_revert(self):
        state = self.cultivator(1001)
        up = lambda target, high=0: cultivate.level_up_star(state, self.tw, 1001, target, high)
        revert = lambda no=1001: cultivate.revert_star(state, self.tw, no)
        self.refused(cultivate.ERR_R_STAR_LEADER, revert, cultivate.LEADER)
        self.refused(cultivate.ERR_R_STAR_NO_STAR, revert, state=state)
        self.refused(cultivate.ERR_STAR_NOT_OPEN, up, 1, 1)
        self.refused(cultivate.ERR_BAD_SHENGXING_NODE, up, 2, state=state)
        self.refused(cultivate.ERR_LACK_SHENGXING_STUFF, up, 1, state=state)
        costs = {}
        for node in range(1, 13):
            for number, count in self.tw.rows['zongmen_draw_card_shengxing_stuff'][
                    f'5_{node}_0']['need_item']:
                if number > 0:
                    costs[number] = costs.get(number, 0) + count
        for number, count in costs.items():
            self.give(state, number, count)
        for target in range(1, 13):
            up(target)
        self.assertEqual([draw.held(state, number) for number in costs], [0] * len(costs))
        record, card = state[OBJ]['disciples'][1001], state[CARDS][1001]
        self.assertEqual((record['star'], card['star_info']['star'], record['passive_id']),
                         (12, 12, 1))
        self.assertEqual(card['star_info'][1], 1)
        record['skills'][4] = {'skill_id': 1, 'level': 2}
        self.refused(cultivate.ERR_R_STAR_HAS_SKILL, revert, state=state)
        record['skills'][4]['level'] = 1
        self.refused(cultivate.ERR_R_STAR_LACK_STUFF, revert, state=state)
        self.give(state, 3171038, 1)
        state[OBJ]['buildings'][4]['worker'] = {1001: {'job': 1, 's_t': NOW, 'strength': 4,
                                                       'unwork': 0}}
        self.refused(cultivate.ERR_DISCIPLE_STATE, revert, state=state)
        del state[OBJ]['buildings'][4]['worker']
        revert()
        self.assertEqual((record['star'], record['skills'], card['star_info']), (0, {}, {}))
        self.assertNotIn('passive_id', record)

    def test_disciple_skill_slots_training_degrade_and_decompose(self):
        state = self.cultivator(1001, 1010)
        disciples = state[OBJ]['disciples']
        state[SKILLS] = {1: {'No': 1, 'level': 0}}
        equip = lambda card, slot: cultivate.equip_skill(state, self.tw, card, 1, slot)
        self.refused(cultivate.ERR_HAS_NO_SLOT, equip, 1001, 0, state=state)
        self.refused(cultivate.ERR_SLOT_HAS_NOT_UNLOCK, equip, 1001, 3, state=state)
        equip(1001, 2)
        self.refused(cultivate.ERR_HAS_SLOT_CANNOT_EQUIP, equip, 1010, 2, state=state)

        train = lambda slot, current: cultivate.disciple_skill_upgrade(
            state, self.tw, 1001, slot, current)
        self.refused(cultivate.ERR_TRAIN_NOT_OPEN, train, 2, 1, state=state)
        state[OBJ]['buildings'][3] = {'level': 1}
        self.refused(cultivate.ERR_LACK_TRAIN_STUFF, train, 2, 1, state=state)
        cost = self.tw.rows['disciple_skill_upgrade'][1]
        self.give(state, cost['upgrade_item_1'], cost['upgrade_num_1'] * 2)
        train(2, 1)
        train(0, 1)  # innate skill of disciple_attrs
        self.assertEqual({slot: entry['level'] for slot, entry in disciples[1001]['skills'].items()},
                         {2: 2, 0: 2})
        self.refused(cultivate.ERR_LIANGONG_LEVEL_NOT_MATCH, train, 2, 2, state=state)
        self.refused(None, train, 2, 1, reason='stale_level')

        cultivate.skill_degrade(state, self.tw, 1001, 2)
        self.assertEqual(disciples[1001]['skills'][2]['level'], 1)
        self.refused(None, cultivate.skill_degrade, state, self.tw, 1001, 2, reason='not_upgraded')
        self.refused(cultivate.ERR_HAS_NO_SLOT, cultivate.skill_decompose, state, self.tw, 1001, 0)
        cultivate.skill_decompose(state, self.tw, 1001, 2)
        self.assertNotIn(2, disciples[1001]['skills'])


class Requests(WorldCase):
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)
        catalog = extended()
        # runtime is imported at the top: a first import under the patch would keep the patched value.
        for module, name, value in ((live, 'CATALOG', catalog), (runtime, 'CATALOG', catalog),
                                    (live, 'P4_ROOTS', {**live.P4_ROOTS, **ROOTS}),
                                    (draw, '_RNG', random.Random(3))):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def request(self, client, name, *args):
        """Send one RPC and return the calls received up to the time_sync marker."""
        await client.call(self.server.rpc_catalog.get(name).index, *args)
        await client.call('time_sync', time.time())
        return await self.until_sync(client)

    async def until_sync(self, client):
        from generated import common_pb2 as pb
        calls, allowed = [], {9: pb.AoiGuid, 10: pb.AoiProp, 11: pb.AreaMessage,
                              12: pb.AreaCreateEntityMsg}
        while True:
            index, msg = await client.receive(allowed)
            if index == 11 and msg.id == client.entity.id:
                if msg.method.md5 == b'client_sync':
                    return calls
                calls.append((msg.method.md5.decode(), read_prop(msg.param) or []))
            elif index == 10 and msg.guid == client.entity.guid:
                apply_area_updates(client.properties, msg.props)

    async def test_recruit_dispatch_pull_and_relogin(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            await client.call('time_sync', time.time())
            await self.until_sync(client)

            def level(state):
                state['base']['level'] = 64
                state['base']['exp'] = self.world.tw.level_start(64)
                return b'fixture'

            async with player.lock:
                await self.world.change_locked(player, 'fixture-level', level)
            await self.request(client, 'rpc_zongmen_create_zongmen', '大梦宗')

            owner = player.actor.properties.snapshot(View.OWNER)
            with mock.patch.object(draw, 'place', wraps=draw.place) as place:
                calls = dict(await self.request(client, 'rpc_zongmen_place_flag', EGG, 1,
                                                [1.0, 2.0], True, 1))
                place.assert_called_once()
            after = player.actor.properties.snapshot(View.OWNER)
            self.assertEqual(after['base']['nickname'], owner['base']['nickname'])
            self.assertEqual(after[ROOT]['zongmen_building'], owner[ROOT]['zongmen_building'])
            self.assertEqual(calls[imp_zongmen_draw.DRAW_EVENT],
                             [draw.ERR_OK, draw.EVENT_FLAG, {'flag_id': 1}])
            self.assertEqual(draw.held({BAG: client.properties[BAG]}, EGG), 10)
            calls = dict(await self.request(client, 'rpc_zongmen_place_flag', EGG, 1,
                                            [1.0, 2.0], True, 1))
            self.assertEqual(calls[imp_zongmen_draw.DRAW_EVENT][0], draw.ERR_NOT_FREE)
            calls = dict(await self.request(client, 'rpc_zongmen_draw_card_multi', 1,
                                            [[3.0, 4.0]] * 9, EGG, False, 1))
            self.assertEqual(calls[imp_zongmen_draw.DRAW_EVENT][:2],
                             [draw.ERR_OK, draw.EVENT_FLAG_ALL])

            calls = dict(await self.request(client, 'rpc_zongmen_draw_card_get_card', 1,
                                            list(range(1, 11)), 1))
            code, event, data = calls[imp_zongmen_draw.DRAW_EVENT]
            self.assertEqual((code, event, len(data['flag_id_to_data'])), (0, 1, 10))
            self.assertEqual(len(calls[imp_zongmen_draw.OBTAIN][0]), 10)
            owned = sorted(client.properties[CARDS])
            self.assertEqual(sorted(client.properties[ROOT]['zongmen_disciple']), owned)
            self.assertGreaterEqual(len(owned), 4)

            for no in (6, 5, 7):
                await self.request(client, 'rpc_zongmen_build_upgrade', no, 1)
            async with player.lock:
                await zongmen.tick_locked(self.world, player, int(time.time()) + 10)
            for no, disciple in zip((4, 6, 5, 7), owned):
                calls = dict(await self.request(client, 'rpc_zongmen_bd_add_disciple_work', no,
                                                disciple, {'strength': 4}))
                self.assertEqual(calls['back_zongmen_building'][0]['err_code'], 0)
            await self.request(client, 'rpc_batch_try_fetch_zongmen_task_reward', [8], 1)
            self.assertEqual(client.properties[ROOT]['zongmen_task_finish_phase'], [1])

            calls = dict(await self.request(client, 'rpc_zongmen_pull_stub_data', 'panel'))
            code, _, info = calls['rpc_zongmen_pull_stub_data_back']
            raw = info['__cc_zongmen__']
            self.assertEqual((code, info['__para__']), (0, {'reason': b'panel'}))
            self.assertEqual(raw['season_info']['season_group'], 10)
            self.assertEqual(sorted(raw['disciples_info']),
                             sorted(f'disciple_{no}' for no in owned))

            calls = dict(await self.request(client, 'rpc_zongmen_card_upgrade', cultivate.LEADER))
            self.assertEqual(calls['rpc_zongmen_card_upgrade_back'],
                             [cultivate.ERR_CARD_NOT_EXIST])
            calls = dict(await self.request(client, 'rpc_zongmen_disciple_reset_potential',
                                            owned[0]))
            self.assertEqual(calls['rpc_zongmen_disciple_reset_potential_back'][0], 0)
            calls = dict(await self.request(client, 'zongmen_draw_card_get_limit_reward', 3))
            self.assertEqual(calls[imp_zongmen_draw.DRAW_EVENT][0], draw.ERR_NOT_LIMIT_OPEN)
            cards = player.actor.properties.snapshot_root(CARDS, View.STORE)

        await self.wait_empty()
        async with self.client() as client:
            player = await self.enter(client)
            self.assertEqual(player.actor.properties.snapshot_root(CARDS, View.STORE), cards)
            self.assertEqual(sorted(client.properties[CARDS]), sorted(cards))
            self.assertIn(DRAW, client.properties)


if __name__ == '__main__':
    unittest.main()
