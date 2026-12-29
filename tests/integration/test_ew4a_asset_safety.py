"""TW 63.1.1.79, server-only draft. Loopback TCP and per-test SQLite only."""
from hjyy.services import item_routing, replace_effects, stacks
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration.lv129_support import Loopback


class AssetSafety(Loopback):
    async def test_face_share_composite_hair_price_and_numerical_plan_after_restart(self):
        peer, role = await self.new_peer(0, school=1, level=129)
        face = self.tw.get('player_face_data', 1)['base_info_new']
        ok, code, _ = await self.rpc(peer, 'face_info_share', face, back='face_info_share_back')
        self.assertTrue(ok)
        hair = 1558
        prices = self.tw.get('hair_color', hair)['item_id_num_10']
        currency, cost = self.tw.get('numerical_plan_switch', 1)['new_fee']
        self.assertEqual(currency, 3)

        def supply(state):
            state['base']['gold'] = cost
            state['equip_views']['has_views'][hair] = -1
            item_routing.grant_stacks(state, self.tw, prices, bind=1)

        await self.edit(role, supply)
        await self.rpc(peer, 'rpc_dress_equip_view', [hair], 0, back='equips_do_event')
        await peer.call('rpc_hair_dyeing_unlock', hair, 10, True)
        back = 'rpc_numerical_plan_back'
        for rpc in ('numerical_plan_unlock_one', 'numerical_plan_apply_one'):
            self.assertEqual((await self.rpc(peer, rpc, 2, back=back))[1], 0)
        self.assertEqual(self.base(role)['gold'], 0)
        for no, _ in prices:
            self.assertEqual(self.item_count(role, no), 0)
        await self.restart()
        peer, role = await self.resume(0)
        record, = await self.rpc(peer, 'face_info_fetch_data', code, '', back='face_info_fetch_data_back')
        self.assertEqual(record['No_1'], face)
        self.assertEqual(peer.props['equip_views'][str(hair)]['hair_cur_plan'], 10)
        self.assertEqual(peer.props['numerical_plan']['current_plan_no'], 2)
        self.assertEqual(self.base(role)['gold'], 0)
        self.assertNotEqual((await self.rpc(peer, 'numerical_plan_unlock_one', 2, back=back))[1], 0)
        self.assertEqual(self.snapshot(role)['equip_views']['hair_dyeing'][hair]['dyeing_plans'], [10])

    async def test_first_snapshot_and_sqlite_keep_rights_but_discard_unsafe_selections(self):
        peer, role = await self.new_peer(0, school=1, level=129)
        key = await self.grant(role, 206116)
        result = await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='rpc_stuff_operation_back')
        self.assertEqual(result, [stacks.USE, stacks.BAD_ITEM, {'No': 206116}])
        props = role.actor.properties
        args = props.entity_id, props.guid, props.schema, props.version, {}
        await self.restart()

        def legacy(state):
            state['equip_views'].update(has_views={10047: -1}, dress_views={
                10047: dict(index=self.tw.get('equip_views', 10047)['view_type'])})
            state['mounts_data'].update(has_mounts={166: -1}, dress_mount=166, dress_mounts={1: 166})
            state[replace_effects.ROOT].update(equip_no=18, bag={18: dict(ID=18, expire_ts=0)})
            return b'legacy'

        with Checkpoints(self.config.database) as db:
            db.delivered(db.execute(props.entity_id, db.load(*args), 'legacy_assets', legacy))
        peer, role = await self.resume(0)
        self.assertFalse(peer.props['equip_views']['dress_views'])
        self.assertFalse(peer.props['mounts_data']['dress_mounts'])
        self.assertEqual(peer.props[replace_effects.ROOT]['equip_no'], 0)
        self.assertEqual(self.item_count(role, 206116), 1)
        with Checkpoints(self.config.database) as db:
            saved = db.load(*args).snapshot(View.STORE)
        self.assertFalse(saved['equip_views']['dress_views'])
        self.assertEqual(saved['equip_views']['has_views'], {10047: -1})
        self.assertEqual(saved['mounts_data']['dress_mount'], -1)
        self.assertEqual(saved['mounts_data']['has_mounts'], {166: -1})
        self.assertEqual(saved[replace_effects.ROOT]['equip_no'], 0)
        self.assertIn(18, saved[replace_effects.ROOT]['bag'])
