"""TW 63.1.1.79 branch, formula and terminal school task contracts. server-only draft."""
from random import Random
import time
import unittest

from hjyy.services import b1_skills_wuxue, battle_math as math, combat, cycled_tasks as cycles
from hjyy.services import p9_guanshan as gs, story_engine
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync import daily
from tests.unit.test_school_skills_p1a import _World, _character, _cast_args


class Contracts(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_school_fifth_ring_rows_and_supported_materials(self):
        tw, now, rng = self.tw, time.time(), Random(0)
        expected = {n for n, row in tw.rows['tasks'].items() if row.get('reward_table_no') in (16107, 16108, 16109)}
        observed = set()
        for school, loop in cycles.SCHOOL_LOOPS.items():
            state = dict(base=dict(school=school, level=89))
            daily.initialize(state, tw)
            record = cycles.refresh_day(state, tw, now, rng)
            for sequence in cycles._sequences(tw, loop):
                record.update(total_cnt=4, random_result=sequence, random_list=[sequence], ring_task_no=0)
                no = cycles.fetch_task(state, tw, str(loop), now, rng)
                self.assertEqual((no,), tw.get('loop_task_sequence', sequence)['random_task_base2'])
                observed.add(no)
                row = tw.get('tasks', no)
                self.assertTrue(cycles.is_school_supply(tw, row))
                self.assertTrue(story_engine.npc_points(tw, row['receiver_space_id'], row['receiver_id']))
                self.assertIn((301890, 2, 2), tw.get('rewards', row['reward_table_no'])['fixed_stuff'])
                for level in (19, 51, 71, 91, 111, 129):
                    mats = cycles.supply_materials(tw, row, level)
                    self.assertEqual(mats, cycles.supply_materials(tw, row, level))
                    self.assertTrue(mats.keys() <= tw.rows['stuff_items'].keys())
        self.assertEqual(observed, expected)
        self.assertEqual(len(observed), 30)
        self.assertFalse(cycles.is_school_supply(tw, tw.get('tasks', 87108)))

    def test_nine_origins_use_the_same_kind_for_spear_blade_formal_and_gear(self):
        tw = self.tw
        mob = MonsterPoint.load(tw, 5, 10032, True)
        for origin in range(1, 10):
            expected = 2 if origin in (3, 4, 6, 7, 9) else 1
            self.assertEqual(math.attack_kind(tw, origin), expected)
            self.assertEqual(math.attack_kind(tw, 10, origin), expected)
            self.assertEqual(gs.destination(tw, 101006 + origin * 100, 10)['id'],
                             tw.get('equip_to_guanshan', f'10_{expected}_1_6')['cast_equip_no'])
            for school, old, no in ((origin, 0, 2001001), (origin, 0, 2001016), (10, origin, 1001001)):
                actor = _character(tw, school, 89, old_school=old).actor
                attrs = math.player_attrs(actor)
                wrong = dict(attrs)
                wrong['old_school' if old else 'm_school'] = 1 if expected == 2 else 3

                def damage(owner):
                    return math.calculate(tw, 'player', owner, mob.attrs, tw.get('skill', f'{no}_1'),
                                          tw.get('skill_dmg', f'{no}_1'),
                                          tw.get('hit_points', f'{no}_1_{no}01'),
                                          random_float=lambda: .5).amount
                self.assertGreater(damage(attrs), damage(wrong), (origin, no))

    def test_only_unchanged_60603_accepts_the_double_hit(self):
        tw = self.tw
        attacker = math.player_attrs(_character(tw, 6).actor)
        defender = MonsterPoint.load(tw, 5, 10032, True).attrs
        point = tw.get('hit_points', '606_1_60603')
        for override in (dict(damage_pct=2.01), dict(hit_point=60601), dict(skill_id=604)):
            with self.assertRaises(TableError):
                math.calculate(tw, 'player', attacker, defender, tw.get('skill', '606_1'),
                               tw.get('skill_dmg', '606_1'), dict(point, **override))

    async def test_charge_minimum_tier_maximum_and_epoch(self):
        world = _World(self.tw)
        p, = world.add(_character(self.tw, 8))
        p.b1_skill_runtime = {}
        now = time.time()
        row = self.tw.get('skill', '811_1')
        b1_skills_wuxue.xuli(p, self.tw, 'xuli_skill_first_use', 811, now)
        self.assertEqual(await p.combat.begin(world, p, _cast_args(811), now + .9), 'invalid_charge')
        for elapsed, multiplier in ((1, 1), (1.99, 1), (2, 2), (3, 2)):
            self.assertEqual(combat._charge_ratio(p, row, now + elapsed, 1), multiplier)
        b1_skills_wuxue.xuli(p, self.tw, 'xuli_skill_interrupt', 811, now + 1)
        self.assertEqual(await p.combat.begin(world, p, _cast_args(811), now + 2), 'invalid_charge')
        b1_skills_wuxue.xuli(p, self.tw, 'xuli_skill_first_use', 811, now + 3)
        p.view.epoch += 1
        self.assertEqual(await p.combat.begin(world, p, _cast_args(811), now + 5), 'invalid_charge')

    async def test_failed_combo_expires_and_never_opens_standalone(self):
        world = _World(self.tw)
        p, = world.add(_character(self.tw, 5))
        now = time.time()
        self.assertEqual(await p.combat.begin(world, p, _cast_args(5203), now), 'unavailable_skill')
        self.assertIsNone(await p.combat.begin(world, p, _cast_args(5201), now))
        self.assertEqual(await p.combat.begin(world, p, _cast_args(5203, 2), p.combat.cast.expiry),
                         'unavailable_skill')
