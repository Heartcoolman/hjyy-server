"""P9-B. TW 63.1.1.79 table, state, protocol and transaction checks, server-only draft."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from functools import cache
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from generated.common_pb2 import PropItem
from hjyy import services
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p9_zongpai as rpc
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode, encode
from hjyy.services import chapter, chapter_rules, level_cap as cap
from hjyy.services import p8_renwuzhi as rw, p9_zongpai as z, story_engine
from hjyy.services.combat import Combat
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p9_zongpai as sync
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE, LIVE_VERSION
from hjyy.sync.schema import Flag, Rule, View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit.test_p8b_xingzhen import CARD_A, CARD_B, cards_state, make_card


def stamp(day, hour=12, minute=0, second=0):
    return int(datetime(2026, 3, day, hour, minute, second,
                        tzinfo=ZoneInfo('Asia/Taipei')).timestamp())


NOW = stamp(8)


@cache
def data():
    return TwData.load()


def avatar(school=1, level=69, *, gold=0, bag=None):
    tw = data()
    base = dict(school=school, body_type=next(iter(tw.schools()[school])),
                level=level, exp=tw.level_start(level), gold=gold, rebirth_level=0)
    state = dict(base=base, skills=Combat.skills(tw, base), tasks_data={}, tasks_finish_map={})
    for slot in (1, 2, 3, 4, 6, 7, 11, 12):
        state['skills'][state['skills']['slot'][slot]]['_level'] = min(level, 69)
    sync.restore(state)
    items = NormalItems.load(tw)
    items.initialize(state)
    for no, qty in (bag or {}).items():
        items.grant(state, no, qty)
    return state


def count(state, no):
    return sum(i['wrap_count'] for _, i in item_entries(state[NORMAL_BAG]) if i['No'] == no)


def schema():
    children = dict(LIVE.children)
    base, skills = children['base'], children['skills']
    # The merger adds the persistent, public school and body fields from P9-C.
    identity = Rule(int, Flag.ALL_CLIENTS | Flag.PERSISTENT | Flag.HOMEWORLD_NEED)
    children['base'] = replace(base, children={
        **base.children, **sync.BASE_CHILDREN, 'school': identity, 'body_type': identity,
        'creation_school': Rule(int, Flag.SERVER_ONLY | Flag.PERSISTENT)})
    children['skills'] = replace(skills, item=replace(skills.item, children={
        **skills.item.children, **sync.SKILL_CHILDREN}))
    return replace(LIVE, children={**children, **sync.ROOTS})


def paths(school, kind):
    """Traverse real task edges, including debate-only incoming edges."""
    tw = data()
    first = (tw.get('zongpai_task_base', school)['zong_has_none_task'] if kind == z.ZONG
             else tw.get('school_change_data', 1)['change_school_task'])
    pending = [(first, [])]
    while pending:
        n, trail = pending.pop()
        row = tw.get('tasks', n)
        debate = row.get('ques_argue_no')
        choices = story_engine.valid_debate_branches(tw, debate) if debate else {()}
        for choice in choices:
            route = [*trail, (n, choice)]
            later = [m for m in choice or row.get('post_task', ())
                     if school in tw.get('tasks', m).get('school_no', (school,))]
            if row.get('change_school') or not later:
                yield route
            else:
                if len(later) != 1 or later[0] in dict(route):
                    raise AssertionError('Invalid school quest branch')
                pending.append((later[0], route))


def advance(state, route):
    tw = data()
    joined = False
    for n, choice in route:
        z.story_view(state, tw)
        tasks = state[chapter.TASKS]
        tid = tasks.pop(chapter.CURRENT)
        item = tasks.pop(tid)
        if item['No'] != n or item['state'] != chapter.DOING:
            raise AssertionError((n, item))
        state[chapter.FINISHED][n] = True
        joined = z.after_finish(state, tw, n, list(choice))
    z.story_view(state, tw)
    return joined


def joined(ident=101, **kwargs):
    tw = data()
    school = tw.get('zongpai_base', ident)['school']
    state = avatar(school, **kwargs)
    row = next(r for r in tw.rows['zongpai_skill_base'].values() if r['zongpai_id'] == ident)
    route = next(p for p in paths(school, z.ZONG) if p[-1][0] in row['join_task'])
    z.offer(state, tw, z.ZONG, NOW)
    if not advance(state, route):
        raise AssertionError('Terminal did not join')
    return state


def face_args(school=2, body=1):
    raw = b'\xff\x03' + b'\0'.join((b'', b'', b'1', b'1', str(body).encode(), b'1',
                                  b'\x01\x01e', b'', b'1.0'))
    return school, body, raw, 1, 1, 1


def transfer_ready():
    tw = data()
    state = avatar(4, 89, bag={301643: 1})
    state[chapter.FINISHED][6020] = True
    z.offer(state, tw, z.CHANGE, NOW)
    route = next(p for p in paths(4, z.CHANGE) if p[-1][0] == 70129)
    advance(state, route[:-1])
    return state


def switch_stub(state, tw, school, now, *, body_type):
    # P9-C owns equipment/skill migration, isolated here to verify the caller.
    base = state['base']
    base.setdefault('creation_school', base['school'])
    base.update(school=school, body_type=body_type)
    state['skills'] = Combat.skills(tw, base)


class Seal(unittest.TestCase):
    def test_128_to_129_keep_xp_without_130(self):
        tw = data()
        for limit in (129, 130, 160, None):
            with self.subTest(limit=limit):
                base = {'level': 128, 'exp': tw.level_start(129) - 1}
                cap.grant_exp_capped(tw, base, 1, limit)
                self.assertEqual((base['level'], base['exp']), (129, tw.level_start(129)))
                cap.grant_exp_capped(tw, base, 888, limit)
                self.assertEqual(base['exp'], tw.level_start(129) + 888)
                cap.grant_exp_capped(tw, base, 999_999_999, limit)
                self.assertEqual(base, {'level': 129, 'exp': tw.level_start(130) - 1})
                cap.grant_exp_capped(tw, base, 1, limit)
                self.assertEqual(tw.level_for_exp(base['exp']), 129)
                self.assertEqual(cap.cap_level(160, limit), 129)

    def test_legacy_seal_and_saves_remain_intact(self):
        tw = data()
        base = {'level': 68, 'exp': tw.level_start(69) - 1}
        cap.grant_exp_capped(tw, base, 99_999_999, 69)
        self.assertEqual((base['level'], base['exp']), (69, tw.level_start(70) - 1))
        for n, seal in ((129, 69), (130, 129), (160, None)):
            base = dict(level=n, exp=tw.level_start(n))
            old = dict(base)
            cap.grant_exp_capped(tw, base, 123, seal)
            self.assertEqual(base, old)
        rebirth = dict(level=160, rebirth_level=1, exp=123)
        cap.grant_exp_capped(tw, rebirth, 654)
        self.assertEqual(rebirth['exp'], 123)
        with self.assertRaises(TableError):
            cap.grant_exp_capped(tw, {'level': 128, 'exp': 0}, 1)
        for limit in (0, -1, False):
            with self.assertRaises(TableError):
                cap.cap_level(1, limit)

    def test_tw_server_seal_all_modes_and_private_host(self):
        tw = data()
        self.assertEqual(len(tw.rows['server_level_data']), 130)
        self.assertEqual(cap.server_days(tw, NOW, NOW), 0)
        self.assertEqual(cap.server_days(tw, NOW, stamp(9, 4, 59, 59)), 0)
        self.assertEqual(cap.server_days(tw, NOW, stamp(9, 5)), 1)
        for days, limit in ((0, 45), (3, 70), (59, 128), (60, 128), (61, 129), (63, 129)):
            self.assertEqual(cap.server_level(tw, 95000, open_days=days), limit)
        for mode, unlock in enumerate((61, 185, 173, 201), 1):
            with self.subTest(mode=mode):
                self.assertLess(cap.server_level(tw, open_days=unlock - 1, mode=mode), 129)
                self.assertEqual(cap.server_level(tw, open_days=unlock, mode=mode), 129)
                self.assertEqual(cap.server_level(tw, open_days=unlock, mode=mode, level_cap=69), 69)
        for kwargs in (dict(open_days=-1), dict(open_days=True), dict(open_days=3, mode=9)):
            with self.assertRaises(ValueError):
                cap.server_level(tw, **kwargs)
        with self.assertRaises(ValueError):
            cap.server_days(tw, NOW, NOW - 1)


class Xingzhen(unittest.TestCase):
    def test_rank_enhance_inherit_use_distinct_tw_openings(self):
        tw = data()
        for n in (138, 139, 140):
            self.assertEqual(tw.get('gameplay_opening_rule', n)['level'], 89)
        for level in (88, 89, 129):
            for rule in (138, 139, 140):
                with self.subTest(level=level, rule=rule):
                    state, items = cards_state(tw, {
                        CARD_A: make_card(CARD_A, 10011, namesake=1),
                        CARD_B: make_card(CARD_B, 10011, power=10000, enhance_level=1)},
                        bag={3154101: 1, 3154201: 2}, level=level)
                    old = deepcopy(state)
                    if rule == 138:
                        code = rw.card_rankup(state, tw, items, CARD_A)
                    elif rule == 139:
                        code = rw.card_enhance(state, tw, items, CARD_A, {3154101: 1})
                    else:
                        code = rw.card_inherit(state, tw, CARD_A, CARD_B)
                    if level == 88:
                        self.assertEqual(code, rw.ERR_CARD_LEVEL[rule])
                        self.assertEqual(state, old)
                    else:
                        self.assertEqual(code, 0)
                        self.assertNotEqual(state, old)

    def test_lianxing_stays_at_140(self):
        tw = data()
        state, items = cards_state(tw, {CARD_A: make_card(CARD_A, 170014)}, level=129)
        old = deepcopy(state)
        self.assertEqual(tw.get('gameplay_opening_rule', 137)['level'], 140)
        self.assertEqual(rw.card_refine(state, tw, items, CARD_A, '3', 1), rw.ERR_CARD_LEVEL[137])
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, '3'), rw.ERR_CARD_LEVEL[137])
        self.assertEqual(state, old)



class Rules(unittest.TestCase):
    def refuse(self, code, state, op, *args, **kwargs):
        before = deepcopy(state)
        with self.assertRaises(z.Refused) as result:
            op(state, data(), *args, **kwargs)
        self.assertEqual(result.exception.code, code)
        self.assertEqual(state, before)

    def test_idempotent_restore_visibility_privacy_and_store(self):
        tw = data()
        rules = schema()
        verify_permissions(rules)
        legacy = {'base': {'level': 69, 'exp': tw.level_start(69), 'school': 1}}
        base = dict(legacy['base'])
        sync.restore(legacy)
        self.assertEqual(legacy['bqk_data'], {})
        self.assertTrue(base.items() <= legacy['base'].items())
        state = joined(101, bag={395003: 1})
        z.decipher(state, tw, [115])
        z.refresh(state, tw, NOW)
        state['base']['server_level'] = 129
        state['zongpai']['check_flag'] = 1
        state['skills'][115]['zongpai_xiulian'] = dict(step=0, state=1)
        before = deepcopy(state)
        sync.restore(state)
        self.assertEqual(state, before)
        props = Properties(1, rules, LIVE_VERSION, state)
        owner = props.snapshot(View.OWNER)
        self.assertEqual(owner['base']['server_level'], 129)
        self.assertEqual(owner['skills'][115]['zongpai_no'], 1)
        self.assertFalse({'check_flag', 'switch_day'} & owner['zongpai'].keys())
        self.assertFalse({'zongpai', 'bqk_data', 'skills'} & props.snapshot(View.OBSERVER).keys())
        stored = props.snapshot(View.STORE)
        self.assertNotIn('server_level', stored['base'])
        self.assertEqual(stored['zongpai']['check_flag'], 1)
        restored = deepcopy(stored)
        sync.restore(restored)
        self.assertEqual(restored, stored)
        self.assertEqual(z.active_no(restored, 115), 1)

    def test_20_join_terminals_160_books_and_unrelated_history(self):
        tw = data()
        seen = set()
        for ident in tw.rows['zongpai_base']:
            with self.subTest(branch=ident):
                state = joined(ident)
                root = state['zongpai']
                self.assertEqual(root['ID'], ident)
                self.refuse(z.DUPLICATE, state, z.join, ident)
                state['tasks_data']['yiwen_reward'] = {106: 1}
                state['tasks_finish_map'][6020] = True
                main = z.story_view(state, tw)
                self.assertEqual(main[chapter.TASKS], {'yiwen_reward': {106: 1}})
                self.assertEqual(main[chapter.FINISHED], {6020: True})
                key = state['base']['school'], root['No']
                costs = [(sid, cost['dj_stuff_no'])
                         for (*prefix, sid), cost in tw.rows['zongpai_decipher_costs'].items()
                         if tuple(prefix) == key]
                self.assertEqual(len(costs), 8)
                for sid, no in costs:
                    NormalItems.load(tw).grant(state, no, 1)
                    z.decipher(state, tw, [sid])
                    self.assertEqual(count(state, no), 0)
                    self.assertEqual(z.active_no(state, sid), root['No'])
                    self.refuse(z.DECIPHERED, state, z.decipher, [sid])
                    seen.add(no)
        self.assertEqual(seen, tw.rows['zongpai_skill_stuff'].keys())

    def test_join_level_wrong_school_rebirth_and_forged_branch(self):
        tw = data()
        for level in (68, 130, 160):
            state = avatar(level=level)
            self.refuse(z.LEVEL, state, z.offer, z.ZONG, NOW)
        state = avatar(level=69)
        state['skills'][115]['_level'] = 68
        self.refuse(z.SKILL_LEVEL, state, z.offer, z.ZONG, NOW)
        state['skills'][115]['_level'] = 69
        self.refuse(z.NO_TASK, state, z.join, 101)
        self.refuse(z.INVALID_SCHOOL, state, z.join, 201)
        self.refuse(z.NO_ZONGPAI, state, z.switch, 102, NOW)
        tid, number = z.offer(state, tw, z.ZONG, NOW)
        self.assertEqual(number, 28061)
        self.refuse(z.NO_TASK, state, z.offer, z.ZONG, NOW)
        state[chapter.TASKS][tid][chapter_rules.AFTER_TASKS] = [28074]
        with self.assertRaises(FieldError):
            z.story_view(state, tw)
        state = avatar(level=129)
        state['base']['rebirth_level'] = 1
        self.refuse(z.LEVEL, state, z.offer, z.ZONG, NOW)
        self.assertFalse(z.is_task(tw, 28159))
        self.assertTrue(all(not z.is_task(tw, n) for n in range(87008, 87049)))

    def test_decipher_upgrade_guards_no_costs(self):
        self.refuse(z.NOT_JOINED, avatar(), z.upgrade_step, 115, -1)
        state = joined()
        self.refuse(z.NO_STUFF, state, z.decipher, [115])
        for bad in (115, [], [115, 115], {'id': 115}):
            self.refuse(z.INVALID, state, z.decipher, bad)
        for bad in ([True], [206], [99999], [{}]):
            self.refuse(z.INVALID_SKILL, state, z.decipher, bad)
        self.refuse(z.INVALID_PILL, state, z.upgrade_step, 115, 0)
        self.refuse(z.SKILL_160, state, z.upgrade_step, 115, -1)
        self.refuse(z.UNAVAILABLE, state, z.shenru, 115)
        self.refuse(z.NOT_SHENRU, state, z.shenru, 115, select=1)
        state['base']['level'] = 129
        state['skills'][115]['_level'] = 160
        self.refuse(z.NOT_MAX_SKILL, state, z.upgrade_step, 115, -1)
        for slot in z.WUXUE_SLOTS:
            state['skills'][state['skills']['slot'][slot]]['_level'] = 160
        self.refuse(z.NOT_REBIRTH, state, z.upgrade_step, 115, -1)
        state['base']['level'] = 160
        state['base']['rebirth_level'] = 1
        self.refuse(z.LEVEL, state, z.upgrade_step, 115, 301642)

    def test_switch_cost_atomicity_tiers_reset_and_inactive_decipher(self):
        tw = data()
        state = joined(101, bag={395003: 1, 301642: 1200}, gold=1_200_000)
        z.decipher(state, tw, [115])
        self.refuse(z.DUPLICATE, state, z.switch, 101, NOW)
        self.refuse(z.OTHER_SCHOOL, state, z.switch, 201, NOW)
        self.refuse(z.INVALID_ID, state, z.switch, True, NOW)
        self.refuse(z.NO_MATERIAL, joined(gold=50000), z.switch, 102, NOW)
        self.refuse(z.NO_MONEY, joined(bag={301642: 50}, gold=49999), z.switch, 102, NOW)
        for i, cost in enumerate((50, 100, 150, 200, 300, 300), 1):
            material, gold = count(state, 301642), state['base']['gold']
            z.switch(state, tw, 102 if i % 2 else 101, NOW)
            self.assertEqual(count(state, 301642), material - cost)
            self.assertEqual(state['base']['gold'], gold - cost * 1000)
            self.assertEqual(state['zongpai']['switch_zongpai_daily_times'], i)
            self.assertEqual(z.active_no(state, 115), -1 if i % 2 else 1)
        self.refuse(z.INVALID, state, z.switch, 102, stamp(7))
        z.refresh(state, tw, stamp(9, 4, 59, 59))
        self.assertEqual(state['zongpai']['switch_zongpai_daily_times'], 6)
        z.refresh(state, tw, stamp(9, 5))
        self.assertEqual(state['zongpai']['switch_zongpai_daily_times'], 0)
        z.switch(state, tw, 102, stamp(9, 5))
        self.assertEqual(count(state, 301642), 50)
        self.assertEqual(state['base']['gold'], 50_000)

    def test_tuple_effect_overrides_and_fallback(self):
        tw = data()
        for name, number, no, source, key in (
                ('skill', 1001011, 2, 'zongpai_replace_skills', (1001011, 2)),
                ('skill_dmg', 227, 2, 'zongpai_skill_dmg', (227, 1, 2)),
                ('magic_fields', 10809, 1, 'zongpai_magic_fields', (10809, 1)),
                ('magic_fields', 323004, 2, 'magic_fields', '323005_1'),
                ('hit_points', 100101801, 1, 'zongpai_hit_points', (100101801, 1)),
                ('hit_points', 90601, 2, 'hit_points', '906_1_90603'),
                ('buffs', 1027, 2, 'zongpai_buffs', (1027, 1, 2)),
                ('buffs', 540155, 1, 'buffs', '540158_1'),
                ('skill', 115, -1, 'skill', '115_1')):
            with self.subTest(table=name, key=key):
                self.assertEqual(z.effect_row(tw, name, number, no), tw.get(source, key))
        self.assertEqual(z.effect_row(tw, 'memory', 325, 101), (1052,))
        self.assertEqual(z.effect_row(tw, 'memory', 325, 1), ())

    def test_ordinary_school_conversion_routes_and_epilogues(self):
        tw = data()
        seen = set()
        for school in range(1, 10):
            for route in paths(school, z.CHANGE):
                number = route[-1][0]
                marker = tw.get('tasks', number)
                if not marker.get('change_school'):
                    self.assertEqual(number, 70132)
                    continue
                with self.subTest(source=school, marker=number):
                    state = avatar(school, 89, bag={301643: 1})
                    state[chapter.FINISHED][6020] = True
                    z.offer(state, tw, z.CHANGE, NOW)
                    advance(state, route[:-1])
                    target, = state['base']['school_change_info']['school_can_change']
                    self.assertNotEqual(school, target)
                    body = next(iter(tw.schools()[target]))
                    args = face_args(target, body)
                    scene = marker.get('parallel_universes', 17)
                    old_tid = state[chapter.TASKS][chapter.CURRENT]
                    tid, completed, preview = z.change_school(
                        state, tw, args, NOW, scene, switch_school=switch_stub)
                    self.assertEqual((tid, completed), (old_tid, number))
                    self.assertEqual(preview['face_info'], args[2])
                    self.assertEqual(count(state, 301643), 0)
                    self.assertEqual(state['base']['school'], target)
                    self.assertEqual(state['base']['creation_school'], school)
                    self.assertEqual(state['base']['school_change_info']['last_school'], school)
                    self.assertEqual(z.story_view(state, tw)['tasks_finish_map'], {6020: True})
                    seen.add((school, target))
        self.assertEqual(seen, {(s, t) for s in range(1, 10) for t in range(1, 10) if s != t})

    def test_transfer_level_passphrase_scene_cooldown_and_rollback(self):
        tw = data()
        state = avatar(4, 88)
        self.refuse(z.LEVEL, state, z.offer, z.CHANGE, NOW)
        state = avatar(4, 89)
        self.refuse(z.MAIN_REQUIRED, state, z.offer, z.CHANGE, NOW)
        state[chapter.FINISHED][6020] = True
        self.refuse(z.SCHOOL_REQUIRED, state, z.change_school, face_args(), NOW, 17,
                    switch_school=switch_stub)
        ready = transfer_ready()
        self.refuse(z.SCHOOL_DOING, ready, z.offer, z.CHANGE, NOW)
        self.refuse(z.SCHOOL_SPACE, ready, z.change_school, face_args(), NOW, 1,
                    switch_school=switch_stub)
        self.refuse(z.SCHOOL_REQUIRED, ready, z.change_school, face_args(1), NOW, 17,
                    switch_school=switch_stub)
        self.refuse(z.INVALID_SCHOOL, ready, z.change_school, face_args(2, 0), NOW, 17,
                    switch_school=switch_stub)
        self.refuse(z.INVALID, ready, z.change_school, (*face_args()[:3], 2, 1, 1),
                    NOW, 17, switch_school=switch_stub)
        for root, key, value, err in (('team', 'team_id', b'party', z.SCHOOL_TEAM),
                                      ('combat', 'in_battle', True, z.SCHOOL_FORBIDDEN)):
            self.refuse(err, {**ready, root: {key: value}}, z.change_school, face_args(),
                        NOW, 17, switch_school=switch_stub)

        def abort(*args, **kwargs):
            switch_stub(*args, **kwargs)
            raise z.Refused(z.SCHOOL_FORBIDDEN, 'equipment_failure')

        self.refuse(z.SCHOOL_FORBIDDEN, ready, z.change_school, face_args(), NOW, 17,
                    switch_school=abort)
        ready['base']['potential_plan'] = {0: {'STR': 5}}
        z.change_school(ready, tw, face_args(), NOW, 17, switch_school=switch_stub)
        self.assertEqual(ready['base']['potential_plan'], {0: {}})
        self.assertEqual(ready['base']['potential_point'][0], ready['base']['total_potential_point'])
        self.refuse(z.SCHOOL_CD, ready, z.change_school, face_args(), NOW, 17,
                    switch_school=switch_stub)
        advance(ready, [(70130, ())])
        cd = tw.get('school_change_data', 1)['school_change_cd']
        self.refuse(z.SCHOOL_CD, ready, z.offer, z.CHANGE, NOW + cd)
        self.assertEqual(z.offer(ready, tw, z.CHANGE, NOW + cd + 1)[1], 70114)
        self.assertEqual(ready[chapter.FINISHED], {6020: True})

    def test_marker_cannot_finish_by_task_call_or_expired_item(self):
        tw = data()
        state = transfer_ready()
        premature = deepcopy(state)
        premature[chapter.FINISHED][70129] = True
        with self.assertRaises(FieldError):
            z.after_finish(premature, tw, 70129, [])
        items = NormalItems.load(tw)
        state[NORMAL_BAG] = {}
        items.initialize(state)
        items.grant(state, 360073, 1)
        self.refuse(z.NO_STUFF, state, z.change_school, face_args(), NOW, 17,
                    switch_school=switch_stub)
        items.grant(state, 301643, 1)
        z.change_school(state, tw, face_args(), NOW, 17, switch_school=switch_stub)
        self.assertEqual(count(state, 360073), 1)
        self.assertEqual(count(state, 301643), 0)

    def test_training_cleared_inactive_until_rejoin(self):
        tw = data()
        state = joined(101, bag={395003: 1})
        z.decipher(state, tw, [115])
        z.save_school(state, tw, 2)
        self.assertEqual(state['zongpai']['last_school_zongpai'], {115: 1})
        self.assertEqual(state['zongpai']['ID'], 0)
        self.assertEqual(z.active_no(state, 115), -1)
        switch_stub(state, tw, 2, NOW, body_type=1)
        z.restore_school(state, tw)
        self.assertEqual(state['zongpai']['ID'], 0)
        z.save_school(state, tw, 1)
        switch_stub(state, tw, 1, NOW, body_type=1)
        for slot in z.WUXUE_SLOTS:
            state['skills'][state['skills']['slot'][slot]]['_level'] = 69
        z.restore_school(state, tw)
        before = dict(state[chapter.FINISHED])
        self.assertIsNone(z.offer(state, tw, z.ZONG, NOW))
        self.assertEqual(state[chapter.FINISHED], before)
        self.assertEqual(state['zongpai']['ID'], 101)
        self.assertEqual(z.active_no(state, 115), -1)

    def test_armory_level_home_proof_and_attr_boundaries(self):
        tw = data()
        state = avatar(level=119)
        self.assertEqual(z.armory_access(state, tw), 121304)
        self.assertEqual(z.armory_attrs(state, tw), {})
        for level in (120, 129):
            state = avatar(level=level)
            self.assertEqual(z.armory_access(state, tw), 0)
            self.assertEqual(z.armory_home(state, tw), z.OK)
            self.assertEqual(z.armory_home(state, tw, ring=2), z.B_BREAK1)
            self.assertEqual(z.armory_home(state, tw, ring=3), z.B_BREAK2)
            from unittest.mock import patch
            with patch('hjyy.services.p13_frozen_fallback.HOME_FROZEN', False):
                self.assertEqual(z.armory_home(state, tw), z.B_NO_HOME)
            self.assertEqual(z.armory_access(state, tw, ring=2), z.B_BREAK1)
            self.assertEqual(z.armory_access(state, tw, ring=3), z.B_BREAK2)
            self.assertEqual(z.armory_request(state, tw, 'rpc_bqk_wujian', (10, 1001, 1)),
                             z.B_CLOSED)
        state['bqk_data'][10] = {1001: {'unlocked': 1}}
        book = state['bqk_data'][10][1001]
        for ring in (1, 2, 3):
            book[ring] = {'unlock_data': {'unlocked': 1, 'self_canwu_exp': 44},
                          'point_data': {1001001 + ring * 100: {'unlocked': 1}}}
        attrs = {'P_ATK_MIN': 4, 'M_ATK_MAX': 1, 'PVP_DMG_UP': 2}
        self.assertEqual(z.armory_attrs(state, tw), attrs)
        owner = schema().project(state, View.OWNER)
        self.assertNotIn('self_canwu_exp', owner['bqk_data'][10][1001][1]['unlock_data'])
        state['base'].update(school=10, old_school=1)
        self.assertEqual(z.armory_attrs(state, tw),
                         dict(tw.get('bingqiku_attr', (1001101, 1001))['compose_attr']))
        book[1]['point_data'][1001101]['unlocked'] = 0
        self.assertEqual(z.armory_attrs(state, tw), {})



class Routes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.registry = Registry(catalog=cls.catalog).current
        cls.schema = schema()

    def test_registry_matches_every_call_and_callback(self):
        self.assertEqual(len(rpc.ROUTES), 13)
        self.assertEqual(set(self.registry.modules['imp_p9_zongpai']), set(rpc.ROUTES))
        for name, method in rpc.ROUTES.items():
            self.assertEqual(method.signatures, set(self.catalog.get(name).sampled_arities))
            self.assertEqual(method.requires, 'catalog')
        for name, declared in (
                ('rpc_zongpai_skill_decipher', ('Int', 'List')),
                ('rpc_zongpai_client_back', ('Dict',)),
                ('zongpai_shenru_rpc_back', ('Dict',)),
                ('rpc_change_body_type_by_stuff_back', ('Int', 'Dict')),
                ('rpc_bqk_back', ('Str', 'Int', 'Dict'))):
            self.assertEqual(self.catalog.get(name).s2c_decls[0].arg_types, declared)

    def environment(self, state):
        props = Properties(1, self.schema, LIVE_VERSION, state)
        sql = sqlite3.connect(':memory:')
        self.addCleanup(sql.close)
        sql.execute('CREATE TABLE avatars(id BLOB, school INTEGER, body_type INTEGER, '
                    'creation_data BLOB, appearance_json TEXT, remove_ts INTEGER)')
        old = encode({'nickname': '本地测试', 'appearance': {'body_info': b'preserved'}})
        with sql:
            sql.execute('INSERT INTO avatars VALUES(?,?,?,?,?,0)',
                        (b'hero', state['base']['school'], state['base']['body_type'],
                         old.SerializeToString(), '{}'))
        log = []
        world = SimpleNamespace(tw=data(), players={}, flush_owner=AsyncMock(
            side_effect=lambda _: log.append('flush')))
        world.app = SimpleNamespace(world=world, db=SimpleNamespace(delivered=AsyncMock()))
        session = SimpleNamespace(
            app=world.app, state='IN_GAME', log=Mock(), entity=SimpleNamespace(guid=1),
            char=SimpleNamespace(appearance={}, face_info_version=0),
            conn=SimpleNamespace(abort=Mock()), reply=AsyncMock(
                side_effect=lambda *args: log.append(args)))
        actor = SimpleNamespace(body=SimpleNamespace(spaceno=17), properties=props)
        player = SimpleNamespace(actor=actor, session=session, pending=False, lock=asyncio.Lock(),
                                 combat=SimpleNamespace(in_battle=False))
        world.players[1] = player

        async def change_locked(who, operation, mutate, *, extra_commit=None):
            self.assertIs(who, player)
            self.assertTrue(player.lock.locked())
            with sql, props.edit() as draft:
                mutate(draft)
                z.story_view(draft, world.tw)
                saved = self.schema.project(draft, View.STORE)
                if extra_commit:
                    extra_commit(sql, b'hero', saved)
            return SimpleNamespace(revision=props.revision, operation=operation)

        world.change_locked = change_locked
        return SimpleNamespace(player=player, session=session, props=props, db=sql,
                               world=world, log=log)

    async def call(self, env, name, *args):
        await self.registry.by_name[name].handler(env.session, name, args)

    async def test_double_decipher_and_double_switch_serialize(self):
        env = self.environment(joined(bag={395003: 2, 301642: 150}, gold=150000))
        await asyncio.gather(*(self.call(env, rpc.DECIPHER, [115]) for _ in range(2)))
        self.assertEqual(env.log, ['flush', (rpc.DECIPHER, 0, []),
                                   (rpc.DECIPHER, z.DECIPHERED, [])])
        self.assertEqual(env.props.revision, 1)
        env.log.clear()
        await asyncio.gather(*(self.call(env, rpc.SWITCH, 102) for _ in range(2)))
        self.assertEqual(env.props.revision, 2)
        self.assertEqual(env.log, ['flush', ('rpc_zongpai_client_back',
                                               {'event': rpc.SWITCH, 'e_c': 0}),
                                   ('rpc_zongpai_client_back',
                                    {'event': rpc.SWITCH, 'e_c': z.DUPLICATE})])
        stored = env.props.snapshot(View.STORE)
        self.assertEqual((count(stored, 395003), count(stored, 301642)), (1, 100))
        self.assertEqual(stored['base']['gold'], 100000)
        reloaded = sync.restore(deepcopy(stored))
        self.assertEqual(reloaded, stored)
        self.assertEqual(reloaded['zongpai']['last_zongpai_status'], {115: 1})
        self.assertEqual(env.world.app.db.delivered.await_count, 2)

    async def test_160_rebirth_combat_and_armory_rejections_have_no_commits(self):
        env = self.environment(joined(level=129))
        await self.call(env, rpc.UPGRADE, 115, -1)
        await self.call(env, rpc.SHENRU, 115)
        await self.call(env, rpc.SELECT, 115, 1)
        self.assertEqual(env.log, [
            ('rpc_zongpai_client_back', {'e_c': 107220, 'event': rpc.UPGRADE}),
            ('zongpai_shenru_rpc_back', {'e_c': 127552, 'event': 'e_zongpai_skill_shenru'}),
            ('zongpai_shenru_rpc_back', {'e_c': 127535, 'event': 'e_zongpai_skill_shenru_select'})])
        for name, args, code in (
                ('rpc_bqk_canwu', ([],), z.B_CLOSED),
                ('rpc_bqk_unlock_jianpu', (10, 1001, 0), z.NO_STUFF),
                ('rpc_bqk_unlock_point', (10, 1001, 2, 1001201), z.B_BREAK1),
                ('rpc_bqk_open_pinjian', (10, 1001, 3), z.B_BREAK2),
                ('rpc_bqk_wujian', (10, 1001, 1), z.B_CLOSED)):
            await self.call(env, name, *args)
            self.assertEqual(env.log[-1], ('rpc_bqk_back', rpc.ARMORY[name][0], code, {}))
        env.player.combat.in_battle = True
        await self.call(env, rpc.DECIPHER, [115])
        self.assertEqual(env.log[-1], (rpc.DECIPHER, z.IN_BATTLE, []))
        await self.call(env, rpc.CHANGE, *face_args())
        self.assertEqual(env.log[-1], ('rpc_change_body_type_by_stuff_back', z.SCHOOL_FORBIDDEN, {}))
        self.assertEqual(env.props.revision, 0)
        env.world.app.db.delivered.assert_not_awaited()

    async def test_offer_success_and_duplicate_request(self):
        for name, school, level, expected in ((rpc.JOIN, 3, 69, 21439),
                                              (rpc.FETCH, 4, 89, 70114)):
            state = avatar(school, level)
            state['tasks_finish_map'][6020] = True
            env = self.environment(state)
            with patch.object(chapter, 'notify_locked', new_callable=AsyncMock) as announce:
                await self.call(env, name)
                await self.call(env, name)
            self.assertEqual(env.props.revision, 1)
            self.assertEqual(announce.await_count, 1)
            tasks = env.props.snapshot_root('tasks_data', View.OWNER)
            tid = tasks[chapter.CURRENT]
            self.assertEqual(tasks[tid]['No'], expected)
            self.assertEqual(announce.await_args.args[-3:], (tid, expected, chapter.INSERT))
            if name == rpc.JOIN:
                self.assertEqual(env.log[-1], ('rpc_zongpai_client_back',
                                                {'event': 'zongpai_join', 'e_c': z.NO_TASK}))
            else:
                self.assertEqual(env.log[-1], ('rpc_change_body_type_by_stuff_back',
                                                z.SCHOOL_DOING, {}))

    async def test_school_selection_and_face_share_transaction(self):
        env = self.environment(transfer_ready())

        def commit_school(db, entity, saved):
            base = saved['base']
            db.execute('UPDATE avatars SET school=?,body_type=? WHERE id=?',
                       (base['school'], base['body_type'], entity))

        guanshan = SimpleNamespace(commit_school=commit_school, switch_school=switch_stub,
                                   in_form=Mock(return_value=False))
        with (patch.object(services, 'p9_guanshan', guanshan, create=True),
              patch.object(chapter, 'notify_locked', new_callable=AsyncMock) as announce):
            await self.call(env, rpc.CHANGE, *face_args())
        self.assertEqual(announce.await_args.args[-2:], (70129, chapter.DELETE))
        self.assertEqual(env.log[-1], ('rpc_change_body_type_by_stuff_back', 0, {}))
        stored = env.props.snapshot(View.STORE)
        self.assertEqual(stored['base']['school'], 2)
        self.assertEqual(count(stored, 301643), 0)
        self.assertEqual(env.session.char.face_info_version, 2)
        self.assertEqual(env.session.char.appearance['face_info'], face_args()[2])
        school, body, packed, summary = env.db.execute(
            'SELECT school,body_type,creation_data,appearance_json FROM avatars').fetchone()
        self.assertEqual((school, body), (2, 1))
        creation = decode(PropItem.FromString(packed))
        self.assertEqual(creation['appearance']['body_info'], b'preserved')
        self.assertEqual(creation['appearance']['face_info'], creation['face_info'])
        self.assertEqual(creation['nickname'], '本地测试'.encode())
        self.assertEqual(json.loads(summary)['face_info'], face_args()[2].hex())

    async def test_failure_in_post_debit_hook_rolls_back_everything(self):
        env = self.environment(transfer_ready())
        before = env.props.snapshot(View.STORE)

        def reject(db, entity, saved):
            db.execute('UPDATE avatars SET school=2 WHERE id=?', (entity,))
            raise z.Refused(z.SCHOOL_FORBIDDEN, 'failed_commit')

        guanshan = SimpleNamespace(commit_school=reject, switch_school=switch_stub,
                                   in_form=Mock(return_value=False))
        with patch.object(services, 'p9_guanshan', guanshan, create=True):
            await self.call(env, rpc.CHANGE, *face_args())
        self.assertEqual(env.props.revision, 0)
        self.assertEqual(env.props.snapshot(View.STORE), before)
        self.assertEqual(env.db.execute('SELECT school FROM avatars').fetchone()[0], 4)
        self.assertEqual(env.session.char.appearance, {})
        self.assertEqual(env.log[-1], ('rpc_change_body_type_by_stuff_back', z.SCHOOL_FORBIDDEN, {}))
        env.world.app.db.delivered.assert_not_awaited()

    async def test_guanshan_split_before_lock_and_offline_ignored(self):
        busy = self.environment(transfer_ready())
        with patch.object(services, 'p9_guanshan',
                          SimpleNamespace(in_form=Mock(return_value=True)), create=True):
            await self.call(busy, rpc.CHANGE, *face_args())
        self.assertEqual(busy.log[-1], ('rpc_change_body_type_by_stuff_back',
                                       z.SCHOOL_FORBIDDEN, {}))
        self.assertEqual(busy.props.revision, 0)
        for school, target in ((1, 10), (10, 1)):
            env = self.environment(avatar(school, 89))

            async def delegate(session, args):
                self.assertFalse(env.player.lock.locked())

            guanshan = SimpleNamespace(change_school=AsyncMock(side_effect=delegate))
            with patch.object(services, 'p9_guanshan', guanshan, create=True):
                args = face_args(target)
                await self.call(env, rpc.CHANGE, *args)
                env.session.state = 'CLOSED'
                await self.call(env, rpc.CHANGE, *args)
            guanshan.change_school.assert_awaited_once_with(env.session, args)
            self.assertEqual(env.props.revision, 0)


if __name__ == '__main__':
    unittest.main()
