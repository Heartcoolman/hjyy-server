"""TW 63.1.1.79 server-only draft. All source, body and model joins use the real export."""
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from unittest.mock import patch
import unittest

from hjyy.entities.avatar_members.imp_outfits import permanent_mount
from hjyy.services import mounts, outfits
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.snapshot import outfit_fields
from scripts import client_in_audit as audit
from tests.unit import requires_archive


class ResourceSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = outfits.Outfits(cls.tw)
        cls.items = NormalItems.load(cls.tw)
        cls.bodies = [(s, b) for s, row in cls.tw.rows['school_show'].items() for b in row['bodytype']]

    def test_every_unsafe_view_refuses_spending_and_wear_but_repairs_legacy_selection(self):
        self.assertEqual(len(outfits.UNAVAILABLE_VIEWS), 130)
        for no in sorted(outfits.UNAVAILABLE_VIEWS):
            with self.subTest(no=no):
                style = self.catalog.info(no)
                school, body = next(pair for pair in self.bodies if style.allows(*pair))
                base = dict(school=school, body_type=body, level=129)
                state = dict(base=base, equip_views={})
                self.items.initialize(state)
                self.catalog.restore_live(state, 0)
                source = next(i for i in style.mapped_items
                              if outfits.item_view(self.tw.get('stuff_items', i), school, body) == no
                              and self.tw.get('stuff_items', i).get('unlock_mode') == 2)
                self.items.grant(state, source, 1)
                (key, _), = item_entries(state[NORMAL_BAG])
                before = deepcopy(state)
                with self.assertRaisesRegex(outfits.OutfitError, 'unsafe_resource'):
                    self.catalog.unlock(state, key, 0)
                self.assertEqual(state, before)
                self.assertFalse(outfits.view_safe(self.tw, no))

                equip = state['equip_views']
                equip['has_views'].update({no: -1, 10004: -1})
                safe = self.catalog.plan(base, equip['has_views'], {}, [10004])
                with self.assertRaisesRegex(outfits.OutfitError, 'unsafe_resource'):
                    self.catalog.plan(base, equip['has_views'], safe, [no])
                equip['dress_views'] = dict(safe)
                equip['dress_views'][no] = dict(index=style.view_type)
                if style.view_type == 24:
                    equip['dress_pos'][no] = 1
                before = deepcopy(state)
                self.assertTrue(outfits.repair_unsafe_outfits(state, self.tw))
                before['equip_views'].update(dress_views=safe, dress_pos={})
                self.assertEqual(state, before)
                self.assertFalse(outfits.repair_unsafe_outfits(state, self.tw))
                self.catalog.restore_live(state, 0)
                self.assertEqual(equip['has_views'], {no: -1, 10004: -1})
                public = outfit_fields(state)['equip_views']
                self.assertEqual(public['dress_views'], {'19': 10004})
                self.assertNotIn(str(no), public)

    def test_shadow_graph_effects_and_existing_theme_still_unlock_and_equip(self):
        state = dict(base=dict(school=1, body_type=1, level=129), equip_views={})
        self.items.initialize(state)
        self.catalog.restore_live(state, 0)
        equip = state['equip_views']
        for no in (1586, 10004, 10007, 10008):
            self.assertTrue(outfits.view_safe(self.tw, no))
            source, = self.catalog.eligible_items(state['base'], no)
            self.items.grant(state, source, 1)
            (key, _), = item_entries(state[NORMAL_BAG])
            self.assertEqual(self.catalog.unlock(state, key, 0), no)
            equip['dress_views'] = self.catalog.plan(state['base'], equip['has_views'],
                                                    self.catalog.slots(state), [no])
            self.assertIn(no, equip['dress_views'])
            self.assertFalse(outfits.repair_unsafe_outfits(state, self.tw))
            self.catalog.validate_live(state)
        self.assertEqual(set(equip['dress_views']), {10008, 1586})
        self.assertFalse(outfits.repair_unsafe_outfits({}, self.tw))
        for invalid in (False, 0, '10004', 10004.0, self.tw.get('stuff_items', 203087)['meshes']):
            self.assertFalse(outfits.view_safe(self.tw, invalid))

    def test_mapped_mount_and_saddle_sources_are_not_proof_of_availability(self):
        linked = {n: no for n, item in self.tw.rows['stuff_items'].items()
                  if (no := permanent_mount(self.tw, item)) is not None}
        self.assertEqual(len(linked), 28)
        self.assertFalse(any(mounts.ride_available(self.tw, no) for no in linked.values()))
        self.assertEqual([linked[i] for i in (206168, 206173, 206180, 206192)], [145, 149, 155, 166])
        self.assertEqual({no for no in self.tw.rows['saddle_items']
                          if not mounts.saddle_available(self.tw, no)}, {14, 17})

    def test_retired_jinling_point_keeps_diagnostics_but_cannot_spawn(self):
        catalog = SceneCatalog(self.tw)
        point = catalog.point(7, 300602)
        self.assertEqual((point['npc'], point['model_id'], point['is_loaded']), (94007, 20070, 0))
        self.assertNotIn(20070, self.tw.rows['model'])
        self.assertIn('missing_model', point['blocked'])
        with self.assertRaisesRegex(TableError, 'missing_model'):
            catalog.placement(7, 300602)

    def test_table_only_audit_marks_missing_archive_and_detects_a_removed_guard(self):
        with patch.object(audit, 'tw_archive', None), patch.object(audit, 'scan_ui', side_effect=AssertionError):
            report = audit.audit()
        views = report['resources']['equip_views']
        self.assertIn('skipped', views['native'])
        self.assertEqual(views['counts']['missing_model'], 6)
        self.assertIn('skipped', report['ui'])
        blocked = {n for group in report['items']['groups'] for n in group['resource_blocked']}
        self.assertEqual(len(blocked), 30)
        self.assertEqual(sum(group['handlers']['replace_effects.use_item_locked']
                             for group in report['items']['groups']), 34)
        self.assertTrue({206168, 206173, 206180, 206192, 209016, 209017} <= blocked)
        with redirect_stdout(StringIO()) as output:
            audit.summary(report)
        self.assertIn('已跳过原生资源', output.getvalue())
        self.assertNotIn('高危可穿戴外观=0', output.getvalue())
        with patch.object(outfits, 'UNAVAILABLE_VIEWS', outfits.UNAVAILABLE_VIEWS - {10047}):
            views = audit.scan_resources(self.tw, None)['equip_views']
        self.assertEqual(views['counts']['high_risk_wearable'], 1)
        self.assertEqual([r['no'] for r in views['findings'] if r.get('wearable')], [10047])

    @requires_archive
    def test_archive_rederives_all_hazards_and_cross_checks_the_actual_planner(self):
        views = audit.resource_report(self.tw)['equip_views']
        native = views['native']
        if 'skipped' in native:
            self.skipTest(native['skipped'])
        self.assertEqual((native['repository'], native['shader_cache_bytes']), (240171, 5180908))
        self.assertEqual((native['white_meshes'], native['white_missing_shaders']), (804, {}))
        counts = views['counts']
        self.assertEqual([counts[k] for k in ('part_info', 'earrings', 'white_hair', 'jewelry')],
                         [1603, 140, 96, 137])
        self.assertEqual(counts['high_risk_wearable'], 0)
        self.assertEqual((counts['missing_shaders'], counts['blocked_shaders']), (145, 90))
        self.assertEqual((counts['missing_model_effect'], counts['blocked_model_effect']), (21, 19))
        self.assertFalse(any(r.get('wearable') for r in views['findings']))
        blocked = {r['no']: r for r in views['findings'] if r.get('resource_blocked')}
        self.assertEqual(blocked.keys(), outfits.UNAVAILABLE_VIEWS)
        by_cause = Counter(k for row in blocked.values() for k in row if k.startswith('missing_'))
        self.assertEqual(by_cause, dict(missing_model=6, missing_shaders=90, missing_model_effect=19,
                                        missing_effects=7, missing_theme=8))
        self.assertEqual(blocked[10047]['missing_model'], list(range(7280, 7286)))
        shaders = Counter(s for r in blocked.values() for s in r.get('missing_shaders', {}))
        self.assertEqual(shaders, dict(PBR_Crystal=83, PBR_Billboard=13, PBR_SilkEffect=1))
        self.assertIn('PBR_SilkEffect', blocked[1952]['missing_shaders'])
        for no in (4462, 4575):
            self.assertIn('PBR_Billboard', blocked[no]['missing_shaders'])
        self.assertEqual({r['no'] for r in views['findings']
                          if 'missing_model_effect' in r and r['no'] not in blocked}, {3964, 4579})
