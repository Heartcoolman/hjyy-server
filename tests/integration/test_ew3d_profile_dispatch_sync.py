"""TW 63.1.1.79 server-only draft. Local TCP clients and disposable SQLite only."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_playtest_r2c as gifts
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equipment, stacks
from hjyy.sync.b1_bag_daily import LIMITED
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback
from tests.integration.test_dungeon_coop import IDX_MAP
from tests.integration.test_wave_b3_b4 import FACE
from tests.simulator.client import CHARACTER
from tests.unit.test_playtest_r2c_items_forces_gifts import NOW


class PublicProfile(Loopback):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, id_format='base64')

    async def lookup(self, peer, pid, *, host=0, gear=False):
        reply = 'rpc_helper_from_server'
        IDX_MAP[calculate_rpc_index(reply)] = reply
        name = 'query_player_equips' if gear else 'query_player_info'
        await self.keyword_call(peer, name, pid=pid, callback_id=1, hostnum=host)
        callback, data = await self.read_event(peer, reply)
        self.assertEqual(callback, 1)
        return data

    async def test_rank_first_lookup_equipment_and_cold_offline_snapshot(self):
        a, _ = await self.new_peer(0, level=109)
        with patch.dict(CHARACTER, face_info=FACE, face_info_version=2, face=1, hair=1):
            b, role = await self.new_peer(1, level=109)
        views = [1115, 1116]
        gear = []

        def prepare(state):
            gear.append(equipment.grant(state, self.tw, 103101))
            state['equip_views']['has_views'].update(dict.fromkeys(views, -1))
            state['equip_views']['standing_version'] = 1
            state['base']['exp'] += int(self.tw.get('player_exp_level', 109)['task_aver_exp'])
        await self.edit(role, prepare)
        result = await self.rpc(b, 'rpc_equip_stuff', gear[0], back='rpc_stuff_operation_back')
        self.assertEqual(result, [3, 0, {}])
        event, = await self.rpc(b, 'rpc_dress_equip_view', views, 0, back='equips_do_event')
        self.assertEqual(event['errcode'], 0)
        board, = await self.rpc(a, 'rank_get_ranklist', 'wei_total', 1, back='rank_rpc_get_ranklist')
        row, = (r for r in board['rank'] if r['pid'] == b.raw.entity.id)
        pid, host = row['pid'], row['ud']['hostnum']
        self.assertFalse(self.world.teams.by_member)
        attr = role.actor.properties.snapshot_root('attr', View.OWNER)
        exp = self.base(role)['exp']
        appearance = {k: role.session.char.appearance[k] for k in ('hair', 'face', 'cloth')}
        for online in (1, 0):
            if not online:
                await self.restart()
                a, _ = await self.resume(0)
            panel = (await self.lookup(a, pid, host=host))[pid.decode()]
            self.assertEqual(panel['online'], online)
            self.assertEqual(panel['appearance'], appearance)
            self.assertEqual(panel['base']['face_info'], FACE)
            self.assertEqual(panel['base']['face_info_version'], 2)
            self.assertEqual(panel['base']['exp'], exp)
            self.assertGreater(exp, self.tw.level_start(109))
            self.assertCountEqual(panel['equip_views'], views)
            self.assertEqual(panel['standing_version'], 1)
            self.assertEqual(panel['attach_offset'], {})
            self.assertEqual(panel['attr']['XIUWEI'], row['score'])
            self.assertGreater(panel['attr']['HP'], 0)
            self.assertGreater(panel['attr']['XIUWEI'], 0)
            self.assertEqual(panel['attr'], {k: attr[k] for k in (
                'HP', 'HP_MAX', 'MP', 'MP_MAX', 'GP', 'GP_MAX', 'XIUWEI')})
            self.assertTrue({'position', 'team', 'has_views', 'makeup_plan', 'character',
                             'normal_stuffs_data', 'account_id'}.isdisjoint(panel))
            self.assertTrue({'gold', 'silver', 'diamond', 'server_level'}.isdisjoint(panel['base']))
            if online:
                self.assertEqual((await self.lookup(a, pid))[pid.decode()]['attr'], panel['attr'])
                for realm in (0, host):
                    shown = await self.lookup(a, pid, host=realm, gear=True)
                    self.assertEqual(set(shown), set(gear))
                    self.assertNotIn('BASE_ATTR_RATE', shown[gear[0]])
            else:
                self.assertNotIn('space', panel)
                self.assertFalse(await self.lookup(a, pid, gear=True))
            self.assertEqual(await self.lookup(a, pid, host=host + 1), {})
            self.assertEqual(await self.lookup(a, pid, gear=True, host=host + 1), {})
            self.assertEqual(await self.lookup(a, self.server.codec.wire(new_id())), {})

    async def test_reverse_blacklist_survives_cold_restart_without_owner_login(self):
        with patch.dict(CHARACTER, face_info=FACE, face_info_version=2, face=1, hair=1):
            a, _ = await self.new_peer(0)
            b, _ = await self.new_peer(1)
        aid, bid = a.raw.entity.id, b.raw.entity.id
        event, = await self.rpc(b, 'friend_add_blacklist', aid, self.config.server_id, back='friend_do_event')
        self.assertEqual(event['event'], 10)
        for peer, pid in ((a, bid), (b, aid), (None, bid)):
            if peer is None:
                await self.restart()
                peer, _ = await self.resume(0)
            record = (await self.lookup(peer, pid))[pid.decode()]
            self.assertEqual(record['appearance'], {})
            self.assertTrue({'attr', 'equip_views', 'space', 'team'}.isdisjoint(record))
            self.assertEqual(set(record['base']), {'nickname', 'school', 'body_type', 'level', 'server_hostnum'})
            self.assertEqual(await self.lookup(peer, pid, gear=True), {})


class ItemAndShop(Loopback):
    async def test_title_unlock_once_and_duplicate_preserves_stack_after_restart(self):
        peer, role = await self.new_peer(0)
        number = 3390764
        tid = str(self.tw.get('stuff_items', number)['tittle_id'])
        key = await self.grant(role, number)
        IDX_MAP[calculate_rpc_index('title_do_event')] = 'title_do_event'
        reply = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(reply, [stacks.USE, stacks.OK, {'No': number}])
        event, = await peer.wait_rpc('title_do_event')
        self.assertEqual(event, dict(event=1, errcode=0, data=dict(tid=tid.encode())))
        self.assertEqual(self.item_count(role, number), 0)
        self.assertIn(tid, self.snapshot(role)['title']['title'])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertIn(tid, peer.props['title']['title'])
        key = await self.grant(role, number)
        reply = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(reply, [stacks.USE, stacks.BAD_ITEM, {'No': number}])
        self.assertEqual(self.item_count(role, number), 1)
        self.assertFalse(peer.seen('title_do_event'))

    async def test_gift_transient_realm_level_and_durable_claim(self):
        conf = self.tw.get('small_gift_conf', 1)
        peer, role = await self.new_peer(0, level=conf['open_level'])

        async def claim(expected):
            name = 'rpc_small_gift_get_free_gift'
            handler = self.routes.by_name[name].handler
            with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: NOW)):
                reply, = await self.rpc(peer, name, back='small_gift_do_event')
            self.assertEqual(reply['errcode'], expected)
            self.assertEqual(reply['event'], gifts.SMALL_GIFT_EVENT.encode())

        await claim(gifts.ERR_SMALL_GIFT_SERVER_LEVEL_LIMIT)
        self.assertEqual(self.item_count(role, conf['free_reward']), 0)
        self.assertFalse(self.snapshot(role)['activity_info']['small_gift'])
        # Only this temporary actor can reach the TW threshold beyond the realm cap.
        await self.edit(role, lambda d: d['base'].update(server_level=conf['lv_server1']))
        self.assertNotIn('server_level', self.snapshot(role)['base'])
        await claim(0)
        await claim(gifts.ERR_SMALL_GIFT_TODAY_RECEIVED)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn('server_level', self.base(role))
        await claim(gifts.ERR_SMALL_GIFT_SERVER_LEVEL_LIMIT)
        await self.edit(role, lambda d: d['base'].update(server_level=conf['lv_server1']))
        await claim(gifts.ERR_SMALL_GIFT_TODAY_RECEIVED)
        self.assertEqual(self.item_count(role, conf['free_reward']), 1)
        self.assertEqual(self.snapshot(role)['activity_info']['small_gift'][gifts.SMALL_GIFT_POOL_ID],
                         {'free_gift_ts': NOW})

    async def test_limited_shop_only_advertises_redeemable_offers(self):
        peer, role = await self.new_peer(0, level=109)
        await self.rpc(peer, 'rpc_tlshop_open', '20004', back='rpc_tlshop_refresh')
        window = self.snapshot(role)[LIMITED]
        keys = window['item_sort_list']
        self.assertEqual(len(keys), self.tw.get('tlshop_settings', 1)['recommend_sum'])
        self.assertTrue({'20001', '20004'}.isdisjoint(window))
        self.assertEqual(set(keys), {k for k in window if k.isdecimal()})
        self.assertEqual(set(peer.props[LIMITED]['item_sort_list']), {k.encode() for k in keys})
        cost = sum(window[k]['price'] for k in keys)
        await self.edit(role, lambda d: d['base'].update(diamond=cost, free_diamond=0))
        method = 'rpc_tlshop_buy'
        self.assertNotEqual((await self.rpc(peer, method, '20004', 1, back=method))[0], 0)
        self.assertEqual(self.base(role)['diamond'], cost)
        for key in keys:
            self.assertEqual(await self.rpc(peer, method, key, 1, back=method), [0, [key.encode(), 1]])
            self.assertEqual(self.item_count(role, window[key]['No']), 1)
        self.assertEqual(self.base(role)['diamond'], 0)
        await self.restart()
        peer, role = await self.resume(0)
        saved = self.snapshot(role)[LIMITED]
        self.assertEqual(saved['ts_end'], window['ts_end'])
        self.assertTrue({'20001', '20004'}.isdisjoint(saved))
        self.assertTrue(all(saved[key]['count'] == 1 for key in keys))
