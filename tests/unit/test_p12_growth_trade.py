"""TW 63.1.1.79 P12-B1. Local Python, real RPC encoding and temporary SQLite."""
import asyncio
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest import mock

from generated import common_pb2 as pb
from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_life_craft, imp_p12_growth_trade as member
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, day_play, diamonds, equipment, equip_gems, equip_upgrade
from hjyy.services import life_skills, mounts, qinggong
from hjyy.services import p10_shenbing as artifact, p12_growth_trade_gaps as svc
from hjyy.services import shop, silver_bank, trade
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.services.visibility import Actor
from hjyy.sync import p7_life_craft, p10_shenbing, p12_growth_trade as sync, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from tests.unit import test_trade_auction_p6b as support

SCHEMA = sync.extend(CATALOG)
SQL = (ROOT / 'migrations/016_p12_growth_trade.sql').read_text()
OPEN = 'rpc_life_equips_open_suit_fangan'
LIFE = p7_life_craft.LIFE_EQUIPS
# Verified local-only rows. Cross-server goods require serve_level 160.
OFFERS = {'peddler': (301005, 10000, 'silver'), 'market': (301742, 1000, 'black_coin')}
NPC = (60, 509030, 1, 301172, 10)  # npcshop_items[486]


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_rpc_contracts_and_permissions(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(member.ROUTES), 32)
        indirect = set()
        for name, route in member.ROUTES.items():
            evidence = catalog.get(calculate_rpc_index(name))
            self.assertEqual(route.requires, 'catalog')
            if evidence:
                self.assertIn('C2S', evidence.directions)
                self.assertEqual(route.signatures, set(evidence.sampled_arities))
            else:
                indirect.add(name)
        self.assertEqual(indirect, {*member._ORDERS, member._ALARM, member._CUSTOM,
                                    member._SILVER, 'rpc_enter_sea_dive'})
        self.assertEqual(member.ROUTES[member._TRANSFER].wire_signatures, ((3, ('callback_id',)),))
        with mock.patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)
        old = {sync.ALARM: {'switch': 0}, sync.PLANS: {'max_fangan': 2}}
        sync.restore(old)
        clone = deepcopy(old)
        sync.restore(old)
        self.assertEqual(old, clone)
        self.assertEqual(old[sync.ALARM]['switch'], 0)
        self.assertEqual(old[sync.PLANS]['max_fangan'], 2)
        self.assertNotIn(sync.LOCAL, SCHEMA.project(old, View.OWNER))
        self.assertNotIn(sync.FAVORS, SCHEMA.project(old, View.STORE))
        self.assertFalse(SCHEMA.project(old, View.OBSERVER))

    def test_missing_suit_table_and_missing_fee_are_not_free(self):
        tw = self.tw
        state = {LIFE: {'life_equip_suit_open': 1}, 'base': {'gold': 100000}}
        row = tw.get('life_suit_unlock_cost', 2)
        for partial in ({}, {'life_suit_unlock_cost': {2: {'id': row['id']}}}):
            before = deepcopy(state)
            self.assertEqual(life_skills.open_suit_fangan(state, TwData(partial)),
                             life_skills.FANGAN_NO_EXISTS)
            self.assertEqual(before, state)

    def test_reward_switch_weekday_window_and_never_synthesize_350112(self):
        tw = self.tw
        sat = int(datetime(2026, 12, 26, 5, tzinfo=day_play.TZ).timestamp())
        self.assertEqual(svc.reward_row(tw, 52053, sat - 1), tw.get('rewards', 52053))
        self.assertEqual(svc.reward_row(tw, 52053, sat), tw.get('rewards_switch', '52053_0'))
        start, end = map(svc._timestamp, tw.get('rewards_switch_index', 'index')[83010][0][1])
        self.assertNotIn('sid', svc.reward_row(tw, 83010, start - 1))
        self.assertEqual(svc.reward_row(tw, 83010, start)['sid'], '83010_0')
        self.assertNotIn('sid', svc.reward_row(tw, 83010, end))
        with self.assertRaises(TableError):
            svc.reward_row(tw, 350112, sat)

    def test_growth_panel_does_not_grant_exp(self):
        tw = self.tw
        base = dict(level=129, exp=tw.level_start(129))
        before = base.copy()
        start = svc._timestamp(tw.get('player_pursue_exp_consts', 1)['start_time'])
        self.assertEqual(svc.experience_view(tw, base, start - 1)['pursue_percent'], 0)
        result = svc.experience_view(tw, base, support.MORNING)
        self.assertEqual(result['routine_max'], tw.get('player_max_exp', 129)['routine_exp_max_init'])
        factor = tw.get('player_pursue_exp_factor', 3000)['Times']
        self.assertEqual(result['pursue_percent'], (factor - 1) * 100)
        self.assertEqual(base, before)
        base['rebirth_level'] = 1
        self.assertEqual(svc.experience_view(tw, base, support.MORNING)['pursue_percent'], 0)

    def test_shared_world_cooldowns_and_empty_state_transitions(self):
        tw = self.tw
        pair = tw.get('bigjianghu_trigger_invert', 'npc_gift_22821_360004')['trigger_id_list']
        match = (None, 22821, 360004)
        self.assertFalse(svc.cooling_group(tw, 'npc_gift', match, {pair[0]: 100}, 99))
        self.assertTrue(svc.cooling_group(tw, 'npc_gift', match, dict.fromkeys(pair, 100), 99))
        self.assertFalse(svc.cooling_group(tw, 'npc_gift', match, dict.fromkeys(pair, 100), 100))
        self.assertIsNone(svc.status_edge(tw, '', ''))
        self.assertEqual(tw.get('world_common_new_status_state', 'status_state'), ())

    def test_quest_scene_and_preview_sources(self):
        tw = self.tw
        self.assertEqual(svc.main_chain(tw, 1, 15229), (1, 0))
        self.assertEqual(svc.task_presentation(tw, 2101)['actions'][0]['npc_no'], 2001)
        self.assertEqual(svc.task_presentation(tw, 15249)['visibility_checks'], (60137,))
        self.assertFalse(set(tw.rows['task_hide_server_npc']) & set(tw.rows['tasks']))
        self.assertEqual(svc.task_presentation(tw, 1, 2000)['blackboard'], {})
        for no, scene in ((2822, 4902), (2823, 4903)):
            self.assertEqual(tw.get('tasks', no)['fetch_space_no'], scene)
            entry = svc.scene_event(tw, scene, 1)
            self.assertEqual(entry['quest']['serial_id'], 10001)
            self.assertEqual([row['serial_id'] for row in entry['follow']], [3, 11])
        self.assertNotEqual(svc.scene_event(tw, 4902, 1)['quest']['details'],
                            svc.scene_event(tw, 4903, 1)['quest']['details'])
        monster = svc.scene_event(tw, 19286, 1)
        self.assertFalse(monster['loaded'])
        self.assertEqual(monster['monster']['monster_no'], 8089)

    def test_school_mappings_and_nonpaying_quotes(self):
        tw = self.tw
        self.assertEqual(svc.plan_cost(tw, 'diamond', 1), (0, ()))
        self.assertEqual([svc.plan_cost(tw, 'diamond', n)[0] for n in range(2, 6)],
                         [100000, 500000, 1000000, 3000000])
        self.assertEqual(svc.plan_cost(tw, 'refine', 2), (500000, ((304003, 200),)))
        view = svc.school_conversion(dict(base=dict(school=3, level=109,
                                                    school_change_info={'last_school': 1})), tw)
        self.assertEqual(view['books'][320001], (320012, 301644, 150))
        self.assertEqual(view['refine'][2], 3)
        self.assertEqual(view['refine'][3], 2)
        for book in view['books']:
            result = svc.book_refine_spec(tw, book)
            self.assertEqual(result['pieces'][0], tw.get('secret_book', book)['piece_type'])
            self.assertTrue(result['weights'] and result['options'])
        self.assertEqual(svc.gem_conversion(tw, 1, 3, {303162: 1}), ({303162: 303163}, 3072000, 1))
        with self.assertRaises(trade.Refused):
            svc.gem_conversion(tw, 1, 3, {303162: 10})

    def test_weapon_identity_ring_and_home_gate(self):
        tw = self.tw
        self.assertTrue(svc.valid_weapon_point(tw, 1, 101, 1, 101101))
        self.assertFalse(svc.valid_weapon_point(tw, 1, 101, 2, 101101))
        self.assertFalse(svc.valid_weapon_point(tw, 1, 101, 2, 101204))
        ring = svc.weapon_ring({'base': {'level': 129, 'school': 1}}, tw, 101, 1)
        self.assertEqual(ring['points'][101101]['cost'], tw.get('bingqiku_points', 101101)['cost'])
        self.assertEqual(ring['gate'], 0)
        self.assertFalse(ring['unlocked'])

    def test_only_confirmed_orb_scores_affect_the_matching_refine_slot(self):
        value = self.tw.get('dragon_diamond_refine', 1)['xilian_num']
        weapon = {'prob_list_new': {1: {0: 100}}}
        self.assertEqual(svc.orb_attribute(self.tw, weapon, 1, 0, value), value)
        weapon['prob_list'] = weapon.pop('prob_list_new')
        self.assertEqual(svc.orb_attribute(self.tw, weapon, 1, 0, value), value * 3 // 2)
        self.assertEqual(svc.orb_attribute(self.tw, weapon, 2, 0, value), value)
        self.assertEqual(svc.orb_attribute(self.tw, weapon, 1, 1, value), value)
        weapon['prob_list'][1][0] = 1
        self.assertEqual(svc.orb_attribute(self.tw, weapon, 1, 0, value), value + 1)

    def test_limited_jade_promotion_boundaries_and_already_awarded_grades(self):
        from hjyy.services import b1_equip_combat as b1
        tw = self.tw
        event = tw.get('shenbing_prob_up', 1)
        start, end = (artifact._timestamp(event[k]) for k in ('up_start_time', 'up_end_time'))
        for grade, step, cap in tw.get('zlz_prob_up', 1)['give_mode']:
            bag = {'forge_send_extra_zlz': {}}
            self.assertEqual(b1.orb_compose_bonus(tw, bag, start - 1, grade, step), 0)
            self.assertFalse(bag['forge_send_extra_zlz'])
            self.assertEqual(b1.orb_compose_bonus(tw, bag, start, grade, step - 1), 0)
            self.assertEqual(b1.orb_compose_bonus(tw, bag, start, grade, 1), 1)
            self.assertEqual(b1.orb_compose_bonus(tw, bag, end, grade, step * cap), cap - 1)
            self.assertEqual(b1.orb_compose_bonus(tw, bag, end, grade, step), 0)
            self.assertEqual(bag['forge_send_extra_zlz'][grade], step * cap)
            self.assertEqual(b1.orb_compose_bonus(tw, {}, end + 1, grade, step), 0)

    def test_active_orb_tier_excludes_unconfirmed_results_and_auto_sale_is_only_a_quote(self):
        from hjyy.services import b1_equip_combat as b1
        tw = self.tw
        rule = tw.get('zlz_passive_skill', 1)
        weapon = dict(dragon_diamonds_info={i: artifact._hole(i) for i in tw.rows['shenbing_hole_config']})
        # Use real per-hole limits to reach the first grade exactly.
        misc = tw.get('longshouyu_newsys_cuiling', 1)
        slots = misc['zhuoling_num']
        maximum = tw.get('longshouyu_newsys_baozhuxilian', 4)['max_percent']
        full, left = divmod(rule['zhuoling_point'], slots * maximum)
        self.assertEqual(left, 0)
        weapon['prob_list_new'] = {k: dict.fromkeys(range(slots), maximum) for k in range(1, full+1)}
        self.assertIsNone(b1.orb_passive(tw, weapon))
        weapon['prob_list'] = weapon.pop('prob_list_new')
        gem = artifact._diamond(tw, 1, 1, [4], 0, 0)
        state = {'base': {'level': 109}, artifact.WORN: weapon, artifact.DIAMONDS: {'capacity': 1}}
        key = artifact._instance(state, artifact.DIAMONDS, gem)
        before = deepcopy(state)
        details = b1.artifact_details(state, tw)
        self.assertEqual(details['zhuoling']['skill'], rule['skill_no'])
        self.assertTrue(details['jade'][key]['auto_sell'])
        self.assertEqual(state, before)
        self.assertEqual(artifact.bonuses(state, tw)['HP_MAX'],
                         tw.get('buffs', f"{details['zhuoling']['buffs'][0]}_1")['HP_MAX'])
        state[artifact.DIAMONDS][key]['refine_info'].append(1)
        self.assertFalse(b1.artifact_details(state, tw)['jade'][key]['auto_sell'])

    def test_full_indices_preserve_real_rows(self):
        tw = self.tw
        seen = set()
        for number, windows in tw.get('rewards_switch_index', 'index').items():
            for sid, dates, days in windows:
                row = tw.get('rewards_switch', sid)
                self.assertEqual((row['sid'], row['id']), (sid, number))
                self.assertEqual((row.get('reward_replace_time'), row.get('reward_replace_weekday')),
                                 (dates, days))
                seen.add(sid)
        self.assertEqual(seen, set(tw.rows['rewards_switch']))
        for book in tw.rows['secret_book']:
            spec = svc.book_refine_spec(tw, book)
            self.assertTrue(spec['gold'] > 0 and all(low <= high for _, low, high, _ in spec['options']))
        for book, item in tw.rows['bingqiku_weapons'].items():
            for ring in range(1, 4):
                for point in item.get(f'c{ring}_points_data', ()):
                    self.assertTrue(svc.valid_weapon_point(tw, item['school_id'], book, ring, point))
        for item, row in tw.rows['shenbing_sale_items'].items():
            self.assertEqual(row, tw.get('shenbing_shop_stuffs', row['id']))
            self.assertEqual(row['stuff_no'], item)
        for school in tw.get('school_change_data', 1)['school_id']:
            for other in tw.get('school_change_data', 1)['school_id']:
                if school != other:
                    self.assertEqual(len(svc.school_books(tw, school, other)), 4)
        for no, row in tw.rows['npcshop_no_index'].items():
            self.assertIn(row['goods_no'], tw.get('npcshop_stuffs', no)['items_no'])
            self.assertEqual(tw.get('npcshop_items', row['goods_no'])['prop_equip_no'], no)


class GrowthTrade(unittest.IsolatedAsyncioTestCase):
    """The P6 harness uses real World.change_locked, Checkpoints, and IDs."""
    setUpClass = classmethod(support.TradeCase.setUpClass.__func__)
    tearDown = support.TradeCase.tearDown
    player = support.TradeCase.player
    connect = support.TradeCase.connect
    edit = support.TradeCase.edit
    give = support.TradeCase.give
    give_gear = support.TradeCase.give_gear
    state = support.TradeCase.state
    stall = support.TradeCase.stall
    base = support.TradeCase.base
    wire = support.TradeCase.wire
    query = support.TradeCase.query
    count = support.TradeCase.count

    async def asyncSetUp(self):
        await support.TradeCase.asyncSetUp(self)
        await self.db.chat(lambda db: db.executescript(SQL))
        self.world.app.gaps.record = mock.Mock()

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base)
        def restore(state):
            self.normal_items.initialize(state)
            equipment.initialize(state, self.tw)
            diamonds.DiamondItems.load(self.tw).initialize(state)
            silver_bank.begin(state, self.tw, self.now)
            support.sync.initialize(state, self.tw)
            p7_life_craft.initialize(state, self.tw)
            p10_shenbing.restore(state)
            state.setdefault('fair_lunjian', {})
            qinggong.initialize(state, self.tw, self.now)
            mounts.initialize(state, self.tw, char.spaceno, self.now)
            sync.restore(state)
        restore(data)
        for kind in svc.SHOPS.values():
            await self.db.chat(svc.project_purchases, kind, char.id, data[kind.root])
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data, post_restore=restore)

    async def relogin(self, player):
        again = await support.TradeCase.relogin(self, player)
        again.base = player.base
        return again

    async def send(self, player, name, *values, **kwargs):
        method = (imp_life_craft.ROUTES if name == OPEN else member.ROUTES)[name]
        args, keywords = decode_args(encode_args(values, kwargs))
        args += [keywords[k] for k in method.match_keywords(len(args), keywords)]
        start = len(player.session.sent)
        await method.handler(player.session, name, args)
        return [(rpc, support.text(payload)) for rpc, payload in player.session.sent[start:]
                if rpc != 'properties']

    async def purchase_call(self, player, name, *args, code=0):
        before = self.state(player)
        replies = await self.send(player, name, *args)
        self.assertEqual(len(replies), 1)
        rpc, (event, actual, data) = replies[0]
        shop_name, operation = name.split('_', 1)
        self.assertEqual((rpc, event, actual), ('rpc_' + shop_name, operation, code))
        if code:
            self.assertEqual(self.state(player), before)
        return data

    async def test_life_suit_fees_and_restart(self):
        total = sum(row.get('fee', 0) for row in self.tw.rows['life_suit_unlock_cost'].values())
        player = await self.player(level=109, gold=total)
        for opened, fee in enumerate((0, 100000, 150000, 250000, 400000, 500000), 1):
            total -= fee
            self.assertEqual(await self.send(player, OPEN), [(OPEN + '_back', [0])])
            self.assertEqual(self.base(player)['gold'], total)
            player = await self.relogin(player)
            self.assertEqual(self.state(player)[LIFE]['life_equip_suit_open'], opened)
            self.assertEqual(self.base(player)['gold'], total)
        self.assertEqual(await self.send(player, OPEN), [(OPEN + '_back', [life_skills.FANGAN_LIMIT])])

    async def test_life_suit_insufficient_rollback(self):
        p = await self.player(level=109, gold=99999)
        await self.send(p, OPEN)
        before = self.state(p)
        self.assertEqual(await self.send(p, OPEN), [(OPEN + '_back', [life_skills.FANGAN_NO_GOLD])])
        self.assertEqual(self.state(await self.relogin(p)), before)

    async def post(self, buyer, kind='market', n=2, days=1, code=0):
        no, price, _ = OFFERS[kind]
        result = await self.purchase_call(buyer, kind + '_pub_purchase', no, n, price,
                                          {'pub_days': days}, code=code)
        return result.get('req_id')

    async def fill(self, kind, buyer, seller, key, req, count=1, *, code=0):
        no, price, _ = OFFERS[kind]
        return await self.purchase_call(seller, kind + '_pub_sell', key, count, price,
                                        self.wire(buyer), support.HOST, {'req_id': req}, code=code)

    async def test_market_and_peddler_partial_sale_collect_cancel_and_relogin(self):
        for kind, (no, price, currency) in OFFERS.items():
            with self.subTest(shop=kind):
                buyer = await self.player(level=109, gold=10000, **{currency: 2 * price})
                seller = await self.player(level=109)
                key = await self.give(seller, no)
                req = await self.post(buyer, kind)
                self.assertEqual(self.base(buyer)[currency], 0)
                self.assertEqual(self.base(buyer)['gold'], 0)
                self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase']['pub_times'], 1)
                self.assertNotIn(kind + '_data', self.state(buyer))
                self.assertEqual(self.stall(buyer, kind + '_data')['pub_purchase'][req]['wc'], 2)
                result = await self.fill(kind, buyer, seller, key, req)
                self.assertEqual(result, dict(req_id=req, price=price, count=1))
                self.assertEqual(self.base(seller)[currency], price * 92 // 100)
                self.assertEqual(self.count(seller, no), 0)
                order = self.stall(buyer, kind + '_data')['pub_purchase'][req]
                self.assertEqual((order['wc'], order['buy_sales']), (1, [{'count': 1}]))
                await self.purchase_call(buyer, kind + '_end_pub_purchase', req,
                                         {'is_unpub': 1}, code=svc.TAKE_FIRST)
                await self.db.chat(lambda db: db.executescript(SQL))
                buyer = await self.relogin(buyer)
                self.assertEqual(self.stall(buyer, kind + '_data')['pub_purchase'][req], order)
                await self.purchase_call(buyer, kind + '_get_pub_reward', req)
                await self.purchase_call(buyer, kind + '_get_pub_reward', req, code=svc.NO_FILL)
                await self.purchase_call(buyer, kind + '_end_pub_purchase', req, {'is_unpub': 1})
                await self.purchase_call(buyer, kind + '_end_pub_purchase', req, {}, code=svc.OUT)
                buyer = await self.relogin(buyer)
                self.assertEqual(self.base(buyer)[currency], price)
                self.assertEqual(self.count(buyer, no), 1)
                self.assertNotIn(req, self.stall(buyer, kind + '_data')['pub_purchase'])

    async def test_concurrent_sellers_cannot_fill_last_unit_twice(self):
        buyer = await self.player(level=109, black_coin=1000)
        req = await self.post(buyer, n=1)
        sellers = [await self.player(level=109) for _ in range(2)]
        keys = [await self.give(p, 301742) for p in sellers]
        # Force both reads to see the unfilled request before either edit.
        arrived, gate = [], asyncio.Event()
        prepare = svc.Purchase.prepare

        async def overlap(order, app, args):
            await prepare(order, app, args)
            arrived.append(order.order['remaining'])
            if len(arrived) == 2:
                gate.set()
            await asyncio.wait_for(gate.wait(), timeout=5)

        with mock.patch.object(svc.Purchase, 'prepare', overlap):
            calls = [self.send(p, 'market_pub_sell', key, 1, 1000, self.wire(buyer),
                               support.HOST, {'req_id': req}) for key, p in zip(keys, sellers)]
            replies = await asyncio.gather(*calls)
        self.assertEqual(arrived, [1, 1])
        self.assertCountEqual([r[0][1][1] for r in replies], [0, svc.OUT])
        self.assertEqual(sum(self.count(p, 301742) for p in sellers), 1)
        self.assertEqual(sum(self.base(p)['black_coin'] for p in sellers), 920)
        self.assertEqual(await self.query('SELECT COUNT(*) FROM p12_purchase_fill'), [(1,)])
        await self.purchase_call(buyer, 'market_get_pub_reward', req)
        await self.purchase_call(buyer, 'market_get_pub_reward', req, code=svc.OUT)
        self.assertEqual(self.count(buyer, 301742), 1)

    async def test_stale_order_cannot_refund_escrow_after_a_sale(self):
        buyer = await self.player(level=109, black_coin=2000)
        seller = await self.player(level=109)
        req = await self.post(buyer)
        key = await self.give(seller, 301742)
        challenge = svc.Purchase(self.tw, trade.MARKET, 'end_pub_purchase',
                                 trade.owner_of(buyer), self.now, True)
        args = (req, {'is_unpub': 1})
        await challenge.prepare(self.world.app, args)
        await self.fill('market', buyer, seller, key, req)
        before = self.state(buyer)

        def cancel(state):
            challenge.change(state, args)
            return b'cancel'

        async with buyer.lock:
            with self.assertRaises(svc.Refused):
                await self.world.change_locked(buyer, new_id().hex(), cancel, extra_commit=challenge.commit)
        self.assertEqual(before, self.state(buyer))
        self.assertEqual(self.base(await self.relogin(buyer))['black_coin'], 0)
        self.assertEqual(await self.query('SELECT remaining,closed FROM p12_purchase'), [(1, 0)])

    async def test_publish_bad_host_wrong_seller_price_binding_and_level(self):
        poor = await self.player(level=109, gold=9999, silver=20000)
        await self.post(poor, 'peddler', code=trade.ERR_LACK_GOLD)
        self.assertEqual(await self.query('SELECT COUNT(*) FROM p12_purchase'), [(0,)])
        buyer = await self.player(level=109, silver=20000)
        await self.purchase_call(buyer, 'peddler_pub_purchase', 100155, 1, 5000,
                                 {'pub_days': 1}, code=svc.NO_PURCHASE)
        await self.purchase_call(buyer, 'peddler_pub_purchase', 301005, 1, 10001,
                                 {'pub_days': 1}, code=svc.PRICE)
        await self.post(buyer, 'peddler', n=1000, code=svc.COUNT)
        await self.post(buyer, 'peddler', days=2, code=svc.INVALID)
        req = await self.post(buyer, 'peddler')
        seller = await self.player(level=109)
        key = await self.give(seller, 301005)
        for price, host, pid, code in (
                (10000, support.HOST + 1, self.wire(buyer), svc.NO_PURCHASE),
                (10000, support.HOST, self.wire(seller), svc.OUT),
                (10001, support.HOST, self.wire(buyer), svc.PRICE)):
            await self.purchase_call(seller, 'peddler_pub_sell', key, 1, price, pid, host,
                                     {'req_id': req}, code=code)
        await self.fill('peddler', buyer, buyer, key, req, code=svc.SELF)
        await self.edit(seller, lambda s: s[svc.NORMAL_BAG][key].update(bind=1))
        await self.fill('peddler', buyer, seller, key, req, code=trade.ERR_CANNOT_SELL_PEDDLER)
        low = await self.player(level=19, silver=20000)
        await self.post(low, 'peddler', code=trade.ERR_LACK_LEVEL)
        self.assertEqual(self.count(seller, 301005, 1), 1)

    async def test_weekly_limit_is_shared_and_expired_order_refunds_once(self):
        buyer = await self.player(level=109, black_coin=30000, silver=30000)
        req = await self.post(buyer, 'peddler', n=1)
        seller = await self.player(level=109)
        key = await self.give(seller, 301005)
        for _ in range(4):
            await self.post(buyer, 'market')
        await self.post(buyer, 'peddler', n=1, code=svc.QUOTA)
        self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase']['pub_times'], 5)
        await self.purchase_call(buyer, 'peddler_end_pub_purchase', req, {'is_unpub': 0}, code=svc.INVALID)
        self.now += 86401
        await self.fill('peddler', buyer, seller, key, req, code=svc.OUT)
        await self.purchase_call(buyer, 'peddler_end_pub_purchase', req, {'is_unpub': 0})
        self.assertEqual(self.base(buyer)['silver'], 30000)
        self.now = svc._next_week(self.tw, self.now)
        buyer = await self.relogin(buyer)
        await self.post(buyer)
        self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase']['pub_times'], 1)

    async def test_lost_reply_and_same_frame_replay(self):
        p = await self.player(level=109, black_coin=10000)
        p.session.frame_number = 1
        p.session.session_id = new_id().hex()
        original = p.session.reply
        with mock.patch.object(p.session, 'reply', side_effect=ConnectionError('lost')):
            with self.assertRaises(ConnectionError):
                await self.post(p)
        self.assertEqual(self.base(p)['black_coin'], 8000)
        req = await self.post(p)
        self.assertEqual(await self.post(p), req)
        self.assertEqual(await self.query('SELECT req_id FROM p12_purchase'), [(req,)])
        self.assertEqual(self.base(p)['black_coin'], 8000)
        await self.post(p, n=1, code=svc.INVALID)
        self.assertEqual(p.session.reply, original)
        p.session.frame_number += 1
        with mock.patch.object(p.session, 'reply', side_effect=ConnectionError('lost')):
            with self.assertRaises(ConnectionError):
                await self.post(p, n=1)
        p = await self.relogin(p)
        self.assertEqual(self.base(p)['black_coin'], 7000)
        await member.confirm_snapshot(p.session, trade.owner_of(p), p.actor.properties.revision)
        self.assertFalse(await self.db.pending(trade.owner_of(p)))

    async def test_offline_buyer_and_full_bag_keep_fill(self):
        buyer = await self.player(level=109, black_coin=1000)
        seller = await self.player(level=109)
        req = await self.post(buyer, n=1)
        key = await self.give(seller, 301742)
        self.world.players.pop(buyer.actor.guid)
        await self.fill('market', buyer, seller, key, req)
        buyer = await self.relogin(buyer)
        self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase'][req]['buy_sales'], [{'count': 1}])
        size = self.tw.get('stuff_items', 301705)['wraplimit']
        await self.give(buyer, 301705, self.tw.get('stuff_config', 31)['initial_num'] * size)
        await self.purchase_call(buyer, 'market_get_pub_reward', req, code=trade.ERR_BAG_NORMAL_FULL)
        self.assertEqual(await self.query('SELECT claimed FROM p12_purchase_fill'), [(0,)])
        iid = next(iter(dict(svc.item_entries(self.state(buyer)['jingmai_stuffs_data']))))
        await self.edit(buyer, lambda s: s['jingmai_stuffs_data'].pop(iid))
        await self.purchase_call(buyer, 'market_get_pub_reward', req)
        self.assertEqual(self.count(buyer, 301742), 1)

    async def test_npcshop_indexes_daily_limit_and_restart(self):
        player = await self.player(level=109)
        await self.give(player, 301172, 20)
        for args, code in (((60, 509030, 1, 301172, 1), shop.FORBIDDEN),
                           ((82, 509030, 1, 301172, 10), shop.FORBIDDEN),
                           ((60, 509030, 0, 301172, 0), shop.INVALID)):
            before = self.state(player)
            self.assertEqual(await self.send(player, 'npcshop_exchange', *args),
                             [('rpc_npcshop', ['exchange', code, {}])])
            self.assertEqual(self.state(player), before)
        self.assertEqual(await self.send(player, 'npcshop_exchange', *NPC),
                         [('rpc_npcshop', ['exchange', 0, {}])])
        restored = await self.relogin(player)
        self.assertEqual(self.count(restored, 509030), 1)
        self.assertEqual(self.count(restored, 301172), 10)
        self.assertEqual(self.stall(restored, 'npcshop_data')[486], dict(ID=486, count=1))
        self.assertEqual(await self.send(restored, 'npcshop_exchange', *NPC),
                         [('rpc_npcshop', ['exchange', shop.LIMIT, {}])])
        self.now += 86400
        self.assertEqual(await self.send(restored, 'npcshop_refresh'), [('rpc_npcshop', ['refresh', 0, {}])])
        self.assertEqual(self.stall(restored, 'npcshop_data'), {})
        await self.send(restored, 'npcshop_exchange', *NPC)
        self.assertEqual(self.count(restored, 509030), 2)
        self.assertEqual(self.count(restored, 301172), 0)
        self.now += 86400
        previous = self.state(restored)
        self.assertEqual(await self.send(restored, 'npcshop_exchange', *NPC),
                         [('rpc_npcshop', ['exchange', svc.EXCHANGE_LACK, {}])])
        self.assertEqual(self.state(restored), previous)

    async def test_npcshop_full_bag_rolls_back_material_and_counter(self):
        player = await self.player(level=109)
        await self.give(player, 301172, 20)
        await self.give(player, 301005, (self.normal_items.slots - 1) *
                        self.tw.get('stuff_items', 301005)['wraplimit'])
        before = self.state(player)
        self.assertEqual(await self.send(player, 'npcshop_exchange', *NPC),
                         [('rpc_npcshop', ['exchange', trade.ERR_BAG_NORMAL_FULL, {}])])
        self.assertEqual(self.state(player), before)
        self.assertEqual(self.state(await self.relogin(player)), before)

    async def test_silver_wallet_preference_fallback_and_bank_daily_limit(self):
        player = await self.player(level=109, gold=0, silver=30)
        await self.edit(player, lambda s: s[silver_bank.BANK].update(principal=50))
        for source, count, left, bank in ((2, 10, 20, 50), (21, 55, 15, 0), (21, 15, 0, 0)):
            result = await self.send(player, member._SILVER, 3, source, count)
            expected = dict(to_type=3, from_type=source, from_num=count, to_num=count * 100)
            self.assertEqual(result, [('rpc_money_exchange_back', [0, expected])])
            self.assertEqual(self.base(player)['silver'], left)
            self.assertEqual(self.state(player)[silver_bank.BANK]['principal'], bank)
        player = await self.relogin(player)
        self.assertEqual(self.base(player)['gold'], 8000)
        self.assertEqual(self.state(player)[silver_bank.BANK]['day_exchanged'], 50)
        before = self.state(player)
        self.assertEqual(await self.send(player, member._SILVER, 3, 21, 1),
                         [('rpc_money_exchange_back', [trade.ERR_LACK_SILVER, {}])])
        self.assertEqual(self.state(player), before)
        limit = self.tw.get('silver_bank_setting', 1)['day_limit']
        await self.edit(player, lambda s: s[silver_bank.BANK].update(principal=1, day_exchanged=limit))
        before = self.state(player)
        self.assertEqual(await self.send(player, member._SILVER, 3, 21, 1),
                         [('rpc_money_exchange_back', [silver_bank.ERR_SILVER_BANK_WITHDRAW_LIMIT, {}])])
        self.assertEqual(self.state(player), before)

    async def test_smith_returns_only_original_iron_purchases_and_never_gifts(self):
        p = await self.player(level=120, gold=0)
        # NPC 21026 button 2, combined with npcshop_items 2158 and 2159.
        await self.edit(p, lambda s: s['base'].update(weapon_coins=60))
        for args in ((21026, 3113001, 2, 33, 10), (21026, 3113002, 1, 33, 50)):
            self.assertEqual(await self.send(p, 'npcshop_exchange', *args),
                             [('rpc_npcshop', ['exchange', 0, {}])])
        p = await self.relogin(p)
        self.assertEqual(self.base(p)['weapon_coins'], 0)
        keys = {it['No']: k for k, it in svc.item_entries(self.state(p)[sync.XINDE])}
        first, second = keys[3113001], keys[3113002]
        self.assertEqual(self.stall(p, sync.XINDE)[first]['wc'], 2)
        self.assertNotIn('_paid_count', self.stall(p, sync.XINDE)[first])
        self.assertNotIn(sync.XINDE, p.actor.properties.snapshot(View.OBSERVER))
        before = self.state(p)
        for args in ((1, {first: 2, second: 2}), (1, {first: -1}), (2, {first: 1})):
            response = await self.send(p, member._BULK, *args)
            self.assertEqual(response[0][0], 'rpc_stuff_operation_back')
            self.assertNotEqual(response[0][1][1], 0)
            self.assertEqual(self.state(p), before)
        self.assertEqual(await self.send(p, member._SINGLE, 1, first, 1),
                         [('rpc_stuff_operation_back', [19, 0, dict(way_id=1, ID=first, count=1, money=5)])])
        selected = {first: 1, second: 1}
        self.assertEqual(await self.send(p, member._BULK, 1, selected),
                         [('rpc_stuff_operation_back', [19, 0, dict(way_id=1, ID_2_count=selected)])])
        p = await self.relogin(p)
        self.assertEqual(self.base(p)['weapon_coins'], 60)
        self.assertEqual(self.base(p)['gold'], 0)
        self.assertEqual(self.stall(p, 'npcshop_data')[2158]['count'], 2)
        self.assertEqual((await self.send(p, member._BULK, 1, selected))[0][1][1], shop.BAD_ID)
        gift = new_id().hex()
        await self.edit(p, lambda state: state[sync.XINDE].update(
            {gift: dict(No=3113001, index=1, wrap_count=1, bind=0)}))
        reply = await self.send(p, member._SINGLE, 1, gift, 1)
        self.assertEqual(reply[0][1][1], shop.CANNOT_SELL)
        self.assertEqual(self.base(p)['weapon_coins'], 60)

    async def test_smith_material_exchange_uses_bound_rate_and_rejects_wrong_vendor(self):
        p = await self.player(level=120)
        await self.give(p, 301772)
        before = self.state(p)
        for args in ((159, 13113008, 1, 301772, 1), (21026, 3113001, 1, 33, 5),
                     (60, 3113001, 1, 33, 5), (21026, 509030, 1, 301172, 10)):
            self.assertNotEqual((await self.send(p, 'npcshop_exchange', *args))[0][1][1], 0)
            self.assertEqual(self.state(p), before)
        await self.send(p, 'npcshop_exchange', 21026, 13113008, 1, 301772, 1)
        self.assertEqual(self.count(p, 301772), 0)
        (key, entry), = svc.item_entries(self.state(p)[sync.XINDE])
        self.assertEqual((entry['No'], entry['bind']), (3113008, 1))
        rate = self.tw.get('stuff_exchange_money', (3113008, 1, 1))
        self.assertEqual((rate['coin_id'], rate['coin_num']), (33, 5))
        self.assertEqual((await self.send(p, member._SINGLE, 1, key, 1))[0][1][1], 0)
        self.assertEqual(self.base(p)['weapon_coins'], 5)
        self.assertNotIn(key, self.state(p)[sync.XINDE])
        self.assertEqual((await self.send(p, member._SINGLE, 1, key, 1))[0][1][1], shop.BAD_ID)

    async def test_smith_weekly_limit_and_level_gate(self):
        p = await self.player(level=119)
        await self.edit(p, lambda s: s['base'].update(weapon_coins=5))
        args = (21026, 3113001, 1, 33, 5)
        self.assertEqual((await self.send(p, 'npcshop_exchange', *args))[0][1][1], shop.LEVEL)
        self.assertEqual(self.base(p)['weapon_coins'], 5)
        p = await self.player(level=120)
        await self.edit(p, lambda s: s['base'].update(weapon_coins=5))
        await self.send(p, 'npcshop_exchange', *args)
        self.now += 86400
        await self.send(p, 'npcshop_refresh')
        self.assertIn(2158, self.stall(p, 'npcshop_data'))
        self.now = svc._next_week(self.tw, self.now)
        await self.send(p, 'npcshop_refresh')
        self.assertNotIn(2158, self.stall(p, 'npcshop_data'))

    async def test_alarm_switches_own_only_and_relogin(self):
        p = await self.player(level=109)
        self.assertEqual(await self.send(p, member._ALARM, 0), [])
        self.assertEqual(await self.send(p, member._CUSTOM, 0), [])
        p = await self.relogin(p)
        expected = {'switch': 0, 'alarm_clock_info': {'custom_switch': 0}}
        self.assertEqual(self.stall(p, sync.ALARM), expected)
        self.assertNotIn(sync.ALARM, p.actor.properties.snapshot(View.OBSERVER))
        self.assertEqual(await self.send(p, member._CUSTOM, 5), [])
        self.assertEqual(self.state(p)[sync.ALARM], expected)

    async def test_fair_books_have_their_own_checked_slots(self):
        p = await self.player(level=109)
        key = new_id().hex()
        await self.edit(p, lambda s: s.update(secret_book={key: dict(ID=key, No=320009, equiped=0)}))
        before = self.state(p)['secret_book']
        self.assertEqual(await self.send(p, member._FAIR, {key: 1}), [(member._FAIR + '_back', [0])])
        self.assertEqual(self.state(p)['secret_book'], before)
        p = await self.relogin(p)
        self.assertEqual(self.state(p)['fair_lunjian']['battle_secret_books'], {key: 1})
        self.assertEqual(await self.send(p, member._FAIR, {key: 1, new_id().hex(): 1}),
                         [(member._FAIR + '_back', [8])])
        self.assertEqual(self.state(p)['fair_lunjian']['battle_secret_books'], {key: 1})

    async def test_late_gem_conversion_gate_is_retained(self):
        p = await self.player(level=129, gold=3072000)
        def grant(state):
            state['base']['school_change_info'] = dict(last_school=1, last_main_school=1)
            diamonds.DiamondItems.load(self.tw).grant(state, 303162, 1)
        await self.edit(p, grant)
        await self.give(p, 301504)
        before = self.state(p)
        self.assertEqual(await self.send(p, member._GEM, {303162: 1}, False),
                         [(member._GEM + '_back', [177026])])
        self.assertEqual(self.state(p), before)

    async def test_move_dive_and_ignored_malformed_state(self):
        player = await self.player(level=109)
        player.actor = Actor(player.session.entity, player.actor.properties, player.session.char)
        await self.send(player, 'rpc_start_move')
        self.assertIsNone(player.actor.speed)
        await self.send(player, 'rpc_end_move')
        self.assertEqual(player.actor.speed, 0)
        self.assertEqual(player.actor.stop_pose, player.actor.pose)
        await self.send(player, 'rpc_enter_sea_dive', 0)
        self.assertEqual(self.stall(player, 'jump')['InWater'], 1)
        await self.send(player, 'rpc_enter_sea_dive', 3)
        self.assertEqual(self.stall(player, 'jump')['InWater'], 1)
        await self.send(player, 'rpc_enter_sea_dive', 1)
        self.assertEqual(self.stall(player, 'jump')['InWater'], 0)
        self.assertNotIn('InWater', self.state(player)['jump'])

    async def test_transfer_gems_moves_real_sockets_through_callback_id(self):
        p = await self.player(level=109)
        first, second = await self.give_gear(p, 101172), await self.give_gear(p, 101172)

        def socket(state):
            diamonds.DiamondItems.load(self.tw).grant(state, 303002, 1)
            self.assertEqual(equip_gems.socket(state, self.tw, first.encode(), 1, 303002)[0], 0)
            equipment.validate(state, self.tw)

        await self.edit(p, socket)
        response = await self.send(p, member._TRANSFER, first, second, {}, callback_id=1)
        self.assertEqual(response, [('rpc_helper_from_server', [1, {'err': equip_upgrade.SUCCEED}])])
        p = await self.relogin(p)
        equipment.validate(self.state(p), self.tw)
        bag = self.state(p)[equipment.BAG]
        self.assertNotIn('diamond_info', bag[first])
        self.assertEqual(bag[second]['diamond_info'], {1: 303002})
        # The server never takes an output gem assignment from the prompt.
        response = await self.send(p, member._TRANSFER, first, second, {'diamond_info': {1: 303162}},
                                   callback_id=2)
        self.assertEqual(response, [('rpc_helper_from_server', [2, {'err': equip_upgrade.FAILED}])])
        self.assertEqual(self.state(p)[equipment.BAG], bag)

    async def artifact_call(self, player, name, *args, code=0):
        before = self.state(player)
        (rpc, (result,)), = await self.send(player, name, *args)
        self.assertEqual(rpc, 'shenbing_do_event')
        event = (member._ORBS.get(name) or member._CHANGE[name])[0]
        self.assertEqual((result['event'], result['errcode']), (event, code))
        if code:
            self.assertEqual(self.state(player), before)
        return result['data']

    async def seed_artifact(self, p, no, count=1, *, bind=0):
        await self.edit(p, lambda state: artifact.grant(state, self.tw, no, count, bind=bind))
        root = self.state(p)[artifact.bag_for(self.tw, no)]
        return next(key for key, entry in artifact.entries(root)
                    if entry['No'] == no and entry.get('bind', 0) == bind)

    async def build_weapon(self, p):
        await self.seed_artifact(p, 3167001)
        keys = []
        await self.edit(p, lambda state: keys.append(artifact.forge(state, self.tw, 3167001, 1, 0)['ID']))
        return keys[0]

    async def test_school_dragon_property_and_skill_swap_charge_only_once(self):
        p = await self.player(level=109)
        change, skill = 'rpc_dragon_diamond_change_school_prop', 'rpc_dragon_diamond_change_school_skill'
        keys = []
        def prepare(state):
            state['base']['school_change_info'] = dict(last_school=1, last_main_school=1)
            gem = artifact._diamond(self.tw, 1, 1, [7], 3168011, 0)
            keys.append(artifact._instance(state, artifact.DIAMONDS, gem))
            state[artifact.DIAMONDS]['skill_collection'][3168011] = 2
        await self.edit(p, prepare)
        key = keys[0]
        await self.artifact_call(p, change, key, code=equip_upgrade.NO_MATERIAL)
        material = await self.seed_artifact(p, 3168166)
        skill_item = await self.seed_artifact(p, 3168167)
        await self.artifact_call(p, change, key)
        self.assertNotIn(material, self.state(p)[artifact.DIAMONDS])
        self.assertEqual(self.state(p)[artifact.DIAMONDS][key]['refine_info'], [3])
        await self.artifact_call(p, skill, key, True)
        p = await self.relogin(p)
        gems = self.state(p)[artifact.DIAMONDS]
        self.assertEqual(gems[key]['diamond_skill'], 3168015)
        self.assertNotIn(skill_item, gems)
        self.assertEqual(gems['skill_collection'], {3168015: 2})
        await self.artifact_call(p, skill, key, False, code=artifact.LACK_MATERIAL)

    async def test_orbs_compose_repeated_stack_ids_and_binding(self):
        p = await self.player(level=109)
        first = await self.seed_artifact(p, 3168171, 4)
        other = await self.seed_artifact(p, 3168171, 2, bind=1)
        name = 'rpc_dragon_diamond_zlz_compose'
        await self.artifact_call(p, name, [first, first, first, 2], code=304076)
        data = await self.artifact_call(p, name, [first, first, other, 2])
        self.assertEqual(data, {'res_diamonds': {2: 2}, 'bind': 1})
        gems = self.state(await self.relogin(p))[artifact.DIAMONDS]
        self.assertNotIn(first, gems)
        self.assertNotIn(other, gems)
        self.assertEqual([(r['No'], r['wrap_count'], r['bind']) for _, r in artifact.entries(gems)],
                         [(3168172, 2, 1)])

    async def test_paid_inlay_requires_the_whole_jade_cost_and_survives_retry(self):
        player = await self.player(level=109)
        weapon = await self.build_weapon(player)
        orb = await self.seed_artifact(player, 3168174)
        cfg = self.tw.get('longshouyu_newsys_baozhuxilian', 4)
        no, count = cfg['item_cost']
        jade = await self.seed_artifact(player, no, count - 1)
        name = 'rpc_dragon_diamond_zlz_inlay'
        await self.artifact_call(player, name, orb, weapon, 1, code=artifact.LACK_MATERIAL)
        await self.seed_artifact(player, no, 1)
        await self.artifact_call(player, name, orb, weapon, 1)
        state = self.state(player)
        self.assertNotIn(orb, state[artifact.DIAMONDS])
        self.assertNotIn(jade, state[artifact.DIAMONDS])
        scores = state[artifact.BAG][weapon]['prob_list_new'][1]
        self.assertEqual(len(scores), cfg['num'])
        for value in scores.values():
            self.assertTrue(any(low <= value <= high for low, high in cfg['zl_interval']))

    async def test_orbs_reject_mixing_and_full_output_bag_rolls_back(self):
        p = await self.player(level=109)
        first = await self.seed_artifact(p, 3168171, 4)
        second = await self.seed_artifact(p, 3168173)
        name = 'rpc_dragon_diamond_zlz_compose'
        await self.artifact_call(p, name, [first, first, second, 1], code=304042)
        await self.edit(p, lambda s: s[artifact.DIAMONDS].update(capacity=2))
        await self.artifact_call(p, name, [first, first, first, 1], code=150154)
        self.assertEqual(self.state(p)[artifact.DIAMONDS][first]['wrap_count'], 4)

    async def test_orb_inlay_pending_remove_replace_and_fourth_grade_guarantee(self):
        p = await self.player(level=109)
        weapon = await self.build_weapon(p)
        orb = await self.seed_artifact(p, 3168171, 2)
        jade, cost = self.tw.get('longshouyu_newsys_baozhuxilian', 1)['item_cost']
        more, price = self.tw.get('longshouyu_newsys_baozhuxilian', 4)['item_cost']
        self.assertEqual(jade, more)
        await self.seed_artifact(p, jade, cost * 2 + price)
        inlay, remove, replace = ('rpc_dragon_diamond_zlz_' + k for k in ('inlay', 'remove', 'replace'))
        await self.artifact_call(p, inlay, orb, weapon, 2, code=150150)
        self.assertEqual(await self.artifact_call(p, inlay, orb, weapon, 1), {'hole_no': 1})
        p = await self.relogin(p)
        self.assertEqual(self.state(p)[artifact.BAG][weapon]['baozhu_no_new'], {1: 3168171})
        await self.artifact_call(p, replace, weapon, 1)
        active = self.state(p)[artifact.BAG][weapon]['prob_list']
        self.assertEqual(len(active[1]), 1)
        await self.artifact_call(p, inlay, orb, weapon, 1)
        await self.artifact_call(p, remove, weapon, 1)
        self.assertEqual(self.state(p)[artifact.BAG][weapon]['prob_list'], active)
        await self.artifact_call(p, remove, weapon, 1, code=304066)
        grade4 = await self.seed_artifact(p, 3168174)
        await self.edit(p, lambda s: s[artifact.BAG][weapon]['baodi_times'].update({1: 349}))
        await self.artifact_call(p, inlay, grade4, weapon, 1)
        self.assertEqual(self.stall(p, artifact.BAG)[weapon]['baodi_times'], {1: {4: 0}})
        await self.artifact_call(p, replace, weapon, 1)
        scores = self.state(await self.relogin(p))[artifact.BAG][weapon]['prob_list'][1]
        self.assertEqual(len(scores), 8)
        self.assertTrue(all(1 <= s <= 100 for s in scores.values()))
        self.assertGreaterEqual(sum(scores.values()), 650)

    async def test_shenbing_favorites_real_listing_level_guard_and_reset(self):
        from hjyy.entities.avatar_members import imp_p10_shenbing as shen
        seller = await self.player(level=109)
        item = await self.give(seller, 3188058)
        await shen.sell(seller.session, item, 1, 1000)
        _, (_, code, row) = seller.session.sent[-1]
        self.assertEqual(code, 0)
        sid = support.text(row['ID'])
        choose, reset = 'shenbing_sale_set_favor', 'shenbing_sale_reset_favors'
        low = await self.player(level=108)
        reply = await self.send(low, choose, sid, 1, {})
        self.assertNotEqual(reply[0][1][1], 0)
        self.assertEqual(self.stall(low, sync.FAVORS)['favors_id'], [])
        owner = await self.player(level=109)
        reply = await self.send(owner, choose, sid, 1, {'hostnum': support.HOST, 'No': 3168011})
        self.assertEqual(reply[0][1][2]['_favor_add']['No'], 3188058)
        self.assertEqual(reply[0][1][2]['_favor_add']['pid'], self.wire(seller))
        self.assertEqual(reply[0][1][2]['sale_id'].split('_')[0], sid)
        await self.send(owner, choose, sid, 1, {})
        owner = await self.relogin(owner)
        self.assertEqual(self.stall(owner, sync.FAVORS)['favors_id'], [f'{sid}_{support.HOST}'])
        self.assertNotIn(sync.FAVORS, self.state(owner))
        self.assertEqual(await self.send(owner, reset, [sid, sid]), [])
        self.assertEqual(len(self.stall(owner, sync.FAVORS)['favors_id']), 1)
        self.assertEqual(await self.send(owner, choose, sid, 0, {}),
                         [('rpc_shenbing_sale', ['set_favor', 0, {'_favor_rm': sid, 'sid': sid,
                                                             'sale_id': f'{sid}_{support.HOST}'}])])
        await self.send(owner, choose, sid, 1, {})
        await shen.unsell(seller.session, sid)
        await self.send(owner, reset, [sid])
        self.assertEqual(self.stall(await self.relogin(owner), sync.FAVORS)['favors_id'], [])

    async def attach_task(self, player, number, scene):
        """Use a detached owner document to exercise transfer RPCs without
        manufacturing an entire historical sequence or retiring a task.
        """
        from hjyy.sync.engine import Properties
        state = player.actor.properties.snapshot(View.OWNER)
        tid = chapter._start(state[chapter.TASKS], number)
        player.actor.properties = Properties(player.actor.guid, SCHEMA, LIVE_VERSION, state,
                                              entity_id=player.session.char.id)
        player.actor.body.spaceno = scene
        player.actor.body.position = self.tw.get('scene_info', scene)['entrance']
        player.combat = SimpleNamespace(dead=False, forbid_move=False)
        player.session.missing_maps = set()
        self.world.visits = SimpleNamespace(is_solo_or_duel=lambda _scene: False)
        self.world.dungeons = None
        self.world.transform_locked = mock.AsyncMock()
        return tid

    async def test_transfer_is_same_map_and_cannot_finish_or_pay_for_a_task(self):
        for no, scene in ((2822, 4902), (2823, 4903), (2320, 19286)):
            player = await self.player(level=109)
            tid = await self.attach_task(player, no, scene)
            previous = self.state(player)
            await self.send(player, member._FINISH, new_id().hex())
            self.world.transform_locked.assert_not_awaited()
            await self.send(player, member._FINISH, tid)
            self.world.transform_locked.assert_awaited_once()
            self.assertEqual(self.world.transform_locked.await_args.args[1],
                             self.tw.get('tasks', no).get('fetch_space_position',
                                                         self.tw.get('scene_info', scene)['entrance']))
            self.assertEqual(self.state(player), previous)
            await self.send(player, member._RETURN, tid)
            self.world.transform_locked.assert_awaited_once()
            self.assertEqual(self.state(player), previous)
        self.assertFalse(any(row.get('sneak_id') for row in self.tw.rows['tasks'].values()))

    async def test_npc_navigation_uses_the_current_task_only_and_real_poses(self):
        from hjyy.entities.base import Entity
        p = await self.player(level=109)
        await self.attach_task(p, 2346, 19286)
        step = next(x for x in self.tw.get('finish_task_dialogs', 2346)['talk_content']
                    if x.get('navi_target'))
        wire = self.world.app.codec.wire(new_id())
        npc = Actor(Entity('BattleNpc', wire, p.actor.guid + 1), None,
                    SimpleNamespace(position=p.actor.body.position, yaw=0.0), template=step['navi_target'][0])
        original = npc.pose
        p.view = SimpleNamespace(members={npc.guid: SimpleNamespace(actor=npc)})
        p.session.conn.send_batch = mock.AsyncMock()
        self.world.candidates = lambda *a, **kw: {npc.guid: npc}
        args = [[wire], step['navi_pos'], step['navi_yaw'], step['navi_speed']]
        await self.send(p, member._NAV, *args)
        p.session.conn.send_batch.assert_awaited_once()
        packet = pb.AoiInfo.FromString(p.session.conn.send_batch.await_args.args[0][0][1])
        self.assertEqual(packet.pos[0].eid, wire)
        self.assertAlmostEqual(packet.pos[0].pos.x, step['navi_pos'][0][0], places=4)
        self.assertEqual(npc.pose, original)
        await self.send(p, member._NAV, [wire], [self.tw.get('scene_info', 19286)['entrance']], *args[2:])
        await self.send(p, member._NAV, [wire], [], *args[2:])
        self.world.candidates = lambda *a, **kw: {}
        await self.send(p, member._NAV, *args)
        p.session.conn.send_batch.assert_awaited_once()

    async def test_lost_seller_ack_still_wakes_buyer_and_replay_does_not_pay_twice(self):
        seller, buyer = await self.player(level=109), await self.player(level=109, black_coin=2000)
        key = await self.give(seller, 301742, 2)
        req = await self.post(buyer)
        seller.session.session_id = new_id().hex()
        seller.session.frame_number = 1
        with mock.patch.object(seller.session, 'reply', side_effect=ConnectionError('lost')):
            with self.assertRaises(ConnectionError):
                await self.fill('market', buyer, seller, key, req)
        self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase'][req]['buy_sales'], [{'count': 1}])
        await self.fill('market', buyer, seller, key, req)
        self.assertEqual(self.base(seller)['black_coin'], 920)
        self.assertEqual(self.count(seller, 301742), 1)
        seller.session.frame_number += 1
        await self.fill('market', buyer, seller, key, req)
        self.assertEqual(self.stall(buyer, 'market_data')['pub_purchase'][req]['buy_sales'],
                         [{'count': 1}, {'count': 1}])
        await self.purchase_call(buyer, 'market_get_pub_reward', req)
        self.assertEqual(self.count(buyer, 301742), 2)
        self.assertEqual(self.base(seller)['black_coin'], 1840)

    async def test_npcshop_last_unit_competition_buyer_cannot_overspend(self):
        p = await self.player(level=109)
        await self.give(p, 301172, 20)
        # The exact account lock serializes two requests with no frame IDs.
        route = member.ROUTES['npcshop_exchange']
        await asyncio.gather(*(route.handler(p.session, 'npcshop_exchange', list(NPC)) for _ in range(2)))
        codes = [v[1] for name, v in p.session.sent if name == 'rpc_npcshop']
        self.assertCountEqual(codes, [0, shop.LIMIT])
        self.assertEqual((self.count(p, 509030), self.count(p, 301172)), (1, 10))
        self.assertEqual(self.stall(p, 'npcshop_data')[486]['count'], 1)

    async def test_orb_replay_preserves_exact_first_roll(self):
        p = await self.player(level=109)
        weapon = await self.build_weapon(p)
        orb = await self.seed_artifact(p, 3168172, 2)
        jade = await self.seed_artifact(p, *self.tw.get('longshouyu_newsys_baozhuxilian', 2)['item_cost'])
        p.session.session_id = new_id().hex()
        p.session.frame_number = 1
        name = 'rpc_dragon_diamond_zlz_inlay'
        await self.artifact_call(p, name, orb, weapon, 1)
        first = self.state(p)
        self.assertNotIn(jade, first[artifact.DIAMONDS])
        self.assertEqual(first[artifact.DIAMONDS][orb]['wrap_count'], 1)
        self.assertEqual(len(first[artifact.BAG][weapon]['prob_list_new'][1]), 2)
        await self.artifact_call(p, name, orb, weapon, 1)
        self.assertEqual(self.state(p), first)
        self.assertEqual(self.state(await self.relogin(p)), first)
