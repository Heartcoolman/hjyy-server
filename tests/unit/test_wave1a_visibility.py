"""TW 63.1.1.79 event routing and one-writer delivery. server-only draft."""
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services.sync_events import Event, SyncStream
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import Actor, Visibility
from hjyy.storage.models import Character
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION, defaults
from hjyy.transport.connection import Connection


class EventWindow(unittest.TestCase):
    def test_mixed_recipients_at_the_edge_of_the_window(self):
        # RideDown allows both audiences. Jump is observer-only even if
        # requested for both. The first discarded event decides who lost it.
        for count in (63, 64, 65):
            for first_own in (True, False):
                with self.subTest(count=count, first_own=first_own):
                    stream = SyncStream()
                    expected = {True: [], False: []}
                    for index in range(count):
                        own = first_own if index % 2 == 0 else not first_own
                        name = 'RideDown' if own else 'Jump'
                        stream.emit('Avatar', sync_event(name), {}, True, not own)
                        expected[own].append(stream.cursor)
                    for own in (True, False):
                        if count == 65 and first_own == own:
                            with self.assertRaises(ConnectionError):
                                stream.since(0, own=own)
                            first = expected[own].pop(0)
                        else:
                            first = 0
                        self.assertEqual([e.serial for e in stream.since(first, own=own)], expected[own])

    def test_own_only_burst_and_real_public_loss(self):
        stream = SyncStream()
        for _ in range(65):
            stream.emit('Avatar', sync_event('RideDown'), {}, True, False)
        self.assertEqual(list(stream.since(0, own=False)), [])
        with self.assertRaises(ConnectionError):
            stream.since(0, own=True)
        stream.emit('Avatar', sync_event('Revive'), {}, True, True)
        public = stream.cursor
        self.assertEqual([event.serial for event in stream.since(0, own=False)], [public])
        for _ in range(64):
            stream.emit('Avatar', sync_event('RideDown'), {}, True, False)
        with self.assertRaises(ConnectionError):
            stream.since(0, own=False)
        self.assertEqual(list(stream.since(public, own=False)), [])


class Batches(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def actor(self, guid):
        scene = self.tw.get('scene_info', 74)
        char = Character(new_id(), '踏青', 1, 1, self.tw.get('school_show', 1)['bodytype'][0], {},
                         74, scene['entrance'], scene['orientation'], 1)
        props = Properties(guid, LIVE, LIVE_VERSION, defaults(char, guid, 1001))
        return Actor(Entity('Avatar', char.id, guid), props, char)

    async def asyncSetUp(self):
        self.me, self.old, self.new = map(self.actor, (1, 2, 3))
        app = SimpleNamespace(config=SimpleNamespace(catalog_items=False, auto_chapter=False),
                              counters=Counter())
        self.session = SimpleNamespace(app=app, session_id='observer', entity=self.me.entity,
                                       conn=SimpleNamespace(send_batch=AsyncMock()), log=Mock())
        props = self.me.properties
        who = props.join(self.session.session_id, 1, self.me.guid)
        props.sent(props.prepare(who))
        self.view = Visibility(self.session, 1, self.me, who)
        self.scene = dict(enter=0, leave=0)  # collocated at the archived entrance
        await self.view.flush({self.old.guid: self.old}, self.scene)
        self.session.conn.send_batch.reset_mock()
        self.me.sync(sync_event('RideDown'), {})
        self.candidates = {self.new.guid: self.new}

    async def check_failed(self):
        self.assertEqual(set(self.view.members), {self.old.guid})
        self.assertEqual(self.view.owner.sync_cursor, 0)
        self.assertFalse(self.new.properties._cursors)
        self.assertIsNone(self.old.properties.prepare(self.view.members[self.old.guid].audience))
        with self.assertRaisesRegex(ConnectionError, 'Previous visibility'):
            await self.view.flush(self.candidates, self.scene)
        with self.assertRaises(ConnectionError):
            await self.view.depart(2)
        self.view.release()
        self.assertFalse(self.old.properties._cursors)

    async def test_event_encoding_failure_does_not_advance_any_member(self):
        with patch.object(Event, 'frame', side_effect=ValueError('invalid event')):
            with self.assertRaisesRegex(ValueError, 'invalid event'):
                await self.view.flush(self.candidates, self.scene)
        self.session.conn.send_batch.assert_not_awaited()
        await self.check_failed()

    async def test_real_transport_size_rejection_abandons_the_batch(self):
        writer = Mock()
        self.session.conn = Connection(None, writer, max_buffer=64)
        with self.assertRaisesRegex(ValueError, 'batch too large'):
            await self.view.flush(self.candidates, self.scene)
        writer.write.assert_not_called()
        await self.check_failed()

    async def test_writer_failure_keeps_old_subscriptions(self):
        self.session.conn.send_batch.side_effect = ConnectionResetError
        with self.assertRaises(ConnectionResetError):
            await self.view.flush(self.candidates, self.scene)
        await self.check_failed()

    async def test_new_events_while_writing_wait_for_the_next_batch(self):
        cutoff = self.me.stream.cursor

        async def during_write(frames):
            self.assertTrue(frames)
            self.assertEqual(set(self.view.members), {self.old.guid})
            self.assertEqual(self.view.owner.sync_cursor, 0)
            self.me.sync(sync_event('RideDown'), {})

        self.session.conn.send_batch.side_effect = during_write
        await self.view.flush(self.candidates, self.scene)
        self.assertEqual(set(self.view.members), {self.new.guid})
        self.assertFalse(self.old.properties._cursors)
        self.assertEqual(self.view.owner.sync_cursor, cutoff)
        self.session.conn.send_batch.side_effect = None
        await self.view.flush(self.candidates, self.scene)
        self.assertEqual(self.view.owner.sync_cursor, self.me.stream.cursor)
        self.assertEqual(len(self.session.conn.send_batch.await_args.args[0]), 1)
        for _ in range(65):
            self.new.sync(sync_event('RideDown'), {}, observers=False)
        await self.view.flush(self.candidates, self.scene)
        self.assertEqual(self.session.conn.send_batch.await_count, 2)
        self.assertEqual(self.view.members[self.new.guid].sync_cursor, self.new.stream.cursor)
