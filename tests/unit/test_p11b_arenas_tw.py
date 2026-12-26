"""TW 63.1.1.79. Only local actors, disposable SQLite and the real Registry."""
from copy import deepcopy
from datetime import datetime
import json
import sqlite3
import unittest
from unittest.mock import patch

from hjyy.services import day_play, p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.storage import emails
from hjyy.sync.schema import View
from tests.unit import test_p11b_pvp_guild as base


class ArenaTW(unittest.IsolatedAsyncioTestCase):
    # Same isolated World / Registry as the original tests, without inheriting
    # and re-running the old cases when both modules are passed to unittest.
    setUpClass = classmethod(base.LocalPvP.setUpClass.__func__)
    player = base.LocalPvP.player
    props = base.LocalPvP.props
    group = base.LocalPvP.group
    disconnect = base.LocalPvP.disconnect
    rpc = base.LocalPvP.rpc
    tick = base.LocalPvP.tick
    queue_call = base.LocalPvP.queue_call
    start = base.LocalPvP.start
    member = base.LocalPvP.member
    see = base.LocalPvP.see
    strike = base.LocalPvP.strike
    squad = base.LocalPvP.squad

    def setUp(self):
        base.LocalPvP.setUp(self)
        emails.ensure_schema(self.db)

    def test_eighteen_loadouts_cover_gear_and_all_gem_properties(self):
        tw = self.tw
        gems = fair.gemstone_index(tw)
        self.assertEqual(len(tw.rows['fair_lunjian_equip']), 18)
        for key, row in tw.rows['fair_lunjian_equip'].items():
            with self.subTest(key=key):
                school = key if type(key) is int else key[0]
                info = dict(school=school, old_school=0 if type(key) is int else key[1])
                self.assertEqual(fair.template_key(tw, info), key)
                worn = fair.loadout(tw, info, gems)
                self.assertEqual(len(worn), 12)
                for slot, item in worn.items():
                    self.assertEqual(item['No'], row[f'cloth{slot}'])
                    sockets = item['diamond_info']
                    self.assertEqual(len(sockets), 6)
                    self.assertEqual(tuple(tw.get('stuff_items', no)['gem_prop']
                                           for no in sockets.values()),
                                     tw.get('fair_lunjian_diamond', key)[f'part{slot}_gem'])
                naked = fair.normalized(tw, info, 74, worn={})
                rated = fair.normalized(tw, info, 74, worn=worn)
                self.assertGreater(rated['HP_MAX'], naked['HP_MAX'])
                self.assertGreater(rated['HIT'], naked['HIT'])
                if school == 10:
                    physical = tw.get('school_attrs_summary', info['old_school'])['atk_type'] == 1
                    self.assertEqual(rated['P_ATK_MAX'] > rated['M_ATK_MAX'], physical)
        with self.assertRaises(fair.Reject):
            fair.loadout(tw, dict(school=10, old_school=0))

    async def test_fair_replacement_survives_reconnect_without_permanent_changes(self):
        state = self.props(self.a)
        state['attr']['P_ATK_MAX'] += 70000
        state['equips_data'] = {'favorite': {'No': 1234}}
        original = deepcopy(state['equips_data'])
        room = await self.start(fair.SINGLE)
        member = self.member(self.a)
        self.assertLess(member.attrs['P_ATK_MAX'], 70000)
        self.assertEqual(len(member.worn), 12)
        snapshot = deepcopy(member.worn)
        self.disconnect(self.a)
        peer = self.player(1, previous=self.a)
        async with peer.lock:
            await pvp.recover_locked(self.world, peer)
        self.assertEqual(self.member(peer).worn, snapshot)
        self.assertTrue(self.props(peer)[fair.ROOT]['is_in_fair_lunjian'])
        self.member(self.b).hp = 1
        self.strike(peer, self.b.actor)
        await self.tick()
        self.assertEqual(room.winner, member.camp)
        await self.tick(60)
        self.assertFalse(self.props(peer)[fair.ROOT]['is_in_fair_lunjian'])
        self.assertEqual(self.props(peer)['equips_data'], original)
        self.assertGreater(self.props(peer)['attr']['P_ATK_MAX'], 70000)

    def test_chiji_score_ceil_caps_rank_tiers_and_client_cutoffs(self):
        tw = self.tw
        self.assertEqual(pvp.chiji_score(tw, 1, 1000, 1, 2000, 2), 1075)
        self.assertEqual(pvp.chiji_score(tw, 1, 1000, 50, 2001, 2), 1091)
        self.assertEqual(pvp.chiji_score(tw, 2, 1000, 0, 2000, 2), 1060)
        self.assertEqual([pvp.chiji_level(tw, n) for n in (1099, 1100, 2399, 2400, 99999)],
                         [1, 2, 10, 11, 11])
        for mode, minute in ((fair.SINGLE, 0), (pvp.CHIJI, 30)):
            limit = datetime(2027, 1, 1, 5, minute, tzinfo=day_play.TZ).timestamp()
            self.assertEqual(pvp.season_end(tw, mode, limit-1), limit)
            self.assertGreater(pvp.season_end(tw, mode, limit), limit)
        first = pvp.season_end(tw, fair.SINGLE, self.now, self.now)
        self.assertEqual(datetime.fromtimestamp(first, day_play.TZ).month, 2)

    async def test_chiji_verdict_and_mail_rollback_no_duplicate_after_reconnect(self):
        room = await self.start(pvp.CHIJI)
        await self.tick(100)
        self.member(self.b).hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        self.assertEqual(room.results[self.a.session.char.id]['after'], 1075)
        self.assertEqual(self.a.session.sent[-1][1]['data'][self.member(self.a).wire][
            'season_score_delta'], 75)
        self.assertEqual(self.b.session.sent[-1][1]['data']['season_score_delta'], 60)
        await self.tick(60)
        end = self.props(self.a)[pvp.CHIJI]['season_refresh_time']
        self.now = end - 1
        async with self.a.lock:
            await pvp.season_refresh_locked(self.world, self.a)
            self.assertEqual(self.props(self.a)[pvp.CHIJI]['season_score'], 1075)
            self.now = end
            post = pvp.piaomiaolu.post_mail

            def interrupted(db, fields):
                post(db, fields)
                raise sqlite3.IntegrityError('before commit')

            with patch.object(pvp.piaomiaolu, 'post_mail', interrupted):
                with self.assertRaises(sqlite3.IntegrityError):
                    await pvp.season_refresh_locked(self.world, self.a)
            self.assertEqual(self.props(self.a)[pvp.CHIJI]['season_score'], 1075)
            self.assertEqual(list(self.db.execute('SELECT eid FROM character_emails')), [])
            await pvp.recover_locked(self.world, self.a)
            await pvp.recover_locked(self.world, self.a)
        self.assertEqual(self.props(self.a)[pvp.CHIJI]['season_score'], 1000)
        rows = list(self.db.execute('SELECT template_no,source,reward_json FROM character_emails'))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:2], (1590, 'p11_arena_season'))
        self.assertIn([310003, 15], json.loads(rows[0][2])['stuffs'])

    async def test_monthly_duel_mail_uses_own_template_and_currency(self):
        await self.start(fair.SINGLE)
        self.member(self.b).hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        await self.tick(60)
        self.now = self.props(self.a)['p11_pvp'][fair.SINGLE]['season_end']
        async with self.a.lock:
            await pvp.season_refresh_locked(self.world, self.a)
            await pvp.season_refresh_locked(self.world, self.a)
        rows = list(self.db.execute('SELECT template_no,reward_json FROM character_emails'))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 342)
        self.assertEqual(json.loads(rows[0][1])['tokens'], [[3, 50000]])
