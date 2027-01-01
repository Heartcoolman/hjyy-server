"""TW 63.1.1.79 B1. Disposable SQLite, real 127.0.0.1:0 TCP/Protobuf peers."""
import asyncio
from copy import deepcopy
from uuid import uuid4

from hjyy.entities.avatar_members import imp_p9_zongpai as bqk
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, equipment, p9_zongpai as z, p10_shenbing as artifact, secret_book
from hjyy.services.p12_growth_trade_gaps import plan_cost
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG
from hjyy.sync.p12_growth_trade import XINDE
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.unit import test_p10b_dungeons_129 as raids


class WaveB1(Loopback):
    async def test_enlightenment_refund_routes_with_recycle_and_migration_flags_after_restart(self):
        peer, role = await self.new_peer(0, level=129)
        step = self.tw.get('secret_book_dunwu', '320001_1')
        no = step['miji_id']
        level = self.tw.get('secret_book', no)['enhanced_secret_level'][step['enhanced_level'] - 1]
        await self.grant(role, no)
        reply = 'rpc_secret_book_operation_back'
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_activate', no, back=reply), [1, 30101, {}])
        key, = secret_book._book_items(self.snapshot(role)[secret_book.BOOK_ROOT])

        def prepare(state):
            state[secret_book.BOOK_ROOT][key].update(level=level, enhance_level=level)
            state['base']['gold'] = step['upgrade_money'][1]
            for item, qty in zip(step['upgrade_stuff_no'], step['upgrade_stuff_num'], strict=True):
                self.world.normal_items.grant(state, item, qty)

        await self.edit(role, prepare)
        toggle = 'rpc_auto_recycle_stuff'
        self.assertEqual((await self.rpc(peer, toggle, '2_2_5', True, back=toggle + '_back'))[0], 0)
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_dunwu', key, back=reply), [15, 30101, {}])
        self.assertFalse(list(item_entries(self.snapshot(role)[secret_book.BAG])))
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_dunwu_revert', key, back=reply), [18, 30101, {}])
        saved = self.snapshot(role)
        pearl = 320999
        refunds = dict(zip(step['upgrade_stuff_no'], step['return_number'], strict=True))
        self.assertEqual([v['No'] for _, v in item_entries(saved[secret_book.BAG])], [pearl])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[secret_book.BAG], saved[secret_book.BAG])
        normal, books = peer.props[NORMAL_BAG], peer.props[secret_book.BAG]
        self.assertEqual(normal['auto_recycle_stuffs'], {'2_2_5': 1})
        self.assertEqual(books['count'], 1)
        _, stack = next(item_entries(books))
        self.assertEqual((stack['No'], stack['wc'], stack['bind']), (pearl, refunds.pop(pearl), 1))
        self.assertEqual({v['No']: v['wc'] for _, v in item_entries(normal)}, refunds)
        self.assertEqual(normal['count'], len(refunds))
        mentor = peer.props['mentor_stuffs_data']
        self.assertEqual((mentor['initialized'], mentor['migrate_from_normal_stuffs']), (-1, False))
        self.assertEqual(mentor['count'], 0)
        self.assertFalse(list(item_entries(mentor)))

    async def test_dismantle_selected_stack_delivers_only_real_bound_deltas(self):
        peer, role = await self.new_peer(0, level=109)
        self.assertEqual((self.config.host, self.config.port), ('127.0.0.1', 0))
        stone = self.tw.get('dragon_diamond_forge', 1)['stone_id']
        def supply(state):
            for bind in (0, 1):
                artifact.grant(state, self.tw, stone, 1, bind=bind)
        await self.edit(role, supply)
        bag = artifact.DIAMONDS
        keys = {v['bind']: k for k, v in artifact.entries(self.snapshot(role)[bag]) if v['No'] == stone}
        before = self.snapshot(role)
        action = 'rpc_decompose_stuff'
        back = 'rpc_stuff_operation_back'
        self.assertEqual((await self.rpc(peer, action, keys[1], 2, 0, back=back))[:2], [4, 304071])
        self.assertEqual(self.snapshot(role), before)
        reward = 'rpc_reward_recieve'
        start = len(peer.raw.notices)
        self.assertEqual(await self.rpc(peer, action, keys[1], 1, 0, back=back), [4, 0, {'No': stone}])
        # SimulatedClient validates the reward and consumes it before Peer._reader.
        def received():
            return [data for name, data in peer.raw.notices[start:] if name == reward]
        await peer.wait_for(received, desc='haopo reward')
        receipt, = received()
        self.assertEqual(receipt['reason'], b'decompose dragon diamond')
        after = self.snapshot(role)[bag]
        self.assertNotIn(keys[1], after)
        self.assertEqual(after[keys[0]], before[bag][keys[0]])
        outputs = receipt['reward']['special_stuffs']
        self.assertEqual(sum(v['wc'] for _, v in outputs),
                         self.tw.get('longshouyu_newsys_cuiling', 1)['get_baozhu_num'])
        for key, entry in outputs:
            self.assertEqual(entry['bind'], 1)
            self.assertEqual(entry['No'], after[key.decode()]['No'])
            self.assertIn(entry['No'], {r['item'][0] for r in self.tw.rows['longshouyu_newsys_chaijie'].values()})
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[bag], after)

    async def test_frozen_house_first_ring_costs_rollback_and_reopen(self):
        peer, role = await self.new_peer(0, level=119)
        book = self.tw.get('bingqiku_weapons', 1001)
        school, number = book['school_id'], book['weapon_id']
        material, count = book['unlock_cost1']
        point = self.tw.get('bingqiku_points', 1001101)
        unlock = 'rpc_bqk_unlock_jianpu'
        light = 'rpc_bqk_unlock_point'

        async def submit(method, *args):
            event, code, info = await self.rpc(peer, method, school, number, *args, back='rpc_bqk_back')
            self.assertEqual(event, bqk.ARMORY[method][0].encode())
            return code

        self.assertEqual(await submit(unlock, 0), self.tw.get('bingqiku', 1)['unopen_level_text'])
        await self.level(role, 120)
        await self.grant(role, material, count - 1)
        before = self.snapshot(role)
        self.assertNotIn('homeworld', before)
        self.assertEqual(await submit(unlock, 0), z.NO_STUFF)
        self.assertEqual(self.snapshot(role), before)
        await self.grant(role, material)
        self.assertEqual(await submit(unlock, 0), 0)
        self.assertEqual(self.item_count(role, material), 0)
        self.assertFalse(self.snapshot(role)['bqk_data'][school][number][1]['point_data'])

        def note(index):
            no, qty = point['cost'][index]
            def supply(s):
                s[XINDE][uuid4().hex[:24]] = dict(No=no, wrap_count=qty, index=index + 1, bind=1)
            return supply

        await self.edit(role, note(0))
        before = self.snapshot(role)
        self.assertEqual(await submit(light, 1, point['point_id']), z.NO_STUFF)
        self.assertEqual(self.snapshot(role), before)
        await self.edit(role, note(1))
        self.assertEqual(await submit(light, 1, point['point_id']), 0)
        saved = self.snapshot(role)
        self.assertEqual(saved[XINDE].keys(), {'capacity'})
        self.assertEqual(saved['bqk_data'][school][number][1]['point_data'][point['point_id']]['unlocked'], 1)
        self.assertNotEqual(await submit(light, 1, point['point_id']), 0)
        self.assertEqual(await submit(light, 2, 1001201), z.B_BREAK1)
        self.assertEqual(await submit('rpc_bqk_open_pinjian', 3), z.B_BREAK2)
        self.assertEqual(self.snapshot(role), saved)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)['bqk_data'], saved['bqk_data'])
        # common/container/item.py:38–40 projects both ItemBag keys to the
        # owner. Neither the ring nor the point stores that synthetic field.
        expected = deepcopy(saved['bqk_data'])
        ring = expected[school][number][1]
        node = ring['point_data'][point['point_id']]
        self.assertNotIn('ID', ring)
        self.assertNotIn('ID', node)
        ring['ID'], node['ID'] = 1, point['point_id']
        self.assertEqual(peer.props['bqk_data'], expected)

    async def test_skill_funding_then_upgrade_only_spends_once(self):
        peer, role = await self.new_peer(0, level=69, school=1)
        cfg = self.tw.get('skill_intensify_setting', 1)
        pay = 'rpc_skill_intensify_by_gold'
        reply = 'rpc_skill_manager'
        await self.edit(role, lambda s: s['base'].update(gold=cfg['gold_consumption'] - 1))
        before = self.snapshot(role)
        self.assertNotEqual((await self.rpc(peer, pay, 1201, 0, 1, back=reply))[1], 0)
        self.assertEqual(self.snapshot(role), before)
        await self.edit(role, lambda s: s['base'].update(gold=cfg['gold_consumption']))
        self.assertEqual(await self.rpc(peer, pay, 1201, 0, 1, back=reply), [b'intensify_by_gold', 0, {}])
        self.assertEqual(self.base(role)['gold'], 0)
        self.assertEqual(self.snapshot(role)['skills'][1201]['intensify_exp_0'], cfg['zhenyuan_add'])
        self.assertEqual(await self.rpc(peer, 'rpc_skill_intensify', 1201, 0, back=reply),
                         [b'skill_intensify', 0, {}])
        saved = self.snapshot(role)
        self.assertNotEqual((await self.rpc(peer, 'rpc_skill_intensify', 1201, 0, back=reply))[1], 0)
        self.assertEqual(self.snapshot(role), saved)
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(peer.props['skills'][1201]['intensify_level_0'], 1)

    async def test_memory_missing_last_material_refunds_gold(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        cost = self.tw.get('memory_wuxue_cost', '0_1_1')
        item, qty = cost['cost_stuff_no'], cost['cost_stuff_num']
        await self.edit(role, lambda s: s['base'].update(gold=cost['cost_gold']))
        await self.grant(role, item, qty - 1)
        name = 'rpc_memory_wuxue_shengduan'
        before = self.snapshot(role)
        result, = await self.rpc(peer, name, 0, 1, back='memory_do_event')
        self.assertNotEqual(result['errcode'], 0)
        self.assertEqual(self.snapshot(role), before)
        await self.grant(role, item)
        result, = await self.rpc(peer, name, 0, 1, back='memory_do_event')
        self.assertEqual(result, dict(event=b'e_memory_shengduan', errcode=0, data={'stage_no': 1}))
        self.assertEqual((self.base(role)['gold'], self.item_count(role, item)), (0, 0))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['memory_wuxue']['wuxue_level'][0][1], 1)

    async def test_engraving_readback_and_other_player_query_are_public_only(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        observer, _ = await self.new_peer(1, level=129)
        style = self.tw.get('equip_kezi', 1)
        ids = []
        await self.edit(role, lambda s: ids.extend(equipment.grant(s, self.tw, n) for n in (103101, 101172)))
        armor, other = ids
        await self.grant(role, *style['cost_stuff_no'])
        self.assertEqual(await self.rpc(peer, 'rpc_equip_kezi', armor, '江湖', 1, style['color'][0],
                                        back='rpc_equip_studio'), [b'equip_kezi_back', 0, {}])
        self.assertEqual(self.item_count(role, style['cost_stuff_no'][0]), 0)
        self.assertEqual(self.snapshot(role)[BAG][armor]['kezi']['content'], '江湖')
        self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', armor, back='rpc_stuff_operation_back'),
                         [3, 0, {}])
        back = 'rpc_helper_from_server'
        coop.IDX_MAP[calculate_rpc_index(back)] = back
        await self.keyword_call(observer, 'query_player_equips', pid=role.session.entity.wire_id,
                                callback_id=1, hostnum=self.config.server_id)
        callback, exposed = await self.read_event(observer, back)
        self.assertEqual(callback, 1)
        self.assertEqual(set(exposed), {armor})
        self.assertNotIn(other, exposed)
        self.assertEqual(exposed[armor]['No'], 103101)
        self.assertFalse({'BASE_ATTR_RATE', 'refine_info_new', 'refine_info_cand', 'index'} & exposed[armor].keys())
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(peer.props[equipment.WORN][armor]['kezi']['content'], '江湖'.encode())

    async def test_unissued_combat_and_encounter_messages_cannot_award_or_move(self):
        peer, role = await self.new_peer(0, level=129)
        before = self.snapshot(role)
        effects = dict(role.combat.effects)
        point = role.actor.body.position
        unknown = self.server.counters['unknown_rpc']
        # A valid buff and cast id still need a server-authorized source.
        passive = self.tw.get('zlz_passive_skill', 1)['skill_no']
        buff, = self.tw.get('passive_skills', f'{passive}_1')['buff_id']
        await peer.call('buff_rpc_add', [buff])
        await peer.call('buff_rpc_add', buff, 1, 10)
        await peer.call('bot_leader_enter_real_kill_monsters')
        await self.keyword_call(peer, 'combat_report_skill_cue', eid=role.session.entity.wire_id,
                                skill_seq=1, cue_seq=1, skill_id='1201', cue_type=104,
                                cue_data={}, pos=list(point), yaw=role.actor.body.yaw)
        # A reply after the fire-and-forget messages ensures they were dispatched.
        self.assertEqual(await self.rpc(peer, 'ai_report_is_qian_xing', 1,
                                        back='ai_report_is_qian_xing_back'), [0])
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(role.combat.effects, effects)
        self.assertEqual(role.actor.body.position, point)
        self.assertFalse(self.mgr.instances)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown)

    async def test_formula_last_input_failure_then_success_and_relogin(self):
        peer, role = await self.new_peer(0, school=3, level=109)
        formula = self.tw.get('com_formula', 5085)
        self.assertEqual(formula['rate'], 1)
        first, second = zip(formula['stuff_id_list'], formula['stuff_num_list'], strict=True)
        await self.grant(role, *first)

        async def compose():
            return await self.rpc(peer, 'rpc_formula_synthetic', 28, formula['id'], '-1',
                                  back='rpc_stuff_operation_back')

        before = self.snapshot(role)
        self.assertNotEqual((await compose())[1], 0)
        self.assertEqual(self.snapshot(role), before)
        await self.grant(role, *second)
        self.assertEqual((await compose())[:2], [13, 0])
        self.assertEqual(self.item_count(role, formula['stuff_no']), formula['stuff_count'])
        self.assertEqual((self.item_count(role, first[0]), self.item_count(role, second[0])), (0, 0))
        self.assertNotEqual((await compose())[1], 0)
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.item_count(role, formula['stuff_no']), formula['stuff_count'])

    async def test_limited_shop_and_daily_box_share_wallet_and_survive_restart(self):
        peer, role = await self.new_peer(0, level=109, school=3)
        daily = self.tw.get('shopping_cart_cheap_gift', 1)
        deal = self.tw.get('tlshop_items', 20001)
        price = deal['real_price']
        amount = daily['price'][1] + price
        await self.edit(role, lambda s: s['base'].update(diamond=amount, free_diamond=0))
        cheap = 'rpc_shopping_cart_get_daily_cheap_gift'
        notify = 'rpc_shopping_cart_event'
        result, = await self.rpc(peer, cheap, back=notify)
        self.assertEqual(result['err_code'], 0)
        self.assertEqual(self.base(role)['diamond'], price)
        self.assertEqual(self.item_count(role, daily['thbox_stuffs'][0]), daily['thbox_stuffs'][1])
        sku = str(deal['id'])
        self.assertEqual(await self.rpc(peer, 'rpc_tlshop_open', sku, back='rpc_tlshop_refresh'), [])
        method = 'rpc_tlshop_buy'
        self.assertEqual(await self.rpc(peer, method, sku, 1, back=method), [0, [sku.encode(), 1]])
        self.assertEqual(self.base(role)['diamond'], 0)
        await self.restart()
        peer, role = await self.resume(0)
        # Fund another purchase to distinguish the limit from a zero balance.
        await self.edit(role, lambda s: s['base'].update(diamond=amount))
        before = self.snapshot(role)
        self.assertNotEqual((await self.rpc(peer, cheap, back=notify))[0]['err_code'], 0)
        self.assertNotEqual((await self.rpc(peer, method, sku, 1, back=method))[0], 0)
        self.assertEqual(self.snapshot(role), before)

    async def test_recycle_preserves_existing_stacks_and_never_reveals_switches(self):
        peer, role = await self.new_peer(0, level=109)
        other, _ = await self.new_peer(1, level=109)
        no = 304001
        cfg = self.tw.get('recycle_stuff_items', no)
        key = f"{cfg['big_id']}_{cfg['page_no']}_{cfg['small_id']}"
        await self.edit(role, lambda s: self.world.normal_items.grant(s, no, 1, bind=1))
        old = self.base(role).get('gold', 0)
        toggle = 'rpc_auto_recycle_stuff'
        self.assertEqual(await self.rpc(peer, toggle, key, True, back=toggle + '_back'),
                         [0, {'stuff_type': key.encode()}])
        self.assertEqual(self.item_count(role, no), 1)
        peer, role = await self.reconnect(peer, role)
        bag = peer.props['normal_stuffs_data']
        self.assertEqual(bag['auto_recycle_stuffs'], {key: 1})
        await other.wait_for(lambda: role.actor.guid in other.nearby, desc='owner rejoined')
        self.assertNotIn('normal_stuffs_data', other.nearby[role.actor.guid])
        # The award is server-originated. The inbound switch cannot supply loot.
        def drop(s):
            result = self.mgr._award_items(s, {'stuffs': {no + day_play.BIND_OFFSET: 1}})
            self.assertEqual(result, b'dungeon_reward')
        await self.edit(role, drop)
        self.assertEqual(self.item_count(role, no), 1)
        self.assertEqual(self.base(role)['gold'] - old, cfg['back_token'][0][1])
        self.assertEqual((await self.rpc(peer, toggle, key, False, back=toggle + '_back'))[0], 0)
        await self.edit(role, drop)
        self.assertEqual(self.item_count(role, no), 2)

    async def test_concurrent_gift_last_quota_rejects_one_and_keeps_both_accounts_balanced(self):
        a, b, target = [await self.new_peer(i, level=89) for i in range(3)]
        receiver, recipient = target
        rule = self.tw.get('present_type_config', 2)
        limit = rule['receive_max']
        self.assertEqual(limit, self.tw.get('present_config', 2)['separate_gift_max'])
        token, cost = rule['cost_num'][0]
        self.assertEqual(token, 3)
        pairs = [sorted((p.session.char.id, recipient.session.char.id)) for _, p in (a, b)]

        # The favor-level mapping is outside B1. Seed the archived eligibility
        # boundary independently of the gift transaction we exercise over TCP.
        minimum = self.tw.get('present_config', 2)['min_favor']

        def friends(db):
            with db:
                db.executemany('INSERT INTO friend_pairs VALUES(?,?)', pairs)
                db.executemany('INSERT INTO b1_friend_favor VALUES(?,?,0,?)',
                               [(*pair, minimum) for pair in pairs])

        await self.server.db.chat(friends)
        keys = []
        for _, sender in (a, b):
            await self.edit(sender, lambda s: s['base'].update(gold=cost))
            keys.append(await self.grant(sender, 302001, limit))

        async def send(peer, key):
            response, = await self.rpc(peer, 'rpc_present_send_present', recipient.session.entity.wire_id,
                                       {key: limit}, '', '', 2, {}, back='rpc_present_send_present_back')
            return response['e_c']

        codes = await asyncio.gather(send(a[0], keys[0]), send(b[0], keys[1]))
        self.assertEqual(codes.count(0), 1)
        await receiver.wait_for(lambda: self.item_count(recipient, 302001) == limit, desc='gift delivered')
        self.assertEqual(await self.scalar("SELECT count(*) FROM b1_gifts WHERE kind='present'"), 1)
        for code, (_, sender) in zip(codes, (a, b), strict=True):
            self.assertEqual(self.item_count(sender, 302001), limit if code else 0)
            self.assertEqual(self.base(sender)['gold'], cost if code else 0)
        await self.restart()
        _, recipient = await self.resume(2)
        self.assertEqual(self.item_count(recipient, 302001), limit)

    async def test_numerical_plan_unlock_name_apply_and_duplicate(self):
        peer, role = await self.new_peer(0, level=89)
        # numerical_plan_switch[1].new_fee is (3, 200000).
        await self.edit(role, lambda s: s['base'].update(gold=200000))
        back = 'rpc_numerical_plan_back'
        self.assertEqual((await self.rpc(peer, 'numerical_plan_unlock_one', 2, back=back))[1], 0)
        self.assertEqual(self.base(role)['gold'], 0)
        self.assertEqual((await self.rpc(peer, 'rpc_numerical_plan_set_name', 2, '副本', back=back))[1], 0)
        self.assertEqual((await self.rpc(peer, 'numerical_plan_apply_one', 2, back=back))[1], 0)
        before = self.snapshot(role)
        self.assertNotEqual((await self.rpc(peer, 'numerical_plan_unlock_one', 2, back=back))[1], 0)
        self.assertEqual(self.snapshot(role), before)
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(peer.props['numerical_plan']['current_plan_no'], 2)
        self.assertEqual(peer.props['numerical_plan'][2]['name'], '副本'.encode())

    async def test_refine_candidate_does_not_change_equipped_stats_before_activation(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        cost, items = plan_cost(self.tw, 'refine', 2)
        row = self.tw.get('refine_attr', 1)
        keys = []

        def supplies(s):
            s['base']['gold'] = cost + row['cost_refining']
            keys.append(equipment.grant(s, self.tw, 102103))
            for item, qty in items:
                self.world.normal_items.grant(s, item, qty)
            self.world.normal_items.grant(s, row['refining_material_no'], row['material_num'])

        await self.edit(role, supplies)
        key, = keys
        self.assertEqual(await self.rpc(peer, 'rpc_unlock_refine_plan', key, 1, back='rpc_unlock_refine_back'),
                         [112026, 0])
        self.assertEqual(await self.rpc(peer, 'rpc_refine_equip', key, 1, -1, [], 1, back='rpc_refine_equip_back'),
                         [112026, 0])
        self.assertEqual(await self.rpc(peer, 'rpc_confirm_refine', key, 1, 1, back='rpc_confirm_refine_back'),
                         [112026, 0])
        self.assertEqual(self.base(role)['gold'], 0)
        old = self.snapshot(role)[BAG][key]
        candidate = old['refine_info_cand'][1]
        self.assertTrue(candidate)
        self.assertFalse(old.get('refine_info'))
        self.assertEqual(await self.rpc(peer, 'rpc_active_refine_plan', key, 1, back='rpc_active_refine_back'),
                         [112026, 0])
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[BAG][key]['refine_info'], candidate)

    async def test_self_defeat_only_inside_instance_never_grants_clear(self):
        peer = await raids.RaidSockets.group(self, 1, 5)
        player, = self.players
        method = 'rpc_kill_self'
        before = self.snapshot(player)
        self.assertNotEqual(await self.rpc(peer, method, back=method + '_back'), [0])
        self.assertEqual(self.snapshot(player), before)
        inst = await raids.RaidSockets.enter(self, 2040)
        self.assertEqual(await self.rpc(peer, method, back=method + '_back'), [0])
        self.assertTrue(player.combat.dead)
        saved = self.snapshot(player)
        self.assertEqual(saved['attr']['HP'], 0)
        self.assertGreater(saved['instance_data']['kill_self_ts'], 0)
        self.assertNotEqual(await self.rpc(peer, method, back=method + '_back'), [0])
        self.assertFalse(inst.killed_bosses or inst.settled_bosses or inst.rewarded_once)
        self.assertEqual(self.snapshot(player)['instance_data'], saved['instance_data'])
