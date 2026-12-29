"""Faults at real TW SQLite/visibility boundaries. server-only draft."""
import asyncio
from dataclasses import replace
import json
import time
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from hjyy.app import Server
from hjyy.gateway.session import Session
from hjyy.services import (auction, b3_collect_look, friends, p10_scene, p11_treasure_guild_war as wars,
                           p12_festival)
from hjyy.services.character import build_character
from hjyy.storage import trade as store
from hjyy.sync.schema import View
from hjyy.sync.store import Conflict, _unpack
from tests.e2e.chapter_case import ChapterCase
from tests.unit import test_p5_combat as combat


class Timers(ChapterCase):
    async def test_first_save_fails_next_save_waits_while_a_due_lot_settles(self):
        app = Server(replace(self.config, save_interval=.02))
        save = app.db.save_positions
        ready = asyncio.Event()
        release, retrying, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = 0

        async def faulty(updates):
            nonlocal calls
            calls += 1
            if calls == 1:
                await ready.wait()
                raise OSError('first save failed')
            retrying.set()
            await release.wait()
            await save(updates)
            if updates:
                saved.set()

        with patch.object(app.db, 'save_positions', faulty):
            async with app:
                try:
                    async with asyncio.timeout(5):
                        aid = await app.db.login(app.config.users[0])
                        char, raw = build_character(dict(nickname='踏青', school=1), app.config,
                                                    models=app.world.tables.schools)
                        await app.db.create(aid, app.config.server_id, char, raw)
                        marker = next(iter(app.world.tables.rows['markers'].values()))
                        char.position, char.yaw = marker['position'], marker['yaw']
                        app.space.occupants[char.id] = char
                        ready.set()
                        await retrying.wait()
                        self.assertEqual(app.timers['save_positions']['last_error'], 'OSError')
                        self.assertIsNone(app.timers['save_positions']['last_success'])
                        tw = app.world.tw
                        item = tw.get('auction_sale_items', 3150026)
                        currency, price = item['starting_price']
                        start = auction.clock() - 2 * 86400
                        key = uuid4().hex[:24]
                        lot = dict(lot_id=key, seller=char.id, seller_name=char.nickname,
                                   stuff_no=item['item'], serial_id=item['id'], class_id=item['class'],
                                   cnt=1, flag=auction.flag_of(start), start_time=start,
                                   end_time=auction.end_time(tw, start), extend_total=0, start_price=price,
                                   money_type=currency, price=price, bidder=None, bidder_name='',
                                   paid='[]', status=store.OPEN)
                        await app.db.chat(store.immediate, store.add_lot, lot)
                        while (await app.db.chat(store.lot, key))['status'] != store.UNSOLD:
                            await asyncio.sleep(.01)
                        self.assertEqual(calls, 2)
                        self.assertIsNone(app.timers['save_positions']['last_success'])
                finally:
                    ready.set()
                    release.set()
                async with asyncio.timeout(5):
                    await saved.wait()
                stored, = await app.db.characters(aid, app.config.server_id)
                self.assertEqual((stored.position, stored.yaw), (char.position, char.yaw))
                for name in ('save_positions', 'auction'):
                    self.assertIsNotNone(app.timers[name]['last_success'])
                    self.assertEqual(app.timers[name]['failures'], 0)
                self.assertIsNotNone(app.timers['save_positions']['last_failure'])
                app.space.occupants.clear()

    async def test_failed_then_blocked_festival_does_not_delay_wars(self):
        release, blocked = asyncio.Event(), asyncio.Event()
        count = 0

        async def festival(engine):
            nonlocal count
            count += 1
            if count == 1:
                raise RuntimeError('festival refresh failed')
            blocked.set()
            await release.wait()

        with (patch.object(p12_festival.FestivalEngine, 'tick', festival),
              patch.object(wars, 'tick', wraps=wars.tick) as war):
            async with Server(self.config) as app:
                async with asyncio.timeout(5):
                    await blocked.wait()
                    first = war.await_count
                    self.assertGreaterEqual(first, 1)
                    while war.await_count < first + 2:
                        await asyncio.sleep(.01)
                    self.assertEqual(count, 2)
                    self.assertEqual(app.timers['festivals']['last_error'], 'RuntimeError')
                    self.assertIsNone(app.timers['festivals']['last_success'])
                    self.assertIsNotNone(app.timers['wars']['last_success'])
                    release.set()
                    while not app.timers['festivals']['last_success']:
                        await asyncio.sleep(.01)


class CommitAndLogout(combat.Arena):
    async def test_friend_failure_still_settles_logout_and_saves_the_home_pose(self):
        # The arena player is visiting Jiangnan. Keep the original ship pose.
        player, app = self.a, self.app
        self.assertIsNot(player.actor.body, player.session.char)
        app.logs = Mock()
        session = Session(app, AsyncMock())
        session.char, session.entity, session.state = player.session.char, player.session.entity, 'IN_GAME'
        player.session = player.view.session = session
        point = next(iter(self.world.tables.rows['markers'].values()))
        char = session.char
        char.position, char.yaw = point['position'], point['yaw']
        save = app.db.save_positions

        async def reserved(updates):
            self.assertIs(app.space.occupants[char.id], char)
            await save(updates)

        with (patch.object(friends, 'offline', side_effect=OSError('offline notice')),
              patch.object(self.world, '_logout_locked', wraps=self.world._logout_locked) as settle,
              patch.object(app.db, 'save_positions', reserved)):
            with self.assertRaisesRegex(OSError, 'offline notice'):
                await session.cleanup()
        settle.assert_awaited_once()
        session.conn.close.assert_awaited_once()
        self.assertNotIn(char.id, app.space.occupants)
        self.assertNotIn(player.actor.guid, self.world.players)
        aid = await app.db.login(char.nickname)
        stored, = await app.db.characters(aid, app.config.server_id)
        self.assertEqual((stored.spaceno, stored.position, stored.yaw), (74, char.position, char.yaw))

    def gift(self, target):
        # tianjige_scenery_clue[2] permits giving, including the gift_cd check.
        stamp = int(time.time())
        source, dest, ledger = {'clues': {2: stamp}}, {}, {}
        b3_collect_look.clue_gift(self.world.tw, source, dest, ledger, 'tianjige_send_clue', 2, stamp)
        return [(self.a, {'tianjimilu': source, b3_collect_look.LOCAL: ledger}),
                (target, {'tianjimilu': dest})]

    async def assert_checkpoint(self, player):
        props = player.actor.properties
        revision, document = await self.app.db.chat(lambda db: db.execute(
            'SELECT revision,document FROM sync_state WHERE entity=?', (props.entity_id,)).fetchone())
        self.assertEqual(props.revision, revision)
        self.assertEqual(props.snapshot(View.STORE), _unpack(json.loads(document)))

    async def test_repeated_cancellation_at_db_return_publishes_both_under_lock(self):
        peer = await self.login('二')
        db_returned, resume = asyncio.Event(), asyncio.Event()
        commit = self.app.db.commit_properties

        async def pause_after_commit(*args, **kwargs):
            receipt = await commit(*args, **kwargs)
            db_returned.set()
            await resume.wait()
            return receipt

        async def gift():
            async with self.a.lock, peer.lock:
                await p10_scene.commit(self.world, self.gift(peer))

        with patch.object(self.app.db, 'commit_properties', pause_after_commit):
            task = asyncio.create_task(gift())
            async with asyncio.timeout(5):
                await db_returned.wait()
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertTrue(self.a.lock.locked() and peer.lock.locked())
                resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        for player in (self.a, peer):
            await self.assert_checkpoint(player)
            self.assertIn(2, self.state(player)['tianjimilu']['clues'])
        await self.edit(peer, lambda data: data['fall'].update(forbid_disabled=True))
        await self.assert_checkpoint(peer)

    async def test_db_raises_cancelled_after_durable_publication(self):
        peer = await self.login('二')
        commit = self.app.db.commit_properties

        async def interrupt(*args, **kwargs):
            await commit(*args, **kwargs)
            raise asyncio.CancelledError

        async with self.a.lock, peer.lock:
            with patch.object(self.app.db, 'commit_properties', interrupt):
                with self.assertRaises(asyncio.CancelledError):
                    await p10_scene.commit(self.world, self.gift(peer))
            await self.assert_checkpoint(peer)
            self.assertIn(2, self.state(peer)['tianjimilu']['clues'])

    async def test_publish_failure_invalidates_only_the_affected_session(self):
        peer, third = await self.login('二'), await self.login('三')
        writes = self.gift(peer) + [(third, dict(fall=dict(forbid_disabled=True)))]
        async with self.a.lock, peer.lock, third.lock:
            with patch.object(peer.actor.properties, 'publish', side_effect=ValueError('failed publish')):
                with self.assertRaisesRegex(ValueError, 'failed publish'):
                    await p10_scene.commit(self.world, writes)
            peer.session.conn.abort.assert_called_once()
            self.assertFalse(p10_scene.active(self.world, peer))
            with self.assertRaisesRegex(ValueError, 'Expired'):
                await self.world.change_locked(peer, 'stale', lambda state: b'stale')
            await self.assert_checkpoint(third)
            await self.assert_checkpoint(self.a)

    async def test_primary_publish_failure_still_updates_the_other_committed_participant(self):
        peer = await self.login('二')
        async with self.a.lock, peer.lock:
            with patch.object(self.a.actor.properties, 'publish', side_effect=ValueError('primary')):
                with self.assertRaisesRegex(ValueError, 'primary'):
                    await p10_scene.commit(self.world, self.gift(peer))
            self.a.session.conn.abort.assert_called_once()
            self.assertFalse(p10_scene.active(self.world, self.a))
            await self.assert_checkpoint(peer)
            self.assertIn(2, self.state(peer)['tianjimilu']['clues'])

    async def test_preexisting_stale_peer_cannot_keep_retrying_the_same_version(self):
        peer = await self.login('二')
        before = self.a.actor.properties.revision
        # Commit a detached revision, deliberately withholding its publication.
        detached = peer.actor.properties.fork()
        await self.app.db.commit_properties(detached, uuid4().hex, lambda state: b'detached')
        async with self.a.lock, peer.lock:
            with self.assertRaises(Conflict):
                await p10_scene.commit(self.world, self.gift(peer))
            self.assertEqual(self.a.actor.properties.revision, before)
            self.assertTrue(p10_scene.active(self.world, self.a))
            self.assertFalse(p10_scene.active(self.world, peer))
            peer.session.conn.abort.assert_called_once()
