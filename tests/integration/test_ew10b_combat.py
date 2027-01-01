"""TW 63.1.1.79. Local Gate clients and disposable SQLite only. server-only draft."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import b4_scenes_team_login as commands
from hjyy.services import assassination, combat, kill_rewards, lunjian, lunjian_battle
from hjyy.services import lunjian_match, p11_battlefield as rooms, p11_fair_lunjian as fair
from hjyy.storage import database
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_ew9_cross_track_seams as seams
from tests.integration import test_wave3d2_bounty_jail as hunts


class Combat(seams.CombatWire):
    make_team = coop.DungeonCoop.make_team
    bounty = hunts.Encounters.bounty
    create_order = hunts.Encounters.create_order

    async def test_conduct_projection_notifies_in_memory_without_dirtying_character(self):
        (client, leader, _), [(peer, member)] = await self.make_team(0, (1,))
        await client.wait_for(lambda: member.actor.guid in client.nearby)
        await self.pause_ticks(leader)
        await self.pause_ticks(member)
        pid = member.session.entity.wire_id
        props = member.actor.properties
        revision, dirty = props.revision, props.dirty_since
        async with leader.lock:
            result = commands.conduct(self.world, leader, 'conduct_target', [b'follow', pid])
            self.assertEqual(result['errcode'], commands.OK)
        async with member.lock:
            with database.measure_wait() as waits:
                await commands.project_locked(self.world, member)
                await commands.project_locked(self.world, member)
            self.assertEqual(waits[0], 0)
        self.assertEqual(props.snapshot_root('conduct', View.OWNER)['target_id'], {pid: 'follow'})
        self.assertEqual((props.revision, props.dirty_since), (revision, dirty))
        self.assertNotIn('conduct', await self.stored(member))

    async def test_avatar_hit_waits_for_issuer_before_spending_the_lethal_cue(self):
        (_, issuer), (peer, hunter), (_, target) = await self.create_order()
        await self.bounty(peer, 'pickup_task', 20, self.tid, 0)
        await self.approach(peer, hunter, target.actor)
        await self.bounty(peer, 'enter_pvp', self.victim)
        for p in (hunter, target, issuer):
            await self.pause_ticks(p)
        await self.edit(target, lambda data: data['attr'].update(HP=1))
        await self.cast(peer, hunter, 101, self.victim)
        point = self.tw.get('hit_points', '101_1_10101')
        cast = hunter.combat.cast
        data = [hunter.actor.entity.wire_id, cast.row['id'], point['sid'].encode(),
                list(target.actor.body.position), cast.yaw, [[self.victim]], []]
        waiting, checked = asyncio.Event(), []
        resolve = assassination.resolve_hit

        async def settle(*args):
            checked.append(all(combat.owns(p) for p in (issuer, hunter, target)))
            return await resolve(*args)

        acquire = issuer.lock.acquire

        async def acquire_issuer():
            waiting.set()
            return await acquire()

        with patch.object(assassination, 'resolve_hit', settle):
            async with issuer.lock:
                with patch.object(issuer.lock, 'acquire', acquire_issuer):
                    await self.keyword_call(peer, 'combat_avatar_hit', d=data)
                    await asyncio.wait_for(waiting.wait(), 3)
                    self.assertNotIn(point['hit_point'], cast.points)
                    self.assertFalse(target.combat.dead)
            await peer.wait_for(lambda: target.combat.dead)
        self.assertEqual(checked, [True])
        self.assertIn(point['hit_point'], cast.points)
        self.assertFalse(self.snapshot(issuer)['assassination']['published'])
        self.assertEqual(self.base(hunter)['silver'], self.price)
        await self.restart()
        _, hunter = await self.resume(1)
        self.assertEqual(self.base(hunter)['silver'], self.price)

    async def test_duel_gift_receipts_survive_reversed_days_and_restart(self):
        peer, player = await self.new_peer(0, level=60)
        today = int(time.time())
        previous = today - 86400
        clock = SimpleNamespace(time=lambda: today, monotonic=time.monotonic)
        self.enterContext(patch.object(lunjian_match, 'time', clock))
        self.enterContext(patch.object(rooms, 'time', clock))
        pid = player.session.char.id
        modes = (lunjian.ROOT, *fair.MODES)

        async def verdicts(stamp):
            def apply(data):
                opponent = dict(score=self.tw.get('lunjian', 1)['init_score'], school=1)
                lunjian_battle._outcome(self.world, data, True, opponent, stamp)
                for key in fair.MODES:
                    row = self.tw.get(fair.ROOT, 1)
                    for _ in range(row['daily_total_reward_times' + fair.suffix(key)]):
                        fair.outcome(self.tw, data, key, dict(finished=stamp, result=1,
                                                            allied=opponent['score'], enemy=opponent['score']))
            await self.edit(player, apply)

        async def claim(success):
            event, = await self.rpc(peer, 'lunjian_reward', back='lunjian_do_event')
            self.assertEqual(event['errcode'] == lunjian.ERR_OK, success)
            for key in fair.MODES:
                event, = await self.rpc(peer, 'fair_lunjian_reward', key.encode(),
                                        back='fair_lunjian_do_event')
                self.assertEqual(event['errcode'] == 0, success)

        for stamp, success in ((previous, True), (today, True), (previous, False), (today, False)):
            clock.time = lambda: stamp
            await verdicts(stamp)
            await claim(success)
        await self.restart()
        peer, player = await self.resume(0)
        await claim(False)
        data = self.snapshot(player)
        for key, end in ((lunjian.ROOT, ''), (fair.ROOT, '_1'), (fair.ROOT, '')):
            self.assertEqual(data[key]['has_reward' + end], 1)
            self.assertEqual(data[key]['last_finish_time' + end], today)
        receipts = await self.server.db.chat(lambda db: db.execute(
            "SELECT operation FROM sync_results WHERE entity=? AND operation LIKE 'lunjian:reward:%'",
            (pid,)).fetchall())
        self.assertEqual({r[0] for r in receipts}, {lunjian.reward_operation(self.tw, pid, key, stamp)
                                                   for key in modes for stamp in (previous, today)})

    async def test_shutdown_recovers_frozen_kill_and_restart_keeps_one_reward(self):
        peer, player, mob = await self.encounter(0, 6)
        await self.pause_ticks(player)
        before, attempts = self.base(player).get('gold', 0), []
        commit = self.server.db.commit_properties

        async def fault(draft, operation, *args, **kwargs):
            if operation.startswith('kill:'):
                attempts.append(operation)
                if len(attempts) <= 3:
                    raise OSError('checkpoint unavailable')
            return await commit(draft, operation, *args, **kwargs)

        with patch.object(self.server.db, 'commit_properties', fault):
            mob.body.attrs['HP'] = 1
            await self.cast(peer, player, 606, mob.entity.wire_id)
            await self.cue(peer, player, 606, 60603, mob.entity.wire_id)
            await self.wait_empty()
            self.assertEqual(len(attempts), 3)
            gold = self.base(player)['gold']
            self.assertGreater(gold, before)
            await self.restart()
        self.assertEqual(attempts, [attempts[0]] * 4)
        _, player = await self.resume(0)
        self.assertEqual(self.base(player)['gold'], gold)
        self.assertEqual(await kill_rewards.drain(self.world), [])

    async def test_room_rebind_and_wall_replay_follow_real_arrival(self):
        room = await self.arena_entry(fair.SINGLE)
        await self.pvp_tick(room.starts - self.now)
        member = self.members[0]
        peer, player = await self.reconnect(self.peers[0], self.players[0])
        await self.read_event(peer, 'on_teleport_in')
        self.assertTrue(player.pending)
        self.assertIsNone(member.player)
        await self.pvp_tick()
        self.assertEqual(room.phase, rooms.FIGHT)
        await peer.confirm_arrival()
        event, = await peer.wait_rpc('arena_do_event', lambda args: 'barrier' in args[0]['data'])
        self.assertIs(member.player, player)
        self.assertEqual(member.epoch, player.view.epoch)
        self.assertEqual(player.space_id, room.raw)
        cfg = self.tw.get('pvp_battle', fair.PROFILES[room.key])
        self.assertEqual(sorted(event['data']['barrier']), sorted(cfg['barrier']))

    async def test_aircraft_expiry_during_real_transfer_notifies_after_confirmation(self):
        from hjyy.protocol.rpc_index import calculate_rpc_index
        coop.IDX_MAP[calculate_rpc_index('chiji_do_event')] = 'chiji_do_event'
        room = await self.arena_entry(rooms.CHIJI)
        await self.pvp_tick(room.starts - self.now)
        member = self.members[0]
        peer, player = await self.reconnect(self.peers[0], self.players[0])
        await self.read_event(peer, 'on_teleport_in')
        limit = self.tw.get('battle_grounds_landing', 1)['max_time']
        await self.pvp_tick(limit)
        self.assertTrue(player.pending)
        self.assertTrue(member.flying)
        self.assertFalse(peer.has_rpc('chiji_do_event', lambda args: args[0]['event'] == 1))
        await peer.confirm_arrival()
        result, = await peer.wait_rpc('chiji_do_event', lambda args: args[0]['event'] == 1)
        self.assertFalse(member.flying)
        self.assertEqual(player.actor.body.position, rooms._aircraft(self.tw, room, limit))
        for actual, sent in zip(player.actor.body.position, result['data']['pos'], strict=True):
            self.assertAlmostEqual(actual, sent, places=3)
        await self.pvp_tick()
        await peer.drain(.1)
        self.assertFalse(peer.has_rpc('chiji_do_event', lambda args: args[0]['event'] == 1))
