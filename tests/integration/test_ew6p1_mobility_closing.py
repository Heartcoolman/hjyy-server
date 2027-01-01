"""TW 63.1.1.79, server-only draft. Local TCP, disposable characters and SQLite.

Pure P1076–1356. All pose XYZ and receive intervals come from the Android
copy. STOP payloads weren't recorded. Both are reconstructed from P1328.
"""
import math
from unittest.mock import patch

from tests.integration import test_ew6d2_mobility_state_machine as prior
from tests.integration.lv129_support import Loopback

# Milliseconds since P1076, event, value. Includes the preceding local chain.
CAMP = (
    (0.000, 'pose', (349.5458679199219, 70.08303833007812, 398.0610656738281)),
    (79.967, 'start_local_move', None),
    (81.466, 'skill_begin', 601),
    (482.114, 'skill_begin', 602),
    (1124.334, 'skill_begin', 603),
    (2007.390, 'skill_begin', 601),
    (2406.990, 'skill_begin', 602),
    (3011.107, 'skill_begin', 603),
    (3937.525, 'skill_begin', 601),
    (4341.547, 'skill_begin', 602),
    (4982.454, 'skill_begin', 603),
    (6785.114, 'skill_begin', 601),
    (7186.249, 'skill_begin', 602),
    (7789.168, 'skill_begin', 603),
    (8591.361, 'skill_begin', 601),
    (8995.465, 'skill_begin', 602),
    (9600.198, 'skill_begin', 603),
    (10326.013, 'skill_begin', 601),
    (10728.005, 'skill_begin', 602),
    (11369.212, 'skill_begin', 603),
    (12133.970, 'skill_begin', 601),
    (12332.131, 'rpc_combat_skill_end', None),
    (12335.194, 'skill_begin', 607),
    (12340.291, 'combat_magic_field', 605001),
    (14466.176, 'rpc_combat_skill_end', None),
    (14467.358, 'skill_begin', 601),
    (14867.664, 'skill_begin', 602),
    (15473.024, 'skill_begin', 603),
    (16277.853, 'skill_begin', 601),
    (16678.698, 'skill_begin', 602),
    (17281.999, 'skill_begin', 603),
    (18928.643, 'skill_begin', 601),
    (19332.390, 'skill_begin', 602),
    (19975.390, 'skill_begin', 603),
    (20738.863, 'skill_begin', 601),
    (21142.016, 'skill_begin', 602),
    (21781.478, 'skill_begin', 603),
    (22547.321, 'skill_begin', 601),
    (22949.312, 'skill_begin', 602),
    (23589.433, 'skill_begin', 603),
    (24353.612, 'skill_begin', 601),
    (24760.701, 'skill_begin', 602),
    (25360.033, 'skill_begin', 603),
    (27693.124, 'rpc_combat_skill_end', None),
    (27697.841, 'stop_local_move', None),
    (27697.971, 'start_local_move', None),
    (27698.116, 'stop_local_move', None),
    (27699.925, 'pose', (344.80853271484375, 72.01438903808594, 398.5820007324219)),
    (27732.575, 'pose', (344.80853271484375, 72.01438903808594, 398.5820007324219)),
    (27811.551, 'pose', (344.6956481933594, 72.01438903808594, 398.8598937988281)),
    (27930.403, 'pose', (344.37091064453125, 71.68177032470703, 399.6992492675781)),
    (28158.083, 'pose', (344.0461730957031, 71.80860900878906, 400.5386047363281)),
    (28169.018, 'pose', (343.721435546875, 71.89925384521484, 401.3779602050781)),
    (28288.125, 'pose', (343.3966979980469, 72.01322937011719, 402.2173156738281)),
    (28408.189, 'pose', (343.07196044921875, 72.14340209960938, 403.0566711425781)),
    (28530.641, 'pose', (342.7472229003906, 72.31269073486328, 403.8960266113281)),
    (28653.776, 'pose', (342.4224853515625, 72.54590606689453, 404.7353820800781)),
    (28777.668, 'pose', (342.0977478027344, 72.78107452392578, 405.5747375488281)),
    (28895.843, 'pose', (341.77301025390625, 73.02938079833984, 406.4140930175781)),
    (29019.035, 'pose', (341.4482727050781, 73.27711486816406, 407.2534484863281)),
    (29141.436, 'pose', (341.12353515625, 73.50375366210938, 408.0928039550781)),
    (29263.524, 'pose', (340.7987976074219, 73.68013763427734, 408.9321594238281)),
    (29384.505, 'pose', (340.47406005859375, 73.93523406982422, 409.7715759277344)),
    (29505.449, 'pose', (340.1537170410156, 74.16167449951172, 410.6124572753906)),
)


class Camp(Loopback):
    clock = prior.Wire.clock
    at = prior.Wire.at
    pose = prior.Wire.pose
    barrier = prior.Wire.barrier
    cast = prior.Wire.cast
    records = prior.Wire.records
    pause_ticks = prior.Wire.pause_ticks
    gameplay_time = prior.Wire.gameplay_time

    async def test_terminal_handoff_consumes_one_stride_and_emits_field_without_commit(self):
        self.clock()
        self.gameplay_time()
        self.peer, self.role = await self.new_peer(0, school=6)
        peer, role = self.peer, self.role
        await self.arrive(peer, role, 74)
        await self.pause_ticks(role)
        # The recorded run after the cast covers 0.9 m per 120 ms.
        await self.peer.call('rpc_run_set_mode', 1)
        await self.peer.wait_for(lambda: self.peer.props['move_data']['run_mode'] == 1)
        await self.move_to(role, CAMP[0][2])
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        yaw = -1.5538246631622314
        endpoint = next(v for ms, name, v in CAMP if ms and name == 'pose')
        base = self.ms + 1000
        queue = None
        for ms, name, value in CAMP:
            self.at(base+ms)
            if name == 'pose':
                await self.pose(value, yaw)
                self.assertLess(math.dist(role.actor.body.position, value), .0001, ms)
                self.assertIsNone(role.travel.queued)
            elif name == 'skill_begin':
                await self.cast(peer, role, value)
                if value in (603, 607):
                    await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[role.combat.cast.main])
                    await self.barrier()
                if value == 607:
                    queue = role.travel.queued
                    self.assertIsNotNone(queue)
                    grant = queue.distance, queue.deadline
                if queue:
                    self.assertIs(role.travel.queued, queue)
                    self.assertEqual((queue.distance, queue.deadline), grant)
            elif name == 'combat_magic_field':
                with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
                    await peer.call(name, [b'', value, 1, b'', b'', b'', b'', b'', b'', b'',
                                           b'create_1', yaw, list(role.actor.body.position), 607, b''])
                    await self.barrier()
                self.assertEqual(role.combat.fields[-1].row['no'], value)
            elif name == 'rpc_combat_skill_end':
                # End payloads absent: P1192 switches out of a pending
                # normal combo into the observed non-combo successor.
                no = role.combat.cast.row['id']
                await peer.call(name, [no, 607 if no == 601 else 0, role.combat.last_tid+1])
                await self.barrier()
            elif name == 'start_local_move':
                await self.keyword_call(peer, name, space_id=peer.raw.space_id)
                await self.barrier()
            else:
                self.assertEqual(name, 'stop_local_move')
                await self.keyword_call(peer, name, pos=list(endpoint), b=True)
                await self.barrier()
                self.assertIs(role.travel.queued, queue)
                self.assertEqual((queue.distance, queue.deadline), grant)
                self.assertLess(math.dist(role.actor.body.position, CAMP[0][2]), .0001)
        self.assertTrue(queue.handoff)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        costs = [r['commit_ms'] for r in self.records('protocol') if r['event'] == 'combat_timing']
        self.assertTrue(costs)
        self.assertEqual(set(costs), {0})
