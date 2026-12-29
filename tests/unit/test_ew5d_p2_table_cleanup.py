"""TW 63.1.1.79 server-only draft. Exercise the locked joins and incomplete generations."""
from collections import ChainMap, Counter
from copy import deepcopy
from types import SimpleNamespace
import unittest

from hjyy.gm import GmService, debug_presets
from hjyy.services import asset_safety, b1_skills_wuxue as skills, b2_xingdang_jail as jobs
from hjyy.services import day_play, identity_work, item_routing, mall, p9_jianghu_world as world
from hjyy.services import p12_growth_trade_gaps as exchange, xiuwei_rank as rank
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from tests.unit import test_b3_jianghu_story as story, test_p7c_identity_work_and_forge as life
from tests.unit.test_wave8c_asset_protection import MONDAY, VOUCHERS


class LockedJoins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_shared_duration_yayun_and_render_vetoes_are_independent(self):
        tw = self.tw
        items = tw.rows['stuff_items']
        offers = {day_play.split_bound(v['stuff_no'], tw)[0] for v in tw.rows['yayun_shop_item'].values()}
        blocked = {items[n]['saddle'] for n in offers if items.get(n, {}).get('saddle')}
        self.assertEqual(blocked, {7, 8, 10})
        audited = asset_safety.load()['saddles']
        self.assertTrue(blocked.isdisjoint(audited))
        state = {'base': {'level': 129}}
        for no, item in items.items():
            if saddle := item.get('saddle'):
                with self.subTest(no=no):
                    code = mall.check_purchase(state, tw, no, 1, MONDAY)
                    self.assertEqual(code, mall.FORBIDDEN if saddle in blocked | audited else mall.OK)
        self.assertEqual([n for n, v in items.items() if mall._unusable(tw, v)
                          == 'unsupported_shared_duration'], [207001])
        self.assertEqual(state, {'base': {'level': 129}})

    def test_every_authentication_key_selects_its_own_weights(self):
        rows = self.tw.rows['identity_work_authenticate']
        self.assertEqual(len(rows), 20)
        for key, row in rows.items():
            cost = int(key.rsplit('_', 1)[1])
            state = life.character(new_identity=row['hd_id'])
            item = life.put_elite(state, row['stuff_id'], cost_stuff_up=cost)
            rng = life.FakeRng()
            result = identity_work.authenticate(state, self.tw, item, rng=rng)
            self.assertEqual(result[:2], (0, identity_work.E_TALENT_REFRESH))
            self.assertEqual(tuple(zip(*rng.seen[0])), row['final_stuff_id'])

    def test_missing_material_has_no_fallback_and_no_cost(self):
        row = dict(self.tw.get('identity_work_talent', 1))
        state = life.character()
        life.put(state, row.pop('level_up_stuff_id'), self.tw.get(
            'identity_work_upgrade', row['level_up_exp'])['level_1'])
        before = deepcopy(state)
        partial = TwData(ChainMap({'identity_work_talent': {row['id']: row}}, self.tw.rows))
        self.assertEqual(identity_work.upgrade_talent(state, partial, row['id'])[0], identity_work.ERR_NOT_STUFF)
        self.assertEqual(state, before)

    def test_work_modes_and_bowl_follow_item_actions(self):
        tw = self.tw
        for mode, row in tw.rows['offline_work_stories'].items():
            self.assertIs(jobs._work_story(tw, mode), row)
            self.assertIn(row['reward_id_display'], tw.rows['rewards'])
            self.assertEqual(row['if_stuff'], int(any(k.startswith('stuff_match_') for k in row)))
        self.assertEqual(jobs._work_level(tw), 43)
        item = tw.get('stuff_items', jobs._bowl_no(tw))
        self.assertEqual(tw.get('stuff_button_config', item['click_button_config'])['button1_function'], 117)
        with self.assertRaises(jobs.Refused):
            jobs._bowl_no(TwData(ChainMap({'stuff_button_config': {}}, tw.rows)))

    def test_all_lover_patterns_unlock_the_character_npc(self):
        tw = self.tw
        prior = tw.get('npc_alarm_clock', 1)['unlock_qingyi_level'] - 1
        for pattern, row in tw.rows['npc_token_map'].items():
            state = story.player()
            state['npc_token_bag'] = {n: dict(token_No=n, token_star=5, token_level=60)
                                      for n in row['token_nos']}
            state['npc_favor_data'] = dict(favors={pattern: dict(
                qingyi=tw.get('npc_qingyi_level', prior)['need_qingyi'], qingyi_level=prior)})
            story.apply(state, 'qingyi_level_up', pattern)
            npc = tw.get('character_npc', pattern)['npc_id']
            self.assertEqual(state['npc_alarm_clock']['unlock_npcs'], [npc])

    def test_every_lesson_uses_all_casts_including_repeats(self):
        tw = self.tw
        rows = tw.rows['lost_skill_teach_config']
        self.assertEqual(len(rows), 30)
        for (school, level), row in rows.items():
            body = SimpleNamespace(school=school, spaceno=row['scene_id'])
            props = SimpleNamespace(has_root=lambda root: True,
                                    snapshot_root=lambda *args: {'teach_stage': level - 1})
            player = SimpleNamespace(actor=SimpleNamespace(body=body, properties=props),
                                     view=SimpleNamespace(epoch=1), combat=SimpleNamespace(dead=False),
                                     session=SimpleNamespace(app=SimpleNamespace(world=SimpleNamespace(tw=tw))),
                                     b1_skill_runtime={})
            self.assertIs(skills._lesson_row(tw, school, level), row)
            casts = row['skill_list'] * row['repeat_time']
            for ts, number in enumerate(casts):
                with self.assertRaises(skills.Refused):
                    skills.lesson_ready(player, skills.TEACH, ())
                skills.note_cast(player, number, ts)
            self.assertEqual(skills.lesson_ready(player, skills.TEACH, ()), level)
            self.assertIn(row['reward'], tw.rows['rewards'])

    def test_rescue_requires_every_step_and_victim_in_each_scene(self):
        self.assertEqual(len(self.tw.rows['xiayi_rescue']), 14)
        for scene in self.tw.rows['xiayi_rescue']:
            flow = SimpleNamespace(fired={18, 19, 29, 30, 31}, killed={15, 16, 17, 18, 19},
                                   ready_for_clear=lambda: True)
            self.assertTrue(world._rescue_complete(self.tw, scene, flow))
            for evidence in (flow.fired, flow.killed):
                for key in tuple(evidence):
                    evidence.remove(key)
                    self.assertFalse(world._rescue_complete(self.tw, scene, flow))
                    evidence.add(key)

    def test_special_vouchers_match_the_reviewed_live_routes(self):
        # Check every native exchange offer, including unrelated activity tabs.
        tw = self.tw
        reviewed = Counter()
        actual = Counter()
        for row in tw.rows['npcshop_items'].values():
            material = row.get('currency_type')
            if material not in tw.rows['stuff_items']:
                continue
            no, bind = day_play.split_bound(row['prop_equip_no'], tw)
            item = tw.rows['stuff_items'].get(no)
            if not item or item.get('level_require', 0) > 129:
                continue
            if tw.get('stuff_item_no_to_type', no)['stuff_type'] == 3:
                continue
            if item_routing.destination(tw, no) == exchange.props.XINDE:
                # Only the physical smith can exchange notes. A direct shop ID
                # must be rejected even when its voucher preview matches.
                args = row['npcshop_np'], row['prop_equip_no'], 1, material, row['price']
                with self.assertRaises(exchange.Refused) as denied:
                    exchange.npc_exchange({'base': {'level': 129}}, tw, args, MONDAY, True)
                self.assertIn(denied.exception.code, (exchange.shop.FORBIDDEN, exchange.shop.CLOSED))
                continue
            if material in VOUCHERS:
                reviewed[material] += 1
            if exchange._voucher(tw, material, row, item, bind):
                actual[material] += 1
        self.assertEqual(actual, reviewed)
        self.assertEqual(sum(actual.values()), 116)

    def test_all_rank_names_and_school_buckets(self):
        tw = self.tw
        empty = set()
        for name in tw.rows['rank_name_to_config']:
            try:
                board = rank._board(tw, name)
            except rank.Rejected as exc:
                self.assertEqual(exc.reason, 'unavailable_board')
                continue
            conf = tw.get('rank_name_to_config', name)
            group = tw.get('rank_data', conf['rank_no'])
            if board.metric == 'empty':
                empty.add(name)
            if board.school and not group.get('school'):
                self.assertTrue(group['sub_name'][conf['offset']].startswith(
                    tw.get('school_show', board.school)['name']))
            if board.bucket:
                self.assertEqual(board.bucket, group['bucket'])
        self.assertEqual(len(empty), 14)
        self.assertEqual(empty, {n for k in (14, 23, 191, 231)
                                 for n in tw.get('rank_data', k)['real_sub_tag']})
        broken = dict(tw.rows['rank_name_to_config'])
        name = min(empty)
        broken[name] = dict(broken[name])
        del broken[name]['hostnum_type']
        with self.assertRaises(TableError):
            rank._board(TwData(ChainMap({'rank_name_to_config': broken}, tw.rows)), name)

    def test_offline_operator_configuration(self):
        service = GmService()
        self.assertEqual(tuple(s['id'] for s in service._available_scenes()), debug_presets.OFFLINE_SCENES)
        self.assertEqual([s['id'] for s in service._available_scenes() if s['is_home']],
                         [service.default_scene_id()])
        self.assertEqual(debug_presets.CHAPTER_ACTION, 'chapter_side_19080')
        self.assertEqual([line for line, _ in debug_presets.GROWTH_LAB],
                         ['@lv 68', '@fixture gold 100000', '@add 306001 5', '@add 324001 10'])
