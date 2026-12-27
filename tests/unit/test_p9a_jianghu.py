"""TW 63.1.1.79 server-only draft. Locked rows, isolated SQLite and real member routing."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from random import Random
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p9_jianghu as api
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import encode_args, decode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, chapter_rules as rules, story_engine, day_play, mail
from hjyy.services import p9_jianghu as service, p9_jianghu_adventure as adv
from hjyy.services import p9_jianghu_favor as favor, p9_jianghu_world as world, p9_jianghu_guide as guide
from hjyy.services.task_items import NORMAL_BAG, NormalItems
from hjyy.services.tw_data import TwData
from hjyy.storage import emails
from hjyy.sync import daily, p9_jianghu as sync, tw_permissions
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from tests.unit.test_p7c_identity_work_and_forge import Harness, ENTITY, RPCS, TW, put, count

NOW = 1798171200
WIRE = b'npc-local-01'
KEY = '000000000000000000000001'
GIFT, GIFT_NO = service.GIFTS
OBS = service.Observed
BASE = CATALOG.children['adventure']
SCHEMA = daily.with_bound_items(replace(CATALOG, children={
    **CATALOG.children, **sync.ROOTS,
    'adventure': replace(BASE, children={**BASE.children, **sync.ADVENTURE_CHILDREN})}))
BIN = (*world.TABLES, *favor.TABLES, 'collection_npcs', 'npc_mail_collection', 'adventure_idx')


def player(level=55, gifts=0):
    state = dict(base=dict(level=level, school=1, exp=TW.level_start(level), gold=0, silver=0),
                 tasks_data={}, tasks_finish_map={})
    NormalItems.load(TW).initialize(state)
    if gifts:
        put(state, 301180, gifts)
    return state


def point(scene, no):
    return story_engine.npc_points(TW, scene, no)[0]


def trap():
    return TW.get('spaces.s5.trap', 10037)['position']


def witness(scene=5, npc=3669, now=NOW, distance=0):
    xyz = point(scene, npc)
    here = (xyz[0] + distance, *xyz[1:])
    return OBS(scene, here, now, ENTITY, {WIRE: (npc, xyz)}, WIRE)


def request(data, name, args=(), seen=None, tw=None):
    return service.transition(data, tw or TW, seen or witness(), name, args, rng=Random(1))


def step(data, tw, target=None):
    tid = data[adv.TASKS][adv.CURRENT]
    no = data[adv.TASKS][tid]['No']
    row = tw.get('tasks', no)
    scene = row.get('task_npc_world') or row.get('target_space') or row.get('ques_npc_spaceno') or 5
    if no in guide.CHAIN:
        xyz = (point(21, 452135) if no in guide.CHAIN[:2] else tw.get('tasks', 87531)['target_position'])
    elif no == 14729:
        scene, xyz = 12, point(12, 14023)
    elif no == 14848:
        scene, xyz = 17, tw.get('spaces.s17.trap', 6)['position']
    elif row.get('event_npc_no'):
        scene, xyz = row['event_npc_world'], row['event_npc_pos']
    elif no == 14859:
        xyz = trap()
    elif no in (14865, 14866):
        xyz = point(5, 14168)
    elif 'target_position' in row:
        xyz = row['target_position']
    else:
        xyz = point(scene, row.get('finish_npc_no') or row['ques_npc_no'])
    for key in adv._goals(tw, row):
        name = next(k for k, value in rules.REQUESTS.items() if value == key)
        args = ([target] if target else [], 0, []) if key == rules.DEBATE else ()
        if key == rules.NORMAL_Q:
            args = (0.8,)
        changed = adv.progress(data, tw, scene, xyz, name, tid, *args)
        if not changed:
            raise AssertionError((no, key, args))
        chapter.validate_offer(adv.story_view(data, tw), tw)
    event = adv.progress(data, tw, scene, xyz, 'finish_task', tid)
    if not event:
        raise AssertionError(('settlement', no))
    chapter.validate_offer(adv.story_view(data, tw), tw)
    return event, tid


def offered(idx=341):
    data = player()
    if idx == 341:
        event = adv.observe(data, TW, 5, trap(), NOW, rng=Random(31))
    else:
        npc = TW.get('adventure', idx)['connect_npc_no'][0]
        event = adv.observe(data, TW, 7, point(7, npc), NOW, actor_no=npc, rng=Random(1))
    if not event or event[1]['data']['idx'] != idx:
        raise AssertionError(('offer', idx))
    return data


def accepted(idx=341):
    state = offered(idx)
    adv.confirm(state, TW, idx, 1, NOW + 1)
    return state


class Contracts(unittest.TestCase):
    def test_registry_permissions_and_names(self):
        routes = Registry(catalog=RPCS).current.by_name
        names = json.loads((Path(__file__).resolve().parents[2] / 'data/rpc_names.json').read_bytes())['names']
        for key, arity in api.C2S.items():
            self.assertEqual(routes[key].arity, (arity,))
            self.assertIn(key, names)
            self.assertIn((arity, 0), RPCS.get(calculate_rpc_index(key)).sampled_arities)
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)
        state = player()
        before = deepcopy(state)
        self.assertEqual(sync.restore(sync.restore(state)), before)

    def test_missing_dependencies_do_not_debit_or_succeed(self):
        data = player(gifts=2)
        tables_without = TwData({name: TW.rows[name] for name in ('npcs', 'stuff_items')})
        for key, args, missing in ((GIFT, (WIRE, KEY, 1), 'npcs_template'),
                                   ('rpc_npc_collect', (1069,), 'collection_npcs'),
                                   ('rpc_bigjianghu_enter_range', (WIRE, 5), 'world_common_trigger_info')):
            with self.assertRaisesRegex(service.Rejected, missing):
                request(data, key, args, tw=tables_without)
        self.assertEqual(data, player(gifts=2))


class Adventures(unittest.TestCase):
    def test_matching_spatial_edge_chance_and_eligibility(self):
        self.assertEqual(set(adv._catalog(TW)[0]), {22, 178, 179, 180, 181, 182, 340, 341, 375, 376, 459})
        self.assertIsNone(adv.observe(player(54), TW, 5, trap(), NOW, rng=Random(31)))
        self.assertIsNone(adv.observe(player(130), TW, 5, trap(), NOW, rng=Random(31)))
        self.assertIsNone(adv.observe(player(), TW, 7, trap(), NOW, rng=Random(31)))
        state = player()
        self.assertIsNone(adv.observe(state, TW, 5, trap(), NOW, rng=Random(1)))
        self.assertIsNone(adv.observe(state, TW, 5, trap(), NOW, rng=Random(31)))
        self.assertIsNone(adv.observe(state, TW, 5, point(5, 3669), NOW))
        self.assertEqual(adv.observe(state, TW, 5, trap(), NOW, rng=Random(31))[1]['event'], 1)
        self.assertIsNone(adv.observe(state, TW, 7, point(7, 22156), NOW, actor_no=22156, rng=Random(1)))

    def test_expired_refused_malformed_and_replayed_prompt(self):
        data = offered()
        self.assertIsNone(adv.confirm(data, TW, 341, True, NOW + 1))
        self.assertIsNone(adv.confirm(data, TW, 375, 1, NOW + 1))
        self.assertEqual(adv.confirm(data, TW, 341, 1, NOW + 300)[1]['errcode'], adv.EXPIRED)
        self.assertFalse(data[adv.TASKS])
        self.assertFalse(data['adventure'])
        data = offered()
        adv.confirm(data, TW, 341, 0, NOW + 1)
        self.assertIsNone(adv.confirm(data, TW, 341, 1, NOW + 2))
        self.assertFalse(data[adv.TASKS])

    def test_four_watchmen_both_choices_rewards_and_prefix(self):
        for target, gift in ((14865, 509044), (14866, 509045)):
            data = accepted()
            tid = data[adv.TASKS][adv.CURRENT]
            self.assertIsNone(adv.progress(data, TW, 5, (0, 0, 0), 'finish_npc_dialog', tid))
            self.assertIsNone(adv.progress(data, TW, 5, trap(), 'finish_task', tid))
            for _ in range(5):
                step(data, TW)
            tid = data[adv.TASKS][adv.CURRENT]
            for bad in ([87523], [14865, 14866], [True], []):
                self.assertIsNone(adv.progress(data, TW, 5, point(5, 14168), 'finish_task_debate', tid, bad, 0, []))
            step(data, TW, target)
            self.assertEqual(data[sync.FAVOR]['adventure_branch_tasks'][341], [target])
            before = deepcopy(data)
            before[sync.JOURNAL]['choice'][14864] = 14865 if target == 14866 else 14866
            with self.assertRaises(FieldError):
                adv.story_view(before, TW)
            result, tid = step(data, TW)
            self.assertEqual(result[2][1]['event'], adv.FINAL)
            self.assertEqual(data['base']['gold'], 20000)
            self.assertEqual(count(data, gift), 1)
            self.assertEqual(count(data, 305003), 1)
            self.assertTrue(next(i['bind'] for k, i in data[NORMAL_BAG].items() if k != 'capacity' and i['No'] == 305003))
            self.assertIsNone(adv.progress(data, TW, 5, point(5, 14168), 'finish_task', tid))
            self.assertEqual(data['adventure']['finally_finished'], {341: 1})

    def test_both_flower_chains_are_mutually_exclusive(self):
        for idx, other in ((375, 376), (376, 375)):
            data = accepted(idx)
            for _ in TW.get('adventure_tasks', idx)['task_nos']:
                step(data, TW)
            self.assertEqual(data['base']['gold'], 20000)
            self.assertEqual(data['base']['exp'], TW.level_start(55) + 5000)
            self.assertEqual(data['adventure']['finally_finished'], {idx: 1})
            npc = TW.get('adventure', other)['connect_npc_no'][0]
            self.assertIsNone(adv.observe(data, TW, 7, point(7, npc), NOW, actor_no=npc, rng=Random(1)))

    def test_legacy_mix_and_forged_completion(self):
        data = accepted()
        data['base'].update(level=68, exp=TW.level_start(68))
        before = deepcopy(data['adventure'])
        adv.set_legacy(data, adv.legacy._waiting(NOW + 300))
        chapter.validate_offer(adv.story_view(data, TW), TW)
        adv.set_legacy(data, {})
        self.assertEqual(data['adventure'], before)
        data['adventure']['finally_finished'] = {341: 1}
        with self.assertRaises(FieldError):
            adv.story_view(data, TW)


class Gifts(unittest.TestCase):
    def test_favor_stacks_day_clamp_and_threshold_letter(self):
        original = player(gifts=6)
        first = request(original, GIFT, (WIRE, KEY.encode(), 1))
        self.assertEqual(first.messages, [(GIFT, 0, dict(id=WIRE, stuff_no=301180, delta_v=4000))])
        self.assertEqual(count(original, 301180), 6)
        self.assertEqual(count(first.data, 301180), 5)
        letter, = first.letters
        row = TW.get('npc_emails', 471)
        self.assertEqual((letter['title'], letter['content'], letter['sender_npc']),
                         (row['title'], row['content'], row['sender_npc']))
        self.assertEqual(json.loads(letter['reward_json']), {'stuffs': [[500034, 1]]})
        with self.assertRaisesRegex(service.Rejected, 'duplicate_gift'):
            request(first.data, GIFT_NO, (3669, KEY, 1))
        second = request(first.data, GIFT_NO, (3669, KEY, 2), witness(now=NOW + 1))
        self.assertEqual(second.messages[0][-1], dict(No=3669, stuff_no=301180, delta_v=6000))
        self.assertEqual(second.data[sync.FAVOR]['favors'][1069]['common_item']['abs_day'], 10000)
        with self.assertRaisesRegex(service.Rejected, 'daily_favor_limit'):
            request(second.data, GIFT, (WIRE, KEY, 1), witness(now=NOW + 2))
        next_day = request(second.data, GIFT, (WIRE, KEY, 1), witness(now=NOW + 86400))
        self.assertEqual(next_day.letters[0]['template_no'], 472)
        favor_data = next_day.data[sync.FAVOR]['favors'][1069]
        self.assertEqual((favor_data['favor'], favor_data['abs_day']), (14000, 4000))
        self.assertEqual(set(next_day.data[sync.LETTERS]['like_mail'][1069]), {471, 472})

    def test_invalid_gifts_never_debit(self):
        original = player(gifts=2)
        before = deepcopy(original)
        for npc, stack, qty, radius in ((WIRE, KEY, True, 0), (WIRE, KEY, 3, 0),
                                        (WIRE, KEY, 0, 0), (WIRE, KEY, 1, 6),
                                        (WIRE, 'capacity', 1, 0), (WIRE, KEY.upper() + '0', 1, 0),
                                        (b'unknown', KEY, 1, 0), ([], KEY, 1, 0)):
            with self.assertRaises(service.Rejected):
                request(original, GIFT, (npc, stack, qty), witness(distance=radius))
        self.assertEqual(original, before)
        with self.assertRaises(service.Rejected):
            request(original, GIFT_NO, (14103, KEY, 1))
        with self.assertRaises(service.Rejected):
            request(player(130, gifts=2), GIFT_NO, (3669, KEY, 1))
        put(original, 301013)
        with self.assertRaisesRegex(service.Rejected, 'not_npc_gift'):
            request(original, GIFT, (WIRE, KEY, 1))

    def test_zero_item_limit_is_last_tuple_member(self):
        state = player()
        put(state, 307005)
        context = witness()
        context = replace(context, actors={WIRE: (600, context.xyz)})
        self.assertEqual(TW.get('npcs_template', 38)['give_like_value'][0][-1], 0)
        with self.assertRaisesRegex(service.Rejected, 'item_favor_limit'):
            request(state, GIFT, (WIRE, KEY, 1), context)
        self.assertEqual(count(state, 307005), 1)

    def test_collection_is_pattern_scoped_and_ui_read_time_is_separate(self):
        seen = witness(17, 14103)
        original = player()
        for bad in (14103, 1069, True, 0):
            with self.assertRaisesRegex(service.Rejected, 'invalid_collection'):
                request(original, 'rpc_npc_collect', (bad,), seen)
        with self.assertRaisesRegex(service.Rejected, 'pattern_not_present'):
            request(original, 'rpc_npc_collect', (307,), witness())
        first = request(original, 'rpc_npc_collect', (307,), seen)
        again = request(first.data, 'rpc_npc_collect', (307,), replace(seen, now=NOW+10))
        self.assertEqual(first.data, again.data)
        opened = request(again.data, 'rpc_npc_open_collect_ui', (), replace(seen, now=NOW+20))
        self.assertEqual(opened.data[sync.FAVOR], dict(collection={307: NOW}, collection_ui_ts=NOW+20))

    def test_real_gallery_mapping_and_query_shape(self):
        data = player()
        favor.index_mail(data, TW, 2689, NOW)
        favor.index_mail(data, TW, 2689, NOW + 1)
        find = request(data, 'npc_collections_find', (b'67', [b'mail']))
        self.assertEqual(find.messages[0], ('rpc_npc_collect_do_event', dict(
            event=4, npc_no=67, data={'mail': {1: NOW}})))
        all_rows = request(data, 'npc_find_all_collections')
        self.assertEqual(all_rows.messages[0][1]['data']['database'], {'mail': {67: {1: NOW}}})
        with self.assertRaisesRegex(service.Rejected, 'unsupported_gallery_query'):
            request(data, 'npc_collections_find', (b'67', [b'new']))


class CommonWorld(unittest.TestCase):
    def test_authored_range_result_and_cooldown(self):
        self.assertEqual(len(TW.rows[world.TRIGGERS]), 887)
        seen = witness(7, 300186)
        self.assertEqual(world.local_range(TW, 7, seen.xyz, 5)['serial_id'], 824)
        name = 'rpc_bigjianghu_enter_range'
        first = request(player(), name, (WIRE, 5), seen)
        self.assertEqual(first.messages, [('world_common_result_client', dict(
            event='npc_popo', e_c=0, data=dict(npc_id=WIRE, str=list(TW.get(world.EFFECTS, 464)['npc_popo']),
                                              duration=10)))])
        for arg in (True, -5, float('inf'), float('nan'), 4.98, 99999):
            with self.assertRaises(service.Rejected):
                request(player(), name, (WIRE, arg), seen)
        with self.assertRaisesRegex(service.Rejected, 'distant_npc'):
            request(player(), name, (WIRE, 5), witness(7, 300186, distance=5.5))
        with self.assertRaisesRegex(service.Rejected, 'world_cooldown'):
            request(first.data, name, (WIRE, 5), replace(seen, now=NOW+9))
        self.assertEqual(request(first.data, name, (WIRE, 5), replace(seen, now=NOW+10)).messages, first.messages)

    def test_chat_state_tied_to_matched_entity(self):
        xyz = TW.get(world.EFFECTS, 200)['npc_coordinate']
        seen = OBS(7, xyz, NOW, ENTITY, {WIRE: (102013, xyz)}, WIRE)
        name = 'rpc_bigjianghu_chat_with_npc'
        with self.assertRaisesRegex(service.Rejected, 'dialog_not_open'):
            request(player(), name, (WIRE,), replace(seen, dialog_id=None))
        first = request(player(), name, (WIRE,), seen)
        self.assertEqual(first.data[sync.WORLD]['attr']['djh_zengli_player_hongniang_start'], 1.0)
        with self.assertRaisesRegex(service.Rejected, 'no_eligible_world_process'):
            request(first.data, name, (WIRE,), replace(seen, now=NOW+15))

    def test_preference_gifts_use_the_exact_stack_and_reset(self):
        xyz = TW.get(world.EFFECTS, 107)['npc_coordinate']
        seen = OBS(7, xyz, NOW, ENTITY, {WIRE: (102005, xyz)}, WIRE)
        state = player()
        put(state, 301013, 6)
        with self.assertRaisesRegex(service.Rejected, 'no_gift_process'):
            request(state, service.PREFERENCE, (WIRE, KEY, 4), seen)
        self.assertEqual(count(state, 301013), 6)
        first = request(state, service.PREFERENCE, (WIRE, KEY, 3), seen)
        self.assertEqual(count(first.data, 301013), 3)
        self.assertEqual(first.data[sync.WORLD]['attr']['djh_zengli_player_fo'], 3.0)
        self.assertEqual([msg[1]['event'] for msg in first.messages[:3]], ['npc_popo', 'npc_dialog', 'npc_anmi'])
        key = 'djh_zengli_player_limit'
        self.assertEqual(world.attribute(first.data, TW, NOW, key), 3)
        self.assertEqual(world.attribute(first.data, TW, NOW + 86400, key), 0)
        next_day = request(first.data, service.PREFERENCE, (WIRE, KEY, 1), replace(seen, now=NOW + 86400))
        self.assertEqual(world.attribute(next_day.data, TW, NOW + 86400, key), 1)
        self.assertNotIn(sync.FAVOR, first.data)

    def test_npc_decay_and_daily_monthly_reset(self):
        state = player()
        world._change(state, TW, witness(), 'djh_zengli_jiu', 101, 102002)
        self.assertEqual(world.attribute(state, TW, NOW, 'djh_zengli_jiu', 102002), 100)
        self.assertEqual(world.attribute(state, TW, NOW + 180, 'djh_zengli_jiu', 102002), 99)
        self.assertEqual(world.attribute(state, TW, NOW + 8 * 86400, 'djh_zengli_jiu', 102002), 0)
        world._change(state, TW, witness(), 'djh_rob_toy', 1)
        self.assertEqual(world.attribute(state, TW, NOW + 32 * 86400, 'djh_rob_toy'), 0)

    def test_scene21_guide_gates_all_nine_steps_and_payout(self):
        scene = OBS(21, point(21, 452135), NOW, ENTITY)
        name = 'rpc_bigjianghu_enter_space'
        for level in (39, 130):
            with self.assertRaises(service.Rejected):
                request(player(level), name, (21,), scene)
        with self.assertRaises(service.Rejected):
            request(player(), name, (7,), scene)
        result = request(player(40), name, (21,), scene)
        state = result.data
        self.assertEqual(state[sync.WORLD]['attr'], {'djh_zytk': 1.0})
        with self.assertRaises(service.Rejected):
            request(state, name, (21,), scene)
        for number in guide.CHAIN:
            tid = state[adv.TASKS][adv.CURRENT]
            self.assertEqual(state[adv.TASKS][tid]['No'], number)
            self.assertIsNone(adv.progress(state, TW, 21, (0, 0, 0), 'finish_npc_dialog', tid))
            step(state, TW)
        self.assertEqual(count(state, 3391481), 1)
        self.assertEqual(state['base']['gold'], 500000)
        self.assertFalse(state[adv.TASKS])
        self.assertEqual(set(state[adv.DONE]), set(guide.CHAIN))
        self.assertIsNone(adv.progress(state, TW, 21, scene.xyz, 'finish_task', tid))

    def test_watchmen_map_the_named_button_and_require_an_open_dialog(self):
        for n in range(171, 175):
            npc = TW.get('spaces.s7.npc', 282 + n - 171)['npc_no']
            seen = witness(7, npc)
            name = 'rpc_bigjianghu_button_click'
            for number, delay, actor in (
                    (n, 10, replace(seen, dialog_id=None)), (n, 0, seen),
                    (n, 10, replace(seen, buffs=frozenset({112285}))),
                    (171 if n != 171 else 172, 10, seen), (175, 10, seen)):
                with self.assertRaises(service.Rejected):
                    request(player(), name, (number, delay), actor)
            plan = request(player(), name, (n, 10), seen)
            self.assertEqual(plan.buffs, [112285])
            with self.assertRaises(service.Rejected):
                request(plan.data, name, (n, 10), seen)

    def test_watch_thief_earned_achievement_limited_reward_and_rejected_late_node(self):
        xyz = TW.get(world.EFFECTS, 133)['npc_coordinate']
        seen = OBS(7, xyz, NOW, ENTITY, {WIRE: (22837, xyz)}, buffs=frozenset({112285}))
        name = 'rpc_bigjianghu_enter_range'
        state = player()
        with self.assertRaisesRegex(service.Rejected, 'watch_shift_ended'):
            request(state, name, (WIRE, 5), replace(seen, buffs=frozenset()))
        for i in range(3):
            plan = request(state, name, (WIRE, 5), replace(seen, now=NOW + i*20))
            self.assertEqual(plan.drops, {509278: 1})
            self.assertEqual([d['event'] for _, d in plan.messages], ['player_popo', 'npc_popo', 'npc_anmi'])
            state = plan.data
            self.assertEqual(state['achievement']['finish_achievements'], [25010118])
        # Process 175 has already prepared a speech when 176 refuses the
        # fourth reward. The earlier effect cannot update the source draft.
        before = deepcopy(state)
        with self.assertRaisesRegex(service.Rejected, 'world_reward_limit'):
            request(state, name, (WIRE, 5), replace(seen, now=NOW + 60))
        self.assertEqual(state, before)
        self.assertEqual(request(state, name, (WIRE, 5), replace(seen, now=NOW + 86400)).drops,
                         {509278: 1})

    def test_world_expression_requires_current_action_critic_and_region(self):
        seen = replace(witness(7, 102004), expression=48)
        name = 'rpc_bigjianghu_play_expression'
        for actor in (replace(seen, expression=47), replace(seen, scene=5),
                      replace(seen, actors={}), replace(seen, xyz=point(7, 300186))):
            with self.assertRaises(service.Rejected):
                request(player(), name, (48,), actor)
        plan = request(player(), name, (48,), seen)
        self.assertEqual(plan.data['achievement']['finish_achievements'], [25010112])
        self.assertEqual(plan.messages[0][1]['data']['npc_id'], WIRE)
        with self.assertRaisesRegex(service.Rejected, 'world_cooldown'):
            request(plan.data, name, (48,), seen)

    def test_jinling_entry_letter_uses_world_conditions_without_a_favor_pattern(self):
        state = player()
        attrs = {'djh_zengli_player_yun': 20., 'djh_zengli_player_peiyang_hua_mail_start': 2.}
        state[sync.WORLD] = dict(attr=attrs, reset_ts=dict.fromkeys(attrs, NOW))
        plan = request(state, 'rpc_bigjianghu_enter_space', (7,), witness(7, 102004))
        letter, = plan.letters
        self.assertEqual((letter['template_no'], letter['sender_npc']), (3835, 102005))
        self.assertEqual(plan.data['achievement']['finish_achievements'], [25010106])
        self.assertEqual(plan.data[sync.JOURNAL]['world_mail'], {3835: NOW})
        self.assertEqual(plan.data[sync.WORLD]['attr']['djh_zengli_player_peiyang_hua_mail_end'], 1.)
        with self.assertRaises(service.Rejected):
            request(plan.data, 'rpc_bigjianghu_enter_space', (7,), witness(7, 102004))


class Realm(Harness):
    """Real member registry, wire codec, SQLite checkpoint and character_emails."""
    def open(self):
        super().open()
        emails.ensure_schema(self.db.db)
        # As in Runtime, patrols may bind an existing entrance actor. This
        # isolated realm starts without any preloaded entrance placements.
        self.entrance_npcs = {}
        self.app.config = SimpleNamespace(level_cap=129)
        self.session.char = SimpleNamespace(id=ENTITY)
        self.session.entity.wire_id = ENTITY
        self.session.log = lambda *args, **kwargs: None
        self.session.is_simulator = True
        self.player.combat = SimpleNamespace(dead=False)
        self.player.air = SimpleNamespace(active=False)
        self.player.view = SimpleNamespace(members={}, dialog_npc=None,
                                           expired_monsters=set(), private_monsters={})
        self.app.entity = lambda name, key: SimpleNamespace(kind=name, guid=int.from_bytes(key[-7:]), wire_id=key)
        self.place(witness())

    def place(self, seen):
        self.player.actor.body = SimpleNamespace(spaceno=seen.scene, position=seen.xyz)
        self.present = {}
        self.player.view.members.clear()
        self.player.view.dialog_npc = None
        for i, (wire, (no, xyz)) in enumerate(seen.actors.items(), 1):
            actor = SimpleNamespace(guid=i, entity=SimpleNamespace(kind='Npc', guid=i, wire_id=wire),
                                    template=no, body=SimpleNamespace(position=xyz))
            self.present[i] = actor
            self.player.view.members[i] = SimpleNamespace(actor=actor)
            if wire == seen.dialog_id:
                self.player.view.dialog_npc = actor

    def candidates(self, scene, *, simulator, viewer):
        return {**self.present, **world.candidates(self, viewer, scene)}

    async def change_locked(self, player, operation, mutate, *, extra_commit=None):
        assert player.lock.locked()
        properties = player.actor.properties
        draft = properties.fork()
        def validated(state):
            result = mutate(state)
            chapter.validate_offer(adv.story_view(state, self.tw), self.tw)
            return result
        receipt = self.db.execute(ENTITY, draft, operation, validated, on_commit=extra_commit)
        properties.publish(draft)
        return receipt

    async def chat(self, callback, *args):
        # Normal mail readers use Database's row factory. Checkpoints uses tuples.
        connection = sqlite3.connect(self.path)
        try:
            connection.row_factory = sqlite3.Row
            return callback(connection, *args)
        finally:
            connection.close()

    async def delegated(self, name, *args):
        self.sent.clear()
        method = self.registry.current.by_name[name]
        assert (len(args), 0) in method.signatures
        await api.handle(self.session, name, decode_args(encode_args(args))[0])
        return list(self.sent)


class SQLiteAndProtocol(unittest.IsolatedAsyncioTestCase):
    def realm(self, data):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        realm = Realm(Path(temp.name) / 'jianghu.db', state=data, schema=SCHEMA)
        self.addCleanup(lambda: realm.db.__exit__())
        return realm

    async def test_mail_and_gift_commit_together_relog_and_stale_request(self):
        realm = self.realm(player(gifts=1))
        before = realm.state()
        realm.db.db.execute("""CREATE TRIGGER reject_insert BEFORE INSERT ON character_emails
                              BEGIN SELECT RAISE(ABORT, 'reject letter'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            await realm.call(GIFT, WIRE, KEY, 1)
        self.assertEqual(realm.state(), before)
        self.assertFalse(realm.sent)
        self.assertEqual(realm.db.db.execute('SELECT count(*) FROM character_emails').fetchone(), (0,))
        realm.db.db.execute('DROP TRIGGER reject_insert')
        sent = await realm.call(GIFT, WIRE, KEY, 1)
        self.assertEqual([k for k, _ in sent], ['rpc_email_receive_email', 'rpc_email_unread_num_changed', GIFT])
        self.assertEqual(sent[-1][1], [0, dict(id=WIRE, stuff_no=301180, delta_v=4000)])
        self.assertNotIn(sync.JOURNAL, realm.state(View.OWNER))
        self.assertNotIn(sync.LETTERS, realm.state(View.OWNER))
        self.assertNotIn(sync.FAVOR, realm.state(View.OBSERVER))
        self.assertEqual(realm.state(View.OWNER)[sync.FAVOR]['favors'][1069]['favor'], 4000)
        saved = realm.state()
        realm.relog()
        self.assertEqual(realm.state(), saved)
        self.assertEqual((await realm.call(GIFT, WIRE, KEY, 1))[-1][1][0], service.INVALID)
        self.assertEqual(realm.state(), saved)
        rows = await realm.chat(emails.list_emails, ENTITY.hex(), mail.SYS_EMAIL, int(time.time()))
        self.assertEqual([r['template_no'] for r in rows], [471])
        self.assertEqual(rows[0]['title'], TW.get('npc_emails', 471)['title'])
        self.assertFalse(realm.db.pending(ENTITY))

    async def test_concurrent_last_stack_debit_and_single_threshold_letter(self):
        realm = self.realm(player(gifts=1))
        handler = realm.registry.current.by_name[GIFT].handler
        args = decode_args(encode_args((WIRE, KEY, 1)))[0]
        await asyncio.gather(*(handler(realm.session, GIFT, args) for _ in range(6)))
        self.assertEqual(sum(n == GIFT and args[0] == 0 for n, args in realm.sent), 1)
        self.assertEqual(len(await realm.chat(emails.list_emails, ENTITY.hex(), mail.SYS_EMAIL, int(time.time()))), 1)
        self.assertEqual(realm.state()[sync.FAVOR]['favors'][1069]['favor'], 4000)
        self.assertEqual(count(realm.state(), 301180), 0)

    async def test_adventure_bag_failure_rolls_back_and_allows_exactly_one_retry(self):
        data = accepted(341)
        for _ in range(5):
            step(data, TW)
        step(data, TW, 14866)
        for index in range(1, data[NORMAL_BAG]['capacity']+1):
            put(data, 201003, slot=index)
        realm = self.realm(data)
        realm.place(witness(5, 14168))
        tid = data[adv.TASKS][adv.CURRENT]
        item = data[adv.TASKS][tid]
        async with realm.player.lock:
            await adv.request_locked(realm, realm.player, 'finish_npc_dialog', tid, item)
            before = realm.state()
            await adv.request_locked(realm, realm.player, 'finish_task', tid, item)
            self.assertEqual(realm.sent[-1][1][:2], [False, 119])
            self.assertEqual(realm.state(), before)
        realm.relog()
        self.assertEqual(realm.state(), before)
        realm.place(witness(5, 14168))
        def remove_two(state):
            for k in (1, 2):
                del state[NORMAL_BAG][f'{k:024x}']
        await realm.server_event('test.free.slots', remove_two)
        async with realm.player.lock:
            await adv.request_locked(realm, realm.player, 'finish_task', tid, item)
            self.assertEqual(count(realm.state(), 509045), 1)
            self.assertEqual(await adv.request_locked(realm, realm.player, 'finish_task', tid, item),
                             'no_owner_task')
            self.assertEqual(realm.state()['base']['gold'], 20000)
        realm.relog()
        self.assertEqual(count(realm.state(), 305003), 1)
        self.assertEqual(realm.state()['adventure']['finally_finished'], {341: 1})

    async def test_npc_number_form_collection_and_relog(self):
        realm = self.realm(player(gifts=1))
        result = await realm.call(GIFT_NO, 3669, KEY, 1)
        self.assertEqual(result[-1][1], [0, dict(No=3669, stuff_no=301180, delta_v=4000)])
        realm.place(witness(17, 14103))
        await realm.call('rpc_npc_collect', 307)
        self.assertEqual(set(realm.state()[sync.FAVOR]['collection']), {307})
        revision = realm.player.actor.properties.revision
        await realm.call('rpc_npc_collect', 307)
        self.assertEqual(revision, realm.player.actor.properties.revision)
        await realm.call('rpc_npc_open_collect_ui')
        realm.relog()
        self.assertTrue(realm.state()[sync.FAVOR]['collection_ui_ts'])
        self.assertEqual(set(realm.state(View.OWNER)[sync.FAVOR]['collection']), {307})

    async def test_reject_stale_visibility_and_dead_targeting(self):
        realm = self.realm(player(gifts=2))
        saved = realm.state()
        realm.present.clear()
        self.assertNotEqual((await realm.call(GIFT, WIRE, KEY, 1))[-1][1][0], 0)
        realm.place(witness())
        realm.player.combat.dead = True
        self.assertNotEqual((await realm.call(GIFT, WIRE, KEY, 1))[-1][1][0], 0)
        realm.player.combat.dead = False
        realm.player.pending = True
        self.assertFalse(await realm.call(GIFT, WIRE, KEY, 1))
        self.assertEqual(realm.state(), saved)

    async def test_passive_jiangnan_and_jinling_events_keep_distance_and_date_checks(self):
        realm = self.realm(player())
        before = realm.state()
        realm.session.log = events = unittest.mock.Mock()
        realm.place(witness(7, 102004))
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_space', 7))
        self.assertEqual(events.call_args.kwargs['reason'], 'no_eligible_world_process')
        realm.place(witness(5, 406006, distance=2.126))
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_range', WIRE, 2))
        self.assertEqual(realm.gaps[-1][-1], 'distant_npc')
        self.assertEqual(events.call_args.kwargs['distance'], 2.126)
        realm.place(witness(5, 406006, distance=1.538))
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_range', WIRE, 2))
        self.assertEqual(events.call_args.kwargs['reason'], 'no_eligible_world_process')
        self.assertEqual(events.call_args.kwargs['template'], 406006)
        self.assertEqual(len(realm.gaps), 1)
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_range', WIRE, 5))
        self.assertEqual(len(realm.gaps), 2)
        self.assertEqual(realm.state(), before)

    async def test_real_local_range_without_matching_server_spawn_and_relog(self):
        realm = self.realm(player())
        seen = replace(witness(7, 300186), actors={}, dialog_id=None)
        realm.place(seen)
        reply = await realm.delegated('rpc_bigjianghu_enter_range', WIRE, 5)
        self.assertEqual(reply[0][1][0]['event'], b'npc_popo')
        self.assertEqual(reply[0][1][0]['data']['npc_id'], WIRE)
        realm.relog()
        realm.place(seen)
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_range', WIRE, 5))
        self.assertEqual(realm.gaps[-1][-1], 'world_cooldown')

    async def test_authoritative_gift_batch_limit_dialog_without_loss(self):
        data = player()
        put(data, 301013, 5)
        realm = self.realm(data)
        xyz = TW.get(world.EFFECTS, 107)['npc_coordinate']
        realm.place(OBS(7, xyz, NOW, ENTITY, {WIRE: (102005, xyz)}))
        output = await realm.call(service.PREFERENCE, WIRE, KEY, 4)
        self.assertEqual(output[0][1][0]['data']['str'][0].decode(), TW.get(world.EFFECTS, 162)['npc_popo'][0])
        self.assertEqual(count(realm.state(), 301013), 5)
        self.assertNotIn(sync.WORLD, realm.state())
        await realm.call(service.PREFERENCE, WIRE, KEY, 2)
        realm.relog()
        self.assertEqual(count(realm.state(), 301013), 3)
        self.assertEqual(realm.state()[sync.WORLD]['attr']['djh_zengli_player_fo'], 2.0)

    async def test_guide_requests_and_reconnect(self):
        realm = self.realm(player(40))
        realm.place(OBS(21, point(21, 452135), NOW, ENTITY))
        result = await realm.delegated('rpc_bigjianghu_enter_space', 21)
        self.assertEqual(result[0][0], 'task_event_from_server')
        self.assertEqual(result[0][1][1]['task_no'], 87523)
        realm.relog()
        saved = realm.state()
        self.assertEqual(saved[sync.WORLD]['attr']['djh_zytk'], 1.0)
        self.assertEqual(len(list(chapter.instances(saved[adv.TASKS]))), 1)
        realm.place(OBS(21, point(21, 452135), NOW, ENTITY))
        self.assertFalse(await realm.delegated('rpc_bigjianghu_enter_space', 21))
        self.assertEqual(realm.state(), saved)

    async def test_matched_local_chat_and_persisted_prompt(self):
        realm = self.realm(player())
        scene, no = 7, 22156
        realm.place(OBS(scene, point(scene, no), NOW, ENTITY))
        row = dict(npc_id=WIRE, npc_no=no)
        async with realm.player.lock:
            self.assertFalse(await adv.local_chat_locked(realm, realm.player, 'chat_with_npc_end', row))
            self.assertTrue(await adv.local_chat_locked(realm, realm.player, 'chat_with_npc_begin', row))
            self.assertFalse(await adv.local_chat_locked(realm, realm.player, 'chat_with_npc_end',
                                                         {**row, 'npc_id': b'wrong'}))
            self.assertTrue(await adv.local_chat_locked(realm, realm.player, 'chat_with_npc_begin', row))
            with patch.object(adv, 'SystemRandom', return_value=Random(1)):
                self.assertTrue(await adv.local_chat_locked(realm, realm.player, 'chat_with_npc_end', row))
        self.assertIn(375, realm.state()['adventure']['waiting_adventure'])
        realm.relog()
        realm.place(OBS(scene, point(scene, no), NOW, ENTITY))
        reply = await realm.delegated('adventure_confirm_trig', 375, 1)
        self.assertEqual(reply[-1][1][0]['errcode'], adv.OK)
        self.assertEqual(realm.state()['adventure']['finished'], {375: 1})
        self.assertEqual((await realm.call('adventure_finish', 375))[0][1][0]['errcode'], adv.UNFINISHED)
        self.assertFalse(realm.state()[adv.DONE])

    async def test_trap_movement_relog_finish_branch_and_duplicate(self):
        realm = self.realm(player())
        realm.place(OBS(5, trap(), NOW, ENTITY))
        async with realm.player.lock:
            with patch.object(adv, 'SystemRandom', return_value=Random(31)):
                await adv.movement_locked(realm, realm.player)
                await adv.movement_locked(realm, realm.player)
        prompts = [params for name, params in realm.sent if name == 'adventure_do_event']
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0][0]['event'], adv.HAPPENED)
        await realm.delegated('adventure_confirm_trig', 341, 1)
        for no in range(14859, 14866):
            if no in (14864, 14865):
                realm.relog()
            task_data = realm.state()[adv.TASKS]
            tid = task_data[adv.CURRENT]
            item = task_data[tid]
            self.assertEqual(item['No'], no)
            npc = 14168 if no in (14864, 14865) else TW.get('tasks', no).get('finish_npc_no')
            xyz = point(5, npc) if npc else trap()
            realm.place(OBS(5, xyz, NOW, ENTITY))
            async with realm.player.lock:
                if no == 14864:
                    await adv.request_locked(realm, realm.player, 'finish_task_debate', tid, item, [14865], 0, [])
                else:
                    await adv.request_locked(realm, realm.player, 'finish_npc_dialog', tid, item)
                await adv.request_locked(realm, realm.player, 'finish_task', tid, item)
        realm.relog()
        saved = realm.state()
        self.assertEqual(saved['adventure']['finally_finished'], {341: 1})
        self.assertEqual(saved[sync.JOURNAL]['choice'], {14864: 14865})
        self.assertEqual(count(saved, 509044), 1)
        for _ in range(2):
            reply = await realm.call('adventure_finish', 341)
            self.assertEqual(reply[0][1][0], dict(event=adv.FINAL, errcode=adv.OK, data=dict(idx=341)))
        self.assertEqual(realm.state(), saved)
        self.assertFalse(realm.db.pending(ENTITY))


    async def test_region_tip_private_actor_chat_expiry_and_relog(self):
        realm = self.realm(player())
        xyz = TW.get(world.EFFECTS, 200)['npc_coordinate']
        realm.place(OBS(7, xyz, NOW, ENTITY))
        async with realm.player.lock:
            await adv.movement_locked(realm, realm.player)
            await adv.movement_locked(realm, realm.player)
        self.assertEqual(realm.sent, [('area_tip_enter_area', [2])])
        name = 'rpc_bigjianghu_enter_region_in_space'
        await realm.call(name, 7, 3)
        self.assertEqual(realm.gaps[-1][1], 'invalid_region_edge')
        await realm.call(name, 7, 2)
        first, = world.candidates(realm, realm.player, 7).values()
        self.assertEqual((first.template, first.body.position), (102013, xyz))
        self.assertFalse(world.candidates(realm, realm.player, 5))
        await realm.call(name, 7, 2)
        self.assertEqual(realm.gaps[-1][1], 'invalid_region_edge')
        realm.relog()
        realm.place(OBS(7, xyz, NOW, ENTITY))
        npc, = world.candidates(realm, realm.player, 7).values()
        self.assertNotEqual(first.guid, npc.guid)
        self.assertEqual(npc.template, 102013)
        realm.player.view.members[npc.guid] = SimpleNamespace(actor=npc)
        realm.player.view.dialog_npc = npc
        await realm.call('rpc_bigjianghu_chat_with_npc', npc.entity.wire_id)
        self.assertEqual(realm.state(View.OWNER)[sync.WORLD]['attr']['djh_zengli_player_hongniang_start'], 1)
        expiry = realm.state()[sync.JOURNAL]['local_npcs'][102013]['expires']
        with patch.object(world.time, 'time', return_value=expiry):
            self.assertEqual(world.candidates(realm, realm.player, 7), {})
        realm.player.actor.body.position = TW.get(world.EFFECTS, 107)['npc_coordinate']
        await realm.call('rpc_bigjianghu_leave_region_in_space', 7, 2)
        self.assertNotIn(2, realm.state()[sync.JOURNAL]['regions'])

    async def test_region_delete_is_scoped_to_current_encounter(self):
        realm = self.realm(player())
        xyz = TW.get(world.EFFECTS, 550)['npc_coordinate']
        realm.place(OBS(7, xyz, NOW, ENTITY))
        await realm.call('rpc_bigjianghu_enter_region_in_space', 7, 13)
        self.assertIn(102021, realm.state()[sync.JOURNAL]['local_npcs'])
        await realm.call('rpc_bigjianghu_leave_region_in_space', 7, 13)
        self.assertIn(102021, realm.state()[sync.JOURNAL]['local_npcs'])
        realm.player.actor.body.position = point(7, 300186)
        await realm.call('rpc_bigjianghu_leave_region_in_space', 7, 13)
        self.assertNotIn(102021, realm.state()[sync.JOURNAL]['local_npcs'])
        self.assertFalse(world.candidates(realm, realm.player, 7))

    async def test_real_correspondence_private_archive_and_anti_forgery(self):
        realm = self.realm(player(gifts=4))
        realm.place(witness(7, 15163))
        await realm.call(favor.SEND, 67)
        self.assertEqual(realm.gaps[-1][-1], 'uncollected_correspondent')
        await realm.call('rpc_npc_collect', 67)
        await realm.call(GIFT, WIRE, KEY, 4)
        with patch.object(service, 'SystemRandom', return_value=Random(31)):
            await realm.call(favor.SEND, 67)
        saved = realm.state()
        eid = saved[sync.JOURNAL]['outgoing'][67]
        rows = await realm.chat(emails.list_emails, ENTITY.hex(), mail.SYS_EMAIL, int(time.time()))
        self.assertEqual({r['template_no'] for r in rows}, {574, 524})
        await realm.call(favor.SEND, 67)
        self.assertEqual(realm.gaps[-1][-1], 'daily_reply_limit')
        item = dict(eid=eid, etime=eid, etype=mail.NPC_EMAIL, content='江湖再会。', info=dict(sender_pattern=67))
        for forged in ({**item, 'etime': eid - 1}, {**item, 'info': dict(sender_pattern=38)},
                       {**item, 'info': dict(sender_pattern=67, reward={'gold': 200})},
                       {**item, 'content': 'x' * 51}, {**item, 'etype': mail.SYS_EMAIL}):
            self.assertEqual((await realm.call(favor.SAVE, forged))[-1][-1], [service.INVALID])
        self.assertEqual(realm.state(), saved)
        self.assertEqual((await realm.call(favor.SAVE, item))[-1][-1], [0])
        self.assertEqual((await realm.call(favor.SAVE, item))[-1][-1], [service.INVALID])
        realm.relog()
        archive = realm.state()[sync.LETTERS]['npc_mail_box'][67]
        self.assertEqual(archive[str(eid)]['content'], item['content'])
        self.assertNotIn(sync.LETTERS, realm.state(View.OWNER))
        self.assertEqual((await realm.call(favor.DELETE, 67, rows[0]['eid']))[-1][-1], [service.INVALID])
        self.assertEqual((await realm.call(favor.DELETE, 67, str(eid)))[-1][-1], [0])
        self.assertEqual((await realm.call(favor.DELETE, 67, str(eid)))[-1][-1], [service.INVALID])
        self.assertEqual(len(realm.state()[sync.LETTERS]['npc_mail_box'][67]), 2)

    async def test_qingya_extra_letters_all_three_thresholds_once(self):
        for threshold, no in zip((40000, 50000, 60000), (1588, 1587, 1586)):
            data = player(gifts=8)
            data[sync.FAVOR] = {'favors': {38: {'favor': threshold - 4000}}}
            realm = self.realm(data)
            realm.place(witness(7, 303557))
            await realm.call(GIFT, WIRE, KEY, 4)
            realm.relog()
            history = realm.state()[sync.LETTERS]['like_mail'][38]
            self.assertEqual(set(history), {no})
            rows = await realm.chat(emails.list_emails, ENTITY.hex(), mail.SYS_EMAIL, int(time.time()))
            self.assertEqual([r['template_no'] for r in rows], [no])
            self.assertEqual(json.loads(rows[0]['reward_json']), {'stuffs': [[366004, 12]]})
            realm.place(witness(7, 303557))
            await realm.call(GIFT, WIRE, KEY, 4)
            self.assertEqual(len(await realm.chat(emails.list_emails, ENTITY.hex(), mail.SYS_EMAIL, int(time.time()))), 1)


class MapEvidence(unittest.TestCase):
    def test_region_id_matches_all_direct_spawns_not_region_tag(self):
        matched = set()
        for proc in TW.rows[world.PROCESSES].values():
            trig = TW.rows[world.TRIGGERS].get(proc.get('trigger'), {})
            for scene, area in trig.get('scene_range_in', ()):
                for key in proc.get('function', ()):
                    effect = TW.get(world.EFFECTS, key)
                    if 'npc_coordinate' in effect:
                        seen = OBS(scene, effect['npc_coordinate'], NOW, ENTITY)
                        self.assertTrue(world._inside(TW, seen, area), (trig['id'], key))
                        matched.add(trig['id'])
        self.assertEqual(len(matched), 27)
        row = TW.get('spaces.s7.region', 3)
        self.assertEqual(row['region_tag'], 2)
        seen = OBS(7, TW.get(world.EFFECTS, 200)['npc_coordinate'], NOW, ENTITY)
        self.assertTrue(world._inside(TW, seen, 2))
        self.assertFalse(world._inside(TW, seen, 3))
        self.assertEqual(TW.get('spaces.s47.region', 29)['region_tag'], 25)
        self.assertEqual(TW.get(world.PROCESSES, 1198)['probability'], 0.0)
        seen = OBS(47, TW.get(world.EFFECTS, 1143)['stuff_coordinate'], NOW, ENTITY)
        self.assertIsNone(world._inside(TW, seen, 25))
        with self.assertRaisesRegex(service.Rejected, 'invalid_region_edge'):
            request(player(), 'rpc_bigjianghu_enter_region_in_space', (47, 25), seen)



class FurtherAdventures(unittest.TestCase):
    def start(self, idx, scene, serial, level, school):
        xyz = TW.get(f'spaces.s{scene}.trap', serial)['position']
        data = player(level)
        data['base']['school'] = school
        msg = adv.observe(data, TW, scene, xyz, NOW, rng=Random(31))
        self.assertEqual(msg[1]['data']['idx'], idx)
        self.assertEqual(adv.confirm(data, TW, idx, 1, NOW+1)[1]['errcode'], adv.OK)
        return data

    def test_wudang_quiz_rejects_invalid_percent_or_location(self):
        data = self.start(340, 17, 6, 80, 1)
        for _ in range(2):
            step(data, TW)
        tid = data[adv.TASKS][adv.CURRENT]
        pos = point(17, 14205)
        for ratio in (-1, True, 0.3, 1.2, float('nan')):
            self.assertIsNone(adv.progress(data, TW, 17, pos, 'finish_task_normal_question', tid, ratio))
        self.assertIsNone(adv.progress(data, TW, 5, pos, 'finish_task_normal_question', tid, 0.8))
        for _ in range(9):
            step(data, TW)
        self.assertEqual(data['adventure']['finally_finished'], {340: 1})
        self.assertEqual(len(data[adv.DONE]), 11)
        self.assertEqual(data['base']['gold'], 0)

    def test_huanxi_real_three_way_debate_and_school_restriction(self):
        trap_xyz = TW.get('spaces.s12.trap', 1)['position']
        for level, school in ((73, 3), (74, 1)):
            data = player(level)
            data['base']['school'] = school
            self.assertIsNone(adv.observe(data, TW, 12, trap_xyz, NOW, rng=Random(31)))
        for branch, school in ((14730, 3), (14731, 5), (14732, 3)):
            data = self.start(22, 12, 1, 74, school)
            step(data, TW)
            step(data, TW)
            tid = data[adv.TASKS][adv.CURRENT]
            self.assertIsNone(adv.progress(data, TW, 7, point(12, 14023), 'finish_task_debate', tid,
                                           [branch], 0, []))
            step(data, TW, branch)
            step(data, TW)
            self.assertEqual(data['adventure']['finally_finished'], {22: 1})
            self.assertEqual(data[sync.FAVOR]['adventure_branch_tasks'][22], [branch])
            self.assertEqual(set(data[adv.DONE]), {14727, 14728, 14729, branch})
            self.assertEqual(data['base']['gold'], 20000)
            self.assertEqual(data['base']['exp'], TW.level_start(74) + 2000)
            self.assertEqual((count(data, 503001), count(data, 509031)), (5, 1))

    def test_taiyin_tea_event_position_and_debate_fallback(self):
        xyz = TW.get('spaces.s30.trap', 1)['position']
        self.assertIsNone(adv.observe(player(39), TW, 30, xyz, NOW, rng=Random(31)))
        data = self.start(459, 30, 1, 40, 1)
        step(data, TW)
        tid = data[adv.TASKS][adv.CURRENT]
        self.assertIsNone(adv.progress(data, TW, 30, xyz, 'try_finish_task_event', tid))
        for _ in range(4):
            step(data, TW)
        self.assertEqual(data[adv.DONE], dict.fromkeys(range(41119, 41124), True))
        self.assertEqual(data['adventure']['finally_finished'], {459: 1})
        self.assertEqual(data['base']['gold'], 5000)
