"""R6 catalog probes for the shared loopback suite. No external service."""
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import stacks
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.p10_inventory import STAR_BAG
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop


class RoutingChecks:
    async def test_closed_room_and_board_followup_release(self):
        peer, role = await self.new_peer(0, level=129)
        name = 'rpc_cloakroom_event_back'
        coop.IDX_MAP[calculate_rpc_index(name)] = name
        before = role.actor.properties.revision
        for event in (b'cloakroom_get_showrooms', b'sync_cloakroom_data'):
            self.assertEqual(await self.rpc(peer, 'rpc_cloakroom_event', dict(event=event, data={}),
                                            back=name), [dict(event=event, e_c=157271, data={})])
        self.assertEqual(await self.rpc(peer, 'rpc_cloakroom_event', dict(event=b'cloakroom_create', data={}),
                                        back='rpc_notice_pop'), [168038, []])
        for board in self.tw.get('rank_data', 210)['real_sub_tag']:
            name_bytes = board.encode()
            data, = await self.rpc(peer, 'rank_get_ranklist', name_bytes, 1, back='rank_rpc_get_ranklist')
            self.assertEqual(data, dict(r=0, rank_name=name_bytes, page=1, rank=[], my_rank=-1, my_data={}))
            req = peer.raw.entity.id
            self.assertEqual(await self.rpc(peer, 'rank_get_my_data', name_bytes, req,
                                            back='rank_rpc_get_my_data'),
                             [dict(my_rank=-1, my_data={}), req])
        self.assertFalse(self.server.gaps.counts['xiuwei_rank', 'rank_get_ranklist', 'unknown_board'])
        self.assertFalse(peer.has_rpc(name))
        self.assertEqual(role.actor.properties.revision, before)

    async def test_use_fashion_attachment_stale_duplicate_missing_view_and_mount(self):
        peer, role = await self.new_peer(0, level=129)
        back = 'rpc_stuff_operation_back'

        async def use(key, no, code):
            self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key.encode(), back=back),
                             [stacks.USE, code, {'No': no} if no else {}])

        accessory = 205002
        view = self.tw.get('stuff_items', accessory)['meshes']
        key = await self.grant(role, accessory)
        await use(key, accessory, 0)
        self.assertEqual(peer.props['equip_views']['has_views'][str(view)], -1)
        await use(key, None, stacks.BAD_ID)
        duplicate = await self.grant(role, accessory)
        await use(duplicate, accessory, 112077)
        self.assertIn(duplicate, self.snapshot(role)[NORMAL_BAG])
        missing = 203087
        self.assertNotIn(self.tw.get('stuff_items', missing)['meshes'], self.tw.rows['equip_views'])
        key = await self.grant(role, missing)
        await use(key, missing, stacks.BAD_ITEM)
        self.assertIn(key, self.snapshot(role)[NORMAL_BAG])
        self.assertEqual(self.server.gaps.counts['outfit', 'rpc_use_stuff', 'unknown_view'], 0)
        await use(await self.grant(role, 206102), 206102, 0)
        second = await self.grant(role, 206102)
        await use(second, 206102, 6)
        self.assertIn(second, self.snapshot(role)[NORMAL_BAG])
        self.assertFalse(peer.has_rpc(back))

    async def test_star_materials_are_private_and_survive_restart(self):
        peer, role = await self.new_peer(0, level=129)
        no = self.tw.get('renwuzhi_draw_card', 1)['stuff'][0]
        key = await self.grant(role, no, 11)
        self.assertNotIn(key, self.snapshot(role)[NORMAL_BAG])
        self.assertNotIn(STAR_BAG, role.actor.properties.snapshot(View.OBSERVER))
        await self.restart()
        peer, role = await self.resume(0)
        item = peer.props[STAR_BAG][key]
        self.assertEqual((item['No'], item['wc'], item['index']), (no, 11, 0))
        self.assertEqual(self.snapshot(role)[STAR_BAG][key]['wrap_count'], 11)
