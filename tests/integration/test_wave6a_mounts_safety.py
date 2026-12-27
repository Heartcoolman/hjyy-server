"""TW 63.1.1.79 server-only draft. Real loopback frames, disposable SQLite only."""
from dataclasses import replace

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class MountSafety(Loopback):
    async def start(self):
        # Permitted home, so the forbidden-scene logout rule cannot mask a bad save.
        self.config = replace(self.config, spaceno=2001)
        return await super().start()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_notice_pop'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def event(self, viewer, owner, event, payload):
        args = await viewer.wait_rpc('sync_by_id', lambda a: a[:2] == [owner.raw.entity.id, event])
        self.assertEqual(args[2], [payload])

    async def ride(self, owner, no, slot=1):
        await owner.call('rpc_dress_mount_by_No', no, slot)
        await owner.call('rpc_mount_ride')
        await self.event(owner, owner, 41, {'e_c': 0, 'model_id': self.tw.get('ride_data', no)['model']})
        self.assertTrue(owner.props['mount']['is_riding'])
        self.assertEqual(owner.props['mount']['used_mount'], str(no).encode())

    async def test_all_seven_mode_five_rows_and_missing_models_for_both_viewers(self):
        owner, role = await self.new_peer(0, school=4, level=129)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        public = other.nearby[role.actor.guid]
        blocked = (166, 149, 135, 143, 85, 111, 116, 147, 23, 145, 155)
        await self.edit(role, lambda s: s['mounts_data']['has_mounts'].update(dict.fromkeys(blocked, -1)))
        for no in blocked:
            with self.subTest(no=no):
                for pos in self.tw.get('ride_data', no).get('riding_type', (1,)):
                    notice = await self.rpc(owner, 'rpc_dress_mount_by_No', no, pos, back='rpc_notice_pop')
                    self.assertEqual(notice[0], 152216)
                await owner.call('rpc_mount_ride')
                await self.event(owner, owner, 41, {'e_c': 34001})
                self.assertIn('資源', (await owner.wait_rpc('rpc_notice_pop'))[1][0].decode())
                self.assertFalse(owner.props['mount']['is_riding'])
                self.assertFalse(owner.props['mounts_data']['dress_mounts'])
        for no, mode in ((89, 5), (99, 5), (94, 7)):
            item = self.tw.get('ride_data', no)['stuff_no']
            key = await self.grant(role, item)
            self.assertEqual((await self.rpc(owner, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'))[1], 0)
            await self.ride(owner, no)
            await self.event(other, owner, 41, {'e_c': 0, 'model_id': self.tw.get('ride_data', no)['model']})
            self.assertEqual(public['mount']['riding_mode'], mode)
            for invalid in (1, 2, 3, 4, 6, 8, 9):
                await owner.call('rpc_change_riding_mode', invalid)
            await self.rpc(owner, 'rpc_dress_mount_by_No', 166, 1, back='rpc_notice_pop')
            self.assertEqual(owner.props['mount']['riding_mode'], mode)
            self.assertEqual(owner.props['mounts_data']['dress_mount'], no)
            await owner.call('rpc_mount_down', '')
            for viewer in (owner, other):
                await self.event(viewer, owner, 43, {})
                self.assertFalse(any(args[1] in (41, 44) for args in viewer.seen('sync_by_id')))
        self.assertFalse(public['mount']['is_riding'])

    async def test_water_only_land_notice_and_water_dismount_on_restart(self):
        owner, role = await self.new_peer(0)
        await self.edit(role, lambda s: s['mounts_data']['has_mounts'].update({82: -1}))
        await owner.call('rpc_mount_ride')
        await self.event(owner, owner, 41, {'e_c': 34001})
        self.assertIn('陸地', (await owner.wait_rpc('rpc_notice_pop'))[1][0].decode())
        self.assertEqual(self.server.gaps.counts['mount', 'rpc_mount_ride', 'no_compatible_mount'], 1)
        await owner.call('rpc_jump_chg_water', 2, role.actor.body.spaceno)
        await owner.wait_for(lambda: owner.props['jump']['InDeepWater'])
        await self.ride(owner, 82, 2)
        await self.restart()
        owner, _ = await self.resume(0)
        self.assertFalse(owner.props['mount']['is_riding'])
        self.assertEqual(owner.props['mounts_data']['dress_mounts'], {2: 82})

    async def test_shared_seat_prevents_conflicting_rides_and_is_not_restored(self):
        owner, role = await self.new_peer(0)
        passenger, guest = await self.new_peer(1)
        for player in (role, guest):
            await self.edit(player, lambda s: s['mounts_data']['has_mounts'].update({39: -1, 99: -1}))
        await passenger.wait_for(lambda: role.actor.guid in passenger.nearby)
        await owner.wait_for(lambda: guest.actor.guid in owner.nearby)
        await passenger.call('rpc_dress_mount_by_No', 99, 1)
        await self.ride(owner, 39)
        invite = await self.rpc(owner, 'rpc_couple_ride_invite_other', passenger.raw.entity.id,
                                back='rpc_couple_ride_invite_back')
        self.assertEqual(invite, [{'e_c': 0}])
        accept = await self.rpc(passenger, 'rpc_couple_ride_reply_invitation', owner.raw.entity.id, 1,
                                back='rpc_couple_ride_reply_back')
        self.assertEqual(accept, [{'e_c': 0}])
        self.assertEqual(passenger.props['mount']['couple_riding_mount'], 10058)
        await passenger.call('rpc_mount_ride')
        await self.event(passenger, passenger, 41, {'e_c': 34010})
        await owner.call('rpc_change_riding_mode', 2)
        notice = await self.rpc(owner, 'rpc_dress_mount_by_No', 99, 1, back='rpc_notice_pop')
        self.assertIn('共騎', notice[1][0].decode())
        self.assertEqual(owner.props['mount']['riding_mode'], 1)
        self.assertEqual(owner.props['mounts_data']['dress_mount'], 39)
        await self.restart()
        owner, _ = await self.resume(0)
        passenger, _ = await self.resume(1)
        self.assertTrue(owner.props['mount']['is_riding'])
        self.assertFalse(passenger.props['mount']['is_riding'])
        for peer in (owner, passenger):
            self.assertFalse(any(key.startswith('couple_riding_') for key in peer.props['mount']))

    async def test_old_166_checkpoint_repaired_before_creation_then_safe_ride_reconnects(self):
        owner, role = await self.new_peer(0, school=4, level=129)
        props = role.actor.properties
        normal = props.snapshot_root('attr', View.OWNER)['SPD_RIDE_FAST']
        await self.restart()

        def old_checkpoint(s):
            s['mounts_data'].update(has_mounts={166: -1, 39: -1, 82: -1, 99: -1},
                                    dress_mounts={1: 166, 2: 82}, dress_mount=166)
            s['mount'].update(is_riding=True, used_mount='166', riding_mode=5)
            s['attr']['SPD_RIDE_FAST'] = normal * (1 + self.tw.get('riding_mode_data', 5)['speedup'])
            return b'legacy'

        with Checkpoints(self.config.database) as db:
            saved = db.load(props.entity_id, props.guid, props.schema, props.version, {})
            db.delivered(db.execute(props.entity_id, saved, 'legacy_mount', old_checkpoint))
        owner, role = await self.resume(0)
        self.assertFalse(owner.props['mount']['is_riding'])
        self.assertFalse(owner.props['mount']['used_mount'])
        self.assertEqual(owner.props['mount']['riding_mode'], 0)
        self.assertEqual(owner.props['attr']['SPD_RIDE_FAST'], normal)
        self.assertEqual(owner.props['mounts_data']['dress_mount'], -1)
        self.assertEqual(owner.props['mounts_data']['dress_mounts'], {2: 82})
        self.assertEqual(owner.props['mounts_data']['has_mounts'][166], -1)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        self.assertFalse(other.nearby[role.actor.guid]['mount']['is_riding'])
        for no, mode in ((39, 2), (99, 5)):
            await self.ride(owner, no)
            if mode == 2:
                await owner.call('rpc_change_riding_mode', mode)
                await self.event(owner, owner, 44, {'new_mode': mode})
            owner, role = await self.reconnect(owner, role)
            await other.wait_for(lambda: role.actor.guid in other.nearby)
            for state in (owner.props, other.nearby[role.actor.guid]):
                self.assertTrue(state['mount']['is_riding'])
                self.assertEqual(state['mount']['riding_mode'], mode)
                self.assertEqual(state['mounts_data']['dress_mounts'], {1: no, 2: 82})
            self.assertFalse(any(a[1] == 41 for a in owner.seen('sync_by_id')))
            await owner.call('rpc_mount_down', '')
            await self.event(owner, owner, 43, {})

    async def test_missing_animation_does_not_consume_a_real_unlock_item(self):
        owner, role = await self.new_peer(0)
        number = self.tw.get('ride_data', 85)['stuff_no']
        key = await self.grant(role, number)
        reply = await self.rpc(owner, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertNotEqual(reply[1], 0)
        self.assertEqual(self.item_count(role, number), 1)
        self.assertNotIn(85, owner.props['mounts_data']['has_mounts'])
