"""63.1.1.79 server-only draft. TCP peers, authenticated local HTTP, per-case SQLite."""
import asyncio
from datetime import datetime
import json
from random import Random
from types import SimpleNamespace

from hjyy.gm import GmServer, GmService
from hjyy.gm.security import TOKEN_HEADER
from hjyy.services import day_play, mall, p12_festival_rules as rules, p13_frozen_fallback as frozen
from hjyy.services import story_engine
from hjyy.services.console import Console
from scripts import festival_client_patch_template as template
from tests.integration import test_dungeon_coop as coop, test_gm_http as http
from tests.integration.lv129_support import Loopback
from tests.integration.lv129_economy import Economy
from tests.integration.lv129_growth import Growth
from tests.integration.lv129_pvp import Battles
from tests.integration.lv129_raids import Raids


class Festivals(Loopback):
    async def gm_start(self):
        service = GmService(app=self.server, console=Console(self.world),
                            mode='catalog-copy', log_dir=self.root / 'gm')
        self.gm = await self.stack.enter_async_context(GmServer(service, port=0))
        self.engine = self.world.festivals
        self.engine.clock = lambda: self.now

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = self.world.festivals.now()
        await self.gm_start()

    async def api(self, *, refused=False, **params):
        headers = {TOKEN_HEADER: self.gm.auth.launch_token, 'Content-Type': 'application/json'}
        status, _, raw = await http.raw_http(
            self.gm.port, 'POST' if params else 'GET', '/api/festivals' + ('' if params else '?matrix=1'),
            headers=headers, body=json.dumps(params).encode() if params else b'')
        self.assertEqual(status, 400 if refused else 200, raw[:300])
        data = json.loads(raw)
        if refused:
            self.assertEqual(data['type'], 'InvalidPlan')
            self.assertFalse(data['ok'])
        else:
            return data['result' if params else 'data']

    def slot(self, entry, *modes, **extra):
        return dict(festival_id=entry, modes=list(modes), start_ts=self.now - 1,
                    end_ts=self.now + 600, exchange_until=self.now + 900) | extra

    async def publish(self, entry, *modes, refused=False):
        return await self.api(action='publish', instance=f'event{entry}', revision=1,
                              refused=refused, **self.slot(entry, *modes))

    def check_hooks(self, peer):
        # festival_activity_util:172, manager:978, service:744, sale_service:56.
        util = SimpleNamespace(get_whole_festival_time=lambda _: (), check_activity_opened=lambda _: (False, ''))
        manager = SimpleNamespace(_festival_config_cache={}, check_activity_in_time=lambda _: False)
        host = SimpleNamespace(check_is_entrance_open=lambda _: False)
        shop = SimpleNamespace(_sale_stuff_remain_time=lambda _: -1)
        date = lambda t: datetime.fromtimestamp(t, day_play.TZ)
        _, undo = template.install(util, util, manager, host, shop, lambda: peer.props['activity_open_info'],
                                   self.engine.now, date, lambda: 1)
        self.addCleanup(undo)
        self.assertEqual(util.get_whole_festival_time(1),
                         tuple(tuple(date(t).timetuple()[:6]) for t in (self.now - 1, self.now + 600)))
        self.assertEqual(util.check_activity_opened(4), (True, 'doing'))
        self.assertTrue(manager.check_activity_in_time(4))
        self.assertTrue(host.check_is_entrance_open({}))
        self.assertEqual(shop._sale_stuff_remain_time({'data_index': 5}), 600)

    async def test_s7_http_rotation_grace_restore_and_new_batch_restart(self):
        a, role = await self.new_peer(0, level=109)
        await self.grant(role, 397043, 100)
        report = (await self.api())['matrix']
        self.assertEqual((len(report['entries']), len(report['activities'])), (114, 1195))
        missing = {23, 60, 70, 80, 82}
        self.assertEqual({int(n) for n, row in report['entries'].items()
                          if row['status'] == 'missing_reference'}, missing)
        for n in missing:
            await self.publish(n, min(set(report['entries'][str(n)]['modes']) & set(report['missing'])),
                               refused=True)
        await self.publish(1003, 552, refused=True)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p12_festival_publication'), 0)
        permanent = dict(self.world.npcs)
        self.assertEqual(report['entries']['1']['start_time'][0], 2018)
        rotation = [self.slot(1, 1, 4, 7, 9, npc_batch=1),
                    self.slot(84, 968, start_ts=self.now + 900, end_ts=self.now + 1800,
                              exchange_until=self.now + 2100)]
        plan = dict(action='publish', instance='spring', rotation=rotation)
        first = await self.api(**plan, revision=1)
        await a.wait_for(lambda: 1 in a.props.get('activity_open_info', {}))
        b, other = await self.new_peer(1, level=109)
        self.assertEqual(a.props['activity_open_info'], b.props['activity_open_info'])
        visible = []
        for peer, player, scene, expected in ((a, role, 21, 10), (b, other, 28, 4)):
            self.check_hooks(peer)
            npcs = self.engine.candidates(scene)
            self.assertEqual(len(npcs), expected)
            npc = next(iter(npcs.values()))
            await self.arrive(peer, player, scene, npc.body.position)
            await peer.wait_for(lambda: npc.guid in player.view.members, desc='visible festival NPC')
            visible.append((peer, player, npc.guid))
            for actor in npcs.values():
                row = self.tw.get('activity_npc_refresh_pos', actor.placement)
                self.assertEqual(actor.pose, (*row['position'], row['orientation']))
        self.assertEqual({n.template for s in (21, 28) for n in self.engine.candidates(s).values()},
                         set(self.tw.get('activity_npc_refresh_npc_batch', 1)['npc_id']))

        async def buy(*options):
            return await self.rpc(a, rules.SHOP, 5, 119, 1, *options, back=rules.SHOP)

        self.assertEqual(await buy(), [0, [[119, 1]]])
        self.assertEqual(await buy({'immediate_use': 0}), [mall.BUY_LIMIT, []])
        row = self.tw.get('exchange_activity', 1)
        for no in row['need_item_list']:
            await self.grant(role, no)
        self.now += 600
        await a.wait_for(lambda: a.props['activity_open_info'][1]['active_modes'] == [1])
        self.assertEqual((await self.api())['instances']['spring']['state'], 'exchange_only')
        self.assertFalse(self.engine.candidates(21) or self.engine.candidates(28))
        for peer, player, guid in visible:
            await peer.wait_for(lambda: guid not in player.view.members, desc='retired festival NPC')
        self.assertEqual(permanent, self.world.npcs)
        self.assertEqual(await buy(), [rules.ENDED, []])
        result, = await self.rpc(a, rules.REDEEM, 1, 1, back='rpc_exchange_activity_event')
        self.assertEqual(result['errcode'], rules.EXCHANGE_OK)
        self.assertEqual(self.item_count(role, row['reward_item_id']), 1)
        await self.api(action='stop', instance='spring', revision=2)
        self.assertEqual(await buy(), [rules.CLOSED, []])
        rotation[0]['end_ts'] += 200
        restored = await self.api(**plan, revision=3)
        self.assertEqual(restored['batch_id'], first['batch_id'])
        self.assertEqual(await buy(), [mall.BUY_LIMIT, []])
        fresh = await self.api(**plan, revision=4, new_batch=True)
        self.assertNotEqual(fresh['batch_id'], first['batch_id'])
        self.assertEqual(await buy({'immediate_use': 0}), [0, [[119, 1]]])
        await self.restart()
        await self.gm_start()
        a, role = await self.resume(0)
        self.assertEqual((await self.api())['instances']['spring'], {k: v for k, v in fresh.items() if k != 'published'})
        self.assertEqual(a.props['festival_shop_data'][119]['count'], 1)
        self.assertEqual(await buy(), [mall.BUY_LIMIT, []])
        self.assertEqual(await self.scalar('SELECT count(DISTINCT batch) FROM p12_festival_receipt'), 2)
        self.now = rotation[1]['start_ts']
        await a.wait_for(lambda: set(a.props['activity_open_info']) == {84})

    async def test_s7_blocked_boxes_and_bundles_even_with_funds(self):
        peer, role = await self.new_peer(0, level=129)
        await self.edit(role, lambda s: s['base'].update(diamond=1000000))
        cat = self.engine.catalog
        checked = set()
        for shop in sorted(set().union(*cat.shop_modes.values())):
            blocked = [r for r in cat.shop_items(shop) if r['blocked']]
            if not blocked:
                continue
            mode, = [m for m, shops in cat.shop_modes.items() if shop in shops]
            entries = [n for n, r in cat.entrances.items() if mode in r.get('activity_id', ())]
            if entries:
                await self.publish(entries[0], mode)
            else:
                self.assertEqual((shop, mode), (322, 1036))
            before = self.snapshot(role)
            for row in blocked:
                sku = row['id']
                no = cat.sales[sku]['stuff_no']
                checked.add(cat.bundles.get(no, no))
                result = await self.rpc(peer, rules.SHOP, shop, sku, 1, back=rules.SHOP)
                self.assertEqual(result, [mall.FORBIDDEN if entries else rules.CLOSED, []], sku)
            self.assertEqual(self.snapshot(role), before)
        self.assertEqual(len(checked), 30)
        self.assertEqual(checked, cat.line_boxes)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p12_festival_receipt'), 0)

    async def test_s7_draw_socket_lost_before_reply_and_replayed_once(self):
        peer, role = await self.new_peer(0, level=109)
        await self.publish(84, 974)
        cost = self.tw.get('cloth_lottery_config', 7)['one_cost'][1]
        await self.edit(role, lambda s: s['base'].update(diamond=cost * 3))
        # Stall dispatch after frame decoding. Close the real transport before
        # the handler can deliver anything. The actual SQLite commit must run.
        async with role.lock:
            prior = role.session.frame_number
            await peer.call(rules.DRAW, 1)
            await peer.wait_for(lambda: role.session.frame_number > prior)
            await role.session.conn.close()
        peer, role = await self.reconnect(peer, role)
        sql = 'SELECT result FROM p12_festival_receipt'
        original = json.loads(await self.scalar(sql))
        self.assertEqual(self.base(role)['diamond'], cost * 2)
        before = self.snapshot(role)
        async def draw():
            start = len(peer.raw.notices)
            await peer.call(rules.DRAW, 1)
            def rewards():
                return [data for name, data in peer.raw.notices[start:] if name == 'rpc_reward_recieve']
            await peer.wait_for(rewards, desc='lottery reward')
            event, = rewards()
            return event

        event = await draw()
        self.assertEqual(event['reason'], b'view_lottery')
        for name, items in original['reward'].items():
            self.assertEqual(event['reward'][name], items)
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p12_festival_receipt'), 1)
        await draw()
        self.assertEqual(self.base(role)['diamond'], cost)

    async def test_s7_sign_task_commit_compose(self):
        peer, role = await self.new_peer(0, level=109)
        await self.publish(1004, 562)
        day, reward = self.tw.get('festival_activity_signin_reward', 1)['reward'][0]
        item, count, _ = self.tw.get('rewards', reward)['fixed_stuff'][0]
        for _ in range(2):
            self.assertEqual(await self.rpc(peer, rules.SIGN, 562, day, back=rules.SIGN), [0, {}])
            self.assertEqual(self.item_count(role, item), count)
        await self.publish(14, 85)
        self.engine.rng = Random(32)
        self.assertEqual(await self.rpc(peer, rules.TASK, 154, back=rules.TASK + '_back'), [0])
        self.assertIn(self.snapshot(role)['tasks_data']['154']['No'],
                      dict(self.engine.catalog.task_choices(154)))
        for number in (60417, 60418, 60419):
            task = self.tw.get('tasks', number)
            self.assertEqual(self.snapshot(role)['tasks_data']['154']['No'], number)
            scene = task['task_npc_world']
            await self.arrive(peer, role, scene, story_engine.npc_points(self.tw, scene, task['finish_npc_no'])[0])
            await peer.call('finish_npc_dialog', b'154')
            self.assertEqual(await self.rpc(peer, 'finish_task', b'154', back='finish_task_back'),
                             [True, 0, {'task_no': number}, b'154'])
        self.assertEqual(self.item_count(role, 397527), 2)
        self.assertEqual(self.item_count(role, 397525), 1)
        await self.publish(44, 357)
        back = 'rpc_exchange_activity_event'
        choice, = await self.rpc(peer, rules.CHOOSE, 1, back=back)
        self.assertEqual(choice['errcode'], rules.EXCHANGE_OK)
        peer, role = await self.reconnect(peer, role)
        seed = peer.props['festival_commit']['seed_orig']
        no = rules._commit_recipe(self.tw.rows, self.tw.get('festival_commit', 2), 1, seed,
                                  day_play.game_day(self.tw, self.now))
        row = self.tw.get('festival_commit_mode', no)
        for number, amount in row['need_item_list']:
            await self.grant(role, number, amount)
        event, = await self.rpc(peer, rules.COMMIT, 357, 1, back=back)
        self.assertEqual(event['errcode'], rules.EXCHANGE_OK)
        self.assertEqual(self.item_count(role, row['reward_item_id'][0]), 1)
        await self.publish(61, 583)
        recipe = self.tw.get('com_free_compose_data', 7847)
        stuff = dict(zip(recipe['key_stuff'], recipe['key_stuff_min'], strict=True))
        for number, amount in stuff.items():
            await self.grant(role, number, amount)
        self.engine.rng = Random(1)
        response, = await self.rpc(peer, rules.COMPOSE, 67, stuff, b'-1', 0, 1,
                                   back='rpc_activtiy_general_compose_back')
        self.assertEqual(response['e_c'], 0)
        self.assertEqual(response['data']['obtained_no'], list(recipe['final_suc_stuff']))


class Frozen(Loopback):
    async def test_s8_all_denial_shapes_out_of_order_then_live_core(self):
        peer, role = await self.new_peer(0, level=129)
        forms = [(name, count, keys) for name, (_, shapes) in frozen.DECLARATIONS.items()
                 for count, keys in shapes]
        # couple_action_service:333,356 now route to the live two-player
        # action handler, covered by test_wave2d1_world.
        self.assertTrue({'action_state_reply_agree', 'action_state_reply_disagree'}.isdisjoint(frozen.DECLARATIONS))
        self.assertEqual(len(forms), 662)
        Random(631179).shuffle(forms)
        # The simulator normally absorbs rewards. Check that channel as well.
        peer.raw.notices.clear()
        before, revision = self.snapshot(role), role.actor.properties.revision
        coop.IDX_MAP.update(self.server.gaps.names)
        query = 'SELECT document FROM sync_state WHERE entity=?'
        saved = await self.scalar(query, role.session.char.id)
        for offset in range(0, len(forms), 32):
            expected = []
            level_tips = set()
            for name, count, keys in forms[offset:offset + 32]:
                args = [-1, 2**31, b''] * (count // 3 + 1)
                args = args[:count]
                if keys:
                    await self.keyword_call(peer, name, *args, **dict.fromkeys(keys, -1))
                else:
                    await peer.call(name, *args)
                # zhenfa_data_handle:937 sends an integer. imp_formation:28–50
                # handles the activation failure without a second level notice.
                if name == 'rpc_formation_activate':
                    expected.append('rpc_formation_operation_back')
                    continue
                if frozen.DECLARATIONS[name][0] == frozen.CAP_CATEGORY:
                    level_tips.add(len(expected))
                if name in frozen._PARTY:
                    expected.append('rpc_xy_party_operation_callback')
                elif name in frozen._FACE:
                    expected.append('rpc_face_deal_back')
                elif name == 'rpc_xy_double_instance_reply_adventure':
                    expected.append('rpc_xy_double_instance_do_event')
                elif name in frozen._SHOW_ERROR or name in ('rpc_hide_seek_start_match', 'rpc_homeworld_level_up'):
                    expected.append(name + '_back')
                elif name in ('rpc_estate_shop_refresh', 'rpc_estate_shop_buy'):
                    expected.append(name)
                else:
                    if name in frozen._REFRESH:
                        expected.append(name + '_back')
                    if name in ('rpc_estate_shop_get_all', 'rpc_homeworld_garbage_fetch_all_items'):
                        expected.append(name)
                    expected.append('rpc_notice_pop')
            for i, reply in enumerate(expected):
                values = await self.read_event(peer, reply)
                if reply == 'rpc_formation_operation_back':
                    self.assertEqual(values, [5, 121706, {}])
                    continue
                if i in level_tips:
                    self.assertEqual((reply, values), ('rpc_notice_pop', [112006, []]))
                    continue
                self.assertTrue(frozen.CLOSED in values or any(
                    isinstance(v, dict) and frozen.CLOSED in v.values() for v in values), (reply, values))
            self.assertEqual(self.snapshot(role), before)
            self.assertEqual(role.actor.properties.revision, revision)
            self.assertFalse(self.mgr.instances or self.mgr.pending_votes)
            self.assertFalse(self.world.p11_pve.runs or self.world.p11_pve.pending)
            hub = getattr(self.world, '_p11_pvp', None)
            self.assertFalse(hub and (hub.rooms or hub.queue))
        self.assertEqual(saved, await self.scalar(query, role.session.char.id))
        self.assertFalse([n for n, _ in peer.raw.notices if n in ('rpc_reward_recieve', 'rpc_stuff_got_new')])
        rows = [json.loads(line) for line in (self.config.runtime / 'logs/world.jsonl').read_text().splitlines()
                if 'frozen_feature_rejected' in line]
        self.assertEqual([(r['rpc_name'], r['category_name']) for r in rows],
                         [(name, frozen.DECLARATIONS[name][0]) for name, _, _ in forms])
        self.assertEqual(len({r['category_name'] for r in rows}), 7)
        self.assertEqual(await self.rpc(peer, 'rpc_life_equips_open_suit_fangan',
                                        back='rpc_life_equips_open_suit_fangan_back'), [0])
        self.assertFalse(peer.has_rpc('rpc_notice_pop'))
        self.assertEqual(self.snapshot(role)['life_equips_data']['life_equip_suit_open'], 1)


class HitAuthority(Loopback):
    async def test_s4_spoofed_owner_and_replayed_collision_cannot_apply_damage(self):
        # sync_server_skill:568–577 uses keyword d. Exercise the real decoder
        # and a second client, not only the internal collision predicate.
        from unittest.mock import patch
        from tests.unit.test_p10b_dungeons_129 import RaidSockets
        leader = await RaidSockets.group(self, 2, 5)
        inst = await RaidSockets.enter(self, 2050)
        await self.move_to(self.players[0], inst.flow.traps[1]['position'])
        await RaidSockets.step(self)
        await RaidSockets.step(self, 4.1)
        target = inst.boss_actors[18027]
        for peer, role in zip(self.peers, self.players):
            await self.approach(peer, role, target)
        leader.raw.filter_notices = False  # Keep owner damage_stat_data in the peer reader.
        caster = self.players[0]
        eid = target.entity.wire_id
        point = self.tw.get('hit_points', '101_1_10101')
        hp = target.body.attrs['HP']
        # Keep the boss counterattack outside the two-client replay interval.
        target.body.next_attack = float("inf")
        payload = [self.ids[0], 101, point['sid'], list(target.body.position),
                   target.body.yaw, [[hp, eid]], []]

        async def first_hit(peer):
            key, data = await self.rpc(peer, 'aggro_get_exact_boss_first_hit_info', eid,
                                       back='rpc_combat_get_boss_first_hit_info')
            self.assertEqual(key, eid)
            return data

        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        body = caster.actor.body
        tid = caster.combat.last_tid + 1
        begin = [body.yaw, list(body.position), b'', 0, eid, b'', 0, 1, 101, tid, [], b'', []]
        self.assertEqual(await self.rpc(leader, 'combat_skill_begin', begin,
                                        back='rpc_combat_skill_begin_succ'), [{'skill_tid': tid}])
        await self.keyword_call(self.peers[1], 'combat_avatar_hit', d=payload)
        self.assertFalse(await first_hit(self.peers[1]))
        self.assertEqual(target.body.attrs['HP'], hp)
        await self.keyword_call(leader, 'combat_avatar_hit', d=payload)
        self.assertEqual(set(await first_hit(leader)), set(self.ids))
        remaining = target.body.attrs['HP']
        self.assertLess(remaining, hp)
        self.assertGreater(remaining, 0)
        await self.keyword_call(leader, 'combat_avatar_hit', d=payload)
        self.assertEqual(set(await first_hit(leader)), set(self.ids))
        self.assertEqual(target.body.attrs['HP'], remaining)
        await leader.wait_for(lambda: leader.props.get('damage_stat_data', {}).get('xps', {}).get('sum_damage')
                              == hp - remaining, desc='only one authorized hit')
        self.assertFalse(inst.settled_bosses)
