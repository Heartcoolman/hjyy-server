"""TW 63.1.1.79. Only local actors, disposable SQLite and the real Registry."""
from copy import deepcopy
from datetime import datetime
import json
import math
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from generated import common_pb2 as pb
from hjyy.services import battle_math, day_play, p11_battlefield as pvp, p11_fair_lunjian as fair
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

    async def common(self, peer, event, *, eid=None, avatar=None, command=None, extra=None):
        name = 'common_play_do_event'
        index = self.catalog.get(name).index
        method = self.registry.by_name[self.registry.by_index[index]]
        item = self.member(peer)
        data = {b'avatar_id': avatar or item.wire}
        if command is not None:
            data[b'command_id'] = command
        if extra:
            data.update(extra)
        kw = dict(data=data, event=event, eid=eid or item.common.entity.wire_id)
        keys = method.match_keywords(0, kw)
        self.assertEqual(keys, ('eid', 'event', 'data'))
        await method.handler(peer.session, name, [kw[key] for key in keys])
        return peer.session.sent[-1]

    async def test_zhulu_common_play_keyword_sender_identity_and_clock(self):
        room = await self.start(pvp.MOBA)
        a, b = self.member(self.a), self.member(self.b)
        self.assertEqual(self.props(self.a)['faction']['camp'], 3001)
        self.assertEqual(self.props(self.b)['faction']['camp'], 3002)
        for peer in (self.a, self.b):
            entity = self.member(peer).common
            self.assertEqual(entity.entity.kind, 'CommonPlay')
            self.assertEqual(entity.properties.snapshot_root('No', View.OBSERVER), 25)
            self.assertIn(entity.guid, pvp.candidates_for(self.world, room.scene, peer))
            self.see(peer, entity)
        route = self.registry.by_name['common_play_do_event']
        self.assertEqual(route.match_keywords(3, {}), ())
        with self.assertRaises(ValueError):
            route.match_keywords(3, {'data': {}})
        for attack in ({'eid': b.common.entity.wire_id}, {'avatar': b.wire},
                       {'extra': {b'win': True}}):
            self.assertEqual((await self.common(self.a, b'e_request_map', **attack))[0],
                             'rpc_show_client_tip')
        self.assertEqual((await self.common(self.a, b'e_moba_start_jiesuan'))[0],
                         'rpc_show_client_tip')
        self.assertFalse(room.results)
        await self.tick(5)
        name, event, info = await self.common(self.a, b'e_request_map')
        self.assertEqual((name, event), ('rpc_common_play_do_event', b'27'))
        self.assertEqual(info['bingfa'], [1, 2, 3, 4])
        self.assertEqual(info['eid'], a.common.entity.wire_id)
        self.assertEqual(info['barrack_infos'], [])
        self.assertEqual((await self.common(self.a, b'e_broadcast_cmd', command=2))[1],
                         b'e_bradcast_cmd_back')
        self.assertEqual((await self.common(self.a, b'e_broadcast_cmd', command=2))[0],
                         'rpc_show_client_tip')
        await self.tick(27)
        _, event, result = await self.common(self.a, b'e_request_soldiers')
        self.assertEqual(event, b'30')
        self.assertEqual(len(result[3001]), 20)
        self.assertEqual(len(result[3002]), 20)
        first = next(u for u in room.units.values() if u.line == 1)
        x, _, z = first.actor.body.position
        self.assertEqual(result[3002][:2], [x, z])
        if first.route:
            self.assertNotEqual(first.actor.body.position, first.origin)
        self.assertFalse(room.activity)
        self.assertFalse(room.results)

    async def test_warcraft_claim_once_updates_stats_and_expires(self):
        room = await self.start(pvp.MOBA)
        await self.tick(125)
        a, b = self.member(self.a), self.member(self.b)
        first = room.points[1]
        self.assertEqual(first.template, 30214)
        args = [first.entity.wire_id, b'0']
        self.assertTrue(await pvp.intercept(self.a.session, 'rpc_interactcom_collect', args))
        self.assertNotEqual(self.a.session.sent[-1][1], 0)
        self.see(self.a, first)
        self.see(self.b, first)
        before = a.maximum
        await pvp.intercept(self.a.session, 'rpc_interactcom_collect', args)
        self.assertEqual(self.a.session.sent[-1], ('rpc_interactcom_collect_back', 0))
        self.assertNotIn(1, room.points)
        self.assertEqual(a.maximum - before, 50000)
        self.assertEqual(a.hp, a.maximum)
        self.assertIn(19106, a.effects)
        self.assertIn(19138, a.effects)
        await pvp.intercept(self.b.session, 'rpc_interactcom_collect', args)
        self.assertNotEqual(self.b.session.sent[-1][1], 0)
        self.assertNotIn(19106, b.effects)
        await self.tick(90)
        self.assertNotIn(19106, a.effects)
        self.assertEqual(a.hp, a.maximum)
        self.assertEqual(a.maximum, before + 10000)
        await self.tick(30)
        self.assertIn(1, room.points)  # contested, neither client auto-wins it
        self.assertNotEqual(first.entity.wire_id, room.points[1].entity.wire_id)

    async def test_zhulu_stats_titles_result_retry_and_daily_caps(self):
        room = await self.start(pvp.MOBA)
        a, b = self.member(self.a), self.member(self.b)
        self.props(self.a)['title'] = dict(equip_title=[dict(tid='21109')])
        titles = await self.rpc(self.a, 'rpc_battlefield_moba_get_titles', [a.wire, b.wire])
        self.assertEqual(titles[1]['data'][a.wire], 21109)
        self.assertEqual(titles[1]['data'][b.wire], 0)
        refused = await self.rpc(self.a, 'rpc_battlefield_moba_get_titles', [b'outsider'])
        self.assertNotEqual(refused[1]['errcode'], 0)
        b.hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        stats = await self.rpc(self.a, 'get_battlefiled_moba_statistics')
        self.assertEqual(stats[1]['event'], 272)
        self.assertEqual(stats[1]['data'][a.wire]['kill_num'], 1)
        self.assertEqual(stats[1]['data'][b.wire]['dead_num'], 1)
        self.assertEqual(stats[1]['data'][a.wire]['shuchu'], 1)
        denied = await self.rpc(self.a, 'get_battlefield_moba_ping_fen')
        self.assertNotEqual(denied[1]['errcode'], 0)
        await self.tick(room.deadline - self.now)
        self.assertEqual(self.props(self.a)[pvp.MOBA]['season_score'], 1065)
        self.assertEqual(self.props(self.b)[pvp.MOBA]['season_score'], 995)
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 12000)
        self.assertEqual(self.props(self.b)[pvp.OLD]['score'], 6000)
        first = await self.rpc(self.a, 'get_battlefield_moba_ping_fen')
        second = await self.rpc(self.a, 'get_battlefield_moba_ping_fen')
        self.assertEqual(first, second)
        self.assertEqual(first[1]['event'], 28)
        self.assertEqual(first[1]['data'][0]['id'], a.wire)
        self.assertEqual(first[1]['data'][0]['season_score_change'], 65)
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 12000)
        trial = deepcopy(self.props(self.a))
        report = room.results[a.raw]
        self.assertEqual(pvp._moba_rewards(self.tw, trial, report), ())
        self.assertEqual(trial[pvp.OLD]['score'], 18000)
        next_day = dict(report, finished=report['finished']+86400)
        self.assertEqual(pvp._moba_rewards(self.tw, trial, next_day), (83167, 83168))
        self.assertEqual(trial[pvp.OLD]['score'], 30000)
        await self.tick(90)
        self.assertEqual(self.props(self.a)['faction']['camp'], 0)
        self.assertFalse(await pvp.intercept(self.a.session, 'rpc_abandon_collect', []))

    async def test_fire_intercept_cannot_finish_early_or_after_cancel(self):
        room = await self.start(pvp.OLD)
        point = room.points[1]
        self.see(self.a, point)
        await self.rpc(self.a, 'battlefield_collect_start', point.entity.wire_id)
        await self.tick(1)
        self.assertTrue(await pvp.intercept(self.a.session, 'rpc_ahead_finish_collect',
                                            [point.entity.wire_id]))
        self.assertEqual(self.a.session.sent[-1], ('rpc_interactcom_finish_collect_back', fair.BUSY))
        self.assertTrue(await pvp.intercept(self.a.session, 'rpc_abandon_collect', [1]))
        self.assertFalse(self.member(self.a).channel)
        await self.tick(10)
        self.assertEqual(self.member(self.a).carried, 0)
        self.assertIs(room.points[1], point)

    async def test_owner_vitals_gear_and_observer_privacy_restore_on_exit(self):
        self.props(self.a)['equips_data'] = {}
        self.props(self.a)['buffs_data'] = dict(oc_buffs={})
        self.props(self.b)['equips_data'] = {}
        room = await self.start(fair.SINGLE)
        self.see(self.a, self.b.actor)
        owner = self.member(self.a)
        other = self.member(self.b)
        owner.hp -= 45
        other.hp -= 27
        self.a.session.conn.send = send = AsyncMock()
        before = deepcopy(self.props(self.a)['attr'])
        await pvp.flush_visible(self.world, self.a)
        messages = [pb.AoiProp.FromString(c.args[1]) for c in send.await_args_list]
        self.assertEqual(len(messages), 2)
        by_guid = {p.guid: p for p in messages}
        mine = by_guid[self.a.actor.guid]
        theirs = by_guid[self.b.actor.guid]
        self.assertIn(b'equips_data', mine.SerializeToString())
        self.assertNotIn(b'equips_data', theirs.SerializeToString())
        self.assertNotIn(b'buffs_data', theirs.SerializeToString())
        self.assertEqual([p.name.svalue for p in theirs.props], [b'HP'])
        self.assertEqual(self.props(self.a)['attr'], before)
        self.assertFalse(self.props(self.a)['equips_data'])
        await pvp.flush_visible(self.world, self.a)
        self.assertEqual(send.await_count, 2)
        other.hp -= 1
        await pvp.flush_visible(self.world, self.a)
        self.assertEqual(send.await_count, 3)
        other.hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        self.world.flush_owner = lambda p: pvp.flush_visible(self.world, p)
        self.b.session.conn.send = AsyncMock()
        await self.tick(60)
        self.assertFalse(owner.shown)
        self.assertFalse(self.props(self.a)['equips_data'])
        self.assertTrue(any(b'equips_data' in c.args[1] for c in send.await_args_list[3:]))

    async def test_fair_specials_use_actual_damage_and_enforce_drain_cooldown(self):
        room = await self.start(fair.SINGLE, begin=False)
        a, b = self.member(self.a), self.member(self.b)
        for no in (10081, 10121, 10151):
            pos = self.tw.get('fair_lunjian_teji', 1)['pos_a'][a.available[no]]
            self.a.actor.body.position = pos
            accepted = await self.rpc(self.a, 'fair_lunjian_collect_teji', no, list(pos))
            self.assertEqual(accepted[1]['errcode'], 0)
        await self.tick(60)
        hit = battle_math.Hit(500, True, False, False)
        self.assertEqual(fair.strike_bonus(a, b, hit), 600 + int(b.maximum * .02))
        b.hp = b.maximum//2
        self.assertEqual(fair.strike_bonus(a, b, hit), 500 + int(b.maximum * .02))
        a.hp = 1
        with patch.object(fair.RANDOM, 'random', return_value=.1):
            fair.recover_damage(room, a, b, 80, self.now)
            self.assertEqual(a.hp, 49)
            fair.recover_damage(room, a, b, 80, self.now + 9)
            self.assertEqual(a.hp, 49)
            fair.recover_damage(room, a, b, 80, self.now + 10)
            self.assertEqual(a.hp, 97)

    async def test_ground_temporary_gear_backup_armor_drop_and_reconnect(self):
        room = await self.start(pvp.CHIJI)
        a = self.member(self.a)
        await self.tick(100)
        start = a.maximum
        # These item IDs come from the verified TW 68077 and 68097 reward
        # pools. Dropped stacks use the same Registry pickup as random boxes.
        pvp._drop_box(self.world, room, a, {103197: 1, 101008: 1, 101010: 1, 3106021: 5})
        box = next(obj for obj in room.boxes.values() if obj.template == 25004)
        self.see(self.a, box)
        self.see(self.b, box)
        a.capacity = 3
        denied = await self.rpc(self.a, 'rpc_pick_up_all_chiji_stuff', box.entity.wire_id)
        self.assertEqual(denied[2], fair.FULL)
        self.assertFalse(a.spare or a.bag)
        a.capacity = 4
        answer = await self.rpc(self.a, 'rpc_pick_up_all_chiji_stuff', box.entity.wire_id)
        self.assertEqual(answer[2], 0)
        self.assertEqual(answer[3]['added_no'][3106021], 5)
        self.assertEqual(len(a.spare), 3)
        self.assertNotIn(box.guid, room.boxes)
        denied = await self.rpc(self.b, 'rpc_pick_up_all_chiji_stuff', box.entity.wire_id)
        self.assertNotEqual(denied[2], 0)
        ids = {v['No']: k for k, v in self.props(self.a)[pvp.CHIJI]['equip_stuffs_data'].items()}
        self.assertEqual(set(ids), {101008, 101010, 103197})
        denied = await self.rpc(self.b, 'rpc_equip_chiji_stuff', ids[103197].encode())
        self.assertNotEqual(denied[2], 0)
        self.assertFalse(self.member(self.b).worn)
        for no in (103197, 101008):
            frame = await self.rpc(self.a, 'rpc_equip_chiji_stuff', ids[no].encode())
            self.assertEqual(frame[1:3], ('equip_stuff', 0))
        self.assertEqual(a.maximum, start + 1250)
        self.assertEqual(a.hp, start)
        await self.rpc(self.a, 'rpc_equip_backup_chiji_stuff', ids[101010].encode())
        self.assertEqual(self.props(self.a)[pvp.CHIJI]['backup_equip']['No'], 101010)
        await self.rpc(self.a, 'rpc_switch_backup_chiji_equip', ids[101008].encode())
        self.assertEqual(a.worn[1]['No'], 101010)
        self.assertEqual(a.backup['No'], 101008)
        self.disconnect(self.a)
        peer = self.player(1, previous=self.a)
        async with peer.lock:
            await pvp.recover_locked(self.world, peer)
        self.assertEqual(self.member(peer).worn[1]['ID'], ids[101010])
        back = await self.rpc(peer, 'rpc_take_off_backup_chiji_equip', ids[101008].encode())
        self.assertEqual(back[1:], (0, ids[101008].encode()))
        main = await self.rpc(peer, 'rpc_take_off_chiji_equip', ids[101010].encode())
        self.assertEqual(main[1:], (0, ids[101010].encode()))
        self.member(self.b).hp = 1
        self.strike(peer, self.b.actor)
        await self.tick(60)
        self.assertFalse(a.backup or a.spare or a.worn or a.bag)
        self.assertFalse(self.props(peer)[pvp.CHIJI]['equip_stuffs_data'])
        self.assertFalse(self.props(peer).get('equips_data'))

    async def test_real_landing_area_visibility_flags_and_invisibility(self):
        room = await self.start(pvp.CHIJI)
        a = self.member(self.a)
        self.assertGreater(len(room.loot), 250)
        await self.tick(5)
        landing = pvp._aircraft(self.tw, room, 5)
        denied = await self.rpc(self.a, 'chiji_leave_feiting', [126., 75., 380.])
        self.assertEqual(denied[1]['errcode'], fair.FAR)
        for peer in (self.a, self.b):
            await self.rpc(peer, 'chiji_leave_feiting', list(landing))
            self.assertEqual(peer.actor.body.position, landing)
        area = next(iter(room.loot))
        no, point, reward = room.loot[area]
        self.assertEqual(self.tw.get('components', f'{no}_1')['reward_list'], reward)
        self.a.actor.body.position = point
        actor = next(actor for actor in pvp.candidates_for(self.world, 4006, self.a).values()
                     if actor.placement == area)
        self.assertEqual(actor.template, no)
        self.assertNotIn(area, room.loot)
        self.assertIs(pvp.candidates_for(self.world, 4006, self.a)[actor.guid], actor)
        flag = await self.rpc(self.a, 'chiji_set_flag', list(point))
        self.assertEqual(flag[1]['event'], 8)
        self.assertEqual(self.props(self.a)[pvp.CHIJI]['flag_pos'], list(point))
        await self.rpc(self.a, 'chiji_unset_flag')
        self.assertFalse(self.props(self.a)[pvp.CHIJI]['flag_pos'])
        pvp._drop_box(self.world, room, a, {3106031: 1, 3106036: 1})
        dropped = next(o for o in room.boxes.values() if o.template == 25004)
        self.see(self.a, dropped)
        await self.rpc(self.a, 'rpc_pick_up_all_chiji_stuff', dropped.entity.wire_id)
        await self.rpc(self.a, 'rpc_use_chiji_stuff', 3106036)
        self.assertEqual(a.capacity, 30)
        await self.rpc(self.a, 'rpc_use_chiji_stuff', 3106031)
        self.assertNotIn(self.a.actor.guid, pvp.candidates_for(self.world, 4006, self.b))
        await self.tick(10)
        self.assertIn(self.a.actor.guid, pvp.candidates_for(self.world, 4006, self.b))
        self.assertEqual(len(room.centers), 5)
        for i, radius in enumerate(self.tw.get(pvp.GROUND, 1)['circle_radius'][:-1]):
            separation = math.dist(room.centers[i], room.centers[i+1])
            self.assertLessEqual(separation + self.tw.get(pvp.GROUND, 1)['circle_radius'][i+1], radius)

    async def test_death_and_revive_sync_once_per_subscription_after_hp(self):
        room = await self.start(pvp.OLD)
        self.world.flush_owner = lambda p: pvp.flush_visible(self.world, p)
        for peer in (self.a, self.b):
            peer.session.conn.send = AsyncMock()
        self.see(self.a, self.b.actor)
        for peer in (self.a, self.b):
            await pvp.flush_visible(self.world, peer)
        member = self.member(self.b)
        member.hp = 1
        cast = base.NS(row=self.tw.get('skill', '101_1'), growth=self.tw.get('skill_dmg', '101_1'),
                       yaw=.1)
        point = base.battle_hits._point(self.tw, cast, 10101)
        self.assertIsNone(pvp.resolve_hit(self.world, self.a, [self.b.actor], cast, point, self.now))
        await self.tick()

        def sync(peer):
            return [f for f in peer.session.sent if f[0] == 'sync_by_id']

        for peer in (self.a, self.b):
            await pvp.flush_visible(self.world, peer)
            self.assertEqual(len(sync(peer)), 1)
            death = sync(peer)[0]
            self.assertEqual(death[1:3], (member.wire, pvp.sync_event('Die')))
            self.assertEqual(death[3][0][0][0][2], self.a.session.entity.wire_id)
            self.assertEqual(death[3][0][0][1][0], member.wire)
            self.assertFalse(peer.combat.dead)
            self.assertGreater(self.props(peer)['attr']['HP'], 0)

        self.disconnect(self.b)
        back = self.player(2, previous=self.b)
        back.session.conn.send = AsyncMock()
        async with back.lock:
            await pvp.recover_locked(self.world, back)
            await pvp.flush_visible(self.world, back)
        self.assertEqual(sync(back)[0][3], [[[], False, [b'', b'', b'']]])
        epoch = back.view.epoch
        xyz, yaw = pvp._spawn(self.tw, room, member, revive=True)
        await self.rpc(back, 'revive_in_battlefield', xyz)
        self.assertEqual(len(sync(back)), 1)
        await self.tick(member.respawn - self.now)
        await self.rpc(back, 'revive_in_battlefield', xyz)
        await self.rpc(back, 'revive_in_battlefield', xyz)
        self.assertEqual(back.view.epoch, epoch)
        self.assertEqual(member.hp, member.maximum)
        self.assertEqual(len(sync(back)), 2)
        self.assertEqual(sync(back)[1][1:], (member.wire, pvp.sync_event('Revive'),
                                            [dict(pos=list(xyz), yaw=float(yaw))]))

    def test_rank_expansion_and_fair_selection_behind_early_outlier(self):
        def item(stage, tid=b''):
            return pvp.Entry(fair.SINGLE, None, (None,), (), 1, self.now, tid, stage)

        first, near, further, far = item(1), item(2), item(3), item(7)
        for other, delay in ((near, 30), (further, 60), (far, 90)):
            self.assertFalse(pvp._select(self.tw, [first, other], self.now + delay - .01))
            self.assertEqual(pvp._select(self.tw, [first, other], self.now + delay),
                             [(1, first), (2, other)])
        peer = item(3)
        self.assertEqual(pvp._select(self.tw, [first, further, peer], self.now),
                         [(1, further), (2, peer)])
        self.assertEqual(pvp._select(self.tw, [first, far, near], self.now + 90),
                         [(1, first), (2, near)])
        self.assertFalse(pvp._select(self.tw, [item(1, b'x'), item(1, b'x')], self.now + 100))

    async def test_full_ground_match_keeps_intact_parties_and_fills_all_camps(self):
        players = [self.a, self.b, *(self.player(i % 9 + 1) for i in range(58))]
        count = self.tw.get('match_param', 10)['group_number']
        parties = [players[i:i+5] for i in range(0, len(players), 5)]
        for squad in parties:
            self.group(squad)
            await self.rpc(squad[0], *self.queue_call(pvp.CHIJI))
            self.assertTrue(all(pvp.busy(self.world, peer) for peer in squad))
        entries = list(dict.fromkeys(pvp.state(self.world).queue.values()))
        self.assertEqual(len(entries), count)
        early = pvp.Entry(pvp.CHIJI, None, (None,), (), entries[0].band, self.now - 30)
        packed = pvp._select(self.tw, [early, *entries], self.now)
        self.assertIs(packed[0][1], early)
        self.assertEqual(len(packed), count)
        await self.tick()
        room = pvp.battle_for(self.world, self.a)
        self.assertEqual(len(room.members), 60)
        self.assertEqual(room.phase, pvp.PREPARE)
        for camp, squad in enumerate(parties, 11):
            self.assertEqual([m.player for m in room.side(camp)], squad)
            for peer in squad:
                props = self.props(peer)['match']
                self.assertEqual(props['match_idx'], camp)
                self.assertEqual(len(props['battle_pids']), 5)
                self.assertEqual(len(props['battle_to_pids']), 55)
                self.assertFalse(props['match_dict'])

    async def test_ground_promotion_after_two_games_even_at_daily_item_limit(self):
        first = await self.start(pvp.CHIJI)
        await self.tick(100)
        self.member(self.b).hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        self.assertEqual(first.phase, pvp.DONE)
        await self.tick(60)
        for peer in (self.a, self.b):
            await self.rpc(peer, *self.queue_call(pvp.CHIJI))
        await self.tick(30)
        second = pvp.battle_for(self.world, self.a)
        self.assertIsNot(second, first)
        await self.tick(second.starts - self.now + 100)
        self.member(self.b).hp = 1
        self.strike(self.a, self.b.actor)
        await self.tick()
        self.assertEqual(second.phase, pvp.DONE)
        root = self.props(self.a)[pvp.CHIJI]
        self.assertEqual(root['max_season_score_level'], 2)
        self.assertTrue(root['first_season_level'])
        await self.rpc(self.a, 'chiji_remove_first_season_level')
        self.assertFalse(self.props(self.a)[pvp.CHIJI]['first_season_level'])
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 1000)
        await self.tick(60)
        async with self.a.lock:
            await pvp.recover_locked(self.world, self.a)
        items = {v['No']: v['wrap_count'] for _, v in base.item_entries(self.props(self.a)[base.NORMAL_BAG])}
        self.assertEqual(items, {503705: 1, 503808: 1, 502002: 9})
        self.assertEqual(self.props(self.a)[pvp.CHIJI]['attend_num'], 2)

    async def test_room_cast_resources_and_chiji_mana_never_rewrite_character(self):
        from hjyy.services.combat import mana_cost

        self.assertIsNone(pvp.cast_context(self.world, self.a, self.now))
        self.assertFalse(pvp.forbid_move(self.world, self.a))
        attrs = self.props(self.a)['attr']
        attrs.update(SCHOOL_RES=81, MP=23)
        original = deepcopy(attrs)
        room = await self.start(pvp.CHIJI, begin=False)
        self.assertFalse(pvp.cast_context(self.world, self.a, self.now).enabled)
        await self.tick(room.starts - self.now)
        self.assertFalse(pvp.cast_context(self.world, self.a, self.now).enabled)
        await self.tick(100)
        member = self.member(self.a)
        start = member.attrs['MP']
        ctx = pvp.cast_context(self.world, self.a, self.now)
        self.assertTrue(ctx.enabled)
        growth, local, skill = ctx.inputs(104, {'mp_reduce_rate': .85},
                                          self.tw.get('skill_dmg', '104_30'))
        self.assertEqual(growth, self.tw.get('skill_dmg', '104_1'))
        self.assertEqual(local['SCHOOL_RES'], 0)
        cost = mana_cost(growth, skill, local, ctx.effects)
        self.assertEqual(cost, 62)

        def pay(data):
            data['attr']['MP'] -= cost
            data['attr']['SCHOOL_RES'] += 2

        self.assertTrue(ctx.apply({}, pay))
        self.assertEqual(member.attrs['MP'], start - cost)
        self.assertEqual(member.attrs['SCHOOL_RES'], 2)
        self.assertEqual(self.props(self.a)['attr'], original)
        pvp._drop_box(self.world, room, member, {3106022: 2, 101008: 1})
        box = next(obj for obj in room.boxes.values() if obj.template == 25004)
        self.see(self.a, box)
        await self.rpc(self.a, 'rpc_pick_up_all_chiji_stuff', box.entity.wire_id)
        await self.rpc(self.a, 'rpc_equip_chiji_stuff', next(iter(member.spare)).encode())
        self.assertEqual(member.attrs['MP'], start - cost)
        self.assertEqual(member.attrs['SCHOOL_RES'], 2)
        prior = pvp.cast_context(self.world, self.a, self.now)
        self.disconnect(self.a)
        self.assertFalse(prior.apply({}, pay))
        back = self.player(1, previous=self.a)
        async with back.lock:
            await pvp.recover_locked(self.world, back)
        self.assertFalse(prior.apply({}, pay))
        self.assertEqual(member.attrs['MP'], start - cost)
        self.assertEqual((await self.rpc(back, 'rpc_use_chiji_stuff', 3106022))[2], 0)
        self.assertEqual(member.attrs['MP'], start)
        self.assertEqual((await self.rpc(back, 'rpc_use_chiji_stuff', 3106022))[2], fair.BUSY)
        self.assertEqual(member.bag[3106022], 1)
        current = pvp.cast_context(self.world, back, self.now)
        member.hp = 1
        self.assertIsNone(self.strike(self.b, back.actor))
        self.assertFalse(current.apply({}, pay))
        self.assertTrue(pvp.forbid_move(self.world, back))
        await self.tick(60)
        self.assertIsNone(pvp.cast_context(self.world, back, self.now))
        self.assertFalse(pvp.forbid_move(self.world, back))
        self.assertEqual(self.props(back)['attr'], original)

    async def test_old_field_retains_skill_level_and_rejects_new_control_during_cast(self):
        room = await self.start(pvp.OLD)
        ctx = pvp.cast_context(self.world, self.a, self.now)
        learned = self.tw.get('skill_dmg', '104_30')
        skill = {'mp_reduce_rate': .3}
        growth, attrs, trained = ctx.inputs(104, skill, learned)
        self.assertEqual((growth, trained), (learned, skill))
        self.assertIsNot(attrs, self.member(self.a).attrs)
        pvp.battle_effects.apply(self.member(self.a).effects, self.tw, 1, self.now, room.scene,
                                 battle=True, duration=1)
        self.assertFalse(ctx.apply({}, lambda state: self.fail('stale debit ran')))
        self.assertTrue(pvp.forbid_move(self.world, self.a))
        await self.tick(1)
        self.assertFalse(pvp.forbid_move(self.world, self.a))

    async def test_registered_fields_filter_range_team_subscription_and_recover_on_exit(self):
        from hjyy.services import battle_fields
        from hjyy.services.combat import Cast, Combat

        healer, distant, outsider = self.player(3), self.player(4), self.player(5)
        self.group([self.a, healer])
        self.group([self.b, distant])
        for peer in (self.a, self.b, healer, distant, outsider):
            body = peer.actor.body
            body.body_type = self.tw.get('school_show', body.school)['bodytype'][0]
            self.props(peer)['base']['body_type'] = body.body_type
            peer.combat = Combat()
            self.props(peer)['buffs_data'] = dict(oc_buffs={})
            peer.session.conn.send = AsyncMock()
        room = await self.start(pvp.OLD)
        self.world.flush_owner = lambda peer: pvp.flush_visible(self.world, peer)
        before = deepcopy(self.props(healer)['attr'])
        a, b, c, d = (self.member(peer) for peer in (self.a, self.b, healer, distant))
        for member in (a, b, c, d):
            member.hp = member.maximum // 2
        self.b.actor.body.position = self.a.actor.body.position
        outsider.actor.body.position = self.a.actor.body.position
        for peer in (self.b, self.a, outsider):
            self.see(healer, peer.actor)
        for peer in (healer, self.b):
            self.see(self.a, peer.actor)
        self.a.view.members[distant.actor.guid] = base.NS(actor=distant.actor)

        def register(peer, main, number):
            cast = Cast(self.tw.get('skill', f'{main}_1'), self.tw.get('skill_dmg', f'{main}_1'),
                        main, 10, peer.view.epoch, b'', self.now+10)
            peer.combat.cast = cast
            data = [None, number, 1, None, None, None, None, None, b'', None, None,
                    None, None, main, None]
            self.assertIsNone(battle_fields.create(self.world, peer, data, self.now))
            return peer.combat.fields[0]

        heal = register(healer, 307, 1)
        attack = register(self.a, 1201, 20006)
        self.assertFalse(pvp.resolve_field(self.world, outsider, heal, self.now))

        async def pulse(world, player, field, now):
            self.assertTrue(pvp.resolve_field(world, player, field, now))

        with patch.object(battle_fields, '_fire', pulse):
            await battle_fields.tick(self.world, healer, self.now)
            self.assertGreater(a.hp, a.maximum // 2)
            self.assertGreater(c.hp, c.maximum // 2)
            self.assertEqual(b.hp, b.maximum // 2)
            self.assertIn(103, c.effects)
            self.assertFalse(healer.combat.effects or outsider.combat.effects)
            await pvp.flush_visible(self.world, healer)
            self.assertTrue(any(b'oc_buffs' in call.args[1]
                                for call in healer.session.conn.send.await_args_list))
            hp = c.hp
            await battle_fields.tick(self.world, self.a, self.now)
            self.assertLess(b.hp, b.maximum // 2)
            self.assertEqual(c.hp, hp)
            self.assertEqual(d.hp, d.maximum // 2)
            self.assertIn(2, b.effects)
            self.assertNotIn(2, c.effects)
            first = b.hp
            await battle_fields.tick(self.world, self.a, self.now)
            self.assertEqual(b.hp, first)
            del self.a.view.members[self.b.actor.guid]
            await self.tick(.26)
            await battle_fields.tick(self.world, self.a, self.now)
            self.assertEqual(b.hp, first)
            self.see(self.a, self.b.actor)
            self.a.view.epoch += 1
            self.assertTrue(pvp.resolve_field(self.world, self.a, attack, self.now))
            self.a.view.epoch -= 1
            self.assertEqual(b.hp, first)

        await self.tick(room.deadline - self.now)
        await self.tick(90)
        self.assertFalse(pvp.busy(self.world, healer))
        self.assertFalse(pvp.resolve_field(self.world, healer, heal, self.now))
        self.assertFalse(healer.combat.effects)
        self.assertEqual(self.props(healer)['attr'], before)
        self.assertEqual(self.props(healer)['buffs_data'], dict(oc_buffs={}))
