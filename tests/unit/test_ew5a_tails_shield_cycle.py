"""TW 63.1.1.79. Server-only draft, locked rows and isolated characters."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import (attribute_panel, b1_bag_daily as plans, battle_effects as buffs,
                           battle_hits, chapter, combat, cycled_tasks, dungeon_flow, equipment,
                           p11_battlefield as field, piaomiaolu_instance as solo)
from hjyy.services.battle_math import Hit
from hjyy.services.story_engine import locked_catalog
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from tests.unit import test_piaomiaolu_p4d as instances, test_wave6d_growth_stats as growth


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = locked_catalog()
        cls.scene = next(iter(cls.tw.rows['arena_battle'].values()))['battle_space_no']

    def test_reject_stale_plan_and_accept_default_zero_index(self):
        state = dict(base=dict(used_potential_plan=0), numerical_plan={2: dict(potential_no=1)})
        with self.assertRaises(plans.Refused) as caught:
            plans.plan(state, self.tw, 'numerical_plan_apply_one', (2,), 0)
        self.assertEqual(caught.exception.code, 181219)
        self.assertNotIn('current_plan_no', state['numerical_plan'])
        state['numerical_plan'][2]['potential_no'] = 0
        self.assertEqual(plans.plan(state, self.tw, 'numerical_plan_apply_one', (2,), 0), {})
        self.assertEqual(state['numerical_plan']['current_plan_no'], 2)
        self.assertEqual(state['base']['used_potential_plan'], 0)

    def test_tracking_uses_school_index_and_preserves_existing_story_selection(self):
        for school, number in cycled_tasks.school_loops(self.tw).items():
            tid = str(number)
            sequence = cycled_tasks._sequences(self.tw, number)[0]
            first = self.tw.get('loop_task_sequence', sequence)['random_task_base'][0]
            self.assertIn(school, self.tw.get('tasks', first)['school_no'])
            for has_main in (False, True):
                tasks = {}
                main = chapter._start(tasks, chapter.START) if has_main else None
                state = {chapter.TASKS: tasks, cycled_tasks.CYCLED: {
                    tid: dict(ring_task_no=first, total_cnt=0)}}
                chapter.start_cycle(state, tid, first)
                self.assertEqual(tasks[chapter.CURRENT], main or tid)
        for row in self.tw.rows['force_richang_task'].values():
            self.assertFalse(cycled_tasks.school_instance(str(row['task']), {'cycle_number': 1}))

    def test_all_buff_amount_sources_are_recognised_once(self):
        rows = self.tw.rows['buffs']
        self.assertEqual(len(rows), 22273)
        gem = self.tw.get('stuff_items', 303289)
        stat = 'STEADY_' + self.tw.get('attr_name_consts', gem['gem_prop'])['prop_name_en']
        maximum = self.tw.get('avatar_attrs', '3_19_0')['HP_MAX']
        hp = self.tw.get('avatar_attrs', '3_1_0')['HP_MAX']
        attrs = {'HP': hp, 'HP_MAX': maximum, stat: gem['num_prop']}
        sources = dict(hp_shield=1, hp_per_shield=maximum, self_hp_per_shield=maximum,
                       lost_hp_per_shield=maximum - hp, atk_per_shield=attrs[stat], GP_shield=1)
        found = []
        for key, row in rows.items():
            if not any('shield' in k.lower() for k in row):
                continue
            no = row['No']
            effects = {no: buffs.Effect(row, 0., self.scene, 0., 1)}
            terms = row.keys() & sources.keys()
            self.assertEqual(buffs.pending_shields(effects, {}, {}), bool(terms), key)
            shields, gp = {}, {}
            buffs.init_shields(effects, attrs, shields, gp)
            if not terms:
                self.assertFalse(shields or gp, key)
                continue
            term, = terms
            if term == 'atk_per_shield':
                self.assertEqual(row['atk_per_shield_name'], stat)
            value = row[term][0] if term == 'lost_hp_per_shield' else row[term]
            self.assertEqual((gp if term == 'GP_shield' else shields)[no], sources[term] * value, key)
            self.assertFalse(buffs.pending_shields(effects, shields, gp), key)
            found.append(term)
        self.assertEqual(set(found), sources.keys())
        self.assertEqual(len(found), 481)

    def test_named_stat_uses_unmodified_equipment_only_on_activation(self):
        state = growth.character(self.tw, level=80, school=4)
        key = equipment.grant(state, self.tw, 109471)
        equipment.move(state, self.tw, key, remove=False)
        state['attr']['DMG_DC_FIRST'] = 1
        state[equipment.WORN][key]['diamond_info'] = {2: 303289}
        equipment.validate(state, self.tw)
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        app = SimpleNamespace(world=SimpleNamespace(tw=self.tw), config=growth.PURE)
        player = SimpleNamespace(actor=SimpleNamespace(properties=props, body=SimpleNamespace(level=80, school=4)),
                                 session=SimpleNamespace(app=app))
        effects, pools = {}, {}
        row = self.tw.get('buffs', '112368_1')
        buffs.apply(effects, self.tw, row['No'], 0., self.scene, battle=True)
        with patch.object(attribute_panel, '_values', wraps=attribute_panel._values) as query:
            attrs = combat._shield_attrs(player, effects, pools)
            buffs.init_shields(effects, attrs, pools, {})
            self.assertEqual(pools[row['No']], self.tw.get('stuff_items', 303289)['num_prop'] * row['atk_per_shield'])
            combat._shield_attrs(player, effects, pools)
            query.assert_called_once()

    def test_missing_life_is_sampled_once_at_cast_including_full_hp(self):
        no = 3037
        row = self.tw.get('buffs', f'{no}_1')
        self.assertIn(no, self.tw.get('skill', '322_1')['skill_begin_buff'])
        attrs = self.tw.get('avatar_attrs', '3_19_0')
        maximum = attrs['HP_MAX']
        effects, pools = {}, {}
        buffs.apply(effects, self.tw, no, 0., self.scene)
        buffs.init_shields(effects, dict(HP=maximum, HP_MAX=maximum), pools, {})
        for hp in (maximum, maximum // 2):
            hit = Hit(maximum // 4, False, False, False)
            impact = battle_hits.resolve_health(self.tw, hit, hp, maximum, effects, 0., self.scene, shields=pools)
            self.assertEqual(impact.hp, hp - hit.amount)
            self.assertFalse(buffs.pending_shields(effects, pools, {}))
        self.assertFalse(buffs.active(effects, row['rm_param'], self.scene, battle=True))
        buffs.init_shields({}, attrs, pools, {})
        self.assertFalse(pools)
        member = field.Member(b'', b'', None, {}, 1, (), attrs, 0, 0, b'', maximum // 2)
        field._set_effects(member, effects)
        amount = (maximum - member.hp) * row['lost_hp_per_shield'][0]
        self.assertEqual(member.suit_shields[no], amount)
        left, broken = buffs.absorb_damage(effects, member.suit_shields, 1, self.tw, 0., self.scene)
        self.assertEqual((left, broken), (0, []))
        field._set_effects(member, effects)
        self.assertEqual(member.suit_shields[no], amount - 1)

    def test_real_dialog_serial_drives_delayed_over_once(self):
        events, points = solo._script(self.tw, 7112)
        script = solo.SoloEvents(7112, events, points)
        run = SimpleNamespace(finished_at=None)
        dialog, = [n for n, row in events.items() if row['No'] == dungeon_flow.DIALOG and row.get('next_event')]
        row = events[dialog]
        self.assertTrue(row['dialog_id'])
        over, = row['next_event']
        delay, = row['next_event_delay']
        script._schedule(dialog, 0.)
        script.run_due(None, run, 0.)
        self.assertIsNone(run.finished_at)
        self.assertIn((f'space_events_{dialog}', dialog), script.outbox)
        script.run_due(None, run, delay)
        script.run_due(None, run, delay)
        self.assertEqual(run.finished_at, delay)
        self.assertEqual(script.fired_order, [dialog, over])
        self.assertEqual(script.outbox.count((f'space_events_{over}', over)), 1)


class ReturnSafety(instances.Case):
    async def asyncSetUp(self):
        self.enterContext(patch.object(instances, 'TW', locked_catalog(), create=True))
        await super().asyncSetUp()

    async def test_rejected_settlement_retries_before_departure_and_only_pays_once(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        run = await self.enter(player, 7103)
        self.world.refuse_commits = True
        await self.finish(run)
        self.assertTrue(run.blocked)
        self.assertFalse(run.settled)
        self.assertEqual(run.script.gaps, [('spaces.s7103.event.10', 'missing_event')])
        self.assertNotIn(10, run.script.fired)
        self.assertEqual(self.read(player)['fragment'], 0)
        self.world.refuse_commits = False
        await self.tick(solo.RETRY_DELAY)
        self.assertTrue(run.settled)
        player.pending = True
        await self.tick()
        self.assertIs(self.manager.instance_for_player(player), run)
        player.pending = False
        with patch.object(self.world.visits, 'story_transfer', side_effect=ConnectionError):
            await self.tick()
        self.assertIs(self.manager.instance_for_player(player), run)
        await self.tick()
        await self.tick()
        self.assertFalse(self.manager.runs)
        self.assertEqual(self.read(player)['fragment'], 1)
        self.assertEqual(self.world.visits.log.count((run.home[0], 'piaomiaolu_complete')), 1)
