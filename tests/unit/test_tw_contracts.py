"""Integration of the unmodified 63.1.1.79 research exports."""
import unittest
from unittest.mock import patch

from hjyy.services import tw_contracts
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXTRA, M2DE, ExportRows, SUPPLEMENTS, files


class ResearchTests(unittest.TestCase):
    def test_p8_declared_roots_and_members_match_exact_tw_flags(self):
        from hjyy.sync.live import CATALOG, P8_MODULES
        from hjyy.sync.schema import View
        from hjyy.sync.tw_permissions import _members, verify_permissions
        verify_permissions(CATALOG)
        roots = tw_contracts.property_schema()['root_entities']['avatar']['properties']
        for module in P8_MODULES:
            for key, rule in module.ROOTS.items():
                if key in roots:
                    self.assertEqual(int(rule.flags), roots[key]['flag_mask'], key)
            for key in module.PERMISSIONS_GROUPS:
                fields = _members(key)
                for name, child in CATALOG.children[key].children.items():
                    if child.allows(View.OWNER):
                        self.assertEqual(int(child.flags), fields[name]['flag_mask'],
                                         (key, name))

    def test_p8_chat_extension_retains_r2_unlock_rule(self):
        from hjyy.sync.live import CATALOG, R2_ROOTS
        old = R2_ROOTS['chat'].children['custom_show_expire_ts'].children['touxiang']
        merged = CATALOG.children['chat'].children['custom_show_expire_ts']
        self.assertIs(merged.children['touxiang'], old)

    def test_r2_roots_have_client_and_storage_permissions(self):
        from hjyy.sync.live import CATALOG, R2_ROOTS
        from hjyy.sync.tw_permissions import property_schema, verify_permissions
        verify_permissions(CATALOG)
        roots = property_schema()['root_entities']['avatar']['properties']
        for key in R2_ROOTS:
            self.assertEqual(set(roots[key]['flags']), {'OWN_CLIENT', 'PERSISTENT'}, key)

    def test_default_core_preserved_and_supplements_coexist(self):
        primary = ExportRows()
        self.assertEqual(len(primary), 73)
        self.assertNotIn('hit_points', primary)
        m2 = files(M2DE)
        self.assertEqual((len(m2), sum(e.rows for e in m2.values())), (23, 46799))
        all_rows = TwData.load().rows
        self.assertEqual(len(all_rows), 73 + 23 + sum(
            len(files(folder)) for folder in SUPPLEMENTS if folder.exists()) - int(EXTRA.exists()))
        self.assertTrue(m2.keys() <= all_rows.keys())
        self.assertEqual(set(map(type, all_rows['hit_points'])), {int, str})
        self.assertEqual(all_rows['equip_attr_name'][1]['prop_name_en'], 'CON')
        self.assertEqual(all_rows['jump_resume'][1]['QP_total'], 300)
        if EXTRA.exists():
            self.assertEqual(all_rows.entries['move_speed'].path.parent.parent, EXTRA)

    def test_reviewed_inputs_cannot_be_silently_substituted(self):
        lock = dict(tw_contracts.research_lock())
        lock['tw_sync_events.json'] = '0' * 64
        with patch.object(tw_contracts, 'research_lock', return_value=lock):
            with self.assertRaisesRegex(TableError, 'file_checksum'):
                tw_contracts.read_reviewed('tw_sync_events.json')
        with self.assertRaisesRegex(TableError, 'unexpected_contract'):
            tw_contracts.read_reviewed('../tw_sync_events.json')

    def test_event_ids_and_read_only_declarations(self):
        events = tw_contracts.sync_events()
        self.assertEqual(len(events), 190)
        self.assertEqual([tw_contracts.sync_event(k) for k in
                          ('ChangePos', 'BehitPacked', 'Die', 'Revive', 'Jump', 'Ride')],
                         [0, 9, 10, 11, 18, 41])
        with self.assertRaises(TypeError):
            events['Die']['id'] = 11
        doc = tw_contracts.property_schema()
        self.assertEqual(doc['stats']['unresolved_flag_count'], 8)
        self.assertEqual(len(doc['modules']), 671)
        roots = doc['root_entities']
        self.assertEqual(roots['avatar']['properties']['jingmai_data']['flag_mask'], 10)
        self.assertNotIn('jingmai_data', roots['other_avatar']['properties'])
        self.assertEqual(roots['monster']['properties']['buffs_data']['flag_mask'], 4)
        with self.assertRaises(TypeError):
            roots['avatar']['properties']['jingmai_data']['flag_mask'] = 4
