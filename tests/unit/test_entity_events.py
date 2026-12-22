import unittest

from generated import common_pb2 as pb
from hjyy.entities.base import Entity
from hjyy.services.sync_events import SyncStream
from hjyy.services.tw_contracts import sync_event
from tests.simulator.protocol import read_prop


class SyncStreamTests(unittest.TestCase):
    def test_rpc_sync_uses_monster_receiver_and_preserves_positional_data(self):
        stream = SyncStream()
        stream.emit('Monster', sync_event('Die'), {'die_idle': 1}, True, True)
        self.assertEqual(list(stream.since(0, own=True)), [])
        event, = stream.since(0, own=False)
        monster = Entity('Monster', b'monster', 2)
        method, payload = event.frame(Entity('Avatar', b'viewer', 1), monster)
        msg = pb.AreaMessage.FromString(payload)
        self.assertEqual((method, msg.id, msg.guid, msg.method.md5), (11, b'monster', 2, b'rpc_sync'))
        self.assertEqual(read_prop(msg.param), [10, {'die_idle': 1}])
        with self.assertRaises(ValueError):
            stream.emit('Monster', sync_event('RideDown'), {}, True, True)

    def test_lost_predecessors_cannot_be_replayed_as_a_complete_sequence(self):
        stream = SyncStream()
        for _ in range(stream.events.maxlen + 1):
            stream.emit('Avatar', sync_event('RideDown'), {}, True, True)
        with self.assertRaises(ConnectionError):
            stream.since(0, own=False)
        self.assertEqual(list(stream.since(stream.cursor, own=False)), [])
        self.assertEqual(len(list(stream.since(stream.discarded, own=True))), stream.events.maxlen)
