"""Use the real typed TW groups. All installation and failure tests use private copies."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from hjyy.services import tw_export
from hjyy.services.tables import TableError
from scripts import prepare_tw_supplements as tool


SOURCES = {p.name: p for p in tw_export.SUPPLEMENTS}
MANIFEST = 'exported_tables_manifest.json'


def copy_export(stage, tables):
    source = SOURCES[stage.name]
    shutil.copyfile(source / MANIFEST, stage / MANIFEST)
    (stage / 'tables').mkdir()
    for name in tables:
        relative = f'tables/{name}.json'
        shutil.copyfile(source / relative, stage / relative)


class SupplementTests(unittest.TestCase):
    def test_old_generations_are_not_retained_by_quest_and_hit_indices(self):
        import gc
        import weakref
        from hjyy.services import battle_hits, story_engine, tasks
        from hjyy.services.tw_data import TwData

        first = TwData.load()
        second = TwData.load()
        self.assertIs(first.rows['tasks'], second.rows['tasks'])
        self.assertIs(tasks.index(first), tasks.index(first))
        self.assertIsNot(tasks.index(first), tasks.index(second))
        self.assertIsNot(battle_hits._hit_points(first), battle_hits._hit_points(second))
        self.assertEqual(story_engine._cached(first, 'test', 1, lambda: 1), 1)
        self.assertEqual(story_engine._cached(second, 'test', 1, lambda: 2), 2)
        previous = weakref.ref(first)
        del first
        gc.collect()
        self.assertIsNone(previous())

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.targets = tuple(self.root / name for name in SOURCES)
        self.lock = tw_export.supplement_lock()

    def copy(self, index):
        folder = self.targets[index]
        folder.mkdir()
        copy_export(folder, self.lock[folder.name])
        return folder

    def test_checked_sources_and_rows_match_the_user_export(self):
        with patch.object(tool, '_export') as exporter:
            result = tool.prepare(check=True)
        exporter.assert_not_called()
        self.assertEqual(result, dict(build='63.1.1.79', groups=134, tables=2544, unique_tables=2639,
                                      rows=726539, bytes=188386996, rebuilt=[], installed=[]))
        self.assertEqual(self.lock, tool._sources())
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS)
        self.assertEqual(len(rows), 73 + 2544)
        for group in self.lock.values():
            for name, info in group.items():
                self.assertEqual(rows.entries[name].source_ref, info['source_ref'])
                self.assertEqual(len(rows[name]), info['row_count'])

    def test_ew4a_look_plan_sources(self):
        folder = tw_export.EW4A_LOOK_PLAN
        rows = tw_export.ExportRows(extra=folder)
        expected = {'player_face_data': 154, 'player_hair_data': 102,
                    'hair_color': 111, 'numerical_plan_switch': 1}
        self.assertEqual(self.lock[folder.name].keys(), expected.keys())
        for name, count in expected.items():
            entry = rows.entries[name]
            self.assertEqual((entry.source, entry.key_type, len(rows[name])), ('bin_table', 'int', count))

    def test_secret_book_and_jingmai_sources_in_full_catalog(self):
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS, m2=True)
        self.assertEqual(len(rows), 2639)
        for folder in (tw_export.SECRET_BOOK, tw_export.JINGMAI):
            for name in self.lock[folder.name]:
                self.assertEqual(rows.entries[name].source, 'bin_table')
        for name in ('jingmai_data', 'jingmai_graph'):
            self.assertEqual(rows.entries[name].path.parent.parent, tw_export.M2DE)
        entry = rows.entries['secret_book_exp']
        self.assertEqual(entry.path.parent.parent, tw_export.SECRET_BOOK_EXP)
        self.assertEqual(entry.source, 'pyc_static:columns_index_table')
        self.assertEqual((entry.key_type, entry.rows, entry.col_count), ('int', 5, 50))
        self.assertEqual(rows['secret_book_exp'][1]['exp_1'], 1000)
        self.assertEqual(rows['jingmai_lvup_effect']['10001_0_1']['xuewei_id'], 10001)

    def test_story_binary_groups_and_debate_branch(self):
        debate, spaces = tw_export.STORY_DEBATE, tw_export.STORY_SPACES
        npcs = (8, 10, 12, 17, 21, 30, 37, 43, 46, 47, 2731, 6000, 6001, 15110, 15111,
                15200, 15201, 15204, 15205, 15206, 15208, 15209, 15210, 15211, 15212,
                15219, 15228, 19286, 19287, 19291, 19326, 19368, 19369, 19370, 21059,
                22004, 22005, 22006, 22007, 22010, 22011, 80227)
        expected = {f'spaces.s{scene}.npc' for scene in npcs}
        expected.update(f'spaces.s{scene}.trap' for scene in (5, 15200, 15204))
        self.assertEqual(set(self.lock[spaces.name]), expected)
        self.assertEqual(set(self.lock[debate.name]), {'debate', 'debate_idx'})
        rows = tw_export.ExportRows(extra=(debate, spaces))
        for folder in (debate, spaces):
            self.assertNotIn(folder, tw_export.SCRIPT_KEYS)
            for name in self.lock[folder.name]:
                entry = rows.entries[name]
                self.assertEqual(entry.source, 'bin_table')
                self.assertEqual(entry.key_type, 'str' if name == 'debate_idx' else 'int')
        self.assertEqual((len(rows['debate']), len(rows['debate_idx'])), (2935, 2931))
        branch = rows['debate'][rows['debate_idx']['2733_1']['debate_idx']]
        self.assertEqual((branch['ques_argue_no'], branch['ques_each_no']), (2733, 1))
        self.assertEqual((branch['param_1'], branch['param_2']), (('2734',), ('2735',)))
        self.assertEqual(rows['spaces.s80227.npc'][1]['npc_no'], 90055)
        self.assertEqual(rows['spaces.s15204.trap'][1]['radius'], 3.0)

    def test_equip_growth_mail_and_dungeon_binary_groups(self):
        scenes = (2040, 2041, 2050)
        expected = {
            tw_export.EQUIP_GROWTH: {
                'inherit_cost', 'equip_compose', 'equip_stage', 'equip_upgrade_target_nos',
                'equip_suits', 'equip_suits_addition', 'equip_teji_config',
            },
            tw_export.MAIL: {'sys_emails', 'fuben_emails', 'tran_emails'},
            tw_export.DUNGEON_69: {
                'instance_guide', 'fuben_rewards', 'fuben_confirm_data', 'fuben_id_to_team_task',
                'fuben_reward_mode', 'instance_rescue',
            } | {f'spaces.s{scene}.{kind}' for scene in scenes for kind in ('monster', 'npc', 'trap')},
        }
        rows = tw_export.ExportRows(extra=tuple(expected))
        for folder, names in expected.items():
            self.assertNotIn(folder, tw_export.SCRIPT_KEYS)
            self.assertEqual(set(self.lock[folder.name]), names)
            for name in names:
                with self.subTest(table=name):
                    entry = rows.entries[name]
                    self.assertEqual((entry.source, entry.key_type), ('bin_table', 'int'))
                    self.assertTrue(all(type(key) is int for key in rows[name]))
        self.assertEqual(rows['equip_teji_config'][1]['equip_skills_unlock_price'], (100000, 300000))
        self.assertEqual(rows['fuben_emails'][1]['category'], 3)
        for scene in scenes:
            self.assertEqual(rows['fuben_id_to_team_task'][scene]['fuben_id'], scene)
            self.assertEqual(len(rows['instance_guide'][scene]['all_boss_id']),
                             len(rows['fuben_rewards'][scene]['boss_no']))

    def test_p3_binary_groups_and_key_types(self):
        expected = {
            tw_export.P3_BOSS: {
                'boss_skill_tips_info', 'boss_stage_change_tips_info',
                'spaces.s2040.bossArea', 'spaces.s2041.bossArea', 'spaces.s2050.bossArea',
            },
            tw_export.P3_STORY_WORLD: (
                {f'spaces.s{s}.npc' for s in (4902, 4903, 12235, 12236, 15207, 15213, 15214,
                                              15215, 15216, 15218, 21000, 21001, 21037)}
                | {f'spaces.s{s}.trap' for s in (7, 11, 17, 21, 24, 28, 47, 4902, 4903, 19287, 19369, 19370)}
                | {f'spaces.s{s}.monster' for s in (7, 11, 17, 21, 28, 4902, 4903, 19287, 19369, 19370)}
                | {f'spaces.s{s}.reservation' for s in (7, 11, 21, 28, 31, 47, 19287, 19369, 19370)}
            ),
            tw_export.P3_EQUIP_OPS: {'equip_repair', 'stuff_batch_decompose_config'},
            tw_export.P3_TITLE: {'title', 'title_class', 'title_class_second', 'title_change_school'},
        }
        rows = tw_export.ExportRows(extra=tuple(expected))
        for folder, names in expected.items():
            self.assertNotIn(folder, tw_export.SCRIPT_KEYS)
            self.assertEqual(set(self.lock[folder.name]), names)
            for name in names:
                with self.subTest(table=name):
                    entry = rows.entries[name]
                    expected_key = 'str' if name in ('title', 'title_change_school') else 'int'
                    self.assertEqual((entry.source, entry.key_type), ('bin_table', expected_key))
        self.assertEqual(rows['equip_repair'][1]['durability_need_special'], 50)
        self.assertIn(18017, rows['boss_stage_change_tips_info'])
        self.assertEqual(len(rows['title']), 2224)

    def test_p4_force_selection_and_school_refresh(self):
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS, m2=True)
        self.assertEqual(rows['force_const_config'][1]['force_guild_difference_value'], 6)
        self.assertEqual(sorted(k for k, row in rows['forces_info'].items()
                                if row.get('guild_choose_pos') == 1),
                         [4, 5, 6, 7, *range(13, 21)])
        for school in range(1, 11):
            item, count = rows['school_play_stuff'][school]['school_item']
            self.assertIn(item, rows['stuff_items'])
            self.assertGreater(count, 0)

    def test_p4_opening_and_ranking_keys(self):
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS, m2=True)
        for no, level in ((3, 10), (15, 61), (24, 19), (588, 10)):
            self.assertEqual(rows['play_index'][no]['require_level'], level)
        for no, level in ((3, 10), (25, 46), (32, 45), (52, 27), (146, 64)):
            self.assertEqual(rows['gameplay_opening_rule'][no]['level'], level)
        board = rows['rank_data'][7]
        self.assertEqual((board['real_tag'], board['num']), ('xiuwei', 100))
        for key in board['real_sub_tag']:
            self.assertEqual(rows['rank_name_to_config'][key]['rank_no'], 7)
        self.assertEqual(rows['lunjian_map'][1]['max_level'], 69)
        self.assertEqual(rows['lunjian'][1]['init_score'], 1000)
        self.assertEqual(rows['guild_skill_cost'][1]['banggong'], 200)
        self.assertEqual(rows['guild_skill_data'][20]['skill_tb_spend'], 7)

    def test_p4_daily_rewards_and_zongmen_task_references(self):
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS, m2=True)
        self.assertEqual(rows.entries['bind_items'].source, 'pyc_static:tagged')
        dates = rows['signin_reward']
        self.assertEqual(len(dates), 366)
        for key, reward in dates.items():
            self.assertEqual(key, reward['month'] * 100 + reward['day'])
            item = reward['reward_no']
            binding = rows['bind_items'].get(item)
            self.assertIn(binding['related_real_stuff_id'] if binding else item, rows['stuff_items'])
        for row in rows['signin_week'].values():
            self.assertIn(row['props_id'], rows['rewards'])
        self.assertEqual([r['level_min'] for r in rows['day_play_reward'].values()],
                         [20, 40, 60, 80, 100])
        for row in rows['day_play_reward'].values():
            for reward in row['props_id']:
                self.assertIn(reward, rows['rewards'])
        phases = rows['zongmen_task_no_to_phase']
        self.assertEqual(len(phases), 133)
        for phase, row in rows['zongmen_tasks_phase'].items():
            self.assertIn(row['finish_reward'], rows['rewards'])
            for task in row['link_task_no']:
                self.assertEqual(phases[task]['phase'], phase)
                self.assertEqual(rows['tasks'][task]['task_type'], 8)

    def test_p4_piaomiaolu_stages_follow_entrance_npc(self):
        rows = tw_export.ExportRows(extra=tw_export.SUPPLEMENTS, m2=True)
        chapter = rows['piaomiaolu_boss'][1]
        tasks = (*chapter['stage_list'], chapter['boss_instance_no'])
        self.assertEqual(tasks, (9008, 9006, 9001, 9002))
        for task, expected in zip(tasks, (7103, 7102, 7002, 7001), strict=True):
            npc = rows['tasks'][task]['task_entrance_npc_no']
            scene = rows['npcs'][npc]['instance_id']
            self.assertEqual(scene, expected)
            self.assertEqual(rows['scene_info'][scene]['is_team_needed'], 0)
            for kind in ('event', 'quest', 'monster', 'navipoint'):
                self.assertTrue(rows[f'spaces.s{scene}.{kind}'])
            for mob in rows[f'spaces.s{scene}.monster'].values():
                self.assertIn(mob['monster_no'], rows['monsters'])
        self.assertEqual(rows['spaces.s7001.monster'][1]['monster_no'], 8006)

    def test_p6_binary_groups_and_key_types(self):
        rows = tw_export.ExportRows(extra=(
            tw_export.P6_MALL, tw_export.P6_TRADE_AUCTION,
            tw_export.P6_WELFARE_GROW, tw_export.P6_ZONGMEN,
            tw_export.P6_WELFARE_CLAIMS, tw_export.P6_DISCIPLE,
        ))
        for folder in (tw_export.P6_MALL, tw_export.P6_TRADE_AUCTION, tw_export.P6_WELFARE_GROW,
                       tw_export.P6_WELFARE_CLAIMS):
            self.assertIn(folder, tw_export.INT_KEY_GROUPS)
            for name in self.lock[folder.name]:
                entry = rows.entries[name]
                self.assertEqual((entry.source, entry.key_type), ('bin_table', 'int'))
        self.assertNotIn(tw_export.P6_ZONGMEN, tw_export.INT_KEY_GROUPS)
        self.assertEqual(len(rows['mall_items_normal']), 154)
        self.assertEqual(len(rows['peddler_items']), 4093)
        self.assertEqual(len(rows['market_items']), 1559)
        self.assertEqual(len(rows['level_gift_conf']), 13)
        self.assertEqual(len(rows['beginner_treasury_task']), 47)
        self.assertEqual(len(rows['disciples']), 6803)
        self.assertEqual(rows.entries['disciple_transfer_rule'].key_type, 'str')
        self.assertEqual(len(rows['disciple_attrs']), 101)
        self.assertEqual(len(rows['guider_activity_task_data']), 62)
        self.assertEqual(rows['welfare_newperson_help_config'][1]['behind_days'], 7)

    def test_p9_to_p11_sources_and_key_types(self):
        from collections import Counter
        t = tw_export
        expected = {
            t.P9_EQUIP_DEEP: dict(int=23, str=4), t.P9_ZONGPAI_CAP: dict(int=11),
            t.P9_ZONGPAI_PYC: dict(tuple=13), t.P9_GUANSHAN: dict(str=3),
            t.P9_STORY_129: dict(int=110), t.P10_SHENBING: dict(int=29, str=5),
            t.P10_DUNGEONS_129: dict(int=134), t.P11_DMJ_PVE: dict(int=152),
            t.P11_DMJ_PYC: dict(int=1, tuple=1), t.P11_PVP_GUILD: dict(int=46),
        }
        for folder, counts in expected.items():
            with self.subTest(group=folder.name):
                group = self.lock[folder.name]
                source = 'pyc_static:tagged' if 'tuple' in counts else 'bin_table'
                self.assertEqual({r.get('source', 'bin_table') for r in group.values()}, {source})
                self.assertEqual(Counter(r['key_type'] for r in group.values()), counts)
                self.assertEqual(folder in t.INT_KEY_GROUPS, set(counts) == {'int'})
                self.assertTrue(all(r['row_count'] > 0 for r in group.values()))
        self.assertEqual({n: r['key_type'] for n, r in self.lock[t.P11_DMJ_PYC.name].items()},
                         {'dmj_singel_param': 'int', 'dmj_single_ps_train': 'tuple'})

    def test_new_binary_groups_reject_string_keys_and_script_sources(self):
        path = self.root / tw_export.SUPPLEMENT_LOCK.name
        doc = json.loads(tw_export.SUPPLEMENT_LOCK.read_bytes())
        for folder in (tw_export.EQUIP_GROWTH, tw_export.MAIL, tw_export.DUNGEON_69,
                       tw_export.P3_BOSS, tw_export.P3_STORY_WORLD, tw_export.P3_EQUIP_OPS,
                       tw_export.P4_DAILY, tw_export.P4_PIAOMIAOLU, tw_export.P4_LUNJIAN,
                       tw_export.P6_MALL, tw_export.P6_TRADE_AUCTION, tw_export.P6_WELFARE_GROW,
                       tw_export.P6_WELFARE_CLAIMS, tw_export.MONEY_EXCHANGE,
                       tw_export.P8_MINGGE, tw_export.P8_ACHIEVE_BOOK,
                       tw_export.DUNGEON_FLOW, tw_export.R3_MISC, tw_export.P9_ZONGPAI_CAP,
                       tw_export.P9_STORY_129, tw_export.P10_DUNGEONS_129,
                       tw_export.P11_DMJ_PVE, tw_export.P11_PVP_GUILD,
                       tw_export.P9_CORE_DEPENDENCIES, tw_export.P11_LOCAL_PLAY,
                       tw_export.P9_WORLD_TRIGGERS, tw_export.P9_ADVENTURE_ENTRANCES,
                       tw_export.P10_SHENBING_CORE, tw_export.P10_P11_ENTRANCES):
            item = next(iter(doc['groups'][folder.name].values()))
            for field, value in (('key_type', 'str'), ('source', 'pyc_static:tagged')):
                with self.subTest(group=folder.name, field=field), patch.dict(item, {field: value}):
                    path.write_text(json.dumps(doc))
                    with patch.object(tw_export, 'SUPPLEMENT_LOCK', path):
                        with self.assertRaisesRegex(TableError, 'invalid_lock'):
                            tw_export.supplement_lock()

    def test_extra_core_sources_include_two_mixed_fair_tables_only(self):
        from collections import Counter
        t = tw_export
        rows = t.ExportRows(extra=t.SUPPLEMENTS, m2=True)
        self.assertEqual(len(rows['world_common_trigger_info']), 887)
        self.assertEqual(rows['longshouyu_npc_shop_misc'][1]['open_level'], 109)
        self.assertEqual(set(rows['longshouyu_npc_shop']), {1, 2})
        # artifact_daily_shop_item:114,134 and net/entities/common_play:28.
        self.assertEqual({(r['kind'], r['get_num']) for r in rows['longshouyu_npc_shop_item'].values()},
                         {(slot, 1) for slot in range(1, 9)})
        self.assertEqual(rows['common_plays'][25]['sheet_name'], '逐鹿雁门关')
        for skill, pair in rows['longshouyu_skill_change'].items():
            self.assertEqual(rows['longshouyu_skill_change'][pair['id_B']]['id_B'], skill)
        for row in rows['longshouyu_skill_decompos'].values():
            self.assertEqual(row['use_item'], rows['school_change_dragon_diamond_cost'][1]['skill_item'])
            self.assertIn(row['get_item'][1], rows['stuff_items'])
        for scene, task in ((12, 14727), (30, 41119)):
            zone = rows[f'spaces.s{scene}.trap'][1]
            self.assertEqual((zone['type'], zone['news_no']), (2, task))
            self.assertIn(task, rows['tasks'])
        self.assertEqual(len(rows['spaces.s7.region']), 35)
        # imp_area_tip:10/14 sends region_id unchanged. Juyongguan 25 has
        # no placement: process 1198 is explicitly disabled, not tag 25.
        missing = []
        for number, trigger in rows['world_common_trigger_info'].items():
            for field in ('scene_range_in', 'scene_range_out'):
                for scene, region in trigger.get(field, ()):
                    areas = rows[f'spaces.s{scene}.region']
                    if region not in areas:
                        missing.append((number, scene, region))
                    else:
                        self.assertEqual(areas[region]['region_id'], region)
        self.assertEqual(missing, [(627, 47, 25)])
        self.assertEqual([(n, row.get('probability')) for n, row in
                          rows['world_common_process_info'].items() if row.get('trigger') == 627],
                         [(1198, 0.)])
        extra = rows['npc_extra_email'][38]
        self.assertEqual(len(extra['need_like_value']), len(extra['npc_email_id']))
        self.assertTrue(set(extra['npc_email_id']) <= rows['npc_emails'].keys())
        self.assertEqual(len(rows['shopping_cart_sales']), 11)
        self.assertEqual(len(rows['spaces.s11000.monster']), 38)
        self.assertEqual(len(rows['components']), 4225)
        self.assertEqual(rows['guild_force_battle_interact']['78_1']['baozang_point'], 1)
        rewards = rows['guild_force_battle_rewards'][1]
        for n in (*rewards['winner_treasure'], *rewards['loser_treasure']):
            self.assertGreater(rows['baoku_data'][rewards[f'treasure_{n}']]['per_max'], 0)
        for size, config in rows['guild_force_battle_secret_treasure'].items():
            if size:
                for n in range(1, rows['guild_force_battle_base'][1]['baozang_upper_limit'] + 1):
                    for item, amount in config.get(f'treasure_{n}', ()):
                        self.assertIn(item, rows['baoku_data'])
                        self.assertGreater(amount, 0)
                    self.assertIn(config[f'treasure_{n}_mail'], rows['npc_emails'])
        self.assertEqual(set(rows['dummy_stat_spaces'][1]['spaces']), set(range(810, 820)))
        for name in ('fair_lunjian_equip', 'fair_lunjian_diamond'):
            self.assertEqual(rows.entries[name].key_type, ('int', 'tuple'))
            self.assertEqual(Counter(type(k) for k in rows[name]), {int: 9, tuple: 9})
        path = self.root / t.SUPPLEMENT_LOCK.name
        doc = json.loads(t.SUPPLEMENT_LOCK.read_bytes())
        for name, key in (('fair_lunjian_equip', 'int'), ('fair_lunjian_diamond', ['tuple', 'int']),
                          ('dummy_stat_spaces', ['int', 'tuple'])):
            with patch.dict(doc['groups'][t.P11_LOCAL_PYC.name][name], {'key_type': key}):
                path.write_text(json.dumps(doc))
                with patch.object(t, 'SUPPLEMENT_LOCK', path), self.assertRaisesRegex(
                        TableError, 'invalid_lock'):
                    t.supplement_lock()

    def test_p12_reviewed_keys_sources_and_missing_references(self):
        t = tw_export
        groups = (t.P12_FESTIVAL, t.P12_CORE_GAPS, t.P12_CORE_PYC)
        rows = t.ExportRows(extra=groups)
        for group, count, string_keys in zip(groups, (42, 52, 4), (
            {'festival_compose_stuff', 'festival_shop_ui_to_activity'},
            {'bigjianghu_trigger_invert', 'rewards_switch', 'school_change_secret_type_to_id',
             'wanfa_common_events', 'wanfa_events'},
            {'rewards_switch_index', 'world_common_new_status_state'},
        )):
            items = self.lock[group.name]
            self.assertEqual(len(items), count)
            self.assertEqual({n for n, m in items.items() if m['key_type'] == 'str'}, string_keys)
            for name in items:
                entry = rows.entries[name]
                self.assertGreater(entry.rows, 0)
                self.assertEqual(entry.source.startswith('pyc_static:'), group == t.P12_CORE_PYC)
                self.assertEqual(entry.key_type, 'str' if name in string_keys else 'int')
                self.assertTrue(rows[name])
        self.assertTrue({'activity_npc_refresh', 'festival_sale_stuff_type',
                         'festival_tab_kinds'}.isdisjoint(rows))
        self.assertEqual(set(rows['world_common_new_status_state']), {'status_state'})
        self.assertIn('index', rows['rewards_switch_index'])
        self.assertEqual(len(rows['main_task_chains']), 10)
        self.assertEqual(len(rows['festival_activity_table']), 1195)
        self.assertEqual(len(rows['festival_activity_entrance_config']), 114)
        self.assertTrue({155, 159, 160, 163, 571, 708, 913, 915, 942}.isdisjoint(
            rows['festival_activity_table']))

    def test_b1_sources_and_exact_key_shapes(self):
        t = tw_export
        groups = (t.B1_SKILLS_WUXUE, t.B1_EQUIP_COMBAT, t.B1_BAG_DAILY, t.B1_PYC)
        rows = t.ExportRows(extra=groups)
        self.assertEqual([len(self.lock[g.name]) for g in groups], [32, 36, 59, 11])
        for folder in groups:
            for name in self.lock[folder.name]:
                self.assertEqual(rows.entries[name].source,
                                 'pyc_static:tagged' if folder == t.B1_PYC else 'bin_table')
        expected = dict.fromkeys(('skill_intensify_ef_buff', 'skill_intensify_ef_cost',
                                  'skill_intensify_ef_damage', 'skill_intensify_exp',
                                  'skill_intensify_level', 'skill_learn_stuffs',
                                  'stuff_exchange_money'), {tuple})
        expected.update(character_core_attr2prop={int, str}, com_formula_auto_learn={int},
                        market_search_items={str}, peddler_search_items={str})
        self.assertEqual({n: set(map(type, rows[n])) for n in self.lock[t.B1_PYC.name]}, expected)
        self.assertEqual({n for (g, n) in t.MIXED_KEY_TABLES if g == t.B1_PYC},
                         {'character_core_attr2prop'})

    def test_tagged_only_table_uses_verified_tuple_key(self):
        rows = tw_export.ExportRows(extra=tw_export.JUEXUE)
        self.assertEqual(rows['juexue_enhance_exp'][1, 1]['cost'], 100)
        with patch.object(tool.subprocess, 'run') as launch:
            tool._run_exporter(self.root, self.lock[tw_export.JUEXUE.name])
        cmd, = launch.call_args.args
        self.assertEqual(cmd[cmd.index('--backend') + 1], 'pyc')

    def test_fishpoint_matches_tagged_scene_module_and_binary_shape(self):
        group = self.lock[tw_export.WAVE9C_FISHPOINT.name]
        name = 'spaces.s5.fishPoint'
        point = group[name]
        self.assertEqual((point['source'], point['key_type'], point['row_count'], point['col_count']),
                         ('pyc_static:tagged', 'int', 80, 6))
        with patch.object(tool.subprocess, 'run') as launch:
            tool._run_exporter(self.root, group)
        cmd, = launch.call_args.args
        self.assertEqual(cmd[cmd.index('--backend') + 1], 'pyc')
        wrong_key = point['source_ref'][:-2] + '0)'
        for field, value in (('source_ref', wrong_key), ('row_count', 79)):
            with self.subTest(field=field), patch.dict(point, {field: value}), \
                    patch.object(tool, 'supplement_lock', return_value=self.lock):
                with self.assertRaisesRegex(TableError, 'source_mismatch'):
                    tool._sources()

    def test_only_standard_folders_may_extend_the_primary_catalog(self):
        for extra in (tw_export.EXPORT, (tw_export.EXTRA, tw_export.EXTRA)):
            with self.assertRaisesRegex(TableError, 'duplicate_table_source'):
                tw_export.ExportRows(extra=extra)
        with self.assertRaisesRegex(TableError, 'unexpected_directory'):
            tw_export.ExportRows(extra=self.copy(0))

    def test_lock_disagrees_with_index_and_cannot_replace_a_primary_table(self):
        first, second = (self.lock[p.name] for p in self.targets[:2])
        table = next(iter(first))
        first[table]['source_ref'] = next(iter(second.values()))['source_ref']
        with patch.object(tool, 'supplement_lock', return_value=self.lock):
            with self.assertRaisesRegex(TableError, 'source_mismatch'):
                tool._sources()
            name = next(iter(tw_export.files(tw_export.EXPORT)))
            first[name] = first.pop(table)
            with self.assertRaisesRegex(TableError, 'duplicate_table_source'):
                tool._sources()

    def test_lock_rejects_cross_group_duplicates_and_unreviewed_group_shapes(self):
        path = self.root / tw_export.SUPPLEMENT_LOCK.name
        doc = json.loads(tw_export.SUPPLEMENT_LOCK.read_bytes())
        first, second = (doc['groups'][p.name] for p in self.targets[:2])
        name = next(iter(first))
        second.pop(next(iter(second)))
        with patch.object(tw_export, 'SUPPLEMENT_LOCK', path):
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(TableError, 'invalid_group'):
                tw_export.supplement_lock()
            second[name] = first[name]
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(TableError, 'duplicate_table_source'):
                tw_export.supplement_lock()

    def test_same_size_header_edit_and_missing_member_fail(self):
        folder = self.copy(0)
        locked = self.lock[folder.name]
        file = folder / 'tables/move_speed.json'
        original = file.read_bytes()
        file.write_bytes(original.replace(b'"source_ref"', b'"source_reF"', 1))
        self.assertEqual(file.stat().st_size, len(original))
        with self.assertRaisesRegex(TableError, 'file_checksum'):
            tw_export.files(folder, locked=locked)
        file.unlink()
        with self.assertRaisesRegex(TableError, 'file_mismatch'):
            tw_export.files(folder, locked=locked)

    def test_manifest_cannot_omit_a_table_even_when_its_totals_add_up(self):
        folder = self.copy(1)
        local = folder / MANIFEST
        manifest = json.loads(local.read_bytes())
        omitted = manifest['exported'].pop()
        manifest['exported_count'] -= 1
        manifest['total_bytes'] -= omitted['bytes']
        manifest['total_rows'] -= omitted['row_count']
        local.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(TableError, 'incomplete_group'):
            tw_export.files(folder, locked=self.lock[folder.name])

    def test_missing_or_incomplete_groups_do_not_trigger_side_effects_in_check_mode(self):
        with patch.object(tool, 'SUPPLEMENTS', self.targets), patch.object(tool, '_export') as run:
            with self.assertRaisesRegex(TableError, 'missing_group'):
                tool.prepare(check=True)
            folder = self.copy(1)
            (folder / 'tables/unlock_buttons.json').unlink()
            with self.assertRaisesRegex(TableError, 'file_mismatch'):
                tool.prepare()
            self.assertEqual(list(self.root.iterdir()), [folder])
            run.assert_not_called()

    def test_redirected_directories_and_manifests_are_rejected(self):
        target = self.targets[0]
        target.symlink_to(SOURCES[target.name], target_is_directory=True)
        with patch.object(tool, 'SUPPLEMENTS', self.targets):
            with self.assertRaisesRegex(TableError, 'redirected_directory'):
                tool.prepare()
        target.unlink()
        target.mkdir()
        (target / MANIFEST).symlink_to(SOURCES[target.name] / MANIFEST)
        with self.assertRaisesRegex(TableError, 'redirected_manifest'):
            tw_export.files(target, locked=self.lock[target.name])

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS exclusive directory installation')
    def test_missing_groups_install_once_and_no_existing_group_changes(self):
        existing = self.copy(1)
        before = tw_export._stamp(existing / MANIFEST)
        with patch.object(tool, 'SUPPLEMENTS', self.targets), \
                patch.object(tool, '_export', side_effect=copy_export) as export:
            result = tool.prepare()
            self.assertEqual(result['installed'], [p.name for p in self.targets if p != existing])
            self.assertEqual(tool.prepare()['installed'], [])
            self.assertEqual(export.call_count, len(self.targets) - 1)
        self.assertEqual(tw_export._stamp(existing / MANIFEST), before)
        self.assertCountEqual(self.root.iterdir(), self.targets)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS exclusive directory installation')
    def test_empty_destination_created_by_another_process_is_not_replaced(self):
        stage = self.copy(0)
        dest = self.targets[1]
        dest.mkdir()
        inode = dest.stat().st_ino
        with self.assertRaises(OSError):
            tool._install(stage, dest)
        self.assertEqual(dest.stat().st_ino, inode)
        self.assertTrue((stage / MANIFEST).is_file())
        self.assertFalse(list(dest.iterdir()))

    @unittest.skipUnless(sys.platform == 'darwin', 'requires the macOS sandbox')
    def test_temp_rebuild_and_failed_later_group_publish_nothing(self):
        def incomplete(stage, tables):
            copy_export(stage, tables)
            if stage.name == self.targets[-1].name:
                next((stage / 'tables').glob('*.json')).unlink()

        with patch.object(tool, 'SUPPLEMENTS', self.targets):
            with patch.object(tool, '_export', side_effect=copy_export), \
                    patch.object(tool, 'wallet_catalog', return_value=tw_export.WALLETS.read_bytes()):
                self.assertEqual(tool.prepare(rebuild_check=True)['installed'], [])
            self.assertFalse(list(self.root.iterdir()))
            with patch.object(tool, '_export', side_effect=incomplete):
                with self.assertRaisesRegex(TableError, 'file_mismatch'):
                    tool.prepare()
            self.assertFalse(list(self.root.iterdir()))

    def test_rebuild_rejects_a_different_wallet_source_before_export(self):
        with patch.object(tool, 'wallet_catalog', return_value=b''), patch.object(tool, '_export') as export:
            with self.assertRaisesRegex(TableError, 'source_mismatch'):
                tool.prepare(rebuild_check=True)
            export.assert_not_called()

    def test_sandbox_cannot_fall_back_to_unsandboxed_execution(self):
        with patch.object(tool, 'SUPPLEMENTS', self.targets), \
                patch.object(tool, 'wallet_catalog', return_value=tw_export.WALLETS.read_bytes()), \
                patch.object(tool.os, 'access', return_value=False), \
                patch.object(tool.subprocess, 'run') as run:
            with self.assertRaisesRegex(TableError, 'sandbox_unavailable'):
                tool.prepare(rebuild_check=True)
            run.assert_not_called()

    def test_only_isolated_bin_export_is_requested(self):
        group = self.lock[self.targets[0].name]
        with patch.object(tool.subprocess, 'run') as launch:
            tool._run_exporter(self.root, group)
        cmd, = launch.call_args.args
        options = launch.call_args.kwargs
        self.assertEqual(cmd[0], '/usr/bin/sandbox-exec')
        self.assertIn('(deny network*)', cmd[cmd.index('-p') + 1])
        self.assertIn('(deny file-write*)', tool.PROFILE)
        self.assertIn(f'RESEARCH={tool.EXPORT.parent}', cmd)
        self.assertIn(f'BACKUPS={tool.BACKUP.parent}', cmd)
        self.assertEqual(cmd[cmd.index('--backend') + 1], 'bin')
        self.assertEqual(cmd[cmd.index('--encoding') + 1], 'typed')
        self.assertEqual(cmd[cmd.index('--out') + 1], str(self.root))
        self.assertEqual(cmd[cmd.index('--tables') + 1].split(','), list(group))
        self.assertFalse({'--verify-parity', '--build-index', '--preset'} & set(cmd))
        self.assertEqual(options['cwd'], self.root)
        self.assertEqual(options['env']['PYTHONPATH'], str(tool.TOOLS))
        self.assertEqual(options['env']['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertTrue(options['check'])
