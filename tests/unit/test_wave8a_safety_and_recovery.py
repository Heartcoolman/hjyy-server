"""TW 63.1.1.79 server-only draft. Real typed rows and optional read-only asset joins."""
from copy import deepcopy
import unittest

from hjyy.services import (b3_collect_look as look, b3_scene_interact as scene, chamber,
                           dyeing, mall, monsters, mounts, outfits, p9_guanshan as gs,
                           replace_effects as effects, story_monsters)
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from scripts import client_in_audit as audit
from tests.unit import requires_archive

NOW = 1780000000
WHITE = [.25, 0., 1.]
BLACK = [.25, 0., 0.]


class Safety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = outfits.Outfits(cls.tw)
        cls.items = NormalItems.load(cls.tw)

    def fresh(self, school=6, body=2):
        state = dict(base=dict(school=school, body_type=body, level=129, gold=500000),
                     equip_views={})
        self.items.initialize(state)
        self.catalog.restore_live(state, NOW)
        return state

    @requires_archive
    def test_full_asset_join_and_live_vetoes(self):
        report = audit.resource_report(self.tw)
        if 'skipped' in report['equip_views']['native']:
            self.skipTest(report['equip_views']['native']['skipped'])
        special = report['part_info']
        self.assertEqual(special['counts']['missing_materials'], 5)
        self.assertEqual(special['counts']['unblocked'], 0)
        white, = (r for r in special['findings'] if r['no'] == 1657)
        self.assertEqual((white['body'], white['mesh'], white['column']), (2, 0, 0))
        self.assertEqual(white['path'], 'C/F/kurong_L/PBR_kr_gsh_L_tops_white_mat')
        self.assertEqual({r['body'] for r in special['findings'] if r['no'] == 1954}, set(range(4)))
        checks = report['replace_effects']
        self.assertEqual(checks['counts']['missing_paths'], 228)
        self.assertEqual(checks['counts']['missing_model_pairs'], 15)
        self.assertEqual(checks['counts']['unblocked'], 0)
        for field, expected in (('missing_paths', effects.MISSING_PATHS), ('missing_models', effects.MISSING_MODELS)):
            found = {}
            for r in checks['findings']:
                if r[field]:
                    found.setdefault(r['school'], set()).add(r['no'])
                if r['missing_models']:
                    self.assertEqual(r['magic_only'], [6185])
            self.assertEqual(found, expected)

    def test_dye_cost_guard_uses_client_white_band_and_preserves_safe_options(self):
        for body in range(4):
            state = self.fresh(10, body)
            equip = state['equip_views']
            equip['has_views'][1657] = -1
            equip['dress_views'][1657] = dict(index=7)
            self.items.grant(state, 366003, 320)
            for params in (WHITE, [.5, 0., .75]):
                self.assertEqual(dyeing.render(self.tw, state['base'], 1657, params)[2], (255, 255, 255))
                args = (1657, 0, params)
                if body == 2:
                    before = deepcopy(state)
                    with self.assertRaisesRegex(outfits.OutfitError, 'unsafe_resource'):
                        dyeing.apply(self.tw, state, 'rpc_equip_view_dyeing', args)
                    self.assertEqual(state, before)
                else:
                    dyeing.apply(self.tw, state, 'rpc_equip_view_dyeing', args)
                    self.assertFalse(outfits.repair_unsafe_outfits(state, self.tw))
            if body == 2:
                dyeing.apply(self.tw, state, 'rpc_equip_view_dyeing', (1657, 0, [.5, .15, .75]))
                self.assertEqual(equip['dress_views'][1657]['dyeing_color'], [254]*3)
                dyeing.apply(self.tw, state, 'rpc_equip_view_dyeing', (1657, 0, BLACK))
                self.assertEqual(equip['dress_views'][1657]['dyeing_color'], [0, 0, 0])
                self.catalog.validate_live(state)

    def test_body_switch_and_dormant_white_plan_cannot_be_reselected(self):
        state = self.fresh(3, 0)
        equip = state['equip_views']
        equip['has_views'][1657] = -1
        equip['dress_views'][1657] = dict(index=7)
        self.items.grant(state, 366003, 320)
        dyeing.apply(self.tw, state, 'rpc_unlock_dyeing_plan', (1657, 1))
        for idx, params in enumerate((BLACK, WHITE)):
            dyeing.apply(self.tw, state, 'rpc_equip_view_dyeing', (1657, idx, params))
        plan = equip['dyeing'][1657]
        old = state['base'].copy()
        state['base'].update(school=10, body_type=2)
        gs._migrate_views(state, self.tw, old, NOW)
        self.assertEqual(plan['used_dyeing_plan'], 0)
        self.assertEqual(plan['dyeing_plans'], [BLACK, WHITE])
        self.assertEqual(equip['dress_views'][1657]['dyeing_color'], [0, 0, 0])
        self.assertFalse(outfits.repair_unsafe_outfits(state, self.tw))
        before = deepcopy(state)
        with self.assertRaisesRegex(outfits.OutfitError, 'unsafe_resource'):
            dyeing.apply(self.tw, state, 'rpc_use_dyeing_plan', (1657, 1))
        self.assertEqual(before, state)
        state['base'].update(body_type=0)
        dyeing.apply(self.tw, state, 'rpc_use_dyeing_plan', (1657, 1))
        self.assertEqual(equip['dress_views'][1657]['dyeing_color'], [255, 255, 255])

    def test_all_46_unsafe_dyeable_views_refuse_before_charging(self):
        state = self.fresh(1, 1)
        self.items.grant(state, 397818, 10)
        cloth, hair = set(), set()
        for no in outfits.UNAVAILABLE_VIEWS:
            try:
                dyeing._source(self.tw, no)
            except outfits.OutfitError:
                pass
            else:
                cloth.add(no)
            if no in look._DYES_7 or no in look._DYES_10:
                hair.add(no)
        self.assertEqual((len(cloth | hair), len(hair)), (46, 10))
        state['equip_views']['has_views'].update(dict.fromkeys(cloth | hair, -1))
        before = deepcopy(state)
        for no in cloth:
            with self.assertRaisesRegex(outfits.OutfitError, 'unsafe_resource'):
                dyeing.apply(self.tw, state, 'rpc_unlock_dyeing_plan', (no, 1))
        for no in hair:
            with self.assertRaises(look.Refused):
                look.wardrobe(state, self.tw, 'rpc_hair_dyeing_unlock', (no, 1, True), NOW)
        self.assertEqual(before, state)

    def test_school_guard_blocks_purchase_activation_wear_and_random_restore(self):
        for sale, number in ((13, 204012), (14, 204015), (15, 204019)):
            state = self.fresh(10, 1)
            state['base']['diamond'] = 100000
            before = deepcopy(state)
            self.assertEqual(mall.buy(state, self.tw, 4, sale, 1, NOW)[0], effects.SCHOOL)
            self.assertEqual(state, before)
            self.items.grant(state, number, 1)
            (key, _), = item_entries(state[NORMAL_BAG])
            before = deepcopy(state)
            self.assertEqual(effects.activate(state, self.tw, key, NOW)[0], effects.SCHOOL)
            self.assertEqual(state, before)
        for school, blocked in effects.MISSING_PATHS.items():
            for no in blocked:
                state = self.fresh(school, self.tw.get('school_show', school)['bodytype'][0])
                effects.initialize(state, self.tw, NOW)
                root = state[effects.ROOT]
                rights = {k: dict(ID=k, expire_ts=0) for k in (no, 14, 24, 28)}
                root.update(equip_no=no, fly_no=24, effects={'28': 11}, bag=deepcopy(rights))
                self.assertTrue(effects.initialize(state, self.tw, NOW))
                self.assertEqual(root['equip_no'], 0)
                for candidate in (no, 14):
                    self.assertEqual(effects.equip(state, self.tw, candidate, False, NOW), effects.NOT_UNLOCKED)
                root['equip_no'] = 14
                self.assertTrue(effects.initialize(state, self.tw, NOW))
                self.assertEqual(root['equip_no'], 0)
                self.assertEqual((root['fly_no'], root['effects'], root['bag']), (24, {'28': 11}, rights))
                state['base'].update(school=4, body_type=1)
                self.assertEqual(effects.equip(state, self.tw, 14, False, NOW), 0)
                self.assertEqual(effects.equip(state, self.tw, no, False, NOW), 0)

    def test_incomplete_effect_is_not_permanent_renewable_or_wearable(self):
        state = self.fresh(1, 1)
        item = dict(ID=1, ts=NOW)
        state[effects.ROOT] = dict(equip_no=1, bag={1: item})
        self.assertTrue(effects.initialize(state, self.tw, NOW))
        self.assertFalse(effects.initialize(state, self.tw, NOW))
        self.assertEqual(effects.equip(state, self.tw, 1, False, NOW), effects.NOT_UNLOCKED)
        self.assertEqual(effects.check_item(state, self.tw, self.tw.get('stuff_items', 204012))[0],
                         effects.NOT_UNLOCKED)
        self.assertEqual(state[effects.ROOT]['bag'][1], dict(ID=1, ts=NOW))

    def test_partial_mount_keys_and_duplicate_or_incompatible_saddles(self):
        for missing in ('has_mounts', 'dress_mounts', 'dress_mount'):
            data = dict(has_mounts={1: -1, 2: -1, 39: -1}, dress_mounts={1: 2}, dress_mount=2,
                        has_saddles={1: -1, 2: -1}, dressed_mount_saddles={1: 1, 2: 1, 39: 2})
            del data[missing]
            state = dict(attr={}, mount={}, mounts_data=data)
            self.assertTrue(mounts.initialize(state, self.tw, 7, NOW))
            self.assertFalse(mounts.initialize(state, self.tw, 7, NOW))
            self.assertEqual(data['has_saddles'], {1: -1, 2: -1})
            self.assertEqual(data['dressed_mount_saddles'], {} if missing == 'has_mounts'
                             else {1 if missing == 'dress_mount' else 2: 1})
            self.assertEqual(data['dress_mount'], -1)

    def test_chamber_clock_rollback_cannot_reset_spent_quota(self):
        entry = dict(No=315000, buy_count_day=1)
        for skew in (120, 121, 86400):
            state = {chamber.BOOK: {'ts_refresh': NOW + skew, '315000': entry.copy()}}
            self.assertIs(chamber.refresh_chamber(state, self.tw, NOW), skew > 120)
            self.assertEqual(state[chamber.BOOK]['ts_refresh'], NOW if skew > 120 else NOW + skew)
            self.assertEqual(state[chamber.BOOK]['315000'], entry)
            self.assertFalse(chamber.refresh_chamber(state, self.tw, NOW))
            self.assertTrue(chamber.refresh_chamber(state, self.tw, NOW + 86400))
            self.assertEqual(state[chamber.BOOK]['315000']['buy_count_day'], 0)
        with self.assertRaises(FieldError):
            chamber.refresh_chamber({chamber.BOOK: {'ts_refresh': NOW + 121, '315000': {}}}, self.tw, NOW)

    def test_missing_take_graph_and_monster_models(self):
        for no in (369497, 369831, 369834):
            key = '%s_%s' % self.tw.get('stuff_items', no)['interact_stuff_no']
            with self.assertRaisesRegex(scene.Refused, 'missing_toy_graph'):
                scene._placement_row(self.tw, key)
        missing = {n for n, r in self.tw.rows['monsters_show'].items()
                   if 'model_id' in r and r['model_id'] not in self.tw.rows['model']}
        self.assertEqual(missing, {12022, 28151, 81003, 81093, 81094, 81095})
        self.assertTrue(monsters.model_available(self.tw, 0))
        self.assertFalse(monsters.model_available(self.tw, None))
        for no in missing:
            with self.assertRaisesRegex(TableError, 'missing_model'):
                monsters.MonsterPoint.template_at(self.tw, 74, 0, no, None, None)
            with self.assertRaisesRegex(TableError, 'missing_model'):
                story_monsters.story_monster_point(self.tw, None, {'task_type': 2, 'task_level': 1},
                                                   74, no, None, None, None, None)
