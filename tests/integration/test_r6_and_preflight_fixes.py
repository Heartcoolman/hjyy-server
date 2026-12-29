"""TW R6. Local Game/Gate TCP, independent Protobuf reader and disposable SQLite."""
import unittest
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import beginner_treasury, chapter, equipment, item_routing, jinling_trial
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.integration.preflight_realm import SAMPLE, project, realm
from tests.integration.r6_panels import PanelChecks
from tests.integration.r6_routing import RoutingChecks


def sample_unlocks(tw):
    paths = beginner_treasury.chains(tw)
    return tuple(n for key in (18, 19, 40) for n in paths[key])


class R6(PanelChecks, RoutingChecks, Loopback):
    async def test_guided_history_mixed_inventory_and_stock_restart(self):
        peer, player = await self.new_peer(0, level=129, school=1)
        # Locked sample rows from test_r4_item_routing plus the TW 3154 tab.
        stacks = (3118001, 3140001, 3130001, 390001, 3112001, 3129001, 301186, 3191001, 392001,
                  321043, 303001, 301705, 400211, 301401, 384001, 3171046, 3147001,
                  3113001, 341077, 3158900, 375001, 3167001, 3168001, 3154004, 3190998)
        expected = {item_routing.destination(self.tw, n): n for n in stacks}
        self.assertEqual(set(expected), set(item_routing.GRANT_BAGS))
        self.assertEqual(len(expected), len(stacks))

        def stage(data):
            jinling_trial.initialize(data, self.tw)
            data[chapter.FINISHED].update(dict.fromkeys(sample_unlocks(self.tw), True))
            item_routing.grant_stacks(data, self.tw, [(n, 1) for n in stacks], bind=0)
            equipment.grant(data, self.tw, 101107)

        await self.edit(player, stage)
        before = player.actor.properties.snapshot(View.STORE)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(await self.rpc(peer, 'rpc_trader_stock_pull_info',
                                        back='stock_trade_do_event'), [2, 0, {}])
        owner, observer = peer.props, project(player, True)
        self.assertEqual(owner[chapter.FINISHED], before[chapter.FINISHED])
        self.assertTrue(set(sample_unlocks(self.tw)) <= owner[chapter.FINISHED].keys())
        self.assertEqual(owner[chapter.TASKS]['current_task_id'][1].decode(),
                         before[chapter.TASKS]['current_task_id'])
        self.assertFalse(observer.keys() & (expected.keys() | {'secret_book', 'renwuzhi_draw_card',
                                                                'jingmai_data', 'guild', 'valentine'}))
        for root, number in expected.items():
            with self.subTest(root=root):
                self.assertTrue(any(isinstance(row, dict) and row.get('No') == number and row['wc'] == 1
                                    for row in owner[root].values()))
        self.assertEqual(set(project(player, False)['equip_stuffs_data']), set(owner['equip_stuffs_data']))

    async def test_existing_empty_opening_map_and_malformed_load_hint(self):
        peer, player = await self.new_peer(0, level=129, school=4)
        await self.edit(player, lambda s: s.update(gameplay_opening={}))
        await self.restart()
        peer, player = await self.resume(0)
        await peer.call('loading_completed', [])
        for invalid in ('²', '9' * 5000):
            event, = await self.rpc(peer, 'show_achievement', {invalid: 1}, back='achievement_do_event')
            self.assertNotEqual(event['errcode'], 0)
        await peer.call('rpc_gameplay_open_one', 106)
        await self.rpc(peer, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')
        self.assertEqual(peer.props['gameplay_opening']['has_open'], {106: 1})
        self.assertEqual(self.server.gaps.counts['movement', 'loading_completed', 'invalid_loading_info'], 1)
        self.assertNotIn('gameplay_opening', project(player, True))

    async def test_ride_water_only_then_dress_land_mount_and_unlock_item_ui(self):
        peer, player = await self.new_peer(0, level=129)
        await self.arrive(peer, player, 7)
        for no in (206099, 206043):
            key = await self.grant(player, no)
            result = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
            self.assertEqual(result, [1, 0, {'No': no}])
            stale = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
            self.assertNotEqual(stale[1], 0)
            if no == 206099:
                notice = await self.rpc(peer, 'rpc_mount_ride', back='rpc_notice_pop')
                self.assertEqual(notice[0], 152216)
                self.assertEqual(self.server.gaps.counts['mount', 'rpc_mount_ride', 'no_compatible_mount'], 1)
                self.assertFalse(peer.props['mount']['is_riding'])
        await peer.call('rpc_dress_mount_by_No', self.tw.get('stuff_items', 206043)['horse_change'], 1)
        await peer.call('rpc_mount_ride')
        await peer.wait_for(lambda: peer.props['mount']['is_riding'])
        self.assertEqual(peer.props['mounts_data']['dress_mounts'][1], 39)

    async def test_failed_visibility_batch_cannot_be_prepared_twice(self):
        peer, player = await self.new_peer(0, level=129)
        async with player.lock:
            def change(data):
                data['numerical_plan'][1]['name'] = '副本'
                return b'plan'
            await self.world.change_locked(player, 'before_disconnect', change)
            with patch.object(player.session.conn, 'send_batch', side_effect=ConnectionError) as send:
                for _ in range(2):
                    with self.assertRaises(ConnectionError):
                        await self.world.flush_owner(player)
                self.assertEqual(send.await_count, 1)
                await player.session.conn.close()
        peer, _ = await self.reconnect(peer, player)
        self.assertEqual(peer.props['numerical_plan'][1]['name'], '副本'.encode())

    async def test_manual_dummy_stop_projects_nonzero_seconds_before_event(self):
        peer, player = await self.new_peer(0, level=78, school=1)
        row = next(r for r in self.tw.rows['dummy_npcs'].values() if r['school'] == 1)
        point = self.tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
        await self.arrive(peer, player, row['scene'], point['position'])
        peer.take('on_teleport_in')
        await peer.call('apply_enter_space', row['instance'], b'', {})
        await self.acknowledge_transfer([peer], [player])
        self.assertEqual(await self.rpc(peer, 'rpc_dummy_stat_start', 0, 0,
                                        back='rpc_dummy_stat_start'), [0, 0])
        code, record = await self.rpc(peer, 'rpc_dummy_stat_stop_manual', back='rpc_dummy_stat_end')
        self.assertEqual((code, record['time_limit']), (0, 0))
        self.assertGreater(peer.props['dummy_stat_data']['time_limit'], 0)


@unittest.skipUnless(SAMPLE.is_file(), 'requires the stopped local R6 sample')
class LegacyRole(unittest.IsolatedAsyncioTestCase):
    async def test_core_actions_after_real_checkpoint_restore(self):
        async with realm(SAMPLE) as (server, raw, player):
            peer = coop.Peer(raw, raw.properties)
            replies = {'rpc_get_attr_back', 'stock_trade_do_event', 'rank_rpc_get_max_level',
                       'rpc_cloakroom_event_back',
                       'hongbao_do_event', 'life_attr_fetch_attrs_back'}
            self.enterContext(patch.dict(coop.IDX_MAP, {calculate_rpc_index(n): n for n in replies}))
            try:
                self.assertTrue(set(sample_unlocks(server.world.tw)) <= peer.props[chapter.FINISHED].keys())
                self.assertFalse(set(item_routing.GRANT_BAGS) & project(player, True).keys())
                for name, args, back in (
                    ('rpc_get_attr', ([b'XIUWEI', b'IS_DMG_DC'],), 'rpc_get_attr_back'),
                    ('rank_get_server_max_level', (), 'rank_rpc_get_max_level'),
                    ('hongbao_get_current_visible', (), 'hongbao_do_event'),
                    ('life_attr_fetch_attrs', (), 'life_attr_fetch_attrs_back'),
                    ('rpc_cloakroom_event', (dict(event='cloakroom_get_showrooms', data={}),),
                     'rpc_cloakroom_event_back'),
                    ('rpc_trader_stock_pull_info', (), 'stock_trade_do_event'),
                ):
                    with self.subTest(name=name):
                        await peer.call(name, *args)
                        reply = await peer.wait_rpc(back)
                        if name == 'rpc_cloakroom_event':
                            self.assertEqual(reply, [dict(event=b'cloakroom_get_showrooms', e_c=157271, data={})])
                        else:
                            self.assertTrue(reply)
                self.assertFalse(server._errors)
            finally:
                await peer.close()
