"""P12/P13 only. Short loopback checks with disposable characters, local GM and TW rows."""
import asyncio
from collections import defaultdict
from datetime import datetime
import json
from random import Random
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p10_shenbing
from hjyy.entities.avatar_members.registry import Registry
from hjyy.gm import GmServer, GmService
from hjyy.gm.security import TOKEN_HEADER
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, life_skills, mall, p10_shenbing as artifact, story_engine
from hjyy.services import p11_battlefield as pvp, p12_festival_rules as rules
from hjyy.services import p12_pvp_guild_gaps as guild, p13_frozen_fallback as frozen
from hjyy.services.console import Console
from hjyy.services.task_items import item_entries
from hjyy.services.item_routing import destination
from hjyy.sync.schema import View
from scripts import festival_client_patch_template as template
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop, test_gm_http as http
from tests.integration import test_wave_p9_p10_p11 as prior
from tests.unit import test_p12_combat_dungeon as battle


class Live(OfflineTest):
    # Share the existing transport, login and scene helpers without re-running older waves.
    asyncSetUp, asyncTearDown = prior.Live.asyncSetUp, prior.Live.asyncTearDown
    open_peers, new_peer, reconnect = prior.Live.open_peers, prior.Live.new_peer, prior.Live.reconnect
    rpc, read_event, edit = prior.Live.rpc, prior.Live.read_event, prior.Live.edit
    snapshot, base, item_count = prior.Live.snapshot, prior.Live.base, prior.Live.item_count
    scalar, found_guild, war_clock = prior.Live.scalar, prior.Live.found_guild, prior.Live.war_clock
    arena_clock, arena_entry, pvp_tick = prior.Live.arena_clock, prior.Live.arena_entry, prior.Live.pvp_tick
    arrive, acknowledge_transfer = prior.Live.arrive, prior.Live.acknowledge_transfer

    async def grant(self, player, no, count=1):
        await self.edit(player, lambda s: self.world.normal_items.grant(s, no, count))
        return next(k for k, v in item_entries(self.snapshot(player)[destination(self.tw, no)])
                    if isinstance(v, dict) and v.get('No') == no)

    async def test_gm_2018_rotation_hooks_grace_and_stop(self):
        peer, role = await self.new_peer(0, level=109)
        engine = self.world.festivals
        start = now = engine.now()
        engine.clock = lambda: now
        console = Console(self.world)
        service = GmService(app=self.server, console=console, mode='catalog-copy', log_dir=self.root / 'gm')
        gm = await self.enterAsyncContext(GmServer(service, port=0))
        headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

        async def api(**args):
            method, path = ('POST', '') if args else ('GET', '?matrix=1')
            code, _, response = await http.raw_http(gm.port, method, '/api/festivals' + path,
                headers=headers, body=json.dumps(args).encode() if args else b'')
            self.assertEqual(code, 200, response[:300])
            return json.loads(response)['result' if args else 'data']

        matrix = (await api())['matrix']
        self.assertEqual((len(matrix['entries']), len(matrix['activities'])), (114, 1195))
        self.assertEqual(matrix['entries']['1']['start_time'][0], 2018)
        status, _, raw = await http.raw_http(gm.port, 'GET', '/api/festivals?shop=5', headers=headers)
        self.assertEqual(status, 200)
        offers = {row['id']: row for row in json.loads(raw)['data']}
        self.assertEqual(set(offers), set(self.tw.get('festival_sale_data_index', 5)['stuffs']))
        self.assertEqual(offers[119]['name'], self.tw.get('festival_sale', 119)['name'])
        permanent = dict(self.world.npcs)
        slots = [dict(festival_id=1, modes=[1, 4, 7], start_ts=start, end_ts=start + 60,
                      exchange_until=start + 90, npc_batch=1),
                 dict(festival_id=84, modes=[968], start_ts=start + 90, end_ts=start + 150)]
        plan = dict(action='publish', instance='spring', revision=1, rotation=slots)
        self.assertEqual((await api(**plan))['state'], 'running')
        self.assertFalse((await api(**plan))['published'])
        self.assertEqual(len(engine.candidates(28) | engine.candidates(21)), 14)
        npc = next(iter(engine.candidates(28).values()))
        await self.arrive(peer, role, 28, npc.body.position)
        await peer.wait_for(lambda: npc.guid in role.view.members, desc='festival NPC appeared')
        windows = lambda: peer.props.get('activity_open_info', {})
        await peer.wait_for(lambda: 1 in windows())
        self.assertNotIn('activity_open_info', self.snapshot(role))
        self.assertEqual(windows()[1]['active_modes'], [1, 4, 7])
        util = SimpleNamespace(get_whole_festival_time=lambda _: (), check_activity_opened=lambda _: (False, ''))
        manager = SimpleNamespace(_festival_config_cache={}, check_activity_in_time=lambda _: False)
        host = SimpleNamespace(check_is_entrance_open=lambda _: False)
        shop = SimpleNamespace(_sale_stuff_remain_time=lambda _: -1)
        date = lambda t: datetime.fromtimestamp(t, day_play.TZ)
        changed, undo = template.install(util, util, manager, host, shop, windows, engine.now, date, lambda: 1)
        self.addCleanup(undo)
        self.assertEqual(util.get_whole_festival_time(1)[1], tuple(date(now + 60).timetuple()[:6]))
        self.assertTrue(util.check_activity_opened(4)[0] and manager.check_activity_in_time(4))
        self.assertTrue(host.check_is_entrance_open({}))
        self.assertEqual(shop._sale_stuff_remain_time({'data_index': 5}), 60)
        now += 60
        await engine.tick()
        await peer.wait_for(lambda: windows().get(1, {}).get('active_modes') == [1])
        await peer.wait_for(lambda: npc.guid not in role.view.members, desc='festival NPC removed')
        self.assertFalse(engine.candidates(28) or engine.candidates(21))
        self.assertEqual(self.world.npcs, permanent)
        self.assertEqual((await self.rpc(peer, rules.SHOP, 5, 119, 1, back=rules.SHOP))[0], rules.ENDED)
        self.assertEqual(shop._sale_stuff_remain_time({'data_index': 5}), -1)
        now += 30
        await engine.tick()
        await peer.wait_for(lambda: set(windows()) == {84})
        changed()
        self.assertFalse(host.check_is_entrance_open({}))
        report = await console.execute('@festival status spring')
        self.assertEqual(report['instances']['spring']['festival_id'], 84)
        self.assertEqual((await api(action='stop', instance='spring', revision=2))['state'], 'ended')
        await peer.wait_for(lambda: not windows())
        self.assertFalse(engine._retry)

    async def test_shop_both_signatures_restore_and_realm_stock(self):
        a, buyer = await self.new_peer(0, level=109)
        b, other = await self.new_peer(1, level=109)
        for role in (buyer, other):
            await self.grant(role, 3302401, 30)
        sku = 3024007
        now = self.world.festivals.now()
        await self.world.festivals.publish('exchange', 1, festival_id=84, modes=[968],
            start_ts=now - 90, end_ts=now - 1, exchange_until=now + 120,
            dynamic_limits={sku: 2}, server_limits={sku: 3})

        async def buy(peer, *options):
            return await self.rpc(peer, rules.SHOP, 302, sku, 1, *options, back=rules.SHOP)

        self.assertEqual(await buy(a), [0, [[sku, 1]]])
        self.assertEqual(await buy(a, {'immediate_use': 0}), [0, [[sku, 1]]])
        a, buyer = await self.reconnect(a, buyer)
        self.assertEqual(a.props['festival_shop_data'][sku]['count'], 2)
        await b.wait_for(lambda: buyer.actor.guid in b.nearby, desc='reconnected buyer')
        self.assertIn(84, b.nearby[buyer.actor.guid]['activity_open_info'])
        self.assertNotIn('festival_shop_data', b.nearby[buyer.actor.guid])
        self.assertEqual(await buy(a), [mall.BUY_LIMIT, []])
        self.assertEqual(await buy(b), [0, [[sku, 1]]])
        self.assertEqual(await buy(b), [mall.BUY_LIMIT, []])
        for role, bought in ((buyer, 2), (other, 1)):
            self.assertEqual(self.item_count(role, 500594), bought)
            self.assertEqual(self.item_count(role, 3302401), 30 - 10 * bought)

    async def test_publication_crossing_the_login_snapshot(self):
        engine = self.world.festivals
        load, now = engine.login_view, engine.now()

        async def switch_before_activation(owner):
            snapshot = await load(owner)
            if engine.publications:
                await engine.stop('spring', 2)
            else:
                await engine.publish('spring', 1, festival_id=1, modes=[4], start_ts=now, end_ts=now + 600)
            return snapshot

        with patch.object(engine, 'login_view', side_effect=switch_before_activation):
            peer, role = await self.new_peer(0, level=109)
            await peer.wait_for(lambda: 1 in peer.props.get('activity_open_info', {}))
            peer, role = await self.reconnect(peer, role)
            await peer.wait_for(lambda: not peer.props.get('activity_open_info'))
            self.assertNotIn('activity_open_info', self.snapshot(role))

    async def test_2018_ring_turn_in_uses_the_existing_task_callbacks(self):
        peer, role = await self.new_peer(0, level=109)
        engine = self.world.festivals
        now = engine.now()
        await engine.publish('family', 1, festival_id=14, modes=[85], start_ts=now, end_ts=now + 600)
        with patch.object(engine.rng, 'choices', return_value=[60417]):
            self.assertEqual(await self.rpc(peer, rules.TASK, 154, back=rules.TASK + '_back'), [0])
        for number in (60417, 60418, 60419):
            task = self.tw.get('tasks', number)
            self.assertEqual(self.snapshot(role)['tasks_data']['154']['No'], number)
            scene = task['task_npc_world']
            await self.arrive(peer, role, scene, story_engine.npc_points(self.tw, scene, task['finish_npc_no'])[0])
            await peer.call('finish_npc_dialog', b'154')
            response = await self.rpc(peer, 'finish_task', b'154', back='finish_task_back')
            self.assertEqual(response, [True, 0, {'task_no': number}, b'154'])
        _, role = await self.reconnect(peer, role)
        self.assertNotIn('154', self.snapshot(role)['tasks_data'])
        self.assertEqual(self.item_count(role, 397527), 2)
        self.assertEqual(self.item_count(role, 397525), 1)

    async def test_life_suit_affordability_and_resume(self):
        peer, role = await self.new_peer(0, level=109)
        request = 'rpc_life_equips_open_suit_fangan'
        for slot, cost in enumerate((0, 100000, 150000, 250000, 400000, 500000), 1):
            self.assertEqual(self.tw.get('life_suit_unlock_cost', slot).get('fee', 0), cost)
            if cost:
                await self.edit(role, lambda s: s['base'].update(gold=cost - 1))
                self.assertEqual(await self.rpc(peer, request, back=request + '_back'), [life_skills.FANGAN_NO_GOLD])
                self.assertEqual(self.base(role)['gold'], cost - 1)
                self.assertEqual(self.snapshot(role)['life_equips_data']['life_equip_suit_open'], slot - 1)
            await self.edit(role, lambda s: s['base'].update(gold=cost))
            self.assertEqual(await self.rpc(peer, request, back=request + '_back'), [0])
            self.assertEqual(self.base(role)['gold'], 0)
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)['life_equips_data']['life_equip_suit_open'], 6)
        self.assertEqual(self.base(role)['gold'], 0)

    async def test_school_property_and_shenbing_favorite_after_login(self):
        peer, role = await self.new_peer(0, level=109, school=1)
        seller, source = await self.new_peer(1, level=109)
        keys = []

        def grant_gem(s):
            s['base']['school_change_info'] = dict(last_school=4, last_main_school=4)
            gem = artifact._diamond(self.tw, 1, 1, [3], 3168011, 0)
            keys.append(artifact._instance(s, artifact.DIAMONDS, gem))
            s[artifact.DIAMONDS]['skill_collection'][3168011] = 2
            artifact.grant(s, self.tw, 3168166, 1)

        await self.edit(role, grant_gem)
        event, = await self.rpc(peer, 'rpc_dragon_diamond_change_school_prop', keys[0], back='shenbing_do_event')
        self.assertEqual(event['errcode'], 0)
        fee = self.tw.get('shenbing_sale_setting', 1)['tanweifei_lower']
        await self.edit(source, lambda s: s['base'].update(gold=fee))
        item = await self.grant(source, 3188058)
        sale = 'rpc_shenbing_sale'
        coop.IDX_MAP[calculate_rpc_index(sale)] = sale
        await imp_p10_shenbing.sell(source.session, item, 1, 1000)
        _, code, row = await self.read_event(seller, sale)
        self.assertEqual(code, 0)
        self.assertEqual(self.base(source)['gold'], 0)
        host = self.config.server_id
        _, code, info = await self.rpc(peer, 'shenbing_sale_set_favor', row['ID'], 1, {'hostnum': host}, back=sale)
        self.assertEqual((code, info['_favor_add']['No']), (0, 3188058))
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)[artifact.DIAMONDS][keys[0]]['refine_info'], [7])
        self.assertEqual(peer.props['shenbing_sale_data']['favors_id'], [info['sale_id']])

    async def test_purchase_fill_collect_cancel_and_shop(self):
        peer, buyer = await self.new_peer(0, level=109)
        other, seller = await self.new_peer(1, level=109)
        await self.edit(buyer, lambda d: d['base'].update(gold=10000, black_coin=2000))
        item = await self.grant(seller, 301742)

        async def order(client, operation, *args):
            event, code, data = await self.rpc(client, 'market_' + operation, *args, back='rpc_market')
            self.assertEqual((event, code), (operation.encode(), 0))
            return data

        req = (await order(peer, 'pub_purchase', 301742, 2, 1000, {'pub_days': 1}))['req_id']
        await order(other, 'pub_sell', item, 1, 1000, buyer.session.entity.wire_id,
                    self.config.server_id, {'req_id': req})
        self.assertEqual(self.base(seller)['black_coin'], 920)
        peer, buyer = await self.reconnect(peer, buyer)
        self.assertEqual(peer.props['market_data']['pub_purchase'][req.decode()]['wc'], 1)
        await order(peer, 'get_pub_reward', req)
        await order(peer, 'end_pub_purchase', req, {'is_unpub': 1})
        await self.grant(buyer, 301172, 10)
        result = await self.rpc(peer, 'npcshop_exchange', 60, 509030, 1, 301172, 10, back='rpc_npcshop')
        self.assertEqual(result, [b'exchange', 0, {}])
        _, buyer = await self.reconnect(peer, buyer)
        self.assertEqual([self.item_count(buyer, n) for n in (301742, 509030, 301172)], [1, 1, 0])
        self.assertEqual(self.base(buyer)['black_coin'], 1000)

    async def test_guild_bank_and_declared_enemy(self):
        wars = await self.war_clock()
        self.enterContext(patch.object(guild, 'time', wars.time))
        peer, leader = await self.new_peer(0, level=129)
        _, enemy = await self.new_peer(1, level=129)
        level = self.tw.get('guild_declare_war', 1)['rival_guild_level']
        await self.found_guild([leader], funds=90000000, level=level, force=4)
        target = await self.found_guild([enemy], funds=90000000, level=level, force=5, seq=2)
        no = self.tw.get('guild_bank_type_stuffs', 1)['item_number'][0]
        key = await self.grant(leader, no, 2)

        async def invoke(method, *args):
            response = await self.rpc(peer, method, *args, back=method + '_back')
            self.assertEqual(response[0], 0)
            return response[-1]

        await invoke('rpc_guild_add_stuff_to_bank', key, 1)
        self.assertEqual(self.item_count(leader, no), 1)
        peer, leader = await self.reconnect(peer, leader)
        info = await invoke('rpc_get_guild_bank_stuffs_data', [1])
        slot, = info['__cc_par_bank__'][1]['bag']
        await invoke('rpc_guild_bank_give_back_stuff', slot, 1, 1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM character_emails WHERE source='p12_guild_bank'"), 1)
        wire = self.server.codec.wire(target)
        await invoke('rpc_guild_declare_war_set_enemy', wire)
        await invoke('rpc_guild_declare_war_to_other_guild', wire, 0, 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM guild_conflicts'), 1)

    async def test_zhulu_traps_and_hangup_timer(self):
        room = await self.arena_entry(pvp.MOBA)
        self.enterContext(patch.object(guild, 'time', pvp.time))
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual(room.zhulu_calculations, (120, 121))
        self.assertEqual(len(room.zhulu_traps), 8)
        self.assertEqual(room.points[1].template, self.tw.get('spaces.s24001.interactPointStuff', 1)['No'])
        await self.pvp_tick(self.tw.get('zhulu_reborn_param', 1)['guaji_delay'] + 5)
        peer, member = self.peers[0], self.members[0]
        await peer.call('battlefield_moba_add_hangup_time', 50, False)
        await peer.wait_for(lambda: getattr(member, 'hung_up', False))
        self.assertEqual(member.hangup_seconds, 5)
        await peer.call('battlefield_moba_end_hangup')
        await peer.wait_for(lambda: not member.hung_up)

    async def test_five_frozen_categories_receive_a_tip_with_no_write(self):
        peer, role = await self.new_peer(0, level=129)
        groups = defaultdict(list)
        for name, (category, signatures) in frozen.DECLARATIONS.items():
            # The four cap-only entries have their own hint, exercised by lv129_growth.
            if category == frozen.CAP_CATEGORY:
                continue
            if (0, ()) in signatures and name not in frozen._PARTY:
                groups[category].append(name)
        rng = Random(631179)
        choices = [(key, rng.choice(sorted(names))) for key, names in sorted(groups.items())]
        self.assertEqual(len(choices), 5)
        before, rev = self.snapshot(role), role.actor.properties.revision
        for _, name in choices:
            self.assertEqual(await self.rpc(peer, name, back='rpc_notice_pop'), [frozen.CLOSED, []])
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(role.actor.properties.revision, rev)
        self.assertFalse(self.mgr.instances)
        log = (self.config.runtime / 'logs/world.jsonl').read_text().splitlines()
        rows = [json.loads(line) for line in log if 'frozen_feature_rejected' in line]
        self.assertEqual([(r['category_name'], r['rpc_name']) for r in rows], choices)


class Instances(battle.Case):
    """Control room time only. Use the merged route table, combat, team and SQLite."""
    offer, accepted = battle.Rescue.offer, battle.Rescue.accepted

    @classmethod
    def setUpClass(cls):
        battle.setUpModule()
        cls.routes = Registry().current

    async def rpc(self, player, name, *args):
        method = self.routes.by_name[name]
        n, keywords = method.wire_signatures[0]
        method.match_keywords(n, dict(zip(keywords, args[n:], strict=True)))
        return await method.handler(player.session, name, args)

    async def test_two_sided_rescue_and_restart(self):
        caller, helper, _ = await self.accepted()
        self.world.now = self.rooms.rescues.pending[battle.pid(helper)].ready_at
        action = 'instance_rescue_success'
        self.assertTrue(all(await asyncio.gather(self.rpc(caller, action, 0, b''),
                                                 self.rpc(helper, action, 1, b''))))
        restored = await self.relogin(caller)
        self.assertGreater(battle.root(restored, 'attr')['HP'], 0)
        self.assertEqual(self.read(restored, 'instance_data')['rescued_week'],
                         battle.dungeon.weekly_reset_ts(self.world.now))
        self.assertFalse(await self.rpc(restored, action, 0, b''))

    async def test_assist_and_authoritative_boss_damage(self):
        a, b = await self.roster()
        inst = self.instance([a, b], 2042)
        target = self.boss(inst)
        await self.edit(a, lambda s: self.rooms.consume_boss(s, inst.spaceno, target.template, self.world.now))
        self.assertTrue(await self.rpc(b, 'instance_team_get_teammate_boss_reward_assist_num'))
        _, _, counts = battle.events(b, battle.service._MODE)[-1]
        self.assertEqual((counts[battle.pid(a)][target.template], counts[battle.pid(b)][target.template]), (1, 0))
        cast = await self.begin(a, target, 101)
        reported = [battle.pid(a), cast.row['id'], b'101_1_10101', list(target.body.position),
                    target.body.yaw, [[target.entity.wire_id]], []]
        hp = target.body.attrs['HP']
        self.assertFalse(await self.rpc(b, 'combat_avatar_hit', reported))
        self.assertTrue(await self.rpc(a, 'combat_avatar_hit', reported))
        self.assertFalse(await self.rpc(a, 'combat_avatar_hit', reported))
        await self.tick(a, b)
        damage = hp - target.body.attrs['HP']
        self.assertGreater(damage, 0)
        self.assertEqual(battle.root(a, 'damage_stat_data')['xps']['sum_damage'], damage)
        self.assertFalse(inst.settled_bosses)
