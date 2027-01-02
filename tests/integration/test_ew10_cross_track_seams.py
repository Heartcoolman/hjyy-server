"""TW 63.1.1.79, server-only draft. Local TCP clients and disposable SQLite."""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
import threading
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import airwalls, bath, chapter, chapter_rules as rules, kill_rewards, movement
from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair, p11_schedule
from hjyy.services.tw_contracts import sync_event
from hjyy.storage import database
from hjyy.sync.schema import View
from tests.e2e import test_prologue
from tests.e2e.chapter_case import ChapterCase
from tests.integration import test_engine_e2_combat as live, test_ew9_cross_track_seams as previous
from tests.integration.lv129_support import Loopback, coop
from tests.unit.test_ew9a_mobility_walls import crossing


class Bath(Loopback):
    async def test_client_sync_only_broadcasts_the_owners_checked_pose(self):
        # state_bath:56–59,88–91,111. The owner selects a bath_perfume animation.
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        spot, place = next(iter(self.tw.rows['bath_place'].items()))
        peer, role = await self.new_peer(0, school=3, level=7)
        observer, other = await self.new_peer(1)
        remote, _ = await self.new_peer(2)
        for client, player in ((peer, role), (observer, other)):
            await self.arrive(client, player, place['map_id'], place['bath_pos'])
        await observer.wait_for(lambda: role.actor.guid in observer.nearby)
        event, = await self.rpc(peer, 'bath_enter', spot, back='bath_do_event')
        self.assertEqual(event, dict(event=bath.ENTER, errcode=bath.OK))
        start, end = sync_event('Bath'), sync_event('BathEnd')
        self.assertEqual((start, end), (54, 55))
        body = role.actor.body
        anim = self.tw.get('bath_perfume', 0)['bath_anim'].encode()
        stale = dict(anim=anim, _pos_=list(remote.raw.xyz), _yaw_=body.yaw + 1)

        async def sync(number, payload):
            await self.keyword_call(peer, 'call_other_clients', rpc_name='client_sync',
                                    args=[], kwargs=dict(event=number, data=[payload]))

        def events(client):
            return [args for args in client.seen('sync_by_id')
                    if args[0] == peer.raw.entity.id and args[1] in (start, end)]

        await sync(start, dict(stale, anim=b''))
        await sync(start, stale)
        await observer.wait_for(lambda: events(observer), desc='bath start')
        await sync(end, {})
        await observer.wait_for(lambda: len(events(observer)) == 2, desc='bath end')
        self.assertTrue(role.bath_session)
        stop, = await self.rpc(peer, 'bath_interrupt', back='bath_do_event')
        self.assertEqual(stop['errcode'], bath.OK)
        await observer.drain(.1)
        (_, first, [payload]), (_, last, empty) = events(observer)
        self.assertEqual((first, last, empty), (start, end, [{}]))
        self.assertEqual(set(payload), set(stale))
        self.assertEqual(payload['anim'], anim)
        for actual, checked in zip(payload['_pos_'], body.position, strict=True):
            self.assertAlmostEqual(actual, checked, places=4)
        self.assertAlmostEqual(payload['_yaw_'], body.yaw, places=5)
        self.assertEqual(events(peer), [])
        self.assertEqual(events(remote), [])


class Movies(ChapterCase):
    client = ChapterCase.client_with_residents
    fetch_final_movie = test_prologue.Prologue.fetch_final_movie
    school_arrival = test_prologue.Prologue.school_arrival

    async def test_watch_rechecks_the_exit_when_stop_is_missing(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            tid = await self.fetch_final_movie(client)
            await self.call(client, 'finish_task', tid)
            await self.completed(client, tid, rules.END)
            await self.packet(client, 'finish_task_back')
            await self.named(client, 'rpc_start_cutscene', cutscene_no=rules.END,
                             cutscene_id=client.entity.id, skill_id_interrupted=0)
            await client.time_sync()
            async with player.lock:
                self.assertIsNone(player.air._pending_movie)
                self.assertEqual(player.air.playback.number, rules.END)
                player.air.playback = replace(player.air.playback, deadline=time.monotonic())
            await self.school_arrival(client, 2430)
            self.assertIsNone(player.air.playback)
            self.assertIsNone(player.story_movie)
            self.assertNotIn(rules.END, player.watched_movies)

    async def test_watch_releases_missing_start_only_after_a_real_hand_in(self):
        # tasks.animation_type/animation_no -> task_play_fetch_animation. Both
        # owners omit CutsceneManager.start:159, only the first submits the task.
        await self.start()
        async with self.client() as a, self.client() as b:
            left, right = await self.pair(a, b)
            first = await self.fetch_final_movie(a)
            second = await self.fetch_final_movie(b)
            await self.call(a, 'finish_task', first)
            await self.completed(a, first, rules.END)
            self.assertEqual(await self.packet(a, 'finish_task_back'),
                             [1, 0, {'task_no': rules.END}, first])
            for player, tid in ((left, first), (right, second)):
                async with player.lock:
                    self.assertEqual(player.actor.body.spaceno, rules.SHIP)
                    movie, deadline = player.air._pending_movie
                    self.assertIs(movie, player.story_movie)
                    self.assertEqual((movie.tid, movie.number, movie.client_id),
                                     (tid.decode(), rules.END, None))
                    self.assertGreater(deadline, time.monotonic())
                    # Advance this deadline only. The live World._watch runs normally.
                    player.air._pending_movie = movie, time.monotonic()
            await self.school_arrival(a, 2430)
            async with asyncio.timeout(3):
                while right.story_movie:
                    await asyncio.sleep(self.config.tick_seconds)
            for player in (left, right):
                self.assertIsNone(player.story_movie)
                self.assertIsNone(player.air.playback)
                self.assertNotIn(rules.END, player.watched_movies)
            self.assertEqual(right.actor.body.spaceno, rules.SHIP)
            self.assertEqual(self.tid(b, rules.END), second)
            self.assertNotIn(rules.END, right.actor.properties.snapshot_root(chapter.FINISHED, View.STORE))
            await self.call(b, 'finish_task', second)
            await self.completed(b, second, rules.END)
            await self.packet(b, 'finish_task_back')
            await self.school_arrival(b, 2430)


class ClosedHours(Loopback):
    def arena_clock(self, key):
        super().arena_clock(key)
        # Midnight in Taipei. Both battlefield tables start at 00:01,
        # independently of the weekday window in play_index.
        self.now += 3 * 3600
        if key in fair.MODES:
            self.assertIsNone(p11_schedule.active_window(self.tw, fair.play(self.tw, key), self.now))
        else:
            self.assertFalse(pvp._window(self.tw, key, 1, self.now))


class Schedule(ClosedHours):
    async def start(self):
        self.config = replace(self.config, runtime_mode='debug', ignore_pvp_schedule=True)
        return await super().start()

    async def match(self, key, scene):
        coop.IDX_MAP[calculate_rpc_index('arena_do_event')] = 'arena_do_event'
        room = await self.arena_entry(key)
        self.assertEqual(room.scene, scene)
        cfg = (self.tw.get('pvp_battle', fair.PROFILES[key]) if key in fair.MODES
               else self.tw.get(key + '_space', 1))
        segments = [crossing(airwalls.scene(scene)[n]) for n in cfg['barrier']]
        self.assertTrue(segments)
        self.assertTrue(all(airwalls.blocked_segment(self.world, scene, self.players[0].space_id, *s) for s in segments))
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual(room.phase, pvp.FIGHT)
        self.assertFalse(any(airwalls.blocked_segment(self.world, scene, self.players[0].space_id, *s) for s in segments))
        name = 'arena_do_event' if key in fair.MODES else key + '_do_event'
        for peer in self.peers:
            notice, = await peer.wait_rpc(name, lambda args: 'barrier' in args[0]['data'])
            self.assertCountEqual(notice['data']['barrier'], cfg['barrier'])
        # Empty rooms are void. Play a real 101/10101 attack before the verdict.
        await self.hit(self.peers[0], self.players[0], self.players[1].actor)
        await self.peers[0].wait_for(lambda: room.activity, desc='PvP damage')
        await self.pvp_tick(room.deadline - self.now)
        self.assertEqual(room.phase, pvp.DONE, self.server.gaps.counts)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results WHERE settled=1'), 2)

    async def test_off_hours_fair(self):
        await self.match(fair.SINGLE, 1005)

    async def test_off_hours_new_battlefield(self):
        await self.match(pvp.NEW, 4001)

    async def test_off_hours_old_battlefield(self):
        await self.match(pvp.OLD, 4007)


class Pure(ClosedHours):
    async def start(self):
        self.config = replace(self.config, runtime_mode='pure', ignore_pvp_schedule=False)
        return await super().start()

    async def test_pure_rejects_override_and_all_closed_entrances(self):
        with self.assertRaisesRegex(ValueError, 'ignore_pvp_schedule'):
            replace(self.config, ignore_pvp_schedule=True)
        self.arena_clock(fair.SINGLE)
        peer, role = await self.new_peer(0, level=80)
        await self.arrive(peer, role, 5)
        for key in (fair.SINGLE, pvp.NEW, pvp.OLD):
            name, args = (('fair_lunjian', (key,)) if key in fair.MODES else (key, ()))
            event, = await self.rpc(peer, name + '_match', *args, back=name + '_do_event')
            self.assertEqual(event['errcode'], fair.CLOSED, (key, event))
            self.assertFalse(pvp.busy(self.world, role))


class Checkpoints(previous.CombatWire):
    packet = live.Realtime.packet

    async def test_background_kill_does_not_charge_either_combat_handler(self):
        # SkillHelper.report_to_server -> TW hit_points. Hold the SQLite worker
        # inside a real kill transaction while a second player casts and hits.
        peer, player, mob = await self.encounter(0, 6)
        other, ally, target = await self.encounter(1, 4, 10006)
        for owner in (player, ally):
            await self.pause_ticks(owner)
        mob.body.attrs['HP'] = target.body.attrs['HP'] = 1
        loop, writing, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
        commit, measure = self.server.db.commit_properties, database.measure_wait
        handlers, writers = [], {}

        @contextmanager
        def capture():
            with measure() as seconds:
                handlers.append(seconds)
                yield seconds

        async def hold(draft, operation, change, *, extra_commit=None):
            if not operation.startswith('kill:'):
                return await commit(draft, operation, change, extra_commit=extra_commit)

            def blocked(*args):
                loop.call_soon_threadsafe(writing.set)
                if not release.wait(8):
                    raise TimeoutError('SQLite worker was not released')
                if extra_commit:
                    extra_commit(*args)

            with measure() as seconds:
                writers[asyncio.current_task()] = seconds
                return await commit(draft, operation, change, extra_commit=blocked)

        with (patch.object(self.server.db, 'commit_properties', hold),
              patch.object(database, 'measure_wait', capture)):
            try:
                await self.cast(peer, player, 606, mob.entity.wire_id)
                await self.cue(peer, player, 606, 60603, mob.entity.wire_id)
                await asyncio.wait_for(writing.wait(), 3)
                ticket = self.world.kill_writes[player.session.char.id]
                await self.cast(other, ally, 401, target.entity.wire_id)
                await self.cue(other, ally, 401, 40101, target.entity.wire_id)
                hit = await self.packet(other, 401, 40101, target.entity.wire_id)
                self.assertGreater(hit[4], 0)
                await other.wait_for(lambda: len(writers) == 2, desc='second queued kill')
                queued = self.world.kill_writes[ally.session.char.id]
                self.assertEqual(set(writers), {ticket.task, queued.task})
                self.assertFalse(ticket.task.done())
                self.assertFalse(queued.task.done())
            finally:
                release.set()
            self.assertEqual(await kill_rewards.drain(self.world), [])
        for seconds in writers.values():
            self.assertGreater(seconds[0], 0.)
        # Keep references past scope exit to detect a late inherited write.
        self.assertEqual(handlers, [[0.]] * 4)
        self.assertEqual(self.waits('combat_skill_begin'), [0., 0.])
        self.assertEqual(self.waits('combat_hit'), [0., 0.])
        self.assertEqual((await self.stored(player))['base']['gold'], self.base(player)['gold'])
