"""TW 63.1.1.79, isolated SQLite checkpoints and loopback login. server-only draft."""
import asyncio
from dataclasses import replace
import json
import sqlite3
from unittest.mock import patch

from hjyy.app import Server
from hjyy.services import kill_rewards
from hjyy.sync.schema import View
from tests.e2e import test_wave_p4
from tests.simulator.client import SimulatedClient
from tests.unit import test_p5_combat as combat


class PendingShares(combat.Arena):
    request = test_wave_p4.WaveP4.request

    async def arrange(self):
        other = await self.login(self.app.config.users[1])
        await self.visit(other)
        mob = await self.spawn(combat.WEATHER_GOLD)
        for fighter in (self.a, other):
            fighter.actor.body.position = mob.body.position
        await self.kill(other, mob, damage=1)
        self.assertGreater(mob.body.hate[other.actor.guid], 0)
        return other, mob

    async def pending(self, other):
        return await self.app.db.chat(kill_rewards._pending, other.session.char.id)

    async def test_disconnect_after_commit_then_login_without_any_in_memory_plan(self):
        other, mob = await self.arrange()
        entity = other.session.char.id
        initial = self.money(other)[0]
        deliver = kill_rewards.deliver

        async def disconnect(world, killer, plan):
            # Exactly the gap between the kill checkpoint and the live worker.
            self.assertEqual(len(await self.pending(other)), 1)
            other.session.state = 'CLOSED'
            await world.leave(other.session)
            self.app.space.occupants.pop(entity)
            await deliver(world, killer, plan)

        with patch.object(kill_rewards, 'deliver', disconnect):
            await self.kill(self.a, mob)
        (operation, _, payload), = await self.pending(other)
        self.assertEqual(operation, mob.entity.wire_id.hex())
        amount = json.loads(payload)[0]['drop']['gold']
        low, high = self.world.tw.get('rewards', 90020)['gold']
        self.assertTrue(low <= amount <= high)
        self.assertEqual(self.money(other)[0], initial)

        # A fresh server, world, DB connection, entity GUID and TCP client.
        # Opening the same database also re-runs the idempotent migration.
        with patch.object(kill_rewards, 'roll', side_effect=AssertionError('reroll')) as roll:
            async with Server(self.app.config) as self.server:
                for _ in range(2):
                    async with SimulatedClient(self.server.port, self.server.public_key,
                                               self.server.config.id_format) as client:
                        role, = await client.login(self.app.config.users[1])
                        await client.enter(role['id'])
                        player = self.server.world.players[client.entity.guid]
                        async with asyncio.timeout(5):
                            while await self.pending(other):
                                await asyncio.sleep(.01)
                            async with player.lock:
                                self.assertEqual(self.money(player)[0], initial + amount)
                                self.assertEqual(self.state(player)[kill_rewards.ROOT]['num_map'][
                                    kill_rewards.COUNTERS + 90020], 1)
                        await self.request(client)
                        self.assertEqual(client.properties['base']['gold'], initial + amount)
                    async with asyncio.timeout(5):
                        while self.server.snapshot()['sessions']:
                            await asyncio.sleep(.01)
            roll.assert_not_called()
        receipts = await self.app.db.chat(lambda db: db.execute(
            'SELECT delivered FROM sync_results WHERE entity=? AND operation=?',
            (entity, 'kill_share:' + operation)).fetchall())
        self.assertEqual([row[0] for row in receipts], [1])

    async def test_failed_kill_rolls_back_queued_share_and_retry_uses_identical_roll(self):
        other, mob = await self.arrange()
        before = self.money(self.a), self.money(other)
        commit = kill_rewards.Plan.commit
        captured = []

        def abort(plan, db, entity, saved):
            commit(plan, db, entity, saved)
            captured.extend(kill_rewards._pending(db, other.session.char.id))
            raise OSError('after enqueue')

        with patch.object(kill_rewards.Plan, 'commit', abort), self.assertRaisesRegex(OSError, 'enqueue'):
            await self.kill(self.a, mob)
        self.assertEqual(len(captured), 1)
        self.assertEqual(await self.pending(other), [])
        self.assertEqual((self.money(self.a), self.money(other)), before)
        self.assertIsNone(mob.body.died)
        await self.kill(self.a, mob)
        amount = json.loads(captured[0][2])[0]['drop']['gold']
        self.assertEqual(self.money(other)[0], before[1][0] + amount)
        self.assertEqual(await self.pending(other), [])

    async def test_unscheduled_share_and_failed_credit_are_retryable(self):
        other, mob = await self.arrange()
        initial = self.money(other)
        with (patch.object(kill_rewards, 'deliver', side_effect=ConnectionResetError),
              self.assertRaises(ConnectionResetError)):
            await self.kill(self.a, mob)
        (original,) = await self.pending(other)
        await self.app.db.chat(lambda db: db.executescript("""
            CREATE TRIGGER refuse_credit AFTER DELETE ON kill_reward_pending
            BEGIN SELECT RAISE(ABORT,'injected claim failure'); END;
        """))
        async with other.lock:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected claim'):
                await kill_rewards.recover_locked(self.world, other)
        self.assertEqual(self.money(other), initial)
        self.assertEqual(await self.pending(other), [original])
        await self.app.db.chat(lambda db: db.executescript('DROP TRIGGER refuse_credit;'))
        await asyncio.gather(*(kill_rewards._share(self.world, other) for _ in range(2)))
        self.assertEqual(self.money(other)[0], initial[0] + json.loads(original[2])[0]['drop']['gold'])
        self.assertEqual(await self.pending(other), [])

    async def test_disabling_draft_does_not_disable_archived_drops(self):
        self.app.config = replace(self.app.config, draft_kill_rewards=False)
        initial = self.money(self.a)
        soldier = await self.spawn(combat.SOLDIER)
        await self.kill(self.a, soldier)
        self.assertIsNotNone(soldier.body.died)
        self.assertEqual(self.money(self.a), initial)
        await self.kill(self.a, await self.spawn(combat.WEATHER_GOLD))
        self.assertGreater(self.money(self.a)[0], initial[0])
