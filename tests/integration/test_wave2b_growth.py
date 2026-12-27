"""TW 63.1.1.79 growth across owner queries and temporary SQLite restarts.

Only archived tables supply bonuses. Resources are local test fixtures. No
simulation of an unavailable reset or client entry. server-only draft.
"""
import asyncio
import math
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_jingmai
from hjyy.protocol.entity_id import new_id
from hjyy.services import b1_equip_combat, b1_skills_wuxue as wuxue, cycled_tasks, equipment, growth, item_routing
from hjyy.services import jingmai, p8_mingge as mingge, p8_renwuzhi as cards, p8_ziwei as ziwei
from hjyy.services import p9_zongpai as zong, p10_shenbing as artifact, secret_book as books, title
from hjyy.services.attribute_panel import ATTR_REQUEST, CORE_REQUEST, AttributePanel
from hjyy.services.formula import evaluate, graphs
from hjyy.services.task_items import NormalItems
from hjyy.sync import b1_skills_wuxue as skills, daily, p10_shenbing, p12_growth_trade
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.unit import test_jingmai, test_p9b_zongpai_cap129 as school


class GrowthSources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = school.data()
        cls.normal = NormalItems.load(cls.tw)

    def setUp(self):
        self.state = dict(base=dict(school=1, level=129, exp=self.tw.level_start(129)),
                          attr=dict(HP=100, HP_MAX=100))
        self.normal.initialize(self.state)
        equipment.initialize(self.state, self.tw)
        growth.initialize(self.state, self.tw)
        self.baseline = self.state['attr'].copy()
        self.inputs = growth.formula_inputs(self.state, self.tw)

    def restart(self):
        """Recalculate twice, persist, reopen and compare the sheet and every input."""
        state, tw, pid = self.state, self.tw, new_id()
        growth.recalculate(state, tw)
        expected = state['attr'].copy()
        inputs = growth.formula_inputs(state, tw)
        totals = growth.source_totals(state, tw)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'character.sqlite'
            with Checkpoints(path) as db:
                props = db.load(pid, 1, CATALOG, LIVE_VERSION, state)

                def save(draft):
                    growth.recalculate(draft, tw)
                    self.assertEqual(draft['attr'], expected)
                    return b'growth'

                db.execute(pid, props, 'save', save)
            with Checkpoints(path) as db:
                props = db.load(pid, 2, CATALOG, LIVE_VERSION, {},
                                post_restore=lambda s: growth.initialize(s, tw))
                restored = props.snapshot(View.STORE)
                self.assertEqual(restored['attr'], expected)
                self.assertEqual(growth.formula_inputs(restored, tw), inputs)
                self.assertEqual(growth.source_totals(restored, tw), totals)
                keys = 'XIUWEI HP_MAX P_DEF M_DEF STR CON HIT CRI P_ATK_MIN M_ATK_MAX'.split()
                details = ['STEADY_HP_MAX', 'STEADY_P_DEF', 'QP_RECOVERY_RATE']
                reply, sheet = AttributePanel().query(props, tw, ATTR_REQUEST,
                                                       [k.encode() for k in keys + details])
                self.assertEqual(reply, 'rpc_get_attr_back')
                self.assertEqual(sheet, {**{k: expected[k] for k in keys},
                                         **evaluate(tw, 'player', details, inputs)})
                return props

    def isolated(self):
        self.restart()
        self.assertEqual(self.state['attr'], self.baseline)
        self.assertEqual(growth.formula_inputs(self.state, self.tw), self.inputs)
        return growth.source_totals(self.state, self.tw)

    def test_graph_sources_are_distinct(self):
        graph = graphs()['player']
        leaves = {n[1] for n in graph['nodes'] if n[0] == 'NameExpr' and n[2] == -1}
        self.assertEqual((len(graph['nodes']), len(leaves)), (3311, 1126))
        self.assertEqual(sum(k.startswith('ZONGPAI_') for k in leaves), 37)
        self.assertIn('SKILL_ZONGPAI_SCORE', leaves)
        self.assertFalse(leaves & {'EQUIP_DMG_DC', 'EQUIP_DMG_WX', 'SKILL_SCORE'})
        prefixes = ('RWZ_', 'ZWDS_', 'LSY_', 'MEMORY_', 'DUNWU_', 'BOOK_DUNWU_', 'BQK_', 'BINGQIKU_')
        self.assertFalse([k for k in graph['targets'].keys() | leaves if k.startswith(prefixes)])
        self.assertEqual(sum(k.startswith('WUJI_') for k in leaves), 43)
        self.assertEqual({k for k in leaves if k.startswith('CHARACTER_') and k.endswith('_PERCENT')},
                         {k for k, r in self.tw.rows['character_core_attr'].items() if r['type'] == 0})
        for row in self.tw.rows['zongpai_skills'].values():
            book = self.tw.get('zongpai_skill_stuff', row['dj_stuff_no'])
            for key in ('school', 'zongpai_no', 'skill_id', 'dj_xiuwei'):
                self.assertEqual(row[key], book[key])

    def test_zongpai_score_is_per_active_skill_and_reversible(self):
        tw = self.tw
        prices = [tw.get('zongpai_switch_cost', n) for n in (1, 2)]
        # Pay to train all eight skills before running the branch's quest path.
        state = self.state
        state.update(tasks_data={}, tasks_finish_map={})
        entry = tw.get('tasks', tw.get('zongpai_task_base', 1)['zong_has_none_task'])
        ids = [state['skills']['slot'][index] for index in zong.WUXUE_SLOTS]
        state['base']['gold'] = sum(
            tw.get('skill_enhance_money_str_key', f"{tw.get('avatar_skill_base', sid)['money']}_{n}")['cost']
            for sid in ids for n in range(1, entry['skill_level']))
        self.assertEqual(growth.enhance(state, tw, ids, quick=True), 0)
        self.assertEqual(state['base']['gold'], 0)
        zong.offer(state, tw, zong.ZONG, school.NOW)
        terminal = tw.get('zongpai_skill_base', 1)['join_task']
        route = next(p for p in school.paths(1, zong.ZONG) if p[-1][0] in terminal)
        self.assertTrue(school.advance(state, route))
        growth.recalculate(state, tw)
        before = state['attr'].copy()
        score = 0
        for row in tw.rows['zongpai_skills'].values():
            if (row['school'], row['zongpai_no']) != (1, 1):
                continue
            self.normal.grant(state, row['dj_stuff_no'], 1)
            zong.decipher(state, tw, [row['skill_id']])
            score += row['dj_xiuwei']
            growth.recalculate(state, tw)
            self.assertEqual(growth.formula_inputs(state, tw)['SKILL_ZONGPAI_SCORE'], score)
            self.assertEqual(state['attr'], dict(before, XIUWEI=before['XIUWEI'] + score))
        self.assertGreater(score, 0)
        self.restart()
        for price, branch in zip(prices, (102, 101), strict=True):
            state['base']['gold'] = price['need_icon'][0][1]
            item_routing.grant_stacks(state, tw, price['need_item'], bind=1)
            zong.switch(state, tw, branch, school.NOW)
            self.restart()
            expected = before['XIUWEI'] + (score if branch == 101 else 0)
            self.assertEqual(state['attr'], dict(before, XIUWEI=expected))
            self.assertEqual(state['base']['max_xiuwei'], before['XIUWEI'] + score)

    def test_chongxue_current_rank_survives_hidden_owner_projection(self):
        state, tw = self.state, self.tw
        row = tw.get('acupoints', 2)
        # Qihai requires a school round. Exercise its actual server counter.
        daily.initialize(state, tw)
        rng = Random(1)
        entry = cycled_tasks.refresh_day(state, tw, school.NOW, rng)
        code, _ = cycled_tasks.start(state, tw, entry['No'], entry['random_list'][0], school.NOW, rng)
        self.assertEqual(code, cycled_tasks.OK)
        for _ in range(tw.get('loop_task', entry['No'])['loop_num_in_each_round']):
            task = cycled_tasks.fetch_task(state, tw, entry['ID'], school.NOW, rng)
            closed = cycled_tasks.finish_task(state, tw, entry['ID'], task, school.NOW, rng=rng)
        self.assertTrue(closed)
        state['base']['gold'] = row['upgrade_cost_2']
        for unlock, field in ((True, 'award_attr_num'), (False, 'upgrade_award_num_2')):
            wuxue.acupoint(state, tw, 2, unlock=unlock)
            expected = {'AP_' + key: n for key, n in zip(row['award_attr'], row[field], strict=True)}
            props = self.restart()
            self.assertNotIn(skills.ACU, props.snapshot(View.OWNER))
            self.assertEqual(growth.formula_inputs(state, tw), {**self.inputs, **expected})
            self.assertGreater(state['attr']['HP_MAX'], self.baseline['HP_MAX'])
            self.assertGreater(state['attr']['XIUWEI'], self.baseline['XIUWEI'])
        self.assertEqual(state['base']['gold'], 0)

    def test_mingge_core_and_talent_have_separate_effects(self):
        state, tw = self.state, self.tw
        points = {29: 999, 28: 999, **dict(tw.get('character_talent', 146)['equip_param'])}
        state['character'] = {'ability_points': sum(points.values())}
        state['base']['free_diamond'] = mingge.ability_reset_cost(tw)
        self.assertEqual(mingge.add_ability_point(state, tw, points)['error_code'], 0)
        props = self.restart()
        attr = state['attr'].copy()
        self.assertGreater(attr['HP_MAX'], self.baseline['HP_MAX'])
        self.assertGreater(attr['P_ATK_MIN'], self.baseline['P_ATK_MIN'])
        self.assertGreater(attr['XIUWEI'], self.baseline['XIUWEI'])
        inputs = growth.formula_inputs(state, tw)
        hp = tw.get('character_core_attr', 'CHARACTER_HP_MAX_PERCENT')
        percent = math.atan(math.sqrt(hp['param_a'] * points[29]) / hp['param_n']) * hp['param_mp']
        self.assertAlmostEqual(inputs['CHARACTER_HP_MAX_PERCENT'], percent)
        self.assertNotIn('CHARACTER_ATK_ADD', inputs)
        _, core = AttributePanel().query(props, tw, CORE_REQUEST, [b'CHARACTER_HP_MAX'])
        self.assertAlmostEqual(core['data']['CHARACTER_HP_MAX'],
                               evaluate(tw, 'player', ('CHARACTER_HP_MAX',), inputs)['CHARACTER_HP_MAX'])
        self.assertGreater(core['data']['CHARACTER_HP_MAX'], 0)
        self.assertEqual(mingge.unlock_talent(state, tw, 146)['error_code'], 0)
        self.assertEqual(mingge.equip_talent(state, tw, 1, 146)['error_code'], 0)
        props = self.restart()
        _, rates = AttributePanel().query(props, tw, ATTR_REQUEST, [b'QP_RECOVERY_RATE'])
        self.assertEqual(rates['QP_RECOVERY_RATE'], 0.12)
        self.assertEqual(state['attr'], dict(attr, QP_RECOVERY_RATE=0.12))
        self.assertEqual(mingge.equip_talent(state, tw, 1, -1)['error_code'], 0)
        self.assertEqual(mingge.reset_ability_point(state, tw)['error_code'], 0)
        self.isolated()

    def test_title_expiry_projects_both_totals_and_details_before_next_commit(self):
        state, tw = self.state, self.tw
        with patch('time.time', return_value=school.NOW):
            self.assertIsNone(title.grant_title(state, tw, '2043'))
            growth.recalculate(state, tw)
        self.assertGreater(state['attr']['HP_MAX'], self.baseline['HP_MAX'])
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        end = state['title']['title']['2043']['remove_time']
        with patch('time.time', return_value=end):
            _, values = AttributePanel().query(props, tw, ATTR_REQUEST,
                                                [b'HP_MAX', b'STEADY_HP_MAX', b'XIUWEI'])
            self.assertEqual(values['HP_MAX'], self.baseline['HP_MAX'])
            self.assertEqual(values['XIUWEI'], self.baseline['XIUWEI'])
            self.assertEqual(values['STEADY_HP_MAX'], self.baseline['HP_MAX'] - 1)
            self.assertEqual(props.revision, 0)
            self.isolated()
        self.assertNotIn('2043', state['title']['title'])

    def test_talent_only_delta_refreshes_subscribed_rate_without_score_tip(self):
        state, tw = self.state, self.tw
        points = dict(tw.get('character_talent', 146)['equip_param'])
        state['character'] = {'ability_points': sum(points.values())}
        self.assertEqual(mingge.add_ability_point(state, tw, points)['error_code'], 0)
        self.assertEqual(mingge.unlock_talent(state, tw, 146)['error_code'], 0)
        growth.recalculate(state, tw)
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        owner = props.join('owner', 1, 1)
        props.sent(props.prepare(owner))
        panel = AttributePanel()
        _, baseline = panel.query(props, tw, ATTR_REQUEST, [b'XIUWEI', b'QP_RECOVERY_RATE'])
        self.assertEqual(baseline['QP_RECOVERY_RATE'], 0)
        for talent, rate in ((146, 0.12), (-1, 0)):
            with props.edit() as draft:
                self.assertEqual(mingge.equip_talent(draft, tw, 1, talent)['error_code'], 0)
                growth.recalculate(draft, tw)
            update = props.prepare(owner)
            self.assertEqual(list(panel.updates(props, tw, update)),
                             [('rpc_get_attr_back', dict(baseline, QP_RECOVERY_RATE=rate))])
            props.sent(update)

    def test_armory_point_has_only_its_own_source(self):
        state, tw = self.state, self.tw
        p12_growth_trade.restore(state)
        state['bqk_data'] = {}
        book = tw.get('bingqiku_weapons', 1001)
        self.normal.grant(state, *book['unlock_cost1'])
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_jianpu', (10, 1001, 0))
        point = book['c1_points_data'][0]
        item_routing.grant_stacks(state, tw, tw.get('bingqiku_points', point)['cost'], bind=1)
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_point', (10, 1001, 1, point))
        self.assertEqual(self.isolated()['bingqiku'], dict(tw.get('bingqiku_attr', (point, 1))['compose_attr']))

    def test_card_collection_and_only_current_plan_are_separate(self):
        state, tw = self.state, self.tw
        informs = []
        cards.obtain_cards(state, tw, {10011: 2, 10012: 1}, Random(1), informs)
        first, second = (item[0] for item in informs)
        collected = self.isolated()
        self.assertTrue(collected['renwuzhi'])
        self.assertNotIn('renwuzhi_wear', collected)
        for index, cid in enumerate((first, second), 1):
            self.assertEqual(cards.card_plan_save(state, tw, index, {cid: 1}, 0), 0)
        self.assertEqual(cards.card_plan_switch(state, tw, 1, school.NOW), 0)
        worn = self.isolated()
        stats = tw.get('renwuzhi_card_numeric', '1001100_0')['valid_numeric_list']
        factor = tw.get('renwuzhi_card_numeric_factor', 129)['equip_factor']
        self.assertEqual(worn['renwuzhi_wear'], {k: max(int(v * factor), 1) for k, v in stats})
        self.assertEqual(worn['renwuzhi'], collected['renwuzhi'])
        self.assertEqual(cards.card_plan_save(state, tw, 1, {}, 0), 0)
        self.assertEqual(self.isolated(), collected)

    def test_ziwei_level_is_not_zhenfa(self):
        state, tw = self.state, self.tw
        count, state['base']['gold'] = ziwei.lvup_cost(tw, 0, 3)
        self.normal.grant(state, tw.get('ziwei_upgrade_cost', 1)['level_up_item'][0], count)
        self.assertEqual(ziwei.upgrade(state, tw, 3, school.NOW)['errcode'], 0)
        self.assertTrue(self.isolated()['ziwei'])

    def test_artifact_only_rates_socketed_gems_while_worn(self):
        state, tw = self.state, self.tw
        p10_shenbing.restore(state)
        gem = tw.get('dragon_diamond_forge', 1)
        for no, n in ((3167001, 1), (gem['book_id'], 1), (gem['stone_id'], gem['stone_num'])):
            artifact.grant(state, tw, no, n)
        workshop = artifact.Workshop
        rng = Random(1)

        def act(action, *args):
            return artifact.operate(state, tw, action, args, rng=rng, now=school.NOW)

        key = act(workshop.build, 3167001, 1, 0)['ID']
        jade = act(workshop.forge_gem, gem['book_id'], gem['stone_id'])['ID']
        act(workshop.take_on_gem, key, 1, jade)
        self.assertNotIn('shenbing_score', self.isolated())
        act(workshop.equip, key)
        totals = self.isolated()
        self.assertGreater(totals['shenbing_score'], 0)
        self.assertEqual(totals['shenbing_score'], totals['shenbing'][gem['score_prop']])
        act(workshop.take_off)
        self.assertNotIn('shenbing_score', self.isolated())

    def test_memory_training_and_hole_score_are_not_book_or_zongpai(self):
        state, tw = self.state, self.tw
        skills.restore(state)
        step = tw.get('memory_wuxue_cost', '0_1_1')
        hole = tw.get('memory_wuxue_hole', '1_1_1')
        state['base']['gold'] = step['cost_gold']
        for row in (step, hole):
            self.normal.grant(state, row['cost_stuff_no'], row['cost_stuff_num'])
        wuxue.memory(state, tw, 'rpc_memory_wuxue_shengduan', (0, 1))
        wuxue.memory(state, tw, 'rpc_memory_wuxue_inlay', (1,))
        totals = self.isolated()
        self.assertTrue(totals['memory_wuxue'])
        self.assertEqual(totals['memory_slots']['SKILL_SCORE'], hole['extra_xiuwei'])

    def test_book_dunwu_paid_upgrade_and_revert_never_double_book_stats(self):
        state, tw = self.state, self.tw
        book = tw.get('secret_book', 320001)
        row = tw.get('secret_book_dunwu', '320001_1')
        self.normal.grant(state, 320001, 1)
        self.assertEqual(books.activate(state, tw, 320001), 0)
        key, = books._book_items(state[books.BOOK_ROOT])
        money = tw.get('secret_book_money', book['upgrade_money_mode'])
        stuff = tw.get('secret_book_level_stuff', book['upgrade_stuff_num_mode'])
        state['base']['gold'] = row['upgrade_money'][1]
        for idx in range(len(book['enhanced_secret_level'])):
            while (level := state[books.BOOK_ROOT][key]['level']) < book['enhanced_secret_level'][idx]:
                state['base']['gold'] += money[f'money_{level}']
                material = book['upgrade_stuff_no_40' if level >= 40 else 'upgrade_stuff_no']
                self.normal.grant(state, material, stuff[f'score_{level}'])
                self.assertEqual(books.level_up(state, tw, key), 0)
            state['base']['gold'] += book['enhanced_money'][idx]
            self.normal.grant(state, book['piece_type'], book['enhanced_piece'][idx])
            self.assertEqual(books.enhance(state, tw, key), 0)
        self.assertEqual(books.plan_save(state, tw, 1, {key: 1}), 0)
        # Owner wire uses names, storage uses numeric IDs. Verify the panel
        # still computes the same details after a real paid, confirmed roll.
        quote = wuxue.quotes.book_refine_spec(tw, 320001)
        state['base']['gold'] += quote['gold']
        self.normal.grant(state, *quote['pieces'])
        item = state[books.BOOK_ROOT][key]
        wuxue.refine(state, tw, item, confirm=False, rng=Random(1))
        self.assertFalse(wuxue.refine_bonuses(state, tw))
        wuxue.refine(state, tw, item, confirm=True)
        self.assertTrue(wuxue.refine_bonuses(state, tw))
        self.restart()
        self.baseline = state['attr'].copy()
        self.inputs = growth.formula_inputs(state, tw)
        item_routing.grant_stacks(state, tw, zip(row['upgrade_stuff_no'], row['upgrade_stuff_num']), bind=1)
        wuxue.enlighten(state, tw, state[books.BOOK_ROOT][key], revert=False)
        expected = {k: row[k] + row[k + '_equip'] for k in row['valid_attrs']}
        self.assertEqual(self.isolated()['secret_book_dunwu'], expected)
        wuxue.enlighten(state, tw, state[books.BOOK_ROOT][key], revert=True)
        self.assertNotIn('secret_book_dunwu', self.isolated())

        # A meridian request recalculates on a second draft before commit.
        # Passing the owner view here used to look up attr_name_consts['VQI'].
        env = test_jingmai.JingmaiHandlerTests()
        env.tw, env.bag = tw, jingmai.JingmaiBag.load(tw)
        env.setUp()
        with env.props.edit() as draft:
            draft.update(state)
        asyncio.run(imp_jingmai.handle(env.session, 'rpc_jm_unlock', (1, 1001)))
        env.session.reply.assert_awaited_once_with('rpc_jm_unlock', 0, [1, 1001])
        self.assertEqual(env.props.snapshot_root(books.BOOK_ROOT, View.STORE), state[books.BOOK_ROOT])
