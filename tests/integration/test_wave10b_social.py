"""TW 63.1.1.79 server-only draft. Two local TCP clients and temporary SQLite."""
from dataclasses import replace
from math import ceil
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import guild, guild_members, p11_spar as spar, xingdang_specials as chef
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_wave3b_pvp
from tests.integration.lv129_support import Loopback
from tests.integration.test_wave_b3_b4 import FACE
from tests.simulator.client import CHARACTER
from tests.unit.test_wave3d1_tables import process


class Social(Loopback):
    make_team = coop.DungeonCoop.make_team
    swing = test_wave3b_pvp.Battles.swing
    exchange = test_wave3b_pvp.Battles.exchange

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, id_format='base64')

    def watch(self, *names):
        coop.IDX_MAP.update({calculate_rpc_index(n): n for n in names})

    async def lookup(self, client, ids, *, batch=False, host=None):
        self.watch('rpc_helper_from_server')
        name = 'query_players_info' if batch else 'query_player_info'
        keys = dict(pids=ids) if batch else dict(pid=ids[0])
        await self.keyword_call(client, name, callback_id=1,
                                hostnum=self.config.server_id if host is None else host, **keys)
        callback, records = await client.wait_rpc('rpc_helper_from_server')
        self.assertEqual(callback, 1)
        return records

    async def test_both_team_showrooms_and_privacy_after_kick_and_restart(self):
        with patch.dict(CHARACTER, face_info=FACE, face_info_version=2, face=1, hair=1):
            (a, left, _), [(b, right)] = await self.make_team(0, (1,), level=129)
        start = self.tw.level_start(129)
        self.assertEqual((start, self.tw.get('player_exp_level', 129)['need_exp']),
                         (131980000, 5290000))
        views = [1115, 1116]  # equip_views view_type 6 and 7
        earned = int(self.tw.get('player_exp_level', 129)['task_aver_exp'])
        for role in (left, right):
            await self.edit(role, lambda d: d['base'].update(exp=start + earned))
        await self.edit(left, lambda d: d['equip_views']['has_views'].update(dict.fromkeys(views, -1)))
        event, = await self.rpc(a, 'rpc_dress_equip_view', views, 0, back='equips_do_event')
        self.assertEqual(event['errcode'], 0)
        for client, other in ((a, right), (b, left)):
            wire = other.session.entity.wire_id
            panel = (await self.lookup(client, [wire]))[wire.decode()]
            self.assertEqual(panel['base']['face_info'], FACE)
            self.assertEqual(panel['base']['face_info_version'], 2)
            self.assertEqual(panel['appearance'], {k: other.session.char.appearance[k]
                                                   for k in ('hair', 'face', 'cloth')})
            self.assertEqual(panel['base']['exp'], self.base(other)['exp'])
            self.assertGreater(panel['base']['exp'] - start, 0)
            owner = other.actor.properties.snapshot_root('attr', View.OWNER)
            self.assertEqual(set(panel['attr']), {'HP', 'HP_MAX', 'MP', 'MP_MAX', 'GP', 'GP_MAX', 'XIUWEI'})
            for key, value in panel['attr'].items():
                self.assertEqual(value, owner[key])
                self.assertGreater(value, 0)
            self.assertNotIn('silver', panel['base'])
            self.assertNotIn('makeup_plan', panel['appearance'])
            self.assertNotIn('has_views', panel)
            if other is left:
                self.assertCountEqual(panel['equip_views'], views)
            public = (await self.lookup(client, [wire], batch=True))[wire.decode()]
            self.assertNotIn('face_info', public['base'])
            self.assertNotIn('attr', public)
        await a.call('team_kick', b.raw.entity.id)
        await b.wait_rpc('team_event', lambda d: d[0] == 11)
        for phase in range(2):
            if phase:
                await self.restart()
                a, left = await self.resume(0)
                b, right = await self.resume(1)
                self.assertEqual(self.base(left)['face_info'], FACE)
                self.assertGreater(self.base(right)['exp'], start)
            wire = a.raw.entity.id
            public = (await self.lookup(b, [wire]))[wire.decode()]
            self.assertEqual(public['appearance'], {k: left.session.char.appearance[k]
                                                    for k in ('hair', 'face', 'cloth')})
            self.assertEqual(public['base']['face_info'], FACE)
            self.assertEqual(public['base']['face_info_version'], 2)
            self.assertEqual(public['base']['exp'], start + earned)
            self.assertCountEqual(public['equip_views'], views)
            owner = left.actor.properties.snapshot_root('attr', View.OWNER)
            for key in ('HP', 'HP_MAX', 'XIUWEI'):
                self.assertEqual(public['attr'][key], owner[key])
                self.assertGreater(public['attr'][key], 0)
            self.assertTrue({'team', 'position', 'has_views', 'makeup_plan'}.isdisjoint(public))
            self.assertTrue({'silver', 'gold', 'diamond'}.isdisjoint(public['base']))

    async def test_jinling_ring_target_menu_accept_fight_and_restart(self):
        a, left = await self.new_peer(0, level=19)
        b, right = await self.new_peer(1, level=19)
        self.watch('arena_do_event', 'chaqi_do_event', 'rpc_notice_pop')
        scene = 7
        polygon = self.tw.get('leitai', scene)['area_list']
        center = tuple(sum(axis) / len(axis) for axis in zip(*polygon))
        self.assertEqual(spar.locate(self.tw, scene, center).region, 18)
        safe = next(r['center'] for r in self.tw.rows['safe_area'].values() if r['space_no'] == scene)
        aid, bid = a.raw.entity.id, b.raw.entity.id
        for peer, role in ((a, left), (b, right)):
            # Route standalone safe_area deltas to Peer.props along with the combat updates.
            peer.raw.filter_notices = False
            await self.arrive(peer, role, scene, safe)
        await a.wait_for(lambda: right.actor.guid in a.nearby)
        await b.wait_for(lambda: left.actor.guid in b.nearby)
        await a.call('qiecuo_invite', bid)
        denied, = await a.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 26)
        self.assertEqual(denied['errcode'], 11)
        self.assertFalse(self.world.p11_team.spar.offers)
        await a.call('chaqi_invite', bid, a.raw.space_id, scene, list(safe))
        await a.wait_rpc('rpc_notice_pop', lambda d: d[0] == 152216)
        self.assertFalse(a.seen('chaqi_do_event'))
        self.assertFalse(self.world.p11_team.spar.offers)
        await self.move_to(left, center)
        await a.wait_for(lambda: right.actor.guid not in a.nearby)
        hidden = (await self.lookup(a, [bid], host=0))[bid.decode()]
        self.assertNotIn('space', hidden)
        await self.move_to(right, center)
        await a.wait_for(lambda: right.actor.guid in a.nearby)
        await b.wait_for(lambda: left.actor.guid in b.nearby)
        await a.call('combat_change_target', bid)
        await a.wait_for(lambda: left.combat.target == bid)
        # skill_locking_target_info, CommonPopPlayerInfo, then arena_qiecuo.
        for host in (0, self.config.server_id, 0):
            profile = (await self.lookup(a, [bid], host=host))[bid.decode()]
            self.assertEqual(profile['base']['nickname'], b.props['base']['nickname'])
            self.assertEqual(profile['online'], 1)
            self.assertEqual(profile['space'], {'space_no': scene})
            self.assertEqual(profile['attr']['XIUWEI'], b.props['attr']['XIUWEI'])
            self.assertGreater(profile['attr']['HP'], 0)
            self.assertNotIn('position', profile)
        await a.call('qiecuo_invite', profile['id'])
        invite, = await b.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 27)
        self.assertEqual(invite['data'], dict(tid_type=b'person', nickname=a.props['base']['nickname']))
        await b.call('qiecuo_reply', True)
        for peer, role, own in ((a, left, aid), (b, right, bid)):
            await peer.wait_for(lambda: peer.props['qiecuo']['is_in_qiecuo'])
            self.assertEqual(peer.props['qiecuo']['battle_ids'], {own.decode(): 1})
            self.assertTrue(peer.props['arena']['is_in_battle'])
            self.assertTrue(peer.props['safe_area']['in_safe_area'])
            self.assertTrue(self.world.p11_team.spar.protected(role))
        await self.exchange(a, left, b, right)
        while spar.battle_for(self.world, left):
            before = b.props['attr']['HP']
            await self.swing(a, left, right)
            await b.wait_for(lambda: not spar.battle_for(self.world, left) or b.props['attr']['HP'] < before)
        for peer in (a, b):
            result, = await peer.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 29)
            self.assertEqual([result['data'][k][0]['pid'] for k in ('win', 'lose')], [aid, bid])
            await peer.wait_for(lambda: not peer.props['arena']['is_in_battle'])
            self.assertFalse(peer.props['qiecuo']['battle_ids'])
        await self.restart()
        for idx in (0, 1):
            peer, _ = await self.resume(idx)
            self.assertFalse(peer.props['qiecuo']['is_in_qiecuo'])
            self.assertFalse(peer.props['arena']['is_in_battle'])
            self.assertEqual(peer.props['attr']['HP'], peer.props['attr']['HP_MAX'])

    async def guild_call(self, peer, action, **kwargs):
        name = 'rpc_guild_' + action
        back = name + '_back'
        self.watch(back)
        await self.keyword_call(peer, name, **kwargs)
        code, route, info = await peer.wait_rpc(back)
        self.assertEqual((code, route), (guild.OK, back.encode()))
        return info

    async def test_pending_applicants_cache_reject_accept_and_cold_restart(self):
        a, leader = await self.new_peer(0)
        b, _ = await self.new_peer(1)
        c, _ = await self.new_peer(2)
        gid = await self.found_guild([leader], funds=0, force=guild.force_ids(self.tw)[0])
        wire = self.server.codec.wire(gid)
        bid, cid = b.raw.entity.id, c.raw.entity.id
        for peer in (b, c):
            await self.guild_call(peer, 'join', guild_id_list=[wire])
        await self.restart()
        a, _ = await self.resume(0)
        b, _ = await self.resume(1)

        async def applicants(viewer):
            # guild_consts:298,355. Reason 2 refreshes player_req_info.
            info = await self.guild_call(viewer, 'pull_stub_data', pull_pinfo=False, reason=2,
                                         bank_type_list=[])
            self.assertEqual(info['__para__']['reason'], 2)
            self.assertFalse(info['__cc_guild__']['auto_accept_flag'])
            return info['__cc_guild__']['player_req_info']

        pending = await applicants(a)
        self.assertEqual(set(pending), {bid.decode(), cid.decode()})
        cached = await self.lookup(a, list(pending), batch=True)
        self.assertEqual(cached[cid.decode()]['online'], 0)
        for key, row in pending.items():
            self.assertEqual(cached[key]['id'], key.encode())
            self.assertEqual(cached[key]['base']['nickname'], row['nickname'])
            self.assertGreater(cached[key]['base']['level'], 0)
            self.assertNotIn('attr', cached[key])
            self.assertNotIn('face_info', cached[key]['base'])
        await self.guild_call(a, 'reply_request', pid=cid, op=guild_members.NO)
        remaining = await applicants(a)
        self.assertEqual(set(remaining), {bid.decode()})
        panel = (await self.lookup(a, list(remaining)))[bid.decode()]
        self.assertEqual(panel['base']['nickname'], b.props['base']['nickname'])
        await self.guild_call(a, 'reply_request', pid=panel['id'], op=guild_members.YES)
        await b.wait_for(lambda: b.props['guild']['gid'] == wire)
        self.assertFalse(await applicants(a))
        # GuildApplicantPanel:260 uses a batch rejection for the clear button.
        c, _ = await self.resume(2)
        await self.guild_call(c, 'join', guild_id_list=[wire])
        self.assertFalse(await applicants(b))
        pending = await applicants(a)
        self.assertEqual(set(pending), {cid.decode()})
        cleared = await self.guild_call(a, 'reply_request_all_no', pid_list=list(pending))
        self.assertEqual(cleared['e_c_dict'], {cid.decode(): guild.OK})
        self.assertFalse(await applicants(a))
        await self.restart()
        for idx in (0, 1, 2):
            peer, _ = await self.resume(idx)
            self.assertEqual(bool(peer.props['guild']['gid']), idx != 2)
            self.assertFalse(peer.props['guild']['req_info'])

    async def test_forces_branch_counts_include_offline_and_exclude_invalid(self):
        a, first = await self.new_peer(0)
        _, second = await self.new_peer(1)
        name = 'get_forces_event_diff_end'
        self.assertEqual(await self.rpc(a, name, back=name), [{}])
        event = self.tw.get('forces_all_events', 7)
        branch = event['post_event_2_branch_player']
        for role in (first, second):
            await self.edit(role, lambda d: d['forces']['forces_event_diff_end'].update({event['id']: branch}))
        self.assertEqual(await self.rpc(a, name, back=name), [{event['id']: {branch: 2}}])
        await self.restart()
        a, first = await self.resume(0)
        self.assertEqual(await self.rpc(a, name, back=name), [{event['id']: {branch: 2}}])
        await self.edit(first, lambda d: d['forces']['forces_event_diff_end'].update(
            {event['id']: event['branch_num'] + 1}))
        self.assertEqual(await self.rpc(a, name, back=name), [{event['id']: {branch: 1}}])

    async def test_tomato_icon_pid_order_stale_quote_and_cold_restart(self):
        cook, seller = await self.new_peer(0)
        customer, buyer = await self.new_peer(1)
        await self.rpc(cook, 'new_identity_confirm_identity', 1, 0, back='new_identity_do_event')
        dish = 3158242
        goods = self.tw.get('chef_commerce_shop_goods', dish)
        price = goods['price']
        self.assertEqual(price, 140)
        config = self.tw.get('chef_commerce_shop_setting', 1)
        fee = min(ceil(price * config['on_sale_fee']), config['on_sale_fee_max'])
        await self.edit(seller, lambda d: d['base'].update(gold=fee))
        await self.edit(buyer, lambda d: d['base'].update(silver=price))
        await self.grant(seller, 3158910)
        cooked, = await self.rpc(cook, 'rpc_elite_chef_cook', process(), back='rpc_elite_chef_cook_back')
        back = 'rpc_elite_chef_shop_do_event'
        listing, = await self.rpc(cook, 'rpc_elite_chef_shop_sell', cooked['data']['stuff_id'],
                                  price, [], back=back)
        self.assertEqual(listing['e_c'], 0)
        rec, = await self.rpc(customer, 'rpc_elite_chef_shop_get_recommend', back=back)
        (pid, stall), = rec['data'].items()
        self.assertEqual(pid, cook.raw.entity.id.decode())
        self.assertEqual(stall['no_to_price'], {dish: [price, price]})
        detail, = await self.rpc(customer, 'rpc_elite_chef_shop_get_item_by_pid', pid, back=back)
        self.assertEqual((detail['event'], detail['e_c']), (7, 0))
        sale, = detail['data'].values()
        self.assertEqual(sale, dict(No=dish, sid=listing['data']['sid'], price=price))
        order = (pid, sale['sid'], sale['price'], sale['No'])
        initial = self.base(seller)['silver']
        for result in (chef.OK, chef.ERR_NOT_ITEM):
            purchase, = await self.rpc(customer, 'rpc_elite_chef_shop_buy', *order, back=back)
            self.assertEqual(purchase, dict(event=3, e_c=result, data={'sid': sale['sid']}))
        await self.restart()
        _, seller = await self.resume(0)
        customer, buyer = await self.resume(1)
        self.assertEqual(self.base(seller)['silver'], initial + price - ceil(price * goods['fee']))
        self.assertEqual(self.base(buyer)['silver'], 0)
        self.assertEqual(self.item_count(buyer, dish), 1)
        self.assertFalse(self.snapshot(seller)[chef.SHOP])
        rec, = await self.rpc(customer, 'rpc_elite_chef_shop_get_recommend', back=back)
        self.assertEqual(rec['data'], {})
