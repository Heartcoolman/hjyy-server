"""TW 63.1.1.79. Room checkpoints and recovery against per-test SQLite."""
import asyncio
import json
import time
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import combat, dungeon, kill_rewards, p11_guild_bandit_pve as pve
from hjyy.storage import database
from tests.unit import test_p11a_dmj_pve as bosses, test_p12_combat_dungeon as rooms


def setUpModule():
    rooms.setUpModule()


class Rewards(rooms.Case):
    async def reopen_db(self):
        path = self.db.path
        await self.db.close()
        self.world.app.db = self.db = database.Database(path)
        await self.db.open()
        await self.db.enable_properties()
        self.addAsyncCleanup(self.db.close)

    async def test_entire_party_registered_before_first_delivery_then_recovered_in_original_week(self):
        players = await self.roster(3)
        inst = self.instance(players, 2040)
        boss = self.boss(inst)
        number, scene = inst.boss_numbers[0], inst.spaceno
        counter = self.rooms._counter_key(inst, number)
        week = dungeon.weekly_reset_ts(self.world.now)
        stamp = week - 1
        boss.body.attrs['HP'], boss.body.died = 0, stamp
        started = asyncio.Event()

        async def stall(*args, **kwargs):
            started.set()
            await asyncio.Future()

        with patch.object(self.rooms, '_grant_with_mail', stall):
            task = asyncio.create_task(self.rooms._settle_boss_death(inst, boss))
            try:
                await asyncio.wait_for(started.wait(), 3)
                saved = await self.rows('SELECT character_id, awards FROM kill_reward_pending')
                self.assertEqual({owner for owner, _ in saved}, {p.session.char.id for p in players})
                for _, raw in saved:
                    drop = json.loads(raw)
                    self.assertEqual(drop['period'], dungeon.weekly_reset_ts(stamp))
                    self.assertEqual(drop['stamp'], stamp)
                    self.assertTrue(drop['reward']['stuffs'])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        # Lose all room state without the normal shutdown handoff.
        self.rooms.instances.clear()
        self.rooms.by_team.clear()
        await self.reopen_db()
        for p in players:
            p = await self.relogin(p)
            p.session.conn.send = AsyncMock()

            def exhaust(state):
                for _ in range(inst.reward_limit):
                    self.assertTrue(self.rooms.consume_boss(state, scene, number, week))

            await self.edit(p, exhaust)
            async with p.lock:
                await kill_rewards.recover_locked(self.world, p)
                await kill_rewards.recover_locked(self.world, p)
            entry = self.read(p, 'drop_ascrip_data')
            self.assertEqual(dungeon.boss_reward_count(entry, counter, 1, stamp), 1)
            self.assertEqual(dungeon.boss_reward_count(entry, counter, 1, week), inst.reward_limit)
            self.assertEqual(entry['num_map'][-counter], week)
            self.assertEqual(entry['refresh_ts'], week)
        self.assertFalse(await self.rows('SELECT * FROM kill_reward_pending'))
        self.assertEqual(len(await self.rows('SELECT eid FROM character_emails')), len(players))

    async def test_live_retry_uses_same_drop_and_period_and_deletes_queue_in_commit(self):
        players = await self.roster()
        inst = self.instance(players, 2040)
        p = players[0]
        p.session.conn.send = AsyncMock()
        number = inst.boss_numbers[0]
        stamp = dungeon.weekly_reset_ts(self.world.now) - 1
        week = stamp + 1
        reward = self.rooms._reward_payload(inst.boss_rewards_ind[0], p.actor.body.level)
        args = inst, rooms.pid(p), number, reward, f'drop_{number}', 0
        with patch.object(dungeon, 'time', Mock(time=lambda: stamp)), patch.object(
                self.rooms, '_online_player', return_value=None):
            await self.rooms._pay_member(*args)
        await self.edit(p, lambda data: self.rooms.consume_boss(data, inst.spaceno, number, week))
        self.assertEqual(len(await self.rows('SELECT * FROM kill_reward_pending')), 1)
        await self.rooms._pay_member(*args)
        self.assertFalse(await self.rows('SELECT * FROM kill_reward_pending'))
        self.assertFalse(inst.pending_personal)
        counter = self.rooms._counter_key(inst, number)
        entry = self.read(p, 'drop_ascrip_data')
        self.assertEqual(dungeon.boss_reward_count(entry, counter, 1, stamp), 1)
        self.assertEqual(dungeon.boss_reward_count(entry, counter, 1, week), 1)

    async def test_shutdown_exhaustion_reports_only_failed_owner_and_restart_has_last_good_state(self):
        first, other = await self.roster()
        world = self.world
        world.kill_writes, world.reward_tasks = {}, set()
        world.app._stopping = asyncio.Event()
        world.app._stopping.set()
        fail = first.session.char.id
        original = self.db.commit_properties
        error = OSError('write unavailable')
        attempts = []
        before = self.read(first, 'base').get('gold', 0)
        amount = rooms.TW.get('rewards', 83167)['gold'][0]

        async def fault(draft, key, *args, **kwargs):
            if draft.entity_id == fail:
                attempts.append(key)
                raise error
            return await original(draft, key, *args, **kwargs)

        def grant(data):
            data['base']['gold'] = data['base'].get('gold', 0) + amount
            return b'combat'

        with patch.object(self.db, 'commit_properties', fault):
            for p in (first, other):
                async with p.lock:
                    kill_rewards.enqueue(world, p, 'kill:' + p.session.char.id.hex(), grant, None)
            errors = await asyncio.wait_for(kill_rewards.drain(world), 3)
        self.assertEqual(errors, [error])
        self.assertEqual(attempts, ['kill:' + fail.hex()] * 5)
        self.assertEqual(list(world.kill_writes), [fail])
        world.kill_writes.clear()
        await self.reopen_db()
        self.assertEqual(self.read(await self.relogin(first), 'base').get('gold', 0), before)
        self.assertEqual(self.read(await self.relogin(other), 'base')['gold'], before + amount)


class Public(bosses.Case):
    hit = bosses.Public.hit
    restart = bosses.Public.restart

    async def test_world_kill_and_auction_survive_earlier_restart(self):
        p = await self.character()
        now = self.world.now = bosses.at(3, 19, 35)
        await self.manager.start()
        current = self.manager.public
        actor, = current.actors.values()
        await self.hit(p, actor, actor.body.attrs['HP'])
        boss = current.manager
        lots = boss.auction_entries()
        self.assertTrue(lots)
        self.world.now = now - 86400
        earlier = (await self.restart()).manager
        self.assertEqual((earlier.day, earlier.boss_id, earlier.hp), (boss.day, boss.boss_id, 0))
        self.assertFalse(earlier.auction_entries())
        self.world.now = now
        restored = (await self.restart()).manager
        self.assertEqual(restored.auction_entries(), lots)
        self.assertEqual(restored.killed_at, boss.killed_at)

    async def test_bandit_round_survives_earlier_window_and_restart(self):
        p = await self.character(78)
        now = self.world.now = bosses.at(3, 21, 30)
        await self.manager.start()
        current = self.manager.public
        actor = next(iter(current.actors.values()))
        await self.hit(p, actor, 1)
        key = current.bandits.round_id
        for stamp in (now - 86400, now - 60, now):
            self.world.now = stamp
            current = await self.restart()
            self.assertEqual(current.bandits.round_id, key)
            self.assertEqual(current.bandits.bosses[actor.template].hp, actor.body.attrs['HP'])


class Jinling(bosses.Case):
    party = bosses.Jinling.party
    request = bosses.Jinling.request
    enter_party = bosses.Jinling.enter_party
    hit = bosses.Jinling.hit
    monster = bosses.Jinling.monster
    minions = bosses.Jinling.minions

    async def test_first_hit_and_phase_change_never_wait_for_sqlite(self):
        self.world.now = bosses.at(3)
        players = await self.party()
        for player in players:
            player.session.conn.send = AsyncMock()
        p = players[0]
        run = await self.enter_party(players)
        await self.minions(p, run)
        serial = run.jinling.boss
        entered, release = asyncio.Event(), asyncio.Event()
        chat = self.db.chat

        async def blocked(*args):
            entered.set()
            await release.wait()
            return await chat(*args)

        p.session.log = Mock()
        with patch.object(self.db, 'chat', blocked):
            try:
                async with asyncio.timeout(3):
                    for amount in (1, None):
                        async with p.lock:
                            with combat.observe(p.session, 'combat_hit', time.perf_counter()):
                                await self.hit(p, run, serial, amount)
                        await entered.wait()
                        self.assertEqual(p.session.log.call_args.kwargs['db_ms'], 0)
                        self.assertEqual(p.session.log.call_args.kwargs['commit_ms'], 0)
                    self.assertIn(serial, run.jinling.first)
                    self.assertTrue(run.jinling.caches)
            finally:
                release.set()
                await run.jinling.checkpoint
        self.assertFalse(run.jinling.dirty)
