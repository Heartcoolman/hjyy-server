"""TW 63.1.1.79 server-only draft. Loopback frames and per-test SQLite checkpoints."""
from copy import deepcopy

from hjyy.entities.avatar_members.imp_outfits import permanent_mount
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b3_collect_look, outfits, stacks
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class ResourceSafety(Loopback):
    async def refused(self, peer, role, number):
        key = await self.grant(role, number)
        before = self.snapshot(role)
        result = await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='rpc_stuff_operation_back')
        self.assertEqual(result, [stacks.USE, stacks.BAD_ITEM, {'No': number}])
        after = self.snapshot(role)
        for field in (NORMAL_BAG, 'equip_views', 'mounts_data', 'mount', 'yayun_achieve'):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(after[NORMAL_BAG][key]['No'], number)

    async def test_models_shaders_effects_and_themes_never_spend_or_publish(self):
        peer, role = await self.new_peer(0, school=1, level=129)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        coop.IDX_MAP[calculate_rpc_index('equips_do_event')] = 'equips_do_event'
        pairs = {10047: 215078, 4462: 2234800, 1952: 202820, 1643: 215050, 10027: 215055, 1742: 202727}
        for no, item in pairs.items():
            with self.subTest(no=no):
                self.assertEqual(self.tw.get('stuff_items', item)['meshes'], no)
                await self.refused(peer, role, item)
        self.assertFalse(peer.take('equips_do_event'))

        # A real legacy entitlement still cannot authorize a render. The
        # second piece of suit 648 is unsafe even though 1558 is safe.
        owned = dict.fromkeys((*pairs, 1558, 1559), -1)
        await self.edit(role, lambda s: s['equip_views']['has_views'].update(owned))
        for no in pairs:
            await peer.call('rpc_dress_equip_view', [no], 0)
        await peer.call('rpc_dress_equip_view', [1558, 1952], 0)
        result = await self.rpc(peer, 'rpc_dress_view_suit', 648, back='rpc_notice_pop')
        self.assertEqual(result, [b3_collect_look.INVALID, []])
        self.assertFalse(peer.take('equips_do_event'))
        self.assertEqual(self.server.gaps.counts['outfit', 'rpc_dress_equip_view', 'unsafe_resource'],
                         len(pairs) + 1)
        self.assertEqual(self.snapshot(role)['equip_views']['has_views'], owned)
        self.assertFalse(peer.props['equip_views']['dress_views'])
        self.assertFalse(other.nearby[role.actor.guid]['equip_views']['dress_views'])
        await peer.call('rpc_dress_equip_view', [1558], 0)
        await self.read_event(peer, 'equips_do_event')
        await other.wait_for(lambda: other.nearby[role.actor.guid]['equip_views']['dress_views'] == {'6': 1558})
        self.assertEqual(peer.props['equip_views']['dress_views'], {'6': 1558})

    async def test_all_unrideable_1611_items_and_both_saddles_remain_after_restart(self):
        peer, role = await self.new_peer(0, level=129)
        numbers = [n for n, row in self.tw.rows['stuff_items'].items()
                   if permanent_mount(self.tw, row) is not None]
        self.assertEqual(len(numbers), 28)
        for saddle in (14, 17):
            number, = self.tw.get('saddle_stuffs', saddle)['stuff_nos']
            numbers.append(number)
        for number in numbers:
            with self.subTest(number=number):
                await self.refused(peer, role, number)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(peer.props['mounts_data']['has_mounts'])
        self.assertFalse(peer.props['mounts_data'].get('has_saddles'))
        for number in numbers:
            self.assertEqual(self.item_count(role, number), 1)

    async def test_checkpoint_callback_detaches_only_unsafe_slots_before_rejoin(self):
        _, role = await self.new_peer(0, school=1, level=129)
        props = role.actor.properties
        await self.restart()
        owned = dict.fromkeys((10004, 10047, 4462, 1952), -1)

        def legacy(state):
            state['equip_views'].update(has_views=deepcopy(owned), dress_views={
                n: dict(index=self.tw.get('equip_views', n)['view_type']) for n in owned})
            return b'legacy'

        def repair(state):
            changed = outfits.repair_unsafe_outfits(state, self.tw)
            self.world.outfits.restore_live(state, 0)
            return changed

        # Run the callback explicitly on the disposable store. runtime.py
        # is wired separately by the integrating branch.
        with Checkpoints(self.config.database) as db:
            args = props.entity_id, props.guid, props.schema, props.version, {}
            saved = db.load(*args)
            db.delivered(db.execute(props.entity_id, saved, 'legacy_outfit', legacy))
            first = db.load(*args, post_restore=repair)
            second = db.load(*args, post_restore=repair)
            self.assertEqual(first.revision, saved.revision + 1)
            self.assertEqual(second.revision, first.revision)
            self.assertEqual(second.snapshot(View.STORE)['equip_views']['has_views'], owned)
        peer, role = await self.resume(0)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        self.assertEqual(peer.props['equip_views']['has_views'], {str(n): -1 for n in owned})
        for viewer in (peer.props, other.nearby[role.actor.guid]):
            equip = viewer['equip_views']
            self.assertEqual(equip['dress_views'], {'19': 10004})
            self.assertTrue({'10047', '4462', '1952'}.isdisjoint(equip))
