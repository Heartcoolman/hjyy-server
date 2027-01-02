"""TW 63.1.1.79, server-only draft. Real Gate sockets and per-test SQLite.

SkillHelper.report_to_server and MFCoreDamage.on_hit use skill / hit_points
and magic_fields respectively. The room service publishes the same barrier
serials as pvp_battle.barrier or the battlefield *_space.barrier.
"""
import asyncio
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import airwalls, battle_fields, combat, kill_rewards, lunjian_battle, movement
from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.storage import database
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave3b_pvp as matches
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew9a_mobility_walls import crossing


class CombatWire(Loopback):
    cast = live.Realtime.cast
    cue = live.Realtime.cue
    end = live.Realtime.end
    records = live.Realtime.records
    encounter = live.Realtime.encounter
    stored = live.Realtime.stored
    pause_ticks = live.Realtime.pause_ticks

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync', 'arena_do_event'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random.random', return_value=.5))

    async def field(self, peer, player, target, skill, number):
        uid = target.entity.wire_id
        await self.cast(peer, player, skill, uid)
        body = player.actor.body
        await peer.call('combat_magic_field', [b'', number, 1, b'', b'', b'', b'', b'', uid, b'',
                                               b'create_1', body.yaw, list(body.position), skill, b''])
        await peer.wait_for(lambda: player.combat.fields, desc='registered field')
        return player.combat.fields[0]

    def waits(self, name):
        return [row['db_ms'] for row in self.records('protocol')
                if row['event'] == 'combat_timing' and row['rpc_name'] == name]


class ConcurrentDuel(CombatWire):
    open_duel = matches.Battles.open_duel

    async def new_peer(self, index, *, level):
        return await super().new_peer(index, level=level, school=3)

    async def exchange(self, peer, left, other, right):
        await self.approach(peer, left, right.actor)
        await other.wait_for(lambda: left.actor.guid in right.view.members)
        battle = lunjian_battle.battle_for(self.world, left)
        tick, dispatch = battle_fields.tick, battle_fields.dispatch_pending
        ready, release = asyncio.Event(), asyncio.Event()
        watching, locked, measured = set(), {}, {}

        async def local(world, player, now):
            task = asyncio.current_task()
            with database.measure_wait() as wait:
                await tick(world, player, now)
            locked[task] = locked.get(task, 0) + wait[0] * 1000

        async def simultaneous(world, player, now):
            # Synchronize only the first two real World._watch callbacks.
            task = asyncio.current_task()
            if task not in watching:
                watching.add(task)
                if len(watching) == 2:
                    ready.set()
                await release.wait()
            with database.measure_wait() as wait:
                await dispatch(world, player, now)
            measured[task] = measured.get(task, 0) + wait[0] * 1000

        async def attack(client, source, target):
            zone = await self.field(client, source, target.actor, 323, 323001)
            await self.end(client, source, 323)
            await ready.wait()
            eid = target.actor.entity.wire_id
            await self.cast(client, source, 301, eid)
            basic = source.combat.cast
            await self.cue(client, source, 301, 30101, eid)
            return zone, basic

        with (patch.object(battle_fields, 'tick', local),
              patch.object(battle_fields, 'dispatch_pending', simultaneous)):
            try:
                attacks = await asyncio.gather(attack(peer, left, right), attack(other, right, left))
            finally:
                release.set()
            for (zone, basic), target in zip(attacks, (right, left)):
                eid = target.actor.entity.wire_id
                await peer.wait_for(lambda: 30101 in basic.points and eid in zone.last_targets,
                                    desc='both basic and field hit the opponent')
                side = battle.sides[target.actor.guid]
                self.assertTrue(0 < side.hp < side.hp_max)
            await peer.wait_for(lambda: len(measured) == 2 and len(self.waits('combat_hit')) == 2)
            self.assertEqual(measured, {left.task: 0., right.task: 0.})
            self.assertEqual(locked, measured)
            self.assertEqual(self.waits('combat_hit'), [0., 0.])
            self.assertEqual(self.waits('combat_magic_field'), [0., 0.])

    async def test_both_watchers_and_opposing_tcp_attacks_progress(self):
        async with asyncio.timeout(25):
            peer, _, other, _, battle = await self.open_duel(129)
            await peer.call('arena_battle_end')
            await other.wait_for(lambda: battle.state == lunjian_battle.SETTLED)


class KillWire(CombatWire):
    async def test_party_kill_delivers_changed_roster_projection_without_sqlite_wait(self):
        peer, player, mob = await self.encounter(0, 4)
        partner, ally = await self.new_peer(1, level=89)
        await self.arrive(partner, ally, 5, mob.body.position)
        pid, uid = player.session.entity.wire_id, ally.session.entity.wire_id
        book, manager = self.world.teams, self.world.p11_team
        await peer.call('team_create', 5)
        await peer.wait_for(lambda: pid in book.by_member)
        await peer.call('team_invite', uid, self.config.server_id)
        await partner.wait_for(lambda: book.invitations)
        await partner.call('team_deal_invite', pid, '0', {})
        await peer.wait_for(lambda: uid in peer.props['team']['players_base'])
        await self.pause_ticks(player)
        await self.pause_ticks(ally)
        zone = await self.field(peer, player, mob, 424, 424001)
        (field_id, link), = manager.fields.by_owner[pid].items()
        manager.clock = lambda: zone.start + zone.timers[0] + .001
        mob.body.attrs['HP'] = 1  # deterministic final strike, real drop and team paths
        manager.follows[uid] = book.by_member[pid].tid, pid
        book.send(pid, refresh=True)
        self.assertFalse(peer.props['team']['players_base'][uid].get('follow'))
        delivered = []
        deliver = manager.deliver

        async def track(owner):
            with database.measure_wait() as wait:
                await deliver(owner)
            delivered.append((owner is player, combat.observing(), wait[0] * 1000))

        data = [field_id, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        with patch.object(manager, 'deliver', track):
            await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=data)
            await peer.wait_for(lambda: self.waits('mf_hit'), desc='field report and team delivery')
        self.assertEqual(link.acknowledged, 1)
        self.assertIsNotNone(mob.body.died)
        self.assertEqual(delivered, [(True, True, 0.)])
        self.assertEqual(self.waits('mf_hit'), [0.])
        await peer.wait_for(lambda: peer.props['team']['players_base'][uid].get('follow'))
        self.assertEqual(await kill_rewards.drain(self.world), [])
        self.assertEqual((await self.stored(player))['base']['gold'], self.base(player)['gold'])

    async def test_failed_kill_logout_then_login_retry_and_failed_shutdown(self):
        # After three live attempts, login can recover the frozen write.
        # Shutdown instead has two final attempts, never a second reward roll.
        for index, recovery in enumerate(('login', 'shutdown', 'exhausted')):
            peer, player, mob = await self.encounter(index, 6)
            await self.pause_ticks(player)
            entity = player.session.char.id
            before = await self.stored(player)
            attempts = []
            commit = self.server.db.commit_properties

            async def fault(draft, operation, *args, **kwargs):
                if operation.startswith('kill:'):
                    attempts.append(operation)
                    if recovery == 'exhausted' or len(attempts) <= (3 if recovery == 'login' else 4):
                        raise OSError('checkpoint unavailable')
                return await commit(draft, operation, *args, **kwargs)

            with (patch.object(self.server.db, 'commit_properties', fault),
                  patch.object(self.server.db, 'save_positions', wraps=self.server.db.save_positions) as save):
                mob.body.attrs['HP'] = 1
                await self.cast(peer, player, 606, mob.entity.wire_id)
                await self.cue(peer, player, 606, 60603, mob.entity.wire_id)
                await self.wait_empty()
                self.assertEqual(len(attempts), 3)
                self.assertIn(entity, self.world.kill_writes)
                self.assertTrue(player.session.checkpoint_invalid)
                save.assert_not_awaited()
                self.assertEqual(await self.stored(player), before)
                gold = self.base(player)['gold']
                self.assertGreater(gold, before['base'].get('gold', 0))
                await peer.close()
                self.open_peers.remove(peer)
                if recovery == 'login':
                    with patch.object(kill_rewards, 'await_login_ready',
                                      wraps=kill_rewards.await_login_ready) as ready:
                        _, loaded = await self.resume(index)
                        ready.assert_awaited_once_with(self.world, entity)
                    self.assertEqual(attempts, [attempts[0]] * 4)
                    self.assertNotIn(entity, self.world.kill_writes)
                    self.assertEqual(self.base(loaded)['gold'], gold)
                    self.assertEqual((await self.stored(loaded))['base']['gold'], gold)
                    await self.restart()
                elif recovery == 'shutdown':
                    await self.restart()
                    self.assertEqual(attempts, [attempts[0]] * 5)
                    self.assertEqual((await self.stored(player))['base']['gold'], gold)
                    _, loaded = await self.resume(index)
                    self.assertEqual(self.base(loaded)['gold'], gold)
                    await self.restart()
                else:
                    app = self.server
                    with self.assertRaises(ExceptionGroup) as group:
                        await self.stack.aclose()
                    error, = group.exception.exceptions
                    self.assertIsInstance(error, OSError)
                    self.assertEqual(str(error), 'checkpoint unavailable')
                    self.assertEqual(attempts, [attempts[0]] * 5)
                    self.assertIsNone(app.db.db)
                    self.assertIsNone(app.db.checkpoints)
                    self.assertTrue(all(h.stream is None for h in app.logs.handlers.values()))
                    await self.restart()
                    self.assertEqual(await self.stored(player), before)


class Walls(Loopback):
    offset = 0

    async def new_peer(self, index, *, level):
        return await super().new_peer(self.offset + index, level=level)

    def arena_clock(self, key):
        if not self.offset:
            super().arena_clock(key)
            self.opening = self.now
        else:
            self.now = self.opening + self.offset

    async def check_rooms(self, key, scene):
        ledger = airwalls.ledger(self.world)
        cfg = (self.tw.get('pvp_battle', fair.PROFILES[key]) if key in fair.MODES
               else self.tw.get(key + '_space', 1))
        segments = [crossing(airwalls.scene(scene)[serial]) for serial in cfg['barrier']]
        self.assertTrue(segments)
        rooms = []
        for offset in (0, 2):
            self.offset = offset
            room = await self.arena_entry(key)
            self.assertEqual(room.scene, scene)
            player = self.players[0]
            self.assertEqual(player.space_id, room.raw)
            self.assertFalse(ledger.is_default(scene, (scene, room.raw)))
            self.assertTrue(all(airwalls.blocked_segment(self.world, scene, player.space_id, *pair) for pair in segments))
            rooms.append((room, player))
        (first, a), (second, b) = rooms
        self.assertNotEqual(first.raw, second.raw)
        await self.pvp_tick(first.starts - self.now)
        self.assertEqual((first.phase, second.phase), (pvp.FIGHT, pvp.PREPARE))
        for pair in segments:
            self.assertFalse(airwalls.blocked_segment(self.world, scene, a.space_id, *pair))
            self.assertTrue(airwalls.blocked_segment(self.world, scene, b.space_id, *pair))
        await self.pvp_tick(second.starts - self.now)
        self.assertFalse(any(airwalls.blocked_segment(self.world, scene, b.space_id, *pair) for pair in segments))
        await self.pvp_tick(second.deadline - self.now)
        await self.pvp_tick(self.tw.get('lunjian', 1)['back_time'])
        for room, _ in rooms:
            self.assertNotIn(room.raw, pvp.state(self.world).rooms)
            self.assertTrue(ledger.is_default(scene, (scene, room.raw)))

    async def test_fair(self):
        await self.check_rooms(fair.SINGLE, 1005)

    async def test_battlefield(self):
        await self.check_rooms(pvp.OLD, 4007)

    async def test_new_battlefield(self):
        await self.check_rooms(pvp.NEW, 4001)
