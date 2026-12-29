"""P8-A 命格属性 / 天分 / 脸谱 / 灵犀: TW 63.1.1.79 tables, rules and routes."""
import asyncio
import copy
import math
import unittest
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import p8_mingge
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p8_mingge as sync_mingge
from hjyy.sync import tw_permissions
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION
from hjyy.sync.schema import SUPPORTED, View

ROOT = sync_mingge.ROOT
CHARACTER = 'rpc_character_event'
LINGXI = 'npc_token_do_event'
NAMES = (
    'character_add_ability_point', 'character_reset_ability_point',
    'character_reset_value', 'character_confirm_yushe',
    'character_confirm_zidingyi', 'character_finish_new_progress',
    'character_unlock_talent', 'character_equip_talent',
    'character_talent_swap', 'character_equip_face', 'character_show_faces',
    'rpc_npc_token_apply_to_lingxi', 'rpc_npc_token_reply_lingxi_apply',
)


def root_state(**overrides):
    root = sync_mingge.defaults()
    root.update(overrides)
    return root


def bag_state(*stacks):
    bag = {'capacity': 200}
    for key, index, count in stacks:
        bag[key] = {'No': 301140, 'index': index, 'wrap_count': count,
                    'stuff_add_ts': 0}
    return bag


class Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_constants_match_the_tw_client_declaration(self):
        self.assertEqual((
            p8_mingge.EVENT_SET_YUESHE, p8_mingge.EVENT_SET_ZIDINGYI,
            p8_mingge.EVENT_COMMIT_TAG, p8_mingge.EVENT_TAG_CHANGE,
            p8_mingge.EVENT_SYNTHESIZE, p8_mingge.EVENT_ADD_ABILITY_POINT,
            p8_mingge.EVENT_CHARACTER_CHANGE, p8_mingge.EVENT_ABILITY_RESET,
            p8_mingge.EVENT_TALENT_EQUIP, p8_mingge.EVENT_FACE_EQUIP,
            p8_mingge.EVENT_CHARACTER_RESET, p8_mingge.EVENT_OBTAIN_FACE,
            p8_mingge.EVENT_TALENT_UNLOCK, p8_mingge.EVENT_TALENT_SWAP,
            p8_mingge.EVENT_SHOW_FACES, p8_mingge.EVENT_CHARACTER_TILI,
            p8_mingge.EVENT_TARGET_FINISH, p8_mingge.EVENT_GET_CORE_ATTR,
            p8_mingge.EVENT_MEET_TAG_INVITE,
            p8_mingge.EVENT_SET_CP_EFFECT_SWITCH_STATUS), tuple(range(20)))
        self.assertEqual((
            p8_mingge.E_OK, p8_mingge.E_ERR_YUSHE_FAIL,
            p8_mingge.E_ERR_ZIDINGYI_SENSITIVE, p8_mingge.E_ERR_ZIDINGYI_OVERTIME,
            p8_mingge.E_ERR_ZIDINGYI_SHIBIE, p8_mingge.E_ERR_TAG_LOCK,
            p8_mingge.E_ERR_NAME_NOT_IN_TABLE, p8_mingge.E_ERR_WORD_NOT_IN_TABLE,
            p8_mingge.E_ERR_VALUE_NOT_ENOUGH, p8_mingge.E_ERR_TAG_NOT_IN_TABLE,
            p8_mingge.E_ERR_ABILITY_NOT_ABILITY,
            p8_mingge.E_ERR_ABILITY_POINT_NOT_ENOUGH,
            p8_mingge.E_ERR_ABILITY_UP_LIMIT,
            p8_mingge.E_ERR_ABILITY_RESET_NOT_ENOUGH_DIAMOND,
            p8_mingge.E_ERR_TALENT_NOT_IN_TABLE, p8_mingge.E_ERR_TALENT_POS_ERROR,
            p8_mingge.E_ERR_TALENT_TASK_ERROR, p8_mingge.E_ERR_TALENT_VAL_ERROR,
            p8_mingge.E_ERR_TALENT_HAS_USED,
            p8_mingge.E_ERR_RESET_CANNOT, p8_mingge.E_ERR_RESET_VAL_ERROR,
            p8_mingge.E_ERR_RESET_STUFF_NUM_NOT_ENOUGH,
            p8_mingge.E_ERR_SWAP_TALENT_POS_ERROR,
            p8_mingge.E_ERR_ZIDINGYI_FACE_POS_DUPLICATE,
            p8_mingge.E_ERR_YUSHE_NOT_NEW, p8_mingge.E_ERR_ZIDINGYI_SAME_TARGET,
            p8_mingge.E_ERR_ZIDINGYI_BEFORE_ERROR,
            p8_mingge.E_ERR_YUESHE_HAS_ALREADY_SET,
            p8_mingge.E_ERR_ZIDINGYI_HAS_FINISH,
            p8_mingge.E_ERR_ZIDINGYI_ALL_FINISH,
            p8_mingge.E_ERR_JIEYUAN_CP_CHARACTER_EFFECT_NOT_PERMIT,
            p8_mingge.E_ERR_CHARACTER_CHANGED_BY_CP, p8_mingge.E_ERR_SOUL,
            p8_mingge.E_ERR_HW), (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13,
                                  14, 15, 16, 17, 18, 18, 19, 20, 21, 22, 23,
                                  24, 25, 26, 27, 28, 29, 30, 31, 32))
        self.assertEqual((p8_mingge.E_ERR_FACE_NOT_IN_TABLE,
                          p8_mingge.E_ERR_FACE_HAS_USED,
                          p8_mingge.E_ERR_FACE_POS_ERROR,
                          p8_mingge.E_ERR_FACE_NOT_OBTAIN), (14, 15, 16, 17))
        self.assertEqual((
            p8_mingge.ERR_CHARACTER_YUSHE_FAIL,
            p8_mingge.ERR_CHARACTER_ZIDINGYI_SENSITIVE,
            p8_mingge.ERR_CHARACTER_ZIDINGYI_OVERTIME,
            p8_mingge.ERR_CHARACTER_ZIDINGYI_SHIBIE,
            p8_mingge.ERR_CHARACTER_TAG_LOCK,
            p8_mingge.ERR_CHARACTER_NAME_NOT_IN_TABLE,
            p8_mingge.ERR_CHARACTER_WORD_NOT_IN_TABLE,
            p8_mingge.ERR_CHARACTER_VALUE_NOT_ENOUGH,
            p8_mingge.ERR_CHARACTER_TAG_NOT_IN_TABLE,
            p8_mingge.ERR_CHARACTER_ABILITY_NOT_ABILITY,
            p8_mingge.ERR_CHARACTER_ABILITY_POINT_NOT_ENOUGH,
            p8_mingge.ERR_CHARACTER_ABILITY_UP_LIMIT,
            p8_mingge.ERR_CHARACTER_ABILITY_RESET_NOT_ENOUGH_DIAMOND,
            p8_mingge.ERR_CHARACTER_ZIDINGYI_HAS_FINISH,
            p8_mingge.ERR_JIEYUAN_CP_CHARACTER_EFFECT_NOT_PERMIT,
            p8_mingge.ERR_CHARACTER_CHANGED_BY_CP,
            p8_mingge.ERR_SOUL_AVATAR_FORBID,
            p8_mingge.ERR_HW_AVATAR_FORBID),
            (800034, 115028, 800036, 800037, 800038, 800039, 800048,
             800040, 800041, 800042, 800043, 800044, 800045, 115027,
             129182, 129146, 150381, 152745))
        self.assertEqual((p8_mingge.ABILITY_TYPE, p8_mingge.MERIT_TYPE,
                          p8_mingge.ATTR_TALENT_TYPE, p8_mingge.ATTR_CHARACTER_TYPE),
                         (0, 2, 1, 2))
        self.assertEqual((p8_mingge.TARGET_STATE_NO_YUSHE,
                          p8_mingge.TARGET_STATE_YUSHE_UNREACHED,
                          p8_mingge.TARGET_STATE_NO_ZIDINGYI,
                          p8_mingge.TARGET_STATE_ZIDINGYI_DEFINED), (0, 1, 2, 3))
        self.assertEqual((
            p8_mingge.LINGXI_OK, p8_mingge.LINGXI_EVENT_APPLY_TO_LINGXI,
            p8_mingge.LINGXI_EVENT_RECEIVE_LINGXI_APPLY,
            p8_mingge.LINGXI_EVENT_RECEIVE_LINGXI_REPLY), (0, 7, 8, 9))
        self.assertEqual((
            p8_mingge.ERR_NPC_TOKEN_BEEN_APPLIED_TO_LINGXI,
            p8_mingge.ERR_NPC_TOKEN_OWNER_BEEN_APPLIED_BY_OTHERS,
            p8_mingge.ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT,
            p8_mingge.ERR_NPC_TOKEN_REJECT_TO_LINGXI,
            p8_mingge.ERR_NPC_TOKEN_INTERACT_TIME_OVER,
            p8_mingge.ERR_NPC_TOKEN_CONFIRM_APPLY_TO_LINGXI,
            p8_mingge.ERR_NPC_TOKEN_BE_CLOSE_TO_NPC_TO_INTERACT),
            (219101, 219102, 219103, 219104, 219105, 219106, 219107))
        self.assertEqual((p8_mingge.ABILITY_RESET_COST, p8_mingge.TARGET_TEXT_MAX,
                          p8_mingge.TALENT_POSITIONS, p8_mingge.FACE_POSITIONS),
                         (1000, 64, (1, 2, 3, 4, 5), (1, 2, 3, 4, 5, 6)))

    def test_character_attr_tables(self):
        tw = self.tw
        attrs = p8_mingge.attributes(tw)
        self.assertIs(attrs, tw.rows['character_attr'])
        self.assertEqual(sorted(attrs), list(range(1, 30)))
        self.assertEqual(Counter(row['type'] for row in attrs.values()),
                         Counter({1: 20, 2: 9}))
        self.assertEqual([attrs[i]['name'] for i in (1, 4, 17, 26, 29)],
                         ['根骨', '身手', '正义霸道', '聪慧', '饭量'])
        for attr_id in (1, 4, 16, 28, 29):
            self.assertEqual((attrs[attr_id]['type'], attrs[attr_id]['up_limit'],
                              attrs[attr_id]['down_limit']), (1, 9999, 0))
        for attr_id in (11, 26, 27):
            self.assertNotIn('up_limit', attrs[attr_id])
        for attr_id in range(17, 23):
            row = attrs[attr_id]
            self.assertEqual((row['type'], row['show_type'], row['reset_item']),
                             (2, 1, 301140))
            self.assertEqual(row['reset_item_num'][-1], (1001, 9999,
                                                          10 if attr_id == 17 else 5))
        self.assertEqual(attrs[17]['reset_item_num'],
                         ((0, 100, 2), (101, 300, 4), (301, 500, 6),
                          (501, 1000, 8), (1001, 9999, 10)))
        for attr_id in (23, 24, 25):
            self.assertEqual((attrs[attr_id]['show_type'],
                              attrs[attr_id].get('reset_item'),
                              attrs[attr_id].get('reset_item_num')), (0, None, None))

    def test_attr2core_attr2talent_talent_and_effect_tables(self):
        tw = self.tw
        self.assertEqual(sorted(p8_mingge.attr2core(tw)), [6, 9, 12, 13])
        core_map = p8_mingge.attr2core(tw)
        self.assertEqual(core_map[6]['prop_name'], ('power_noon', 'power_night'))
        self.assertEqual(core_map[9]['prop_name'],
                         ('SHOP_DISCOUNT_PERCENT', 'SHOP_DISCOUNT'))
        self.assertEqual(core_map[12]['prop_name'],
                         ('BUFF_CHARACTER_PRO_DEF_PERCENT',))
        self.assertEqual(core_map[13]['prop_name'], ('PRESTIGE_RISE_PERCENT',))
        two_talent = p8_mingge.attr2talent(tw)
        self.assertEqual(len(two_talent), 12)
        flattened = []
        for attr_id, row in two_talent.items():
            self.assertEqual(row['attr_id'], attr_id)
            self.assertEqual(len(row['talent_ids']), 9)
            flattened.extend(row['talent_ids'])
        self.assertEqual(sorted(flattened), list(range(48, 156)))
        self.assertEqual(two_talent[4]['talent_ids'], tuple(range(48, 57)))
        self.assertEqual(two_talent[14]['talent_ids'], tuple(range(84, 93)))
        self.assertEqual(two_talent[9]['talent_ids'], tuple(range(147, 156)))
        talents = p8_mingge.talents(tw)
        self.assertEqual(sorted(talents), list(range(48, 156)))
        groups = Counter(row['group'] for row in talents.values())
        self.assertEqual(groups, Counter({group: 9 for group in range(1, 13)}))
        levels = [1, 1, 2, 2, 3, 3, 4, 4, 5]
        unlock = [1, 40, 80, 160, 320, 640, 1280, 1920, 2880]
        equip = [40, 80, 160, 320, 640, 1280, 1920, 2880, 3840]
        for group in range(1, 13):
            rows = [talents[tid] for tid in range(48 + (group - 1) * 9,
                                                   48 + group * 9)]
            self.assertEqual([row['level'] for row in rows], levels)
            self.assertEqual([row['unlock_param'][0][1] for row in rows], unlock)
            self.assertEqual([row['equip_param'][0][1] for row in rows], equip)
            for offset, row in enumerate(rows):
                self.assertEqual(row['id'], 48 + (group - 1) * 9 + offset)
                self.assertIn(row['effect'][0], p8_mingge.talent_effects(tw))
        self.assertEqual(talents[48]['position'], (1, 2, 3, 4, 5))
        self.assertEqual(talents[84]['position'], (1,))
        self.assertEqual(talents[85]['position'], (2,))
        self.assertEqual(talents[120]['position'], (3,))
        effects = p8_mingge.talent_effects(tw)
        self.assertEqual(len(effects), 155)
        self.assertEqual(effects[48]['effect_id'], 120288)
        self.assertEqual((effects[84]['other_effect_id'],
                          effects[84]['other_effect_param']), (1, ('7',)))
        self.assertEqual((effects[111]['skill_id'], effects[111]['effect_id']),
                         (10442, 120398))
        self.assertEqual(effects[147]['effect_id'], 120387)
        self.assertEqual(effects[120]['other_effect_param'], ('34',))
        buffs = p8_mingge.buffs(tw)
        self.assertEqual(buffs['120288_1']['DRUG_ADD_PERCENT'], 0.05)
        self.assertEqual(buffs['120359_1']['SPD_RIDE_FAST_RATE'], 0.1)
        self.assertEqual(buffs['120395_1']['forces_id'], tuple(range(4, 21)))
        self.assertEqual(buffs['120395_1']['forces_value'], (0.12,) * 17)
        numeric = set()
        for tid, row in talents.items():
            effect = effects[row['effect'][0]]
            if 'effect_id' in effect:
                buff = buffs.get(f"{effect['effect_id']}_1")
                if buff:
                    numeric.update(key for key, value in buff.items()
                                   if type(value) in (int, float)
                                   and not isinstance(value, bool)
                                   and key not in ('No', 'state_type', 'level', 'type',
                                                   'group', 'rm_cond', 'show', 'imu',
                                                   'blow', 'die_delete',
                                                   'change_battle_space_delete',
                                                   'buff_reduce_level'))
        self.assertEqual(numeric, set(p8_mingge.TALENT_BUFF_FIELDS))

    def test_core_attr_formula_matches_the_client(self):
        tw = self.tw
        rows = p8_mingge.core_attrs(tw)
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows['CHARACTER_CRI_PERCENT']['param_mp'], 0.318)
        self.assertEqual(rows['power_noon']['param_n'], 100.0)
        self.assertEqual(p8_mingge.core_attr_cal(tw, 'MISSING', {3: 100}), 0)
        self.assertEqual(p8_mingge.core_attr_cal(tw, 'CHARACTER_CRI_PERCENT', {}), 0)
        cri = p8_mingge.core_attr_cal(tw, 'CHARACTER_CRI_PERCENT', {3: 100})
        expected_cri = math.atan(math.sqrt(abs(0.5 * 100)) / 100.0) * 0.318
        self.assertAlmostEqual(cri, expected_cri)
        hp_row = rows['CHARACTER_HP_MAX_PERCENT']
        hp = p8_mingge.core_attr_cal(tw, 'CHARACTER_HP_MAX_PERCENT', {29: 80, 10: 20})
        expected_hp = math.atan(math.sqrt(abs(0.8 * 80) + abs(0.2 * 20))
                                / 100.0) * 0.318
        self.assertAlmostEqual(hp, expected_hp)
        self.assertEqual(hp_row['char_attri_1'], 29)
        noon = p8_mingge.core_attr_cal(tw, 'power_noon', {6: 100})
        self.assertAlmostEqual(noon, math.atan(math.sqrt(100.0) / 100.0) * 254.0)
        values = p8_mingge.core_attr_values(tw, {3: 100, 29: 80, 10: 20})
        expected_keys = {row['prop_name_value'] for row in rows.values()
                         if row.get('prop_name_value')}
        self.assertEqual(set(values), expected_keys)
        self.assertNotIn('power_noon', values)
        self.assertAlmostEqual(values['CHARACTER_CRI'], cri)
        self.assertAlmostEqual(values['CHARACTER_HP_MAX'], hp)
        self.assertAlmostEqual(values['CHARACTER_ATK_ADD'],
                               p8_mingge.core_attr_cal(tw, 'CHARACTER_P_ATK_PERCENT',
                                                       {3: 100, 29: 80, 10: 20}))

    def test_npc_follow_lingxi_and_config_accessor(self):
        tw = self.tw
        self.assertEqual(sorted(tw.rows['npc_follow_lingxi']), [1])
        self.assertEqual(tw.rows['npc_follow_lingxi'][1]['respond_time'], 10)
        self.assertEqual(p8_mingge.lingxi_config(tw),
                         {'respond_time': 10, 'send_request_time': 10,
                          'interact_time': 60, 'interact_distance': 8})
        self.assertIsNone(p8_mingge.lingxi_config(None))
        self.assertIsNone(p8_mingge.lingxi_config(SimpleNamespace(rows={})))
        for bad in ({}, {'respond_time': '10', 'send_request_time': 10,
                         'interact_time': 60, 'interact_distance': 8},
                    {'respond_time': 10, 'send_request_time': 10,
                     'interact_time': 60, 'interact_distance': -1}):
            fake = SimpleNamespace(rows={'npc_follow_lingxi': {1: bad}})
            self.assertIsNone(p8_mingge.lingxi_config(fake))
        fake = SimpleNamespace(rows={'npc_follow_lingxi': {
            1: {'respond_time': 5, 'send_request_time': 6,
                'interact_time': 7, 'interact_distance': 8}}})
        self.assertEqual(p8_mingge.lingxi_config(fake),
                         {'respond_time': 5, 'send_request_time': 6,
                          'interact_time': 7, 'interact_distance': 8})


class SchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children,
                                             ROOT: sync_mingge.ROOTS[ROOT]})

    def test_roots_and_permissions_match_the_tw_declaration(self):
        self.assertEqual(ROOT, 'character')
        self.assertEqual(set(sync_mingge.ROOTS), {ROOT})
        self.assertEqual(sync_mingge.PERMISSIONS_GROUPS, {
            'character': ('avatar/character.CharacterProp',
                          'other_avatar/character.CharacterProp')})
        doc = property_schema()
        prefix = 'hexm/common/property_define/'
        members = {}
        for ref in sync_mingge.PERMISSIONS_GROUPS['character']:
            module, name = ref.rsplit('.', 1)
            classes = doc['modules'][prefix + module + '.py']['classes']
            cls = next(c for c in classes if c['name'] == name)
            for prop in cls['properties']:
                members[prop['name']] = prop
        root_rule = sync_mingge.ROOTS[ROOT]
        self.assertEqual(int(root_rule.flags),
                         doc['root_entities']['avatar']['properties']['character']
                         ['flag_mask'] & int(SUPPORTED))
        self.assertEqual(set(root_rule.children), set(members))
        self.assertEqual(set(root_rule.children), set(sync_mingge.defaults()))
        for name, rule in root_rule.children.items():
            self.assertEqual(int(rule.flags),
                             members[name]['flag_mask'] & int(SUPPORTED), name)
        face = root_rule.children['faces'].item
        self.assertEqual(set(face.children), {'ID', 'passive_skill_id'})
        self.assertEqual(face.children['ID'].flags,
                         root_rule.children['faces'].item.children['ID'].flags)
        self.assertEqual(int(face.flags), 10)
        # verify_permissions uses _GROUPS to check direct children; patch it
        # exactly as Merger will register the group.
        old = tw_permissions._GROUPS.get('character')
        tw_permissions._GROUPS['character'] = sync_mingge.PERMISSIONS_GROUPS['character']
        tw_permissions._members.cache_clear()
        try:
            tw_permissions.verify_permissions(self.schema)
            merged = tw_permissions._members('character')
            self.assertEqual(set(merged), set(root_rule.children))
        finally:
            if old is None:
                tw_permissions._GROUPS.pop('character', None)
            else:
                tw_permissions._GROUPS['character'] = old
            tw_permissions._members.cache_clear()

    def test_defaults_restore_and_validation(self):
        self.assertEqual(set(sync_mingge.defaults()),
                         set(sync_mingge.ROOTS[ROOT].children))
        self.assertEqual(sync_mingge.defaults()['ability_points'], 0)
        self.assertEqual(sync_mingge.defaults()['character_tag_use'], -1)
        self.assertEqual(sync_mingge.defaults()['character_meet_level'], 2)
        self.assertEqual(sync_mingge.defaults()['character_meet_read_priority'], 1)
        self.assertIs(sync_mingge.defaults()['show_faces'], False)
        d1 = sync_mingge.defaults()
        d1['faces'][1] = {'ID': 1, 'passive_skill_id': ''}
        self.assertEqual(sync_mingge.defaults()['faces'], {})
        self.assertIs(sync_mingge.initialize, sync_mingge.restore)
        data = {'character': {'ability_points': 7, 'targets': [2],
                              'target_zidingyi': '遊歷',
                              'faces': {101: {'ID': 101}}}}
        root = sync_mingge.restore(data, self.tw)
        self.assertIs(root, data['character'])
        self.assertEqual(root['ability_points'], 7)
        self.assertEqual(root['used_ability_points'], {})
        self.assertEqual(root['targets'], [2])
        self.assertEqual(root['target_zidingyi'], '遊歷')
        self.assertEqual(root['faces'][101],
                         {'ID': 101, 'passive_skill_id': ''})
        self.assertEqual(root['character_tag_use'], -1)
        snapshot = copy.deepcopy(root)
        self.assertIs(sync_mingge.restore(data), root)
        self.assertEqual(root, snapshot)
        empty = {}
        sync_mingge.restore(empty)
        self.assertEqual(empty[ROOT], sync_mingge.defaults())
        broken = {'character': None}
        self.assertEqual(sync_mingge.restore(broken), sync_mingge.defaults())
        sync_mingge.ROOTS[ROOT].validate(sync_mingge.defaults())
        full = root_state(
            character_values={1: 10, 25: -5},
            character_values_has_get=[1],
            merit_point={1: 3},
            ability_points=2,
            used_ability_points={1: 5},
            init_flags={1: 1},
            targets=[1],
            target_zidingyi='x',
            target_finish_map={1: 100, 'x': 200},
            target_zidingyi_bg={'x': 1},
            talent={1: 48},
            unlock_talent={48: 1},
            faces={101: {'ID': 101, 'passive_skill_id': ''}},
            character_meet_candidates={1: 2},
            character_values_by_buff={1: 1},
            character_tag_use=3,
            equip_faces={1: 101},
            show_faces=True)
        self.schema.validate({'base': {'level': 1}, ROOT: full})
        props = Properties(1, self.schema, LIVE_VERSION,
                           {'base': {'level': 1}, ROOT: full})
        store = props.snapshot_root(ROOT, View.STORE)
        self.assertNotIn('character_meet_candidates', store)
        self.assertEqual(store['character_values'], {1: 10, 25: -5})
        self.assertEqual(store['faces'][101]['ID'], 101)
        self.assertEqual(store['equip_faces'], {1: 101})
        self.assertTrue(store['show_faces'])
        owner = props.snapshot_root(ROOT, View.OWNER)
        self.assertEqual(owner['character_meet_candidates'], {1: 2})
        self.assertEqual(owner['ability_points'], 2)
        self.assertNotIn(ROOT, props.snapshot(View.OBSERVER))
        for bad in ({'ability_points': '0'}, {'ability_points': True},
                    {'equip_faces': {1: 'x'}}, {'show_faces': 1},
                    {'faces': {1: {'ID': 1, 'passive_skill_id': 2}}},
                    {'targets': ['x']}, {'character_values': {1: 'x'}},
                    {'talent': {1: 48, 'x': 1}}):
            with self.assertRaises(ValueError):
                sync_mingge.ROOTS[ROOT].validate({**sync_mingge.defaults(), **bad})

    def test_ready_and_registry_catalog_routes(self):
        props = SimpleNamespace(schema=self.schema)
        player = SimpleNamespace(actor=SimpleNamespace(properties=props))
        self.assertTrue(p8_mingge.ready(player))
        live_props = SimpleNamespace(schema=LIVE)
        self.assertFalse(p8_mingge.ready(
            SimpleNamespace(actor=SimpleNamespace(properties=live_props))))
        self.assertFalse(p8_mingge.ready(SimpleNamespace(actor=None)))
        self.assertFalse(p8_mingge.ready(object()))
        catalog = RpcCatalog.load(EXPORT)
        registry = Registry(catalog=catalog).current
        self.assertEqual(set(registry.modules['imp_p8_mingge']), set(NAMES))
        self.assertIn('character_get_core_data', registry.modules['imp_attr'])
        self.assertNotIn('character_get_core_data',
                         registry.modules['imp_p8_mingge'])
        indices = {
            'character_add_ability_point': 2039385977,
            'character_reset_ability_point': 1499047330,
            'character_reset_value': 462292199,
            'character_confirm_yushe': 686185500,
            'character_confirm_zidingyi': 509832681,
            'character_finish_new_progress': 1568652740,
            'character_unlock_talent': 513424871,
            'character_equip_talent': 1899337459,
            'character_talent_swap': 276591176,
            'character_equip_face': 549450717,
            'character_show_faces': 1831701553,
            'rpc_npc_token_apply_to_lingxi': 311021815,
            'rpc_npc_token_reply_lingxi_apply': 885917082,
        }
        for name in NAMES:
            method = catalog.by_name[name]
            route = registry.by_name[name]
            self.assertEqual(method.index, indices[name])
            self.assertEqual(route.requires, 'catalog')
            self.assertTrue(route.signatures.issubset(set(method.sampled_arities)))
            self.assertEqual(route.arity, (0,) if name in (
                'character_reset_ability_point', 'character_finish_new_progress',
                'character_show_faces') else
                ((2,) if name in ('character_confirm_zidingyi',
                                  'character_equip_talent',
                                  'character_talent_swap',
                                  'character_equip_face') else (1,)))


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_parse_add_data_shapes_and_rejections(self):
        self.assertEqual(p8_mingge.parse_add_data(4), [(4, 1)])
        self.assertEqual(p8_mingge.parse_add_data({'attr': 4, 'num': 2}), [(4, 2)])
        self.assertEqual(p8_mingge.parse_add_data({'attr_id': 4}), [(4, 1)])
        self.assertEqual(p8_mingge.parse_add_data({'4': 2, '5': 1}),
                         [(4, 2), (5, 1)])
        self.assertEqual(p8_mingge.parse_add_data({'4': {'num': 2}}), [(4, 2)])
        self.assertEqual(p8_mingge.parse_add_data({'attr': {4: 2, 5: 1}}),
                         [(4, 2), (5, 1)])
        self.assertEqual(p8_mingge.parse_add_data([4, 5]), [(4, 1), (5, 1)])
        self.assertEqual(p8_mingge.parse_add_data([(4, 2), {'attr': 4, 'count': 1}]),
                         [(4, 3)])
        for bad in (None, True, False, 0, -1, '4', 4.0, [], (), {}, ['4'],
                    [-1], [True], [4, -1], [(4, 0)], [{'attr': 4, 'num': 0}],
                    {'attr': 4, 'num': True}, {'0': 1}, {'x': 1}, {'4': 0}):
            self.assertIsNone(p8_mingge.parse_add_data(bad), repr(bad))

    def test_add_and_reset_ability_point(self):
        state = {'character': root_state(ability_points=2,
                                         character_values={4: 1})}
        result = p8_mingge.add_ability_point(state, self.tw, 4)
        self.assertEqual(result, {'event': 5, 'error_code': 0,
                                  'data': {'attr': {4: 1}}})
        root = state['character']
        self.assertEqual(root['character_values'], {4: 2})
        self.assertEqual(root['used_ability_points'], {4: 1})
        self.assertEqual(root['ability_points'], 1)
        state = {'character': root_state(ability_points=3)}
        result = p8_mingge.add_ability_point(state, self.tw, {'4': 1, '5': 2})
        self.assertEqual(result['data'], {'attr': {4: 1, 5: 2}})
        self.assertEqual(state['character']['ability_points'], 0)
        self.assertEqual(state['character']['character_values'], {4: 1, 5: 2})
        self.assertEqual(state['character']['used_ability_points'], {4: 1, 5: 2})
        # rejected shapes/attributes do not mutate state
        for raw, code in ((None, 800042), (17, 800042), (999, 800042),
                          (True, 800042), ({'x': 1}, 800042), ({'1' * 5000: 1}, 800042)):
            clean = {'character': root_state(ability_points=2)}
            snapshot = copy.deepcopy(clean)
            result = p8_mingge.add_ability_point(clean, self.tw, raw)
            self.assertEqual((result['event'], result['error_code']), (5, code))
            self.assertEqual(clean, snapshot)
        clean = {'character': root_state(ability_points=1)}
        self.assertEqual(p8_mingge.add_ability_point(clean, self.tw, {4: 2})['error_code'],
                         800043)
        self.assertEqual(clean['character']['ability_points'], 1)
        self.assertEqual(clean['character']['character_values'], {})
        clean = {'character': root_state(ability_points=5,
                                         character_values={4: 9998})}
        self.assertEqual(p8_mingge.add_ability_point(clean, self.tw, {4: 2})['error_code'],
                         800044)
        self.assertEqual(clean['character']['character_values'], {4: 9998})
        self.assertEqual(clean['character']['ability_points'], 5)
        self.assertEqual(p8_mingge.add_ability_point(clean, self.tw, {4: 1})['error_code'],
                         0)
        self.assertEqual(clean['character']['character_values'], {4: 9999})
        self.assertEqual(clean['character']['ability_points'], 4)
        # 协作 (11) has no up_limit key
        clean = {'character': root_state(ability_points=1,
                                         character_values={11: 9999})}
        self.assertEqual(p8_mingge.add_ability_point(clean, self.tw, 11)['error_code'],
                         0)
        self.assertEqual(clean['character']['character_values'], {11: 10000})
        # reset: free diamonds first, then paid; used cleared; points returned
        state = {'base': {'free_diamond': 100, 'diamond': 950},
                 'character': root_state(ability_points=1,
                                         used_ability_points={4: 2, 5: 1},
                                         character_values={4: 3, 5: 2})}
        result = p8_mingge.reset_ability_point(state, self.tw)
        self.assertEqual(result, {'event': 7, 'error_code': 0,
                                  'data': {'attr': {4: -2, 5: -1}}})
        self.assertEqual(state['base'], {'free_diamond': 0, 'diamond': 50})
        self.assertEqual(state['character']['character_values'], {4: 1, 5: 1})
        self.assertEqual(state['character']['used_ability_points'], {})
        self.assertEqual(state['character']['ability_points'], 4)
        # insufficient diamonds: no partial deduction and no state change
        state = {'base': {'free_diamond': 100, 'diamond': 899},
                 'character': root_state(ability_points=0,
                                         used_ability_points={4: 2},
                                         character_values={4: 2})}
        snapshot = copy.deepcopy(state)
        result = p8_mingge.reset_ability_point(state, self.tw)
        self.assertEqual((result['event'], result['error_code']), (7, 800045))
        self.assertEqual(state, snapshot)
        state = {'character': root_state(used_ability_points={4: 1},
                                         character_values={4: 1})}
        self.assertEqual(p8_mingge.reset_ability_point(state, self.tw)['error_code'],
                         800045)
        # empty/irrelevant used entries: no-op, never charge
        state = {'base': {'free_diamond': 0, 'diamond': 0},
                 'character': root_state(used_ability_points={17: 5, 999: 1, 4: 0})}
        snapshot = copy.deepcopy(state)
        result = p8_mingge.reset_ability_point(state, self.tw)
        self.assertEqual(result, {'event': 7, 'error_code': 0,
                                  'data': {'attr': {}}})
        self.assertEqual(state, snapshot)
        # optional character_ability_reset row overrides the 1000 fallback
        fake = SimpleNamespace(rows={'character_attr': self.tw.rows['character_attr'],
                                     'character_ability_reset': {
                                         1: {'param_id': 1, 'xiaohao_yuanbao': 500}}})
        self.assertEqual(p8_mingge.ability_reset_cost(fake), 500)
        state = {'base': {'free_diamond': 0, 'diamond': 500},
                 'character': root_state(used_ability_points={4: 1},
                                         character_values={4: 5})}
        self.assertEqual(p8_mingge.reset_ability_point(state, fake)['error_code'], 0)
        self.assertEqual(state['base']['diamond'], 0)
        self.assertEqual(state['character']['character_values'], {4: 4})

    def test_reset_value_deducts_reset_items_in_index_order(self):
        stack_a, stack_b = 'a' * 24, 'b' * 24
        state = {'character': root_state(character_values={17: 150}),
                 'normal_stuffs_data': bag_state((stack_a, 2, 2), (stack_b, 1, 3))}
        result = p8_mingge.reset_value(state, self.tw, 17)
        self.assertEqual(result, {'event': 10, 'error_code': 0,
                                  'data': {'attr': {17: -150}, 'attr_id': 17,
                                           'value': 0}})
        self.assertEqual(state['character']['character_values'], {17: 0})
        bag = state['normal_stuffs_data']
        self.assertEqual(bag['capacity'], 200)
        self.assertEqual(bag[stack_a]['wrap_count'], 1)
        self.assertNotIn(stack_b, bag)
        self.assertEqual(state['normal_stuffs_data'],
                         {'capacity': 200, 'a' * 24: {
                             'No': 301140, 'index': 2, 'wrap_count': 1,
                             'stuff_add_ts': 0}})
        # exact band 101..300 for 17 costs 4; negative values use abs()
        for value, cost in ((100, 2), (101, 4), (300, 4), (301, 6), (1000, 8),
                            (1001, 10), (-150, 4)):
            self.assertEqual(p8_mingge._reset_band_cost(
                p8_mingge.attributes(self.tw)[17]['reset_item_num'], value), cost)
        self.assertEqual(p8_mingge._reset_band_cost(
            p8_mingge.attributes(self.tw)[18]['reset_item_num'], 150), 2)
        # 18 costs 2 at 150; deducts across stacks
        state = {'character': root_state(character_values={18: -150}),
                 'normal_stuffs_data': bag_state((stack_a, 2, 1), (stack_b, 1, 5))}
        self.assertEqual(p8_mingge.reset_value(state, self.tw, 18)['error_code'], 0)
        self.assertEqual(state['character']['character_values'], {18: 0})
        self.assertEqual(state['normal_stuffs_data'][stack_b]['wrap_count'], 3)
        self.assertEqual(state['normal_stuffs_data'][stack_a]['wrap_count'], 1)
        # insufficient items, malformed bag and missing bag leave state intact
        for bag in (bag_state((stack_a, 1, 3)), None,
                    bag_state((stack_a, 1, 0)),
                    {stack_a: {'No': 301140, 'wrap_count': 100}}):
            state = {'character': root_state(character_values={17: 150})}
            if bag is not None:
                state['normal_stuffs_data'] = bag
            snapshot = copy.deepcopy(state)
            result = p8_mingge.reset_value(state, self.tw, 17)
            self.assertEqual((result['event'], result['error_code']),
                             (10, 20), repr(bag))
            self.assertEqual(state, snapshot)
        # row gates and value gates
        for attr_idx in (None, '17', True, 1, 23, 999):
            state = {'character': root_state(character_values={17: 150}),
                     'normal_stuffs_data': bag_state((stack_a, 1, 10))}
            snapshot = copy.deepcopy(state)
            result = p8_mingge.reset_value(state, self.tw, attr_idx)
            self.assertEqual((result['event'], result['error_code']),
                             (10, 18), repr(attr_idx))
            self.assertEqual(state, snapshot)
        for value in (0, 10000):
            state = {'character': root_state(character_values={17: value}),
                     'normal_stuffs_data': bag_state((stack_a, 1, 10))}
            snapshot = copy.deepcopy(state)
            result = p8_mingge.reset_value(state, self.tw, 17)
            self.assertEqual((result['event'], result['error_code']),
                             (10, 19), str(value))
            self.assertEqual(state, snapshot)

    def test_core_data_helpers_are_pure(self):
        values = {3: 100, 29: 80, 10: 20}
        snapshot = dict(values)
        first = p8_mingge.core_attr_values(self.tw, values)
        second = p8_mingge.core_attr_values(self.tw, values)
        self.assertEqual(first, second)
        self.assertEqual(values, snapshot)
        self.assertEqual(p8_mingge.core_attr_cal(self.tw, 'CHARACTER_CRI_PERCENT',
                                                 None), 0)

    def test_yushe_zidingyi_and_new_progress(self):
        state = {'character': root_state()}
        result = p8_mingge.confirm_yushe(state, self.tw, 1)
        self.assertEqual(result, {'event': 0, 'error_code': 0,
                                  'data': {'tid': 1, 'targets': [1],
                                           'target_zidingyi': ''}})
        self.assertEqual(state['character']['targets'], [1])
        self.assertEqual(state['character']['target_zidingyi'], '')
        snapshot = copy.deepcopy(state)
        result = p8_mingge.confirm_yushe(state, self.tw, 2)
        self.assertEqual(result['error_code'], 26)
        self.assertEqual(state, snapshot)
        state = {'character': root_state(target_finish_map={2: 123})}
        self.assertEqual(p8_mingge.confirm_yushe(state, self.tw, 2)['error_code'], 23)
        for bad in (None, 0, -1, '1', True):
            clean = {'character': root_state()}
            snapshot = copy.deepcopy(clean)
            result = p8_mingge.confirm_yushe(clean, self.tw, bad)
            self.assertEqual((result['event'], result['error_code']),
                             (0, 800034), repr(bad))
            self.assertEqual(clean, snapshot)
        fake = SimpleNamespace(rows={'character_yushe_data': {1: {}, 2: {}}})
        clean = {'character': root_state()}
        self.assertEqual(p8_mingge.confirm_yushe(clean, fake, 3)['error_code'],
                         800034)
        self.assertEqual(p8_mingge.confirm_yushe(clean, fake, 2)['error_code'], 0)
        # zidingyi
        state = {'character': root_state()}
        result = p8_mingge.confirm_zidingyi(state, self.tw, '闖蕩江湖', 2)
        self.assertEqual(result, {'event': 1, 'error_code': 0,
                                  'data': {'tid': 2, 'targets': [2],
                                           'target_zidingyi': '闖蕩江湖'}})
        self.assertEqual(state['character']['targets'], [2])
        self.assertEqual(state['character']['target_zidingyi'], '闖蕩江湖')
        self.assertEqual(state['character']['target_zidingyi_bg'], {'闖蕩江湖': 2})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.confirm_zidingyi(
            state, self.tw, '闖蕩江湖', 2)['error_code'], 24)
        self.assertEqual(state, snapshot)
        state = {'character': root_state()}
        result = p8_mingge.confirm_zidingyi(state, self.tw, '', 3)
        self.assertEqual(result['error_code'], 0)
        self.assertEqual(state['character']['target_zidingyi'], '')
        self.assertEqual(state['character']['targets'], [3])
        self.assertEqual(state['character']['target_zidingyi_bg'], {})
        state = {'character': root_state(target_finish_map={2: 1})}
        self.assertEqual(p8_mingge.confirm_zidingyi(
            state, self.tw, 'x', 2)['error_code'], 115027)
        for text, idx in ((None, 2), (123, 2), ('x' * 65, 2), ('a\x00b', 2),
                          ('x', None), ('x', 0), ('x', '2'), ('x', True)):
            clean = {'character': root_state()}
            snapshot = copy.deepcopy(clean)
            result = p8_mingge.confirm_zidingyi(clean, self.tw, text, idx)
            self.assertEqual((result['event'], result['error_code']),
                             (1, 800037), (repr(text)[:20], repr(idx)))
            self.assertEqual(clean, snapshot)
        clean = {'character': root_state()}
        self.assertEqual(p8_mingge.confirm_zidingyi(
            clean, self.tw, 'x' * 64, 1)['error_code'], 0)
        fake = SimpleNamespace(rows={'character_yushe_data': {1: {}}})
        clean = {'character': root_state()}
        self.assertEqual(p8_mingge.confirm_zidingyi(
            clean, fake, 'x', 2)['error_code'], 800037)
        # finish_new_progress
        state = {'character': root_state()}
        result = p8_mingge.finish_new_progress(state, self.tw)
        self.assertEqual(result, {'event': 6, 'error_code': 0,
                                  'data': {'is_reward': True, 'attr': {}}})
        self.assertEqual(state['character']['new_progress_state'], 1)
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.finish_new_progress(state, self.tw), result)
        self.assertEqual(state, snapshot)
        state = {}
        self.assertEqual(p8_mingge.finish_new_progress(state, self.tw)['error_code'], 0)
        self.assertEqual(state['character']['new_progress_state'], 1)


class TalentRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_unlock_talent(self):
        state = {'character': root_state(character_values={4: 40})}
        result = p8_mingge.unlock_talent(state, self.tw, 48)
        self.assertEqual(result, {'event': 12, 'error_code': 0, 'data': 48})
        self.assertEqual(state['character']['unlock_talent'], {48: 1})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.unlock_talent(state, self.tw, 48),
                         {'event': 12, 'error_code': 18, 'data': 48})
        self.assertEqual(state, snapshot)
        for tid, code, data in ((999, 14, 999), ('48', 14, 0), (47, 14, 47)):
            clean = {'character': root_state(character_values={4: 40})}
            snap = copy.deepcopy(clean)
            result = p8_mingge.unlock_talent(clean, self.tw, tid)
            self.assertEqual((result['event'], result['error_code'],
                              result['data']), (12, code, data))
            self.assertEqual(clean, snap)
        clean = {'character': root_state(character_values={4: 0})}
        self.assertEqual(p8_mingge.unlock_talent(clean, self.tw, 48),
                         {'event': 12, 'error_code': 17, 'data': 48})
        # unlock uses unlock_param (49 needs 40), not equip_param (80)
        state = {'character': root_state(character_values={4: 40})}
        self.assertEqual(p8_mingge.unlock_talent(state, self.tw, 49)['error_code'], 0)
        self.assertEqual(state['character']['unlock_talent'], {49: 1})

    def test_equip_talent_gates_merge_and_mutex(self):
        state = {'character': root_state(character_values={4: 40},
                                         unlock_talent={48: 1})}
        result = p8_mingge.equip_talent(state, self.tw, 1, 48)
        self.assertEqual(result, {'event': 8, 'error_code': 0,
                                  'data': {'pos': 1, 'talent_id': 48}})
        self.assertEqual(state['character']['talent'], {1: 48})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 48), result)
        self.assertEqual(state, snapshot)
        # position gates
        for pos in (0, 6, None, '1', True):
            clean = {'character': root_state(character_values={4: 40},
                                             unlock_talent={48: 1})}
            self.assertEqual(p8_mingge.equip_talent(clean, self.tw, pos, 48)
                             ['error_code'], 15, repr(pos))
        for tid in (999, '48', None):
            clean = {'character': root_state(character_values={4: 40},
                                             unlock_talent={48: 1})}
            self.assertEqual(p8_mingge.equip_talent(clean, self.tw, 1, tid)
                             ['error_code'], 14, repr(tid))
        # locked talent (even if thresholds are met)
        clean = {'character': root_state(character_values={4: 3840})}
        self.assertEqual(p8_mingge.equip_talent(clean, self.tw, 1, 56)
                         ['error_code'], 16)
        # equip_param unmet (49 unlock 40, equip 80)
        clean = {'character': root_state(character_values={4: 40},
                                         unlock_talent={49: 1})}
        self.assertEqual(p8_mingge.equip_talent(clean, self.tw, 1, 49)
                         ['error_code'], 17)
        # position tuple restriction: 84 only pos 1; 120 only pos 3
        state = {'character': root_state(character_values={4: 40, 14: 40, 8: 40},
                                         unlock_talent={84: 1, 120: 1})}
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 2, 84)
                         ['error_code'], 15)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 84)
                         ['error_code'], 0)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 120)
                         ['error_code'], 15)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 3, 120)
                         ['error_code'], 0)
        # group 1 exclusivity: 48 at pos1, 49 at pos2 rejected; override same slot allowed
        state = {'character': root_state(character_values={4: 3840},
                                         unlock_talent={48: 1, 49: 1})}
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 48)
                         ['error_code'], 0)
        result = p8_mingge.equip_talent(state, self.tw, 2, 49)
        self.assertEqual(result['error_code'], 18)
        self.assertEqual(state['character']['talent'], {1: 48})
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 2, 48)
                         ['error_code'], 18)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 49)
                         ['error_code'], 0)
        self.assertEqual(state['character']['talent'], {1: 49})
        # different group replaces the occupant at the same slot
        state = {'character': root_state(character_values={4: 40, 6: 40},
                                         unlock_talent={48: 1, 138: 1})}
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 48)
                         ['error_code'], 0)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, 138)
                         ['error_code'], 0)
        self.assertEqual(state['character']['talent'], {1: 138})
        # -1 unequips; missing slot is an idempotent no-op
        result = p8_mingge.equip_talent(state, self.tw, 1, -1)
        self.assertEqual(result, {'event': 8, 'error_code': 0,
                                  'data': {'pos': 1, 'talent_id': -1}})
        self.assertEqual(state['character']['talent'], {})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 1, -1), result)
        self.assertEqual(state, snapshot)
        self.assertEqual(p8_mingge.equip_talent(state, self.tw, 0, -1)
                         ['error_code'], 15)

    def test_swap_talent(self):
        state = {'character': root_state(talent={1: 48, 2: 57})}
        result = p8_mingge.swap_talent(state, self.tw, 1, 2)
        self.assertEqual(result, {'event': 13, 'error_code': 0,
                                  'data': {'pos1': 1, 'pos2': 2}})
        self.assertEqual(state['character']['talent'], {1: 57, 2: 48})
        # empty destination moves and clears the source
        state = {'character': root_state(talent={1: 48})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)['error_code'], 0)
        self.assertEqual(state['character']['talent'], {2: 48})
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 2, 1)['error_code'], 0)
        self.assertEqual(state['character']['talent'], {1: 48})
        # both empty: no-op success
        state = {'character': root_state()}
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2),
                         {'event': 13, 'error_code': 0,
                          'data': {'pos1': 1, 'pos2': 2}})
        self.assertEqual(state, snapshot)
        # invalid positions and equal slots
        for pos1, pos2 in ((1, 1), (0, 2), (6, 2), (None, 2), ('1', 2), (True, 2)):
            clean = {'character': root_state(talent={1: 48})}
            snap = copy.deepcopy(clean)
            result = p8_mingge.swap_talent(clean, self.tw, pos1, pos2)
            self.assertEqual((result['event'], result['error_code']),
                             (13, 21), (repr(pos1), repr(pos2)))
            self.assertEqual(clean, snap)
        # position tuple compatibility
        state = {'character': root_state(talent={1: 84})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)
                         ['error_code'], 21)
        self.assertEqual(state['character']['talent'], {1: 84})
        state = {'character': root_state(talent={1: 120, 2: 48})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 3)
                         ['error_code'], 0)
        self.assertEqual(state['character']['talent'], {3: 120, 2: 48})
        state = {'character': root_state(talent={1: 84, 2: 48})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)
                         ['error_code'], 21)
        # unknown talent and conflicting groups/talents
        state = {'character': root_state(talent={1: 999})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)
                         ['error_code'], 14)
        state = {'character': root_state(talent={1: 48, 2: 49})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)
                         ['error_code'], 18)
        state = {'character': root_state(talent={1: 48, 3: 49})}
        self.assertEqual(p8_mingge.swap_talent(state, self.tw, 1, 2)
                         ['error_code'], 18)
        self.assertEqual(state['character']['talent'], {1: 48, 3: 49})

    def test_talent_attr_bonus_points_and_groups(self):
        self.assertEqual(p8_mingge.talent_attr_bonus({}, self.tw), {})
        self.assertEqual(p8_mingge.talent_attr_bonus({'character': {}}, self.tw), {})
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 48}}, self.tw),
                         {'DRUG_ADD_PERCENT': 5})
        self.assertEqual(p8_mingge.talent_attr_bonus(
            {'character': {'talent': {1: 48}}}, self.tw),
            {'DRUG_ADD_PERCENT': 5})
        # two groups, including the 17-force buff tuple
        state = {'character': root_state(talent={
            1: 146, 2: 119, 3: 56, 4: 155, 5: 57})}
        expected = {'QP_RECOVERY_RATE': 12, 'SPD_RIDE_FAST_RATE': 10,
                    'DRUG_ADD_PERCENT': 45, 'FOOD_ADD_PERCENT': 10}
        expected.update({f'FORCES_{fid}': 12 for fid in range(4, 21)})
        snapshot = copy.deepcopy(state)
        bonus = p8_mingge.talent_attr_bonus(state, self.tw)
        self.assertEqual(bonus, expected)
        self.assertEqual(p8_mingge.talent_attr_bonus(state, self.tw), bonus)
        self.assertEqual(state, snapshot)
        # group 3 dual numeric fields, group 10 adventure, group 12 forces level 1
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 71}}, self.tw),
                         {'ENDURE_REDUCE_PERCENT': 55, 'ENDURE_DIE_PERCENT': 20})
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 129}}, self.tw),
                         {'ADVENTURE_PERCENTAGE': 10})
        forces3 = p8_mingge.talent_attr_bonus({'talent': {1: 147}}, self.tw)
        self.assertEqual(forces3, {f'FORCES_{fid}': 3 for fid in range(4, 21)})
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 66}}, self.tw),
                         {'ENDURE_REDUCE_PERCENT': 10})
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 75}}, self.tw),
                         {'EXP_ADD_PERCENT': 3})
        self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: 138}}, self.tw),
                         {'QP_RECOVERY_RATE': 2})
        # effects without numeric buff fields contribute nothing
        for tid in (84, 93, 102, 111, 120):
            self.assertEqual(p8_mingge.talent_attr_bonus({'talent': {1: tid}},
                                                         self.tw), {}, tid)
        # same group: first equipped slot wins (deterministic by pos)
        self.assertEqual(p8_mingge.talent_attr_bonus(
            {'talent': {1: 56, 2: 48}}, self.tw), {'DRUG_ADD_PERCENT': 45})
        self.assertEqual(p8_mingge.talent_attr_bonus(
            {'talent': {1: 48, 2: 56}}, self.tw), {'DRUG_ADD_PERCENT': 5})
        # invalid entries are ignored
        self.assertEqual(p8_mingge.talent_attr_bonus(
            {'talent': {1: 999, 'x': 48, 2: '48'}}, self.tw), {})
        self.assertEqual(p8_mingge.talent_attr_bonus(None, self.tw), {})


class FaceRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_equip_face_and_show_faces(self):
        faces = {101: {'ID': 101, 'passive_skill_id': ''},
                 102: {'ID': 102, 'passive_skill_id': 'skill'}}
        state = {'character': root_state(faces=copy.deepcopy(faces))}
        result = p8_mingge.equip_face(state, self.tw, 1, 101)
        self.assertEqual(result, {'event': 9, 'error_code': 0,
                                  'data': {'pos': 1, 'face_id': 101}})
        self.assertEqual(state['character']['equip_faces'], {1: 101})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 1, 101), result)
        self.assertEqual(state, snapshot)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 2, 101)
                         ['error_code'], 15)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 1, 102)
                         ['error_code'], 0)
        self.assertEqual(state['character']['equip_faces'], {1: 102})
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 1, 1)
                         ['error_code'], 17)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 1, 999)
                         ['error_code'], 14)
        for pos in (0, 7, None, '1', True):
            clean = {'character': root_state(faces=copy.deepcopy(faces))}
            self.assertEqual(p8_mingge.equip_face(clean, self.tw, pos, 101)
                             ['error_code'], 16, repr(pos))
        for face_id in (0, -2, None, '101', True):
            clean = {'character': root_state(faces=copy.deepcopy(faces))}
            self.assertEqual(p8_mingge.equip_face(clean, self.tw, 1, face_id)
                             ['error_code'], 14, repr(face_id))
        result = p8_mingge.equip_face(state, self.tw, 1, -1)
        self.assertEqual(result, {'event': 9, 'error_code': 0,
                                  'data': {'pos': 1, 'face_id': -1}})
        self.assertEqual(state['character']['equip_faces'], {})
        snapshot = copy.deepcopy(state)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 1, -1), result)
        self.assertEqual(state, snapshot)
        self.assertEqual(p8_mingge.equip_face(state, self.tw, 0, -1)
                         ['error_code'], 16)
        fake = SimpleNamespace(rows={'character_face': {101: {}, 102: {}}})
        clean = {'character': root_state(faces=copy.deepcopy(faces))}
        self.assertEqual(p8_mingge.equip_face(clean, fake, 1, 103)
                         ['error_code'], 14)
        self.assertEqual(p8_mingge.equip_face(clean, fake, 1, 101)
                         ['error_code'], 0)
        self.assertEqual(clean['character']['equip_faces'], {1: 101})
        # show_faces toggles
        state = {'character': root_state()}
        self.assertEqual(p8_mingge.show_faces(state, self.tw),
                         {'event': 14, 'error_code': 0,
                          'data': {'show_faces': True}})
        self.assertTrue(state['character']['show_faces'])
        self.assertEqual(p8_mingge.show_faces(state, self.tw)['data'],
                         {'show_faces': False})
        self.assertFalse(state['character']['show_faces'])
        state = {}
        self.assertEqual(p8_mingge.show_faces(state, self.tw)['data'],
                         {'show_faces': True})
        self.assertTrue(state['character']['show_faces'])


class LingxiRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        p8_mingge.clear_pending()

    def tearDown(self):
        p8_mingge.clear_pending()

    def test_apply_pending_expiry_and_owner_payload(self):
        result = p8_mingge.lingxi_apply(self.tw, 5, 1, '甲', now=100.0)
        self.assertEqual(result['errcode'], 0)
        self.assertEqual(result['record'], {
            'npc_id': 5, 'applicant_guid': 1, 'owner_guid': 1,
            'applicant_nickname': '甲', 'created': 100.0})
        self.assertIsNone(result['owner_payload'])
        self.assertEqual(result['payload'], {
            'event': 7, 'errcode': 0, 'data': {'npc_id': 5}, 'npc_id': 5})
        self.assertEqual(p8_mingge.pending_applications(), {5: result['record']})
        duplicate = p8_mingge.lingxi_apply(self.tw, 5, 2, '乙', now=109.0)
        self.assertEqual(duplicate['errcode'], 219101)
        self.assertEqual(duplicate['payload'], {
            'event': 7, 'errcode': 219101, 'data': {}})
        # exact timeout boundary is still pending; beyond expires
        self.assertEqual(p8_mingge.lingxi_apply(
            self.tw, 5, 2, '乙', now=110.0)['errcode'], 219101)
        renewed = p8_mingge.lingxi_apply(self.tw, 5, 2, '乙', now=110.5)
        self.assertEqual(renewed['errcode'], 0)
        self.assertEqual(renewed['record']['applicant_guid'], 2)
        self.assertEqual(renewed['record']['created'], 110.5)
        # owner notification when the owner differs
        p8_mingge.clear_pending()
        owned = p8_mingge.lingxi_apply(self.tw, 6, 1, '甲', owner_guid=2, now=50.0)
        self.assertEqual(owned['errcode'], 0)
        self.assertEqual(owned['owner_payload'], {
            'event': 8, 'errcode': 0, 'data': {'1': {'base': {'nickname': '甲'}}},
            'npc_id': 6})
        self.assertEqual(owned['record']['owner_guid'], 2)
        # invalid arguments and missing config
        p8_mingge.clear_pending()
        for npc_id in (None, 0, -1, '5', True):
            bad = p8_mingge.lingxi_apply(self.tw, npc_id, 1, '甲', now=1.0)
            self.assertEqual(bad['errcode'], 219103)
            self.assertEqual(bad['payload'],
                             {'event': 7, 'errcode': 219103, 'data': {}})
        self.assertEqual(p8_mingge._pending, {})
        fake = SimpleNamespace(rows={})
        self.assertEqual(p8_mingge.lingxi_apply(fake, 5, 1, '甲', now=1.0)
                         ['errcode'], 219103)
        p8_mingge.clear_pending()
        self.assertEqual(p8_mingge.pending_applications(), {})

    def test_reply_parsing_accept_reject_owner_and_timeout(self):
        self.assertEqual(p8_mingge._parse_lingxi_reply(5), (5, True))
        self.assertEqual(p8_mingge._parse_lingxi_reply((5, False)), (5, False))
        self.assertEqual(p8_mingge._parse_lingxi_reply({'npc_id': 5}), (5, True))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'accept': False}), (5, False))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'agree': 1}), (5, True))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'ok': 0}), (5, False))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'errcode': 0}), (5, True))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'errcode': 219104}), (5, False))
        self.assertEqual(p8_mingge._parse_lingxi_reply(
            {'npc_id': 5, 'status': 0}), (5, False))
        self.assertEqual(p8_mingge._parse_lingxi_reply({'id': 5, 'result': 1}),
                         (5, True))
        for bad in (None, {}, {'npc_id': '5'}, {'npc_id': 0},
                    {'npc_id': 5, 'accept': 'yes'},
                    {'npc_id': 5, 'errcode': '0'}, (0, True), True):
            self.assertIsNone(p8_mingge._parse_lingxi_reply(bad), repr(bad))
        p8_mingge.lingxi_apply(self.tw, 5, 1, '甲', now=100.0)
        result = p8_mingge.lingxi_reply(self.tw, {'npc_id': 5, 'accept': True},
                                        1, '甲', now=105.0)
        self.assertEqual(result, {
            'errcode': 0, 'applicant_guid': 1, 'reply_code': 0,
            'accepted': True,
            'payload': {'event': 9, 'errcode': 0, 'data': {
                'nickname': '甲', 'errcode': 0, 'npc_id': 5}},
            'ack': None})
        self.assertEqual(p8_mingge.pending_applications(), {})
        self.assertEqual(p8_mingge.lingxi_reply(
            self.tw, {'npc_id': 5}, 1, '甲', now=106.0)['errcode'], 219103)
        # reject
        p8_mingge.lingxi_apply(self.tw, 5, 1, '甲', now=100.0)
        rejected = p8_mingge.lingxi_reply(self.tw, {'npc_id': 5, 'accept': False},
                                          1, '甲', now=101.0)
        self.assertEqual(rejected['errcode'], 0)
        self.assertEqual(rejected['reply_code'], 219104)
        self.assertEqual(rejected['payload']['data']['errcode'], 219104)
        self.assertEqual(p8_mingge.pending_applications(), {})
        # wrong replier keeps the pending request
        p8_mingge.lingxi_apply(self.tw, 6, 1, '甲', owner_guid=2, now=100.0)
        wrong = p8_mingge.lingxi_reply(self.tw, {'npc_id': 6}, 1, '甲', now=101.0)
        self.assertEqual(wrong['errcode'], 219102)
        self.assertEqual(wrong['payload'], {
            'event': 9, 'errcode': 219102, 'data': {}})
        self.assertIn(6, p8_mingge._pending)
        good = p8_mingge.lingxi_reply(self.tw, {'npc_id': 6, 'accept': True},
                                      2, '乙', now=102.0)
        self.assertEqual(good['errcode'], 0)
        self.assertEqual(good['payload']['data'],
                         {'nickname': '乙', 'errcode': 0, 'npc_id': 6})
        self.assertEqual(good['ack'], {
            'event': 7, 'errcode': 0, 'data': {'npc_id': 6}, 'npc_id': 6})
        self.assertEqual(p8_mingge.pending_applications(), {})
        # expired pending returns INTERACT_TIME_OVER and is dropped
        p8_mingge.lingxi_apply(self.tw, 7, 1, '甲', owner_guid=2, now=100.0)
        expired = p8_mingge.lingxi_reply(self.tw, {'npc_id': 7}, 2, '乙', now=111.0)
        self.assertEqual(expired['errcode'], 219105)
        self.assertEqual(expired['payload'], {
            'event': 9, 'errcode': 219105, 'data': {}})
        self.assertEqual(p8_mingge.pending_applications(), {})
        # missing config or bad data
        fake = SimpleNamespace(rows={})
        self.assertEqual(p8_mingge.lingxi_reply(fake, {'npc_id': 5}, 1, '甲',
                                                now=1.0)['errcode'], 219103)
        self.assertEqual(p8_mingge.lingxi_reply(self.tw, None, 1, '甲',
                                                now=1.0)['errcode'], 219103)


class Routes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children,
                                             ROOT: sync_mingge.ROOTS[ROOT]})
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.routes = Registry(catalog=cls.catalog).current.by_name

    def setUp(self):
        p8_mingge.clear_pending()
        self.state = {
            'base': {'level': 1, 'nickname': '甲',
                     'diamond': 1000, 'free_diamond': 100},
            'normal_stuffs_data': bag_state(('a' * 24, 1, 3), ('b' * 24, 2, 2)),
            ROOT: root_state(
                ability_points=2,
                character_values={4: 40, 6: 3840, 17: 150},
                unlock_talent={48: 1, 146: 1},
                faces={101: {'ID': 101, 'passive_skill_id': ''}}),
        }
        props = Properties(1, self.schema, LIVE_VERSION, self.state)
        self.props = props
        receipts = self.receipts = []
        order = self.order = []
        world = self.world = SimpleNamespace(
            tw=self.tw, flushed=0, receipts=receipts, order=order, players={})

        async def change_locked(player, operation, mutate):
            with props.edit() as draft:
                result = mutate(draft)
            receipt = f'receipt-{len(receipts)}'
            receipts.append((operation, result))
            return receipt

        async def flush_owner(player):
            world.flushed += 1
            order.append('flush')

        world.change_locked = change_locked
        world.flush_owner = flush_owner
        world.app = SimpleNamespace(db=SimpleNamespace(delivered=AsyncMock()),
                                    world=world)
        session = self.session = SimpleNamespace(
            reply=AsyncMock(side_effect=lambda *args: order.append(('reply', *args))),
            conn=SimpleNamespace(abort=Mock()), state='IN_GAME', app=world.app,
            log=Mock(), entity=SimpleNamespace(guid=1))
        actor = SimpleNamespace(properties=props,
                                body=SimpleNamespace(spaceno=5,
                                                     position=(0.0, 0.0, 0.0)))
        self.player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False,
            combat=SimpleNamespace(dead=False), travel=True, story_movie=None)
        world.players[1] = self.player

    def tearDown(self):
        p8_mingge.clear_pending()

    async def call(self, name, *args, session=None):
        session = session or self.session
        session.reply.reset_mock()
        if session is self.session:
            self.world.order.clear()
        await self.routes[name].handler(session, name, args)

    def add_owner(self, guid, nickname):
        props = Properties(guid, self.schema, LIVE_VERSION,
                           {'base': {'level': 1, 'nickname': nickname}})
        session = SimpleNamespace(
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()),
            state='IN_GAME', app=self.world.app, log=Mock(),
            entity=SimpleNamespace(guid=guid))
        actor = SimpleNamespace(properties=props,
                                body=SimpleNamespace(spaceno=5,
                                                     position=(0.0, 0.0, 0.0)))
        player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False,
            combat=SimpleNamespace(dead=False), travel=True, story_movie=None)
        self.world.players[guid] = player
        return player, session

    def assert_persisted(self, count):
        self.assertEqual(len(self.world.receipts), count)
        self.assertEqual(self.world.flushed, count)
        self.assertEqual(self.world.app.db.delivered.await_count, count)
        self.assertEqual(self.world.order[0::2], ['flush'] * count)
        self.assertEqual(self.world.order[-1:],
                         [self.world.order[-1]] if count else [])

    async def test_add_and_reset_ability_point_routes(self):
        await self.call('character_add_ability_point', 4)
        payload = {'event': 5, 'error_code': 0, 'data': {'attr': {4: 1}}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(self.world.receipts[0][0].split(':')[0], 'p8mingge')
        self.assertRegex(self.world.receipts[0][0],
                         r'^p8mingge:character_add_ability_point:[0-9a-f]{32}$')
        self.assertEqual(self.world.receipts[0][1], b'character_add_ability_point')
        self.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        root = self.props.snapshot_root(ROOT, View.STORE)
        self.assertEqual(root['character_values'][4], 41)
        self.assertEqual(root['used_ability_points'], {4: 1})
        self.assertEqual(root['ability_points'], 1)
        # insufficient points: reply-only error, no persistence
        await self.call('character_add_ability_point', {'4': 2})
        payload = {'event': 5, 'error_code': 800043, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 1)
        self.assertEqual(self.world.flushed, 1)
        # reset ability points charges 1000 diamonds and returns the used point
        await self.call('character_reset_ability_point')
        payload = {'event': 7, 'error_code': 0, 'data': {'attr': {4: -1}}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 2)
        self.assertEqual(self.world.app.db.delivered.await_args_list[-1].args,
                         ('receipt-1',))
        root = self.props.snapshot_root(ROOT, View.STORE)
        base = self.props.snapshot_root('base', View.STORE)
        self.assertEqual(root['character_values'][4], 40)
        self.assertEqual(root['used_ability_points'], {})
        self.assertEqual(root['ability_points'], 2)
        self.assertEqual((base['free_diamond'], base['diamond']), (0, 100))
        # empty used list: success without persistence
        await self.call('character_reset_ability_point')
        payload = {'event': 7, 'error_code': 0, 'data': {'attr': {}}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 2)
        # insufficient diamonds: error, no state or wallet change
        with self.props.edit() as draft:
            draft['base']['diamond'] = 0
            draft['base']['free_diamond'] = 0
            draft[ROOT]['used_ability_points'] = {4: 1}
            draft[ROOT]['character_values'][4] = 41
        before = copy.deepcopy(self.props.snapshot_root(ROOT, View.STORE))
        base_before = copy.deepcopy(self.props.snapshot_root('base', View.STORE))
        await self.call('character_reset_ability_point')
        payload = {'event': 7, 'error_code': 800045, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 2)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE), before)
        self.assertEqual(self.props.snapshot_root('base', View.STORE), base_before)

    async def test_reset_value_route_deducts_bag_and_persists(self):
        await self.call('character_reset_value', 17)
        payload = {'event': 10, 'error_code': 0,
                   'data': {'attr': {17: -150}, 'attr_id': 17, 'value': 0}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertRegex(self.world.receipts[0][0],
                         r'^p8mingge:character_reset_value:[0-9a-f]{32}$')
        self.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        root = self.props.snapshot_root(ROOT, View.STORE)
        self.assertEqual(root['character_values'][17], 0)
        bag = self.props.snapshot_root('normal_stuffs_data', View.STORE)
        self.assertEqual(bag['capacity'], 200)
        self.assertEqual(bag['b' * 24]['wrap_count'], 1)
        self.assertNotIn('a' * 24, bag)
        # insufficient bag: reply-only error and bag/value untouched
        with self.props.edit() as draft:
            draft[ROOT]['character_values'][17] = 150
            draft['normal_stuffs_data'] = bag_state(('a' * 24, 1, 1))
        before_root = copy.deepcopy(self.props.snapshot_root(ROOT, View.STORE))
        before_bag = copy.deepcopy(
            self.props.snapshot_root('normal_stuffs_data', View.STORE))
        await self.call('character_reset_value', 17)
        payload = {'event': 10, 'error_code': 20, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 1)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE), before_root)
        self.assertEqual(self.props.snapshot_root('normal_stuffs_data', View.STORE),
                         before_bag)
        await self.call('character_reset_value', 1)
        payload = {'event': 10, 'error_code': 18, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(len(self.world.receipts), 1)

    async def test_yushe_zidingyi_and_finish_new_progress_routes(self):
        await self.call('character_confirm_yushe', 1)
        payload = {'event': 0, 'error_code': 0,
                   'data': {'tid': 1, 'targets': [1], 'target_zidingyi': ''}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['targets'], [1])
        await self.call('character_confirm_yushe', 2)
        payload = {'event': 0, 'error_code': 26, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 1)
        await self.call('character_confirm_zidingyi', '闖蕩', 2)
        payload = {'event': 1, 'error_code': 0,
                   'data': {'tid': 2, 'targets': [2], 'target_zidingyi': '闖蕩'}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        root = self.props.snapshot_root(ROOT, View.STORE)
        self.assertEqual(root['targets'], [2])
        self.assertEqual(root['target_zidingyi'], '闖蕩')
        self.assertEqual(root['target_zidingyi_bg'], {'闖蕩': 2})
        await self.call('character_confirm_zidingyi', '闖蕩', 2)
        payload = {'event': 1, 'error_code': 24, 'data': {}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(len(self.world.receipts), 2)
        await self.call('character_finish_new_progress')
        payload = {'event': 6, 'error_code': 0,
                   'data': {'is_reward': True, 'attr': {}}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)
                         ['new_progress_state'], 1)
        self.assertEqual(len(self.world.receipts), 3)
        await self.call('character_finish_new_progress')
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 3)

    async def test_talent_unlock_equip_swap_and_unequip_routes(self):
        await self.call('character_unlock_talent', 49)
        payload = {'event': 12, 'error_code': 0, 'data': 49}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)
                         ['unlock_talent'][49], 1)
        await self.call('character_unlock_talent', 49)
        payload = {'event': 12, 'error_code': 18, 'data': 49}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 1)
        await self.call('character_unlock_talent', 999)
        self.session.reply.assert_awaited_once_with(
            CHARACTER, {'event': 12, 'error_code': 14, 'data': 999})
        await self.call('character_unlock_talent', 56)
        self.session.reply.assert_awaited_once_with(
            CHARACTER, {'event': 12, 'error_code': 17, 'data': 56})
        self.assertEqual(len(self.world.receipts), 1)
        # equip 48 at pos 1
        await self.call('character_equip_talent', 1, 48)
        payload = {'event': 8, 'error_code': 0,
                   'data': {'pos': 1, 'talent_id': 48}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['talent'],
                         {1: 48})
        self.assertEqual(len(self.world.receipts), 2)
        # idempotent repeat: reply only
        await self.call('character_equip_talent', 1, 48)
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 2)
        # duplicate talent in another slot and errors: reply only
        for args, code in (((2, 48), 18), ((0, 48), 15), ((1, 999), 14),
                           ((1, 57), 16)):
            await self.call('character_equip_talent', *args)
            expected = {'event': 8, 'error_code': code,
                        'data': {'pos': args[0], 'talent_id': args[1]}}
            self.session.reply.assert_awaited_once_with(CHARACTER, expected)
            self.assertEqual(self.world.order, [('reply', CHARACTER, expected)])
        self.assertEqual(len(self.world.receipts), 2)
        # equip 146 (group 11) in slot 2, then swap 1 and 2
        await self.call('character_equip_talent', 2, 146)
        payload = {'event': 8, 'error_code': 0,
                   'data': {'pos': 2, 'talent_id': 146}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['talent'],
                         {1: 48, 2: 146})
        self.assertEqual(len(self.world.receipts), 3)
        await self.call('character_talent_swap', 1, 2)
        payload = {'event': 13, 'error_code': 0, 'data': {'pos1': 1, 'pos2': 2}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['talent'],
                         {1: 146, 2: 48})
        self.assertEqual(len(self.world.receipts), 4)
        await self.call('character_talent_swap', 1, 1)
        payload = {'event': 13, 'error_code': 21,
                   'data': {'pos1': 1, 'pos2': 1}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 4)
        # unequip slot 1 then idempotent repeat
        await self.call('character_equip_talent', 1, -1)
        payload = {'event': 8, 'error_code': 0,
                   'data': {'pos': 1, 'talent_id': -1}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['talent'],
                         {2: 48})
        self.assertEqual(len(self.world.receipts), 5)
        await self.call('character_equip_talent', 1, -1)
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 5)
        self.assertEqual(self.world.flushed, 5)

    async def test_face_routes(self):
        await self.call('character_equip_face', 1, 101)
        payload = {'event': 9, 'error_code': 0,
                   'data': {'pos': 1, 'face_id': 101}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order,
                         ['flush', ('reply', CHARACTER, payload)])
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['equip_faces'],
                         {1: 101})
        await self.call('character_equip_face', 1, 101)
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.world.order, [('reply', CHARACTER, payload)])
        self.assertEqual(len(self.world.receipts), 1)
        for args, code in (((2, 101), 15), ((1, 1), 17), ((1, 999), 14), ((0, 101), 16)):
            await self.call('character_equip_face', *args)
            expected = {'event': 9, 'error_code': code,
                        'data': {'pos': args[0], 'face_id': args[1]}}
            self.session.reply.assert_awaited_once_with(CHARACTER, expected)
            self.assertEqual(self.world.order, [('reply', CHARACTER, expected)])
        self.assertEqual(len(self.world.receipts), 1)
        await self.call('character_equip_face', 1, -1)
        payload = {'event': 9, 'error_code': 0,
                   'data': {'pos': 1, 'face_id': -1}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['equip_faces'],
                         {})
        self.assertEqual(len(self.world.receipts), 2)
        await self.call('character_show_faces')
        payload = {'event': 14, 'error_code': 0, 'data': {'show_faces': True}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertTrue(self.props.snapshot_root(ROOT, View.STORE)['show_faces'])
        self.assertEqual(len(self.world.receipts), 3)
        await self.call('character_show_faces')
        payload = {'event': 14, 'error_code': 0, 'data': {'show_faces': False}}
        self.session.reply.assert_awaited_once_with(CHARACTER, payload)
        self.assertFalse(self.props.snapshot_root(ROOT, View.STORE)['show_faces'])
        self.assertEqual(len(self.world.receipts), 4)

    async def test_malformed_character_calls_reply_errors_without_writes(self):
        cases = (
            ('character_add_ability_point', (), 5, 800042),
            ('character_reset_value', (), 10, 18),
            ('character_confirm_yushe', (), 0, 800034),
            ('character_confirm_zidingyi', (), 1, 800037),
            ('character_unlock_talent', (), 12, 14),
            ('character_equip_talent', (), 8, 15),
            ('character_talent_swap', (), 13, 21),
            ('character_equip_face', (), 9, 16),
        )
        for name, args, event, code in cases:
            await self.call(name, *args)
            expected = {'event': event, 'error_code': code}
            if name == 'character_talent_swap':
                expected['data'] = {'pos1': None, 'pos2': None}
            elif name == 'character_equip_talent':
                expected['data'] = {'pos': None, 'talent_id': None}
            elif name == 'character_equip_face':
                expected['data'] = {'pos': None, 'face_id': None}
            else:
                expected['data'] = {} if name != 'character_unlock_talent' else 0
            self.session.reply.assert_awaited_once_with(CHARACTER, expected)
            self.assertEqual(self.world.order, [('reply', CHARACTER, expected)])
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)
        self.world.app.db.delivered.assert_not_awaited()

    async def test_routes_respect_lock_pending_state_and_ready_guard(self):
        self.player.pending = True
        await self.call('character_add_ability_point', 4)
        self.session.reply.assert_not_awaited()
        self.player.pending = False
        self.session.state = 'LOGIN'
        await self.call('character_add_ability_point', 4)
        self.session.reply.assert_not_awaited()
        self.session.state = 'IN_GAME'
        del self.world.players[1]
        await self.call('character_add_ability_point', 4)
        self.session.reply.assert_not_awaited()
        self.world.players[1] = self.player
        # schema without character root: silent log, no reply/write, no crash
        live_props = Properties(1, LIVE, LIVE_VERSION, {'base': {'level': 1}})
        self.player.actor.properties = live_props
        self.session.log.reset_mock()
        await self.call('character_add_ability_point', 4)
        self.session.reply.assert_not_awaited()
        self.session.log.assert_called_once_with(
            'protocol', event='p8_mingge_not_ready',
            rpc='character_add_ability_point')
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)
        # lingxi does not require the character root
        await self.call('rpc_npc_token_apply_to_lingxi', 5)
        self.session.reply.assert_awaited_once_with(
            LINGXI, {'event': 7, 'errcode': 0, 'data': {'npc_id': 5},
                     'npc_id': 5})
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)

    async def test_lingxi_single_machine_apply_and_reply_routes(self):
        await self.call('rpc_npc_token_apply_to_lingxi', 5)
        payload = {'event': 7, 'errcode': 0, 'data': {'npc_id': 5}, 'npc_id': 5}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        self.assertEqual(self.world.order, [('reply', LINGXI, payload)])
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)
        self.assertEqual(p8_mingge.pending_applications()[5]['applicant_nickname'],
                         '甲')
        await self.call('rpc_npc_token_apply_to_lingxi', 5)
        payload = {'event': 7, 'errcode': 219101, 'data': {}}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        await self.call('rpc_npc_token_apply_to_lingxi', 0)
        payload = {'event': 7, 'errcode': 219103, 'data': {}}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        await self.call('rpc_npc_token_reply_lingxi_apply',
                        {'npc_id': 5, 'accept': True})
        payload = {'event': 9, 'errcode': 0,
                   'data': {'nickname': '甲', 'errcode': 0, 'npc_id': 5}}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        self.assertEqual(p8_mingge.pending_applications(), {})
        # reject
        await self.call('rpc_npc_token_apply_to_lingxi', 6)
        await self.call('rpc_npc_token_reply_lingxi_apply',
                        {'npc_id': 6, 'accept': False})
        payload = {'event': 9, 'errcode': 0,
                   'data': {'nickname': '甲', 'errcode': 219104, 'npc_id': 6}}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        # expired pending: 219105
        with patch.object(p8_mingge, '_now', return_value=100.0):
            await self.call('rpc_npc_token_apply_to_lingxi', 7)
        with patch.object(p8_mingge, '_now', return_value=111.0):
            await self.call('rpc_npc_token_reply_lingxi_apply',
                            {'npc_id': 7, 'accept': True})
        payload = {'event': 9, 'errcode': 219105, 'data': {}}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        self.assertEqual(self.world.receipts, [])

    async def test_lingxi_lan_owner_flow_and_guards(self):
        owner, owner_session = self.add_owner(2, '乙')
        self.world.lingxi_owners = {5: 2}
        await self.call('rpc_npc_token_apply_to_lingxi', 5)
        self.session.reply.assert_awaited_once_with(
            LINGXI, {'event': 7, 'errcode': 0, 'data': {'npc_id': 5},
                     'npc_id': 5})
        owner_session.reply.assert_awaited_once_with(
            LINGXI, {'event': 8, 'errcode': 0,
                     'data': {'1': {'base': {'nickname': '甲'}}},
                     'npc_id': 5})
        self.assertEqual(p8_mingge.pending_applications()[5]['owner_guid'], 2)
        # the applicant cannot reply to the owner's NPC
        await self.call('rpc_npc_token_reply_lingxi_apply',
                        {'npc_id': 5, 'accept': True})
        self.session.reply.assert_awaited_once_with(
            LINGXI, {'event': 9, 'errcode': 219102, 'data': {}})
        self.assertIn(5, p8_mingge._pending)
        # owner replies: applicant gets event 9, owner gets event 7 ack
        self.session.reply.reset_mock()
        owner_session.reply.reset_mock()
        await self.routes['rpc_npc_token_reply_lingxi_apply'].handler(
            owner_session, 'rpc_npc_token_reply_lingxi_apply',
            ({'npc_id': 5, 'accept': True},))
        self.session.reply.assert_awaited_once_with(
            LINGXI, {'event': 9, 'errcode': 0,
                     'data': {'nickname': '乙', 'errcode': 0, 'npc_id': 5}})
        owner_session.reply.assert_awaited_once_with(
            LINGXI, {'event': 7, 'errcode': 0, 'data': {'npc_id': 5},
                     'npc_id': 5})
        self.assertEqual(p8_mingge.pending_applications(), {})
        # offline mapped owner: apply succeeds, no owner event, applicant cannot reply
        self.world.lingxi_owners = {6: 99}
        await self.call('rpc_npc_token_apply_to_lingxi', 6)
        payload = {'event': 7, 'errcode': 0, 'data': {'npc_id': 6}, 'npc_id': 6}
        self.session.reply.assert_awaited_once_with(LINGXI, payload)
        await self.call('rpc_npc_token_reply_lingxi_apply',
                        {'npc_id': 6, 'accept': True})
        self.session.reply.assert_awaited_once_with(
            LINGXI, {'event': 9, 'errcode': 219102, 'data': {}})
        p8_mingge.clear_pending()
        # pending/state guards apply to lingxi too
        self.player.pending = True
        await self.call('rpc_npc_token_apply_to_lingxi', 5)
        self.session.reply.assert_not_awaited()
        self.player.pending = False
        owner.pending = True
        await self.call('rpc_npc_token_reply_lingxi_apply',
                        {'npc_id': 5})
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)


if __name__ == '__main__':
    unittest.main()
