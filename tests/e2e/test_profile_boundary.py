"""A Python client using the local Android profile never receives Python-only fixtures."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.console import Console
from tests.simulator.protocol import read_area_fields
from .test_android_local import android_identity
from .world_case import WorldCase


class ProfileBoundary(WorldCase):
    async def test_mobile_world_reload_and_updates_need_no_synthetic_catalog(self):
        with patch('hjyy.services.runtime.Wardrobe.load', side_effect=AssertionError):
            await self.start()
            async with self.client() as a:
                await self.mobile(a)
                await self.admin.execute('@reload tables')
                await self.admin.execute('@weapon 1')
                data = await a.expect(10, pb.AoiProp)
                self.assertEqual(read_area_fields(data.props), {'hide_weapon': 1})
            await self.wait_empty()

    async def test_local_balance_fixture_is_opt_in_owner_only_and_never_implicitly_seeded(self):
        await self.start()
        admin = Console(self.world, test_balances=True)
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            guid = a.entity.guid
            with self.assertRaises(ValueError):
                await self.admin.execute('@fixture gold 11', guid=guid)
            for command in ('gold -1', 'silver 100001', 'unknown 1', 'level 2'):
                with self.assertRaises(ValueError):
                    await admin.execute('@fixture ' + command, guid=guid)
            for field in ('gold', 'silver'):
                self.assertNotIn(field, a.properties['base'])
                await admin.execute(f'@fixture {field} 125', guid=guid)
                update = await a.expect(10, pb.AoiProp)
                prop, = update.props
                self.assertEqual([k.svalue for k in prop.path], [b'base'])
                self.assertEqual(read_area_fields(update.props), {field: 125})
                await b.time_sync()
        await self.wait_empty()
        async with self.client() as again, self.client() as observer:
            await self.enter(again)
            await self.enter(observer, 2)
            await self.appears(again, observer)
            base = (await self.appears(observer, again))['base']
            for field in ('gold', 'silver'):
                self.assertEqual(again.properties['base'][field], 125)
                self.assertNotIn(field, base)
        await self.wait_empty()

    async def mobile(self, c, number=2):
        await c.connect()
        await c.check_version()
        rows = await c.authenticate_identity(android_identity(self.config.users[number - 1]))
        pid = rows[0]['id'] if rows else await c.create(f'本机开发{number}')
        await c.enter(pid)
        player = self.world.players[c.entity.guid]
        self.assertFalse(player.session.is_simulator)
        return player

    async def test_mixed_peers_keep_ordinary_visibility_but_hide_unmapped_test_outfits(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            await self.mobile(b)
            await self.appears(a, b)
            await self.appears(b, a)
            for cmd in ('@action roll', '@add 1 1', '@wardrobe grant 91001 2', '@preview wear 92001'):
                with self.assertRaises(ValueError):
                    await self.admin.execute(cmd, guid=b.entity.guid)
            await self.admin.execute('@action roll', guid=a.entity.guid)
            await self.admin.execute('@action cancel', guid=a.entity.guid)
            await self.cue(a, a, 'roll', 'start', 1)
            await self.cue(a, a, 'roll', 'cancel', 2)
            # No action convention is sent to the Android-profile observer.
            await self.admin.execute('@weapon 1', guid=a.entity.guid)
            for client in a, b:
                msg = await client.expect(10, pb.AoiProp)
                self.assertEqual(read_area_fields(msg.props), {'hide_weapon': 1})
            await self.admin.execute('@wardrobe grant 91001 2', guid=a.entity.guid)
            owner = await a.expect(10, pb.AoiProp)
            self.assertIn('wardrobe', read_area_fields(owner.props))
            notice = await b.expect(9, pb.AoiGuid)
            self.assertEqual(list(notice.remove), [a.entity.guid])
            await self.admin.execute('@wardrobe unlock 92001', guid=a.entity.guid)
            await a.expect(10, pb.AoiProp)
            await self.admin.execute('@wardrobe wear 92001', guid=a.entity.guid)
            await a.expect(10, pb.AoiProp)
            await b.call('chat_get_personal_chat_history', a.entity.id, 0)
            await b.call('chat_dec_personal_unread_num', a.entity.id, 1)
            await b.call('chat_send_message', dict(c='world', msg='平安'))
            for client in a, b:
                self.assertEqual((await self.chat(client))['msg'], '平安'.encode())
            self.assertEqual(self.server.counters['unknown_rpc'], 2)
        await self.wait_empty()

    async def test_test_only_inventory_is_not_restored_to_android_login(self):
        await self.start()
        async with self.client() as a:
            await self.enter(a)
            await self.admin.execute('@wardrobe grant 91001 1')
            await a.expect(10, pb.AoiProp)
        await self.wait_empty()
        async with self.client() as b:
            await b.connect()
            await b.check_version()
            rows = await b.authenticate_identity(android_identity(self.config.users[0]))
            await b.call('player_login', rows[0]['id'])
            await self.expect_closed(b)
        await self.wait_empty()
        async with self.client() as again:
            await self.enter(again)
            self.assertEqual(again.properties['normal_stuffs_data'][1]['No'], 91001)
        await self.wait_empty()

    async def test_m0_keeps_inactive_features_in_its_gap_report(self):
        self.config = replace(self.config, framework=False, travel_checks=False, share_avatars=False)
        await self.start()
        async with self.client() as a:
            await a.login()
            await a.enter(await a.create('原型测试'))
            await a.call('rpc_jump_state_change', 305, [], 0.)
            await a.call('chat_send_message', dict(c='world', msg='原型'))
            await a.time_sync()
            self.assertEqual(self.server.counters['unknown_rpc'], 2)
        await self.wait_empty()
