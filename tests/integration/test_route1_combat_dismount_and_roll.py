"""TW 63.1.1.79 server-only draft. Two local TCP clients and a disposable store."""
from dataclasses import replace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, mounts
from hjyy.services.tw_contracts import sync_event
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave6a_mounts_safety as safety
from tests.integration.lv129_support import Loopback


class MountedCast(Loopback):
    ride = safety.MountSafety.ride
    event = safety.MountSafety.event
    stored = live.Realtime.stored
    pause_ticks = live.Realtime.pause_ticks
    cast = live.Realtime.cast

    async def start(self):
        self.config = replace(self.config, spaceno=2001)
        return await super().start()

    async def exercise(self, skill):
        for name in ('sync_by_id', 'rpc_client_jump_on_syn_info'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        owner, player = await self.new_peer(0, school=4, level=89)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: player.actor.guid in other.nearby)
        observer = other.nearby[player.actor.guid]
        foot = owner.props['move_data']['speed']
        ride_stat = owner.props['attr']['SPD_RIDE_FAST']
        await self.edit(player, lambda s: s['mounts_data']['has_mounts'].update({3: -1}))
        await self.ride(owner, 3)
        await self.event(other, owner, sync_event('Ride'),
                         {'e_c': 0, 'model_id': self.tw.get('ride_data', 3)['model']})
        self.assertGreater(observer['attr']['SPD_RIDE_FAST'], ride_stat)
        self.assertGreater(owner.props['move_data']['speed'], foot)
        await self.pause_ticks(player)
        before = await self.stored(player)
        self.assertTrue(before['mount']['is_riding'])
        db = self.server.db
        with (patch.object(db, 'commit_properties', wraps=db.commit_properties) as write,
              patch.object(db, 'delivered', wraps=db.delivered) as delivered,
              patch.object(mounts, '_refresh_mount', side_effect=AssertionError('economic edit'))):
            await self.cast(owner, player, skill)
            for viewer, state in ((owner, owner.props), (other, observer)):
                await self.event(viewer, owner, sync_event('RideDown'), {})
                self.assertFalse(state['mount']['is_riding'])
                self.assertFalse(state['mount'].get('is_flying'))
                self.assertFalse(state['mount']['used_mount'])
                self.assertEqual(state['mount']['riding_mode'], 0)
                self.assertEqual(state['attr']['SPD_RIDE_FAST'], ride_stat)
            self.assertEqual(owner.props['move_data']['speed'], foot)
            roll = player.travel.unpaid_roll(player, time.monotonic())
            if roll is not None:
                jp = owner.props['jump']['JP']
                await self.rpc(owner, actions.ROLL_COST, back='rpc_client_jump_on_syn_info')
                self.assertTrue(roll.paid)
                paid = owner.props['jump']['JP']
                self.assertLess(paid, jp)
                await owner.call(actions.ROLL_COST)
                await owner.call('time_sync', 1)
                await owner.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == 1)
                self.assertEqual(self.snapshot(player)['jump']['JP'], paid)
            self.assertEqual(write.call_count, 0)
            self.assertEqual(delivered.call_count, 0)
        self.assertIsNotNone(player.actor.properties.dirty_since)
        self.assertEqual(await self.stored(player), before)
        async with player.lock:
            await player.combat.save_dirty(self.world, player)
        stored = await self.stored(player)
        self.assertFalse(stored['mount']['is_riding'])
        self.assertFalse(stored['mount']['used_mount'])
        self.assertEqual(stored['mounts_data']['has_mounts'], before['mounts_data']['has_mounts'])
        self.assertIsNone(player.actor.properties.dirty_since)

    async def test_mounted_roll_and_duplicate_stamina_notice(self):
        await self.exercise(400)

    async def test_mounted_attack(self):
        await self.exercise(401)
