"""TW 63.1.1.79. Derived achievement, liveness and rollover checks, server-only draft."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import day_play, level_cap, p8_achieve_book as book
from hjyy.services import new_identity, xingdang_growth, xingdang_specials
from hjyy.storage import emails
from hjyy.sync import p8_achieve_book, p9_zongpai, xingdang
from hjyy.sync.schema import View
from tests.unit.test_daily_p4b import ENTITY, Harness, SCHEMA, SCHOOL_PLAYS, TW, at, character
from tests.unit.test_p9b_zongpai_cap129 import face_args


SAT = at(2026, 12, 26)
SUN = at(2026, 12, 27)
MON = at(2026, 12, 28)


def new(school, level):
    state = character(school, level)
    state['base']['exp'] = TW.level_start(level)
    p8_achieve_book.restore(state)
    return state


class Completion(unittest.TestCase):
    def test_level_from_real_exp_claim_and_replay(self):
        for level, aid, gold in ((10, 1010101, 5000), (90, 1010109, 20000)):
            with self.subTest(level=level):
                state = new(1, level - 1)
                base = state['base']
                book.sync_achievements(state, TW, SAT)
                self.assertNotEqual(book.plan_achievement_claim(state, TW, aid, level - 1).errcode, 0)
                level_cap.grant_exp_capped(TW, base, TW.level_start(level) - base['exp'], 129)
                self.assertEqual(base['level'], level)
                self.assertEqual(book.sync_achievements(state, TW, SUN), (aid,))
                claim = book.plan_achievement_claim(state, TW, aid, level)
                self.assertEqual(claim.errcode, 0)
                book.apply_achievement_claim(state, TW, aid, claim, bound=True, cap=129)
                self.assertEqual(base['gold'], gold)
                snapshot = deepcopy(state)
                self.assertFalse(book.sync_achievements(state, TW, MON))
                self.assertEqual(book.plan_achievement_claim(state, TW, aid, level).errcode,
                                 book.ERR_REWARD_HAS_GET)
                self.assertEqual(state['achievement']['achievements'][str(aid)],
                                 dict(finish=1, reward=1, time=int(SUN)))
                self.assertEqual(state, snapshot)

    def test_task_school_and_real_lunjian_totals(self):
        state = new(2, 30)
        state['tasks_finish_map'] = {2483: 1, 4070: 1, 15250: 1}
        state['base']['max_xiuwei'] = 3000
        results = book.sync_achievements(state, TW, SAT)
        self.assertTrue({1010201, 2010101, 2010103}.issubset(results))
        self.assertNotIn(2010102, results)
        for _ in range(9):
            day_play.credit(state, TW, 24, SAT)
        self.assertFalse(book.sync_achievements(state, TW, SAT))
        day_play.credit(state, TW, 24, SUN)
        self.assertEqual(book.sync_achievements(state, TW, SUN), (3020101,))
        self.assertFalse(book.sync_achievements(new(1, 130), TW, MON))

    def test_all_schools_threshold_and_no_client_credit(self):
        for school, loop in SCHOOL_PLAYS.items():
            for level in (19, 29, 30, 60, 61, 108, 109, 129):
                with self.subTest(school=school, level=level):
                    state = new(school, level)
                    for play, count in ((loop, 5), (3, 5), (24, 10), (65, 1), (15, 5)):
                        for _ in range(count):
                            day_play.credit(state, TW, play, SAT)
                    expected = 55 if level < 30 else 90 if 61 <= level <= 108 else 60
                    self.assertEqual(day_play.liveness(state), expected)
                    self.assertEqual(day_play.add_gameplay_times(TW, 37), day_play.LOCKED)
                    self.assertNotIn(5, state['day_play']['rewards'])
                    for play in (7, 33, 37, 37, 274, 274, 274):
                        day_play.credit(state, TW, play, SAT)
                    self.assertEqual(5 in state['day_play']['rewards'], level >= 40)
                    if level >= 40:
                        self.assertEqual(day_play.receive_reward(state, TW, 5, bound=True), 0)
                        self.assertEqual(day_play.receive_reward(state, TW, 5, bound=True),
                                         day_play.NOT_REWARD)

    def test_guild_trial_offline_through_monday_has_no_stale_points_on_tuesday(self):
        state = new(1, 72)
        self.assertTrue(day_play.credit(state, TW, 52, SAT))
        self.assertEqual(day_play.liveness(state), 10)
        self.assertTrue(day_play.refresh(state, TW, SUN))
        self.assertEqual(day_play.liveness(state), 10)
        self.assertTrue(day_play.refresh(state, TW, MON + 86400))
        self.assertEqual(day_play.liveness(state), 0)
        for name in ('play_times', 'play_times_weekly'):
            self.assertEqual(state['day_play'][name][52], 0)
        self.assertTrue(day_play.credit(state, TW, 52, MON + 86400))
        self.assertEqual(day_play.liveness(state), 10)
        self.assertEqual(state['day_play']['total_play_times'][52], 2)

    def test_jifeng_weekly_limit_and_reset(self):
        for level in (108, 130):
            self.assertFalse(day_play.credit(new(1, level), TW, 274, SAT))
        state = new(1, 109)
        for _ in range(4):
            self.assertTrue(day_play.credit(state, TW, 274, SAT))
        self.assertEqual(day_play.liveness(state), 30)
        day_play.credit(state, TW, 274, SUN)
        self.assertEqual(day_play.liveness(state), 0)
        day_play.credit(state, TW, 274, MON)
        self.assertEqual(day_play.liveness(state), 10)
        self.assertFalse(day_play.credit(state, TW, 274, SUN))
        self.assertEqual(state['day_play']['play_times_weekly'][274], 1)

    def test_join_once_and_drink_only_on_result(self):
        state = new(1, 30)
        xingdang.initialize(state, TW, SAT)
        self.assertEqual(new_identity.confirm(state, TW, 4, new_identity.FREE, SAT), 0)
        self.assertEqual(day_play.liveness(state), 1)
        self.assertNotEqual(new_identity.confirm(state, TW, 4, new_identity.FREE, SAT), 0)
        self.assertEqual(xingdang_specials.request_drink(state, TW, SAT, 1, ENTITY)[0], 0)
        xingdang_specials.quit_drink(state, TW, SAT)
        self.assertEqual(day_play.liveness(state), 1)
        for _ in range(2):
            self.assertEqual(xingdang_specials.request_drink(state, TW, SAT, 1, ENTITY)[0], 0)
            with patch.object(xingdang_growth.RANDOM, 'choice', lambda seq: seq[0]):
                for turn in range(60):
                    xingdang_specials.drink_phase(state, TW, SAT, turn % 3, 1, ENTITY, bound=True)
                    if not state['haoxia']['drink']:
                        break
                self.assertFalse(state['haoxia']['drink'])
            self.assertEqual(day_play.liveness(state), 25)
        self.assertEqual(state['day_play']['play_times'], {48: 1, 544: 2})
        with self.assertRaises(day_play.Unsupported):
            xingdang_specials.drink_phase(state, TW, SAT, 2, 1, ENTITY, bound=True)
        self.assertEqual(state['day_play']['play_times'], {48: 1, 544: 2})


class Daily(Harness):
    def open(self):
        super().open()
        self.session.char = SimpleNamespace(id=ENTITY)
        emails.ensure_schema(self.db.db)

    async def change_locked(self, player, operation, mutate, *, extra_commit=None):
        assert player.lock.locked()
        props = player.actor.properties
        draft = props.fork()
        receipt = self.db.execute(ENTITY, draft, operation, mutate, on_commit=extra_commit)
        props.publish(draft)
        return receipt

    async def settle(self, now):
        async with self.player.lock:
            return await day_play.settle_expired_locked(self, self.player, now)


class Compensation(unittest.IsolatedAsyncioTestCase):
    async def test_failure_retry_one_mail_and_no_reissue_on_relog(self):
        with tempfile.TemporaryDirectory() as folder:
            world = Daily(Path(folder) / 'check.db', state=new(1, 60))
            try:
                for i in range(2):
                    await world.server_event(f'clear-{i}', lambda s: day_play.credit(s, TW, 37, SAT))
                await world.server_event('claim', lambda s: day_play.receive_reward(s, TW, 1, bound=True))
                before = world.state()
                details = before['day_play']['reward_details'][2]['stuffs']
                self.assertEqual(before['day_play']['rewards'], {1: 0, 2: 1})
                world.db.db.execute("CREATE TRIGGER fail_mail BEFORE INSERT ON character_emails "
                                    "BEGIN SELECT RAISE(ABORT,'injected'); END")
                with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected'):
                    await world.settle(SUN)
                self.assertEqual(world.state(), before)
                world.db.db.execute('DROP TRIGGER fail_mail')
                world.relog()
                self.assertTrue(await world.settle(SUN))
                world.relog()
                self.assertFalse(await world.settle(SUN))
                self.assertFalse(await world.settle(MON))
                self.assertFalse(world.state()['day_play']['expired_rewards'])
                rows = world.db.db.execute("SELECT reward_json FROM character_emails "
                                           "WHERE source='day_play'").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(dict(json.loads(rows[0][0])['stuffs']), details)
            finally:
                world.db.__exit__()


class Preferences(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        roots = dict(SCHEMA.children)
        old = roots['gameplay_opening']
        roots['gameplay_opening'] = replace(old, children={**old.children, **p9_zongpai.GAMEPLAY_CHILDREN})
        schema = replace(SCHEMA, children=roots)
        self.world = Daily(Path(temp.name) / 'prefs.db', schema=schema, state=new(2, 89))
        self.addCleanup(lambda: self.world.db.__exit__())

    async def test_server_settings_use_effective_seal(self):
        world = self.world
        world.app.config = SimpleNamespace(level_cap=69)
        result = await world.call('player_setting_get_server_info')
        self.assertEqual(result, [('rpc_player_setting_get_server_info',
                                   [{'server_level': 69, 'factor': 1.0}])])
        world.app.config = SimpleNamespace(level_cap=129, server_open_ts=int(SAT))
        with patch('hjyy.services.level_cap.time.time', return_value=SAT):
            result = await world.call('player_setting_get_server_info')
        self.assertEqual(result[0][1][0]['server_level'], 45)

    async def test_signature_and_seals_survive_relog(self):
        world = self.world
        name = 'rpc_gameplay_xiulian_record'
        await world.call(name, 'luokuan', 2)
        await world.call(name, 'yinzhang', 2022)  # out of range
        await world.call(name, 'yinzhang', 20411)
        self.assertEqual(len(world.gaps), 1)
        rev = world.player.actor.properties.revision
        for value in (5, 201, 102, 404, 20411, 2041109, -1, 0, b'1'):
            await world.call(name, 'yinzhang', value)
        # PropItem encodes True as the valid integer 1. A direct Python
        # invocation can still distinguish and reject a boolean argument.
        await world.registry.current.by_name[name].handler(world.session, name, (b'yinzhang', True))
        await world.call(name, 'luokuan', 8)
        await world.call(name, 'unknown', 2)
        self.assertEqual(world.player.actor.properties.revision, rev)
        world.relog()
        self.assertEqual(world.state()['gameplay_opening']['xiulian_record'],
                         {'luokuan': 2, 'yinzhang': 20411})
        self.assertNotIn('gameplay_opening', world.state(View.OBSERVER))
        await world.call(name, 'yinzhang', 1)
        self.assertEqual(world.state()['gameplay_opening']['xiulian_record']['yinzhang'], 1)

    async def test_visible_current_face_no_offline_or_private_profile_lookup(self):
        world = self.world
        target = b'other-player'
        wire = face_args()[2]
        world.player.actor.body = SimpleNamespace(spaceno=5)
        world.player.view = SimpleNamespace(members={})
        entity = SimpleNamespace(kind='Avatar', wire_id=target)
        actor = SimpleNamespace(entity=entity, body=SimpleNamespace(spaceno=5))
        char = SimpleNamespace(appearance={'face_info': wire, 'nickname': 'not public here'})
        world.players[2] = other = SimpleNamespace(
            actor=actor, session=SimpleNamespace(char=char, state='IN_GAME'), pending=False)
        name = 'face_info_load_other'
        self.assertFalse(await world.call(name, target))
        world.player.view.members[2] = SimpleNamespace(actor=actor)
        self.assertEqual(await world.call(name, target),
                         [('rpc_face_info_other', [{'_id': target, 'face_data': wire}])])
        other.pending = True
        self.assertFalse(await world.call(name, target))
        other.pending = False
        actor.body.spaceno = 6
        self.assertFalse(await world.call(name, target))
        actor.body.spaceno = 5
        char.appearance['face_info'] = b'corrupt'
        self.assertFalse(await world.call(name, target))
        del world.players[2]
        self.assertFalse(await world.call(name, target))
