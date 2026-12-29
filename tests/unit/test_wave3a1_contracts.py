"""TW 63.1.1.79 table joins and boundaries. server-only draft."""
import unittest

from hjyy.services import bandit_boss, battle_math, monsters, piaomiaolu as pm, world_boss
from hjyy.services.tw_data import TwData
from hjyy.sync.piaomiaolu import defaults


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_template_attacks_are_bound_to_their_own_hit_points(self):
        # monster/skills.py:64..70, monsters.skill_list/ai_SM, skill and hit_points.
        for number, fsm, skill_id in (
                (81052, '2022_shijie_boss_fsm', 311544),
                (81073, 'dmj_chuxingren_zs_chuanran_fsm', 308401),
                (81079, 'dmj_boss_huangcuo_danren_fsm', 309501),
                (70375, 'danren_zhaitianzhi_fsm', 308301),
                (70376, 'danren_chuxingren_fsm', 308401),
                (70377, 'danren_taonianyuan_fsm', 308501)):
            with self.subTest(number=number):
                template = self.tw.get('monsters', number)
                proto = self.tw.get('proto_monsters', template['prototype_id'])
                self.assertFalse(proto.get('posi_skill'))
                self.assertEqual(template['ai_SM'], fsm)
                self.assertIn(skill_id, template['skill_list'])
                skill, point, reach, delay = monsters._attack(self.tw, proto, template)
                self.assertEqual((skill['id'], point['skill_id']), (skill_id, skill_id))
                self.assertGreater(min(reach, delay, point['damage_pct']), 0)

    def test_modes_are_identifiers_not_factors(self):
        team = self.tw.get('trial_level', 1)
        self.assertEqual(tuple(team[k] for k in ('boss_rate', 'minion_rate', 'summon_rate')),
                         (51001, 52001, 53001))
        self.assertEqual(self.tw.get('dmj_single_level', 1)['gameplay_rate'], (53568,))
        self.assertEqual(self.tw.get('world_boss', 5)['rate_mode'], 3)
        for number in (81073, 81079, 70375, 70376, 70377):
            row = self.tw.get('monsters', number)
            self.assertEqual(world_boss.base_health(self.tw, number),
                             battle_math.monster_attrs(self.tw, row)['HP_MAX'])

    def test_unfinished_legacy_snapshot_keeps_only_actual_damage(self):
        boss = world_boss.WorldBoss(self.tw)
        boss._roll()
        previous = int(self.tw.get('monsters', boss.boss_no)['HP_MAX'])
        boss.dealers = {boss.boss_id: world_boss.Dealer('少俠', 100)}
        boss.hp = previous - 100
        for _ in range(2):
            boss._roll()
            self.assertEqual(boss.hp, boss.hp_max - 100)

    def test_chapter_gates_first_and_repeat_rewards(self):
        rules = pm.load_rules(self.tw)
        self.assertEqual(rules.boss_levels, {1: 50, 2: 70, 3: 90, 4: 100, 5: 150})
        self.assertEqual((rules.rewarded_per_day, rules.runs_per_week), (2, 5))
        now = 1_800_000_000
        for no, chapter in rules.chapters.items():
            gate = max(rules.open_level, rules.boss_levels[no])
            row = self.tw.get('piaomiaolu_boss', no)
            self.assertEqual(sum(chapter.fragments), sum(chapter.chips))
            root = dict(defaults(), boss_idx=no, max_ins_avail=no * 100)
            idx = no * 100
            self.assertEqual(pm.accept_error(rules, root, gate - 1, idx, now), pm.ERR_TASK_LEVEL_LIMIT)
            self.assertEqual(pm.accept_error(rules, root, gate, idx, now), pm.ERR_OK)
            self.assertEqual(pm.accept_error(rules, root, gate, idx + 1, now), pm.ERR_INS_UNABLE)
            self.assertEqual(pm.sweep_error(rules, root, 108, now), pm.ERR_NOT_FINISH_ALL)
            state = dict(base=dict(level=108), piaomiaolu=root)
            for j, number in enumerate(row['stage_list']):
                self.assertEqual(pm.owed(rules, state, number, idx + j, now),
                                 (row['first_award'][j], row['liaoliaojibi_list'][j]))
                root['ins_finish_before'][idx + j] = now
                self.assertEqual(pm.owed(rules, state, number, idx + j, now),
                                 (row['daily_award'][j], 0))
                self.assertTrue(pm.roll(self.tw, row['daily_award'][j], 108))
            self.assertEqual(pm.accept_error(rules, root, 109, idx, now), pm.ERR_LEVEL_LIMIT)
            self.assertEqual(pm.owed(rules, state, row['boss_instance_no'], 0, now),
                             (self.tw.get('tasks', row['boss_instance_no'])['reward_table_no'], 0))
        root = dict(defaults(), boss_idx=5, max_ins_avail=405, all_boss_finished=True)
        self.assertEqual(pm.accept_error(rules, root, 129, 500, now), pm.ERR_TASK_LEVEL_LIMIT)
        self.assertEqual(pm.challenge_error(rules, root, 129), pm.ERR_BOSS_OVER)
        self.assertEqual(pm.sweep_error(rules, root, 108, now), pm.ERR_OK)
        self.assertEqual(pm.sweep_error(rules, root, 109, now), pm.ERR_SHAO_DANG_LEVEL)

    def test_stale_junior_cannot_read_senior_ranking(self):
        manager = bandit_boss.BanditBoss(self.tw)
        manager._start(bandit_boss.SENIOR_ALREADY, 'bandit_boss_senior',
                       'max_life_time_senior', manager.clock())
        boss, = manager.bosses.values()
        self.assertEqual((boss.space_no, boss.no), (28, 28125))
        manager.record_damage(boss.no, b'player', '少俠', 1, (b'guild', '同門'))
        self.assertTrue(manager.damage_rank(28125))
        self.assertFalse(manager.damage_rank(28122))
