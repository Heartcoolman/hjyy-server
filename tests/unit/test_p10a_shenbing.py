"""TW 63.1.1.79 铭兵(神兵/祭甲) / 奉天玉(龙栖石), server-only draft.

Real TW tables, encoded calls, session locks, World.change_locked, temporary
SQLite checkpoints and listing escrow. No previously saved character is opened.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import random
import unittest
from unittest import mock

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p10_shenbing as member
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol import rpc_index
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import day_play, equipment, p10_shenbing as svc, trade
from hjyy.services.tw_export import EXPORT
from hjyy.storage import trade as store
from hjyy.sync import p8_achieve_book, p8_r3, p10_shenbing as sync, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.p10_shenbing import BAG, WORN, DIAMONDS, REPUTATION, entries
from hjyy.sync.schema import View
from tests.unit import test_trade_auction_p6b as support

_ACTIVITY = CATALOG.children['activity_info']
SCHEMA = replace(support.SCHEMA, children={
    **support.SCHEMA.children, **sync.ROOTS,
    DIAMONDS: sync.extend_diamonds(p8_r3.DRAGON_DIAMOND_STUFFS),
    'activity_info': replace(_ACTIVITY, children={**_ACTIVITY.children, **sync.ACTIVITY_CHILDREN}),
    'achievement': CATALOG.children['achievement']})
BUILD, FORGE = 'rpc_shenbing_build', 'rpc_dragon_diamond_build'
INLAY, REMOVE = 'rpc_shenbing_take_on_diamond', 'rpc_shenbing_take_off_diamond'
ENHANCE, REFINE = 'rpc_dragon_diamond_enhance', 'rpc_dragon_diamond_dianhua'
SHOP = 'shenbing_sale_try_buy'
FREE, PAID = 'rpc_shenbing_fetch_free_gift', 'rpc_shenbing_buy_gift'
EXCHANGE = 'rpc_dragon_diamond_trans_skill_level'
BREAK_SKILL = 'rpc_dragon_diamond_decompose_skill'
TALISMAN, TOKEN = 3168167, 3168168
WOOD, DUST, SCROLL = 3167001, 3167020, 3167022
STONE, BOOK, JADE, SEAL = 3168001, 3168002, 3168042, 3168043


class ShenbingTests(unittest.IsolatedAsyncioTestCase):
    # Reuse only the database/session helpers, never inherit unrelated cases.
    @classmethod
    def setUpClass(cls):
        support.TradeCase.setUpClass.__func__(cls)
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.registry = Registry(catalog=cls.catalog).current

    asyncSetUp = support.TradeCase.asyncSetUp
    tearDown = support.TradeCase.tearDown
    player = support.TradeCase.player
    connect = support.TradeCase.connect
    edit = support.TradeCase.edit
    give = support.TradeCase.give
    state = support.TradeCase.state
    base = support.TradeCase.base
    wire = support.TradeCase.wire
    query = support.TradeCase.query

    async def relogin(self, player):
        restored = await support.TradeCase.relogin(self, player)
        restored.base = player.base
        return restored

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base)

        def restore(state):
            equipment.initialize(state, self.tw)
            state.setdefault('silver_bank_data', {'principal': 0})
            state.setdefault('activity_info', {})
            support.sync.initialize(state, self.tw)
            ach = {}
            p8_achieve_book.restore(ach)
            state.setdefault('achievement', ach['achievement'])
            sync.restore(state)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=restore)

    async def stock(self, player, items, *, bind=0):
        def add(state):
            for no, amount in items.items():
                svc.grant(state, self.tw, no, amount, bind=bind)
        await self.edit(player, add)

    def held(self, player, no, bind=None):
        bag = self.state(player).get(support.destination(self.tw, no), {})
        return sum(item['wrap_count'] for _, item in entries(bag)
                   if item['No'] == no and (bind is None or item.get('bind', 0) == bind))

    async def send(self, player, name, *args):
        start = len(player.session.sent)
        args, kw = decode_args(encode_args(list(args), {}))
        if name in member.ROUTES:
            index = rpc_index.calculate_rpc_index(name)
            method = self.registry.by_name[self.registry.by_index[index]]
            method.match_keywords(len(args), kw)
            await method.handler(player.session, name, args)
        elif name == 'sell':
            await member.sell(player.session, *args)
        elif name == 'unsell':
            await member.unsell(player.session, *args)
        elif name == 'draw_money':
            await member.draw_money(player.session, *args)
        else:
            self.assertTrue(await member.try_shared(player.session, name, args))
        return [(rpc, support.text(values)) for rpc, values in player.session.sent[start:]
                if rpc != 'properties']

    async def call(self, player, name, *args, code=0):
        before = self.state(player) if code else None
        replies = await self.send(player, name, *args)
        self.assertTrue(replies, name)
        (rpc, values), *others = replies
        self.assertFalse(others, others)
        if name in (FREE, PAID):
            self.assertEqual(rpc, name + '_back')
            event, actual, data = values
            self.assertEqual(event, '')
        elif name in (SHOP, 'sell', 'draw_money', 'unsell'):
            self.assertEqual(rpc, 'rpc_shenbing_sale')
            event, actual, data = values
            self.assertEqual(event, 'try_buy' if name == SHOP else name)
        elif name in member.ROUTES:
            self.assertEqual(rpc, 'shenbing_do_event')
            payload, = values
            self.assertEqual(payload.keys(), {'event', 'errcode', 'data'})
            self.assertEqual(payload['event'], member._EVENTS[name][2])
            actual, data = payload['errcode'], payload['data']
        else:
            self.assertEqual(rpc, 'rpc_stuff_operation_back')
            action, actual, data = values
            self.assertEqual(action, member._SHARED[name][1])
        self.assertEqual(actual, code, (name, args, data))
        if code:
            self.assertEqual(self.state(player), before, name)
        return data

    async def build(self, player):
        return (await self.call(player, BUILD, WOOD, 1, 0))['ID']

    async def forge(self, player, book=BOOK):
        result = await self.call(player, FORGE, book, STONE)
        self.assertEqual(result['is_trigger_forge'], 0)
        return result['ID']

    def test_registered_signatures_and_owner_permissions(self):
        catalog, registry = self.catalog, self.registry
        self.assertEqual(len(registry.by_index), len(registry.by_name))
        locked = set(json.loads((ROOT / 'data/rpc_names.json').read_text())['names'])
        self.assertFalse(set(member.ROUTES) - locked)
        self.assertFalse(set(member.ROUTES) & member._SHARED.keys())
        self.assertNotIn(DIAMONDS, sync.ROOTS)
        self.assertNotIn('shenbing_sale_sell', member.ROUTES)
        self.assertNotIn('rpc_shop_buy', member.ROUTES)
        for key in (*member.ROUTES, *member._SHARED):
            index = rpc_index.calculate_rpc_index(key)
            self.assertEqual(registry.by_index[index], key)
            method = registry.by_name[key]
            self.assertEqual(set(catalog.get(index).sampled_arities), method.signatures)
        with mock.patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)

    async def test_old_p8_checkpoint_and_real_owner_record_survive_relogin(self):
        p = await self.player(level=109)
        await self.edit(p, lambda s: s[DIAMONDS].update(
            is_send_email_new_prop=1, forge_history=[7], capacity=48, forge_baodi_times={3: 1}))
        p = await self.relogin(p)
        await self.stock(p, {BOOK: 1, STONE: 3})
        key = await self.forge(p)
        p = await self.relogin(p)
        old = self.state(p)[DIAMONDS]
        self.assertEqual((old['forge_history'], old['capacity'], old['is_send_email_new_prop'],
                          old['forge_baodi_times']), ([7], 48, 1, {3: 1}))
        self.assertEqual(old[key]['No'], 3168012)
        self.assertEqual(svc.diamond_score(self.tw, old[key]), 43)
        owner = p.actor.properties.snapshot(View.OWNER)
        self.assertNotIn('_forge_records', owner[DIAMONDS])
        self.assertNotIn('_last_forge_ts', owner[DIAMONDS])
        self.assertEqual(owner[DIAMONDS]['forge_history'], [
            dict(diamond_no=3168012, refine_no=old[key]['refine_info'][0], skill_no=0)])
        view = sync.project(deepcopy(owner))[DIAMONDS]
        self.assertEqual((view[key]['ID'], view[key]['wc'], view[key]['index'], view['count']),
                         (key, 1, 0, 1))
        self.assertNotIn('ID', owner[DIAMONDS][key])
        peer = p.actor.properties.snapshot(View.OBSERVER)
        self.assertTrue({BAG, WORN, DIAMONDS, REPUTATION}.isdisjoint(peer))

    async def test_sparse_p8_item_supplies_only_missing_defaults_then_refines_in_place(self):
        p = await self.player(level=109)
        gem = await self.gem(p, level=3)

        def legacy(state):
            bag = state[DIAMONDS]
            bag.update(forge_history=[7], is_send_email_new_prop=1, cumulate_forge_times=5)
            for key in ('diamond_skill', 'own_skills', 'enhance_level', 'enhance_progress', 'bind'):
                del bag[gem][key]

        await self.edit(p, legacy)
        p = await self.relogin(p)
        old = self.state(p)[DIAMONDS][gem]
        self.assertEqual((old['bind'], old['enhance_level'], old['enhance_progress'],
                          old['diamond_skill'], old['own_skills']), (0, 0, 0, 0, {}))
        await self.stock(p, {WOOD: 1, SEAL: 1, SEAL + 1: 2, JADE: 37})
        key = await self.build(p)
        await self.call(p, ENHANCE, gem, JADE, 37)
        await self.call(p, INLAY, key, 1, gem)
        await self.call(p, 'rpc_equip_stuff', key)
        self.assertEqual(await self.call(p, REFINE, SEAL, gem),
                         {'refine_idx': 0, 'push_attrs': {'M_ATK_MAX': 48}})
        self.assertEqual(await self.call(p, REFINE, SEAL + 1, gem),
                         {'refine_idx': 0, 'push_attrs': {'M_ATK_MAX': -120, 'P_ATK_MAX': 120}})
        self.assertEqual(await self.call(p, REFINE, SEAL + 1, gem),
                         {'refine_idx': 0, 'push_attrs': {}})
        state = self.state(await self.relogin(p))
        jade = state[WORN]['dragon_diamonds'][gem]
        self.assertEqual((jade['refine_info'], jade['enhance_progress'], jade['bind']), ([8], 37, 1))
        self.assertEqual((state[DIAMONDS]['forge_history'], state[DIAMONDS]['is_send_email_new_prop'],
                          state[DIAMONDS]['cumulate_forge_times']), ([7], 1, 5))

    async def test_sell_purchase_and_taxed_draw(self):
        seller = await self.player(level=109)
        buyer = await self.player(level=109, diamond=697)
        await self.edit(buyer, lambda s: s['base'].update(free_diamond=303))
        await self.stock(seller, {BOOK: 1, STONE: 3, SEAL: 1})
        gem = await self.forge(seller)
        await self.call(seller, 'sell', gem, 1, 1000, code=150168)
        self.assertEqual(await self.call(seller, REFINE, SEAL, gem),
                         {'refine_idx': 0, 'push_attrs': {}})
        await self.call(seller, 'sell', gem, 1, 999, code=150130)
        sale = await self.call(seller, 'sell', gem, 1, 1000)
        self.assertNotIn(gem, self.state(seller)[DIAMONDS])
        self.assertEqual(self.base(seller)['gold'], 900000)
        self.assertEqual(sale['No'], 3168012)
        args = (self.wire(seller), support.HOST, sale['ID'], 1, 1000, 3168012)
        await self.call(buyer, SHOP, *args, code=150087)
        await self.edit(buyer, lambda s: s[REPUTATION].update(score=1200))
        await self.call(buyer, SHOP, *args, code=150196)
        self.now += 8 * 3600
        await self.call(buyer, SHOP, *args, code=150129)
        await self.stock(buyer, {BOOK: 20, STONE: 60})
        for _ in range(20):
            await self.forge(buyer)
        before = self.state(buyer)
        self.assertIn(1060103, before['achievement']['finish_achievements'])
        self.assertEqual(before['achievement']['achievements']['1060103']['finish'], 1)
        def fill(state):
            for _ in range(30):
                svc._instance(state, DIAMONDS, svc._diamond(self.tw, 1, 3, [4], 0, 0))

        await self.edit(buyer, fill)
        filled = self.state(buyer)[DIAMONDS]
        self.assertEqual(len(dict(entries(filled))), filled['capacity'])
        await self.call(buyer, SHOP, *args, code=150154)
        self.assertEqual((await self.db.chat(store.listing, svc.SHOP, sale['ID']))['wc'], 1)
        for player, side in [(seller, 'sell'), (buyer, 'buy')]:
            self.assertFalse(await self.db.chat(store.history, player.session.char.id, svc.SHOP, side))
        extra = sorted(filled.keys() - before[DIAMONDS].keys())
        await self.call(buyer, 'rpc_dragon_diamond_sym', *extra[:2])
        before = self.state(buyer)
        self.assertEqual(await self.call(buyer, SHOP, *args), {'sale_id': sale['ID']})
        buyer = await self.relogin(buyer)
        after = self.state(buyer)
        self.assertEqual(after['base']['diamond'], 0)
        self.assertEqual(after['base']['free_diamond'], 0)
        keys = after[DIAMONDS].keys() - before[DIAMONDS].keys()
        self.assertEqual(len(keys), 1)
        bought = keys.pop()
        received = after[DIAMONDS][bought]
        self.assertEqual((received['No'], received['refine_info']), (3168012, [4]))
        self.assertEqual(received['ts_sale_lock'], self.now + 30 * 86400)
        await self.call(buyer, 'sell', bought, 1, 1000, code=150126)
        combined = (await self.call(buyer, 'rpc_dragon_diamond_sym', bought, extra[2]))['ID']
        self.assertEqual(self.state(buyer)[DIAMONDS][combined]['ts_sale_lock'], received['ts_sale_lock'])
        await self.call(buyer, 'sell', combined, 1, 1000, code=150126)
        for player, side, money in [(seller, 'sell', 920), (buyer, 'buy', 1000)]:
            h = await self.db.chat(store.history, player.session.char.id, svc.SHOP, side)
            self.assertEqual([r['money'] for r in h], [money])
        await self.call(seller, 'draw_money', sale['ID'], code=150132)
        self.now += 86400
        self.assertEqual(await self.call(seller, 'draw_money', sale['ID']),
                         {'money': 920, 'tax_rate': 80})
        seller = await self.relogin(seller)
        self.assertEqual(self.base(seller)['festival_coins'][2000], 920)
        self.assertEqual(self.base(seller)['diamond'], 0)
        await self.call(seller, 'draw_money', sale['ID'], code=150127)

    async def test_minimum_level_and_invalid_types_cannot_spend(self):
        player = await self.player(level=108)
        await self.stock(player, {WOOD: 1, STONE: 3, BOOK: 1})
        for name, method in member.ROUTES.items():
            if name not in member._EVENTS:
                continue
            await self.call(player, name, *([1] * method.arity[0]), code=150184)
        await self.edit(player, lambda s: s['base'].update(level=109))
        await self.call(player, BUILD, STONE, 1, 0, code=150141)
        await self.call(player, BUILD, WOOD, 9, 0, code=150142)
        await self.call(player, BUILD, WOOD, 1, 2, code=svc.BAD_INPUT)
        await self.call(player, FORGE, STONE, BOOK, code=150153)
        await self.call(player, FORGE, BOOK, None, code=150153)
        key = await self.build(player)
        gem = await self.forge(player)
        await self.edit(player, lambda s: s['base'].update(level=108))
        await self.call(player, 'rpc_equip_stuff', key, code=150184)
        await self.call(player, 'rpc_decompose_stuff', gem, 1, 0, code=150184)
        self.assertEqual(svc.bonuses(self.state(player), self.tw), {})

    async def test_overlevel_and_rebirth_check_saved_level_for_actions_shop_and_bonuses(self):
        p = await self.player(level=129, diamond=1000)
        await self.stock(p, {WOOD: 2, STONE: 6, BOOK: 2})
        first, spare = await self.build(p), await self.build(p)
        jade = await self.forge(p)
        await self.call(p, INLAY, first, 1, jade)
        await self.call(p, 'rpc_equip_stuff', first)
        original = self.state(p)
        self.assertEqual(svc.score(original, self.tw), 43)
        self.assertEqual(svc.achievement_counts(original, self.tw)['shenbing_make_num'], 1)
        self.assertTrue(svc.bonuses(original, self.tw))
        seller = await self.player(level=129)
        item = await self.give(seller, 3188058)
        sale = await self.call(seller, 'sell', item, 1, 1000)
        self.now += 8 * 3600
        buy = (self.wire(seller), support.HOST, sale['ID'], 1, 1000, 3188058)
        for level, rebirth in ((130, 0), (129, 1), (109, 1)):
            with self.subTest(level=level, rebirth=rebirth):
                await self.edit(p, lambda s: s['base'].update(level=level, rebirth_level=rebirth))
                p = await self.relogin(p)
                state = self.state(p)
                self.assertFalse(svc._eligible(state, self.tw))
                self.assertEqual(svc.score(state, self.tw), 0)
                self.assertEqual(svc.bonuses(state, self.tw), {})
                self.assertEqual(svc.achievement_counts(state, self.tw),
                                 {'shenbing_make_num': 0, 'lsy_qianghua': {}})
                revision = p.actor.properties.revision
                for name in member._EVENTS:
                    arity = self.registry.by_name[name].arity[0]
                    await self.call(p, name, *([1] * arity), code=svc.BAD_INPUT)
                await self.call(p, 'rpc_equip_stuff', spare, code=svc.BAD_INPUT)
                await self.call(p, 'rpc_decompose_stuff', spare, 1, 0, code=svc.BAD_INPUT)
                await self.call(p, 'rpc_decompose_multi_stuffs', [spare], code=svc.BAD_INPUT)
                await self.call(p, FREE, code=svc.BAD_INPUT)
                await self.call(p, PAID, 2, 1, code=svc.BAD_INPUT)
                await self.call(p, SHOP, *buy, code=svc.BAD_INPUT)
                self.assertEqual(p.actor.properties.revision, revision)
                for root in (BAG, WORN, DIAMONDS):
                    self.assertEqual(self.state(p)[root], original[root])
        await self.edit(p, lambda s: s['base'].update(level=129, rebirth_level=0))
        p = await self.relogin(p)
        self.assertEqual(svc.score(self.state(p), self.tw), 43)
        self.assertEqual(svc.achievement_counts(self.state(p), self.tw)['shenbing_make_num'], 1)
        await self.forge(p)
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 2)

    async def test_lingqi_and_all_materials_hold_the_table_limits(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1})
        await self.give(p, 324001, 2)
        await self.give(p, 364505 + day_play.BIND_OFFSET, 16)
        costs = {324001: 2, 364505: 16}
        self.assertEqual(svc.lingqi_value(self.tw, costs), 50)
        before = self.state(p)
        for bad, code in [({324001: 51}, 150144), ({364507: 1}, 150146),
                          ({BOOK: 1}, 150143), ({324001: True}, 150143)]:
            with self.assertRaises(svc.Refused) as refusal:
                await self.edit(p, lambda s: svc.forge(s, self.tw, WOOD, 1, 1, lingqi=bad))
            self.assertEqual(refusal.exception.code, code)
            self.assertEqual(self.state(p), before)
        await self.edit(p, lambda s: svc.forge(s, self.tw, WOOD, 1, 1, lingqi=costs))
        item, = dict(entries(self.state(p)[BAG])).values()
        self.assertEqual(item['bind'], 1)
        self.assertIn(item['No'], {row['shenbing_item']
                                   for row in self.tw.rows['shenbing_outlook_config'].values()})
        self.assertEqual((self.held(p, 324001), self.held(p, 364505), self.held(p, WOOD)), (0, 0, 0))
        for material in self.tw.rows['shenbing_forge_stuffs']:
            await self.stock(p, {material: 1})
            await self.call(p, BUILD, material, 8, 0)

    async def test_forge_cultivate_revert_retains_bound_count_and_privacy(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1, DUST: 1})
        await self.stock(p, {DUST: 2}, bind=1)
        key = await self.build(p)
        item = self.state(p)[BAG][key]
        self.assertEqual(len(item['enhance_info']), 3)
        slot, spec = next(iter(item['enhance_info'].items()))
        name = 'rpc_shenbing_enhance'
        await self.call(p, name, key, 9, 1, code=150137)
        await self.call(p, name, key, slot, 0, code=svc.BAD_INPUT)
        await self.call(p, name, key, slot, 1000, code=150138)
        await self.call(p, name, key, slot, 4, code=150140)
        await self.call(p, name, key, slot, 3)
        self.assertEqual(self.held(p, DUST), 0)
        p = await self.relogin(p)
        owner = p.actor.properties.snapshot_root(BAG, View.OWNER)[key]['enhance_info'][slot]
        self.assertNotIn('spent', owner)
        self.assertNotIn('spent_bound', owner)
        self.assertAlmostEqual(owner['now_weight'], spec['initial_weight'] + .003)
        await self.call(p, 'rpc_shenbing_enhance_revert', key)
        self.assertEqual((self.held(p, DUST, 0), self.held(p, DUST, 1)), (1, 2))
        self.assertEqual(self.state(p)[BAG][key]['enhance_info'][slot], spec)
        await self.call(p, 'rpc_shenbing_enhance_revert', key)
        self.assertEqual(self.held(p, DUST), 3)

    async def test_bank_round_trip_retains_bound_refund_and_full_bag_rolls_back_both_stacks(self):
        # Use the inventory suite's combined schema and real bank Registry entry.
        from tests.unit.test_p10a_inventory import Inventory
        self.load = Inventory.load.__get__(self)
        self.dispatch = Inventory.dispatch.__get__(self)
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1, DUST: 1, STONE: 3, BOOK: 1})
        await self.stock(p, {DUST: 2}, bind=1)
        key = await self.build(p)
        slot = next(iter(self.state(p)[BAG][key]['enhance_info']))
        await self.call(p, 'rpc_shenbing_enhance', key, slot, 3)
        gem = await self.forge(p)
        await self.call(p, INLAY, key, 1, gem)
        item = self.state(p)[BAG][key]
        await Inventory.call(self, p, 'bank_store', 0, key)
        revert = 'rpc_shenbing_enhance_revert'
        await self.call(p, revert, key, code=150136)
        await self.call(p, REMOVE, key, 1, code=150136)
        p = await self.relogin(p)
        await Inventory.call(self, p, 'bank_fetch', 0, key)
        # One spare slot is enough for the bound stack only.
        await self.edit(p, lambda s: s[BAG].update(capacity=2))
        await self.call(p, revert, key, code=150145)
        p = await self.relogin(p)
        self.assertEqual(self.state(p)[BAG][key], item)
        self.assertEqual(self.held(p, DUST), 0)
        await self.call(p, 'rpc_equip_stuff', key)
        await self.call(p, revert, key)
        p = await self.relogin(p)
        await self.call(p, revert, key)
        self.assertEqual((self.held(p, DUST, 0), self.held(p, DUST, 1)), (1, 2))
        self.assertEqual(self.state(p)[WORN]['dragon_diamonds'][gem], item['dragon_diamonds'][gem])
        await self.call(p, 'rpc_take_off_shenbing', code=150135)

    async def test_incomplete_legacy_enhancement_cannot_reset_or_invent_a_refund(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1, DUST: 2}, bind=1)
        key = await self.build(p)
        slot = next(iter(self.state(p)[BAG][key]['enhance_info']))
        await self.call(p, 'rpc_shenbing_enhance', key, slot, 1)
        await self.edit(p, lambda s: s[BAG][key]['enhance_info'][slot].pop('spent_bound'))
        p = await self.relogin(p)
        await self.call(p, 'rpc_shenbing_enhance_revert', key, code=svc.SYS_D)
        await self.call(p, 'rpc_shenbing_enhance', key, slot, 1, code=svc.SYS_D)
        self.assertEqual(self.held(p, DUST, 1), 1)
        self.assertEqual(self.held(p, DUST, 0), 0)

    async def test_ambiguous_legacy_ids_in_bank_and_backpack_cannot_pay_or_sell(self):
        from tests.unit.test_p10a_inventory import BANK, Inventory
        self.load = Inventory.load.__get__(self)
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1, STONE: 3, BOOK: 1, JADE: 1})
        gem = await self.gem(p, refine=4)

        def duplicate(state):
            page = state[BANK][0]
            for bag in (BAG, DIAMONDS):
                for key, item in entries(state[bag]):
                    if item['No'] in (WOOD, STONE) or key == gem:
                        page[key] = {'index': len(dict(entries(page))), bag: deepcopy(item)}

        await self.edit(p, duplicate)
        p = await self.relogin(p)
        await self.call(p, BUILD, WOOD, 1, 0, code=svc.BAD_ID)
        await self.call(p, FORGE, BOOK, STONE, code=svc.BAD_ID)
        await self.call(p, ENHANCE, gem, JADE, 1, code=svc.BAD_ID)
        await self.call(p, 'sell', gem, 1, 1000, code=svc.BAD_ID)
        self.assertEqual(self.held(p, BOOK), 1)
        self.assertEqual(len(dict(entries(self.state(p)[BANK][0]))), 3)

    async def test_equipment_socket_switch_take_off_and_attributes(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 2, STONE: 6, BOOK: 1, BOOK + 1: 1, JADE: 37, SEAL: 1})
        key, second = await self.build(p), await self.build(p)
        gem, other = await self.forge(p), await self.forge(p, BOOK + 1)
        await self.call(p, INLAY, key, 1, other, code=150151)
        await self.call(p, INLAY, key, 2, other, code=150150)
        await self.call(p, INLAY, key, 1, gem)
        self.assertNotIn(gem, self.state(p)[DIAMONDS])
        self.assertEqual(svc.score(self.state(p), self.tw), 0)
        await self.call(p, 'rpc_equip_stuff', key)
        p = await self.relogin(p)
        state = self.state(p)
        self.assertNotIn(key, state[BAG])
        self.assertEqual(state[WORN]['dragon_diamonds_info'][1], {'hole_type': 1, 'd_id': gem})
        self.assertEqual(state[WORN]['dragon_diamonds'][gem]['bind'], 1)
        self.assertEqual(svc.score(state, self.tw), 43)
        self.assertEqual(svc.bonuses(state, self.tw)['PVP_DMG_UP1'], 43)
        self.assertEqual(state, self.state(p))
        projected = sync.project(p.actor.properties.snapshot(View.OWNER))[WORN]
        self.assertEqual(projected['dragon_diamonds'][gem]['ID'], gem)
        self.assertEqual(projected['dragon_diamonds'][gem]['index'], -1)
        await self.call(p, REFINE, SEAL, gem)
        self.assertEqual(svc.score(self.state(p), self.tw), 53)
        base = self.tw.get('dragon_diamond_base', '1_3')
        self.assertEqual(svc.bonuses(self.state(p), self.tw)['M_ATK_MAX'], base['M_ATK_MAX'] + 120)
        await self.call(p, ENHANCE, gem, JADE, 37)
        self.assertEqual(self.state(p)[WORN]['dragon_diamonds'][gem]['enhance_level'], 1)
        await self.call(p, 'rpc_shenbing_skill_switch', key, gem, code=150152)
        await self.call(p, 'rpc_equip_stuff', second)
        self.assertEqual(svc.score(self.state(p), self.tw), 0)
        await self.call(p, REMOVE, key, 1)
        self.assertIn(gem, self.state(p)[DIAMONDS])
        await self.call(p, REMOVE, key, 1, code=150156)
        await self.call(p, 'rpc_take_off_shenbing')
        self.assertIn(second, self.state(p)[BAG])
        await self.call(p, 'rpc_take_off_shenbing', code=150134)
        self.assertFalse(await member.try_shared(p.session, 'rpc_equip_stuff', ['0' * 24]))

    async def test_slot_preview_logs_only_owned_items_and_never_opens_a_slot(self):
        p = await self.player(level=109)
        p.session.log = mock.Mock()
        await self.stock(p, {WOOD: 1})
        key = await self.build(p)
        saved = self.state(p)
        name = 'rpc_shenbing_unlock_slot_salog'
        self.assertFalse(await self.send(p, name, 1, key))
        self.assertFalse(await self.send(p, name, 1, '0' * 24))
        self.assertFalse(await self.send(p, name, 100, key))
        p.session.log.assert_called_once_with('protocol', event='shenbing_unlock_preview',
                                              previous_slot=1)
        self.assertEqual(self.state(p), saved)

    async def test_live_combat_denies_preview_skill_and_gifts_without_consumption(self):
        p = await self.player(level=109, diamond=60)
        p.session.log = mock.Mock()
        await self.stock(p, {WOOD: 1, TALISMAN: 1})
        key = await self.build(p)
        jade = await self.gem(p, skill=3168045)
        await self.edit(p, lambda s: s.setdefault('combat', {}).update(in_battle=True))
        self.assertFalse(await self.send(p, 'rpc_shenbing_unlock_slot_salog', 1, key))
        p.session.log.assert_not_called()
        await self.call(p, BREAK_SKILL, jade, 0, code=150182)
        await self.call(p, PAID, 2, 1, code=150182)
        await self.call(p, FREE, code=150182)
        self.assertEqual((self.held(p, TALISMAN), self.base(p)['diamond']), (1, 60))
        await self.edit(p, lambda s: s['combat'].update(in_battle=False))
        self.assertFalse(await self.send(p, 'rpc_shenbing_unlock_slot_salog', 1, key))
        p.session.log.assert_called_once()

    async def test_unlock_date_level_score_and_slot_inheritance(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 2})
        src, dst = await self.build(p), await self.build(p)
        unlock = 'rpc_shenbing_open_slot'
        await self.call(p, unlock, src, 3, code=150147)
        start = svc._timestamp(self.tw.get('shenbing_hole_open_upgrade', 2)['kk_day'])
        self.now = start - 1
        await self.call(p, unlock, src, 2, code=150177)
        self.now = start
        await self.call(p, unlock, src, 2)
        await self.call(p, unlock, src, 2, code=150148)
        self.now = support.MORNING
        await self.call(p, unlock, src, 3, code=150178)
        await self.edit(p, lambda s: s['base'].update(level=129))
        await self.call(p, unlock, src, 3, code=150179)
        gem = await self.gem(p, kind=2, level=4, refine=44)
        await self.call(p, INLAY, src, 2, gem)
        await self.call(p, unlock, src, 3)
        await self.call(p, 'rpc_equip_stuff', dst)
        await self.call(p, 'rpc_shenbing_inherit_slots', src, src, code=150136)
        await self.call(p, 'rpc_shenbing_inherit_slots', src, dst)
        state = self.state(p)
        self.assertEqual(set(state[WORN]['dragon_diamonds_info']), {1, 2, 3})
        self.assertEqual(set(state[BAG][src]['dragon_diamonds_info']), {1})
        self.assertIn(gem, state[DIAMONDS])

    async def test_inherit_opened_empty_slot_preserves_matching_gem_and_rolls_back_full_bag(self):
        p = await self.player(level=129)
        await self.stock(p, {WOOD: 2})
        src, dst = await self.build(p), await self.build(p)
        opened, inherit = 'rpc_shenbing_open_slot', 'rpc_shenbing_inherit_slots'
        await self.call(p, opened, src, 2)
        jade = await self.gem(p, kind=2, level=4, refine=44)
        await self.call(p, INLAY, src, 2, jade)
        await self.call(p, opened, src, 3)
        await self.call(p, REMOVE, src, 2)
        first = await self.gem(p)
        await self.call(p, INLAY, dst, 1, first)
        await self.call(p, 'rpc_equip_stuff', dst)
        await self.call(p, inherit, src, dst)
        await self.call(p, INLAY, dst, 2, jade)
        spare = await self.gem(p)

        def sparse(state):
            bag = state[DIAMONDS]
            bag['capacity'] = 1
            bag[spare]['index'] = 2

        await self.edit(p, sparse)
        await self.call(p, inherit, src, dst, code=150154)
        p = await self.relogin(p)
        worn = self.state(p)[WORN]
        self.assertEqual(set(worn['dragon_diamonds_info']), {1, 2, 3})
        self.assertEqual(set(worn['dragon_diamonds']), {first, jade})
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=2))
        await self.call(p, inherit, src, dst)
        state = self.state(await self.relogin(p))
        self.assertEqual(set(state[WORN]['dragon_diamonds']), {first})
        self.assertEqual(state[DIAMONDS][jade], dict(worn['dragon_diamonds'][jade], index=1))
        self.assertEqual(state[DIAMONDS][spare]['index'], 2)

    async def gem(self, p, *, kind=1, level=1, refine=3, skill=0, bind=0):
        """Use a locked template/affix/skill for rare branch fixtures."""
        self.assertIn(kind, self.tw.get('dragon_diamond_refine', refine)['kind'])
        if skill:
            self.assertIn(skill, self.tw.rows['dragon_diamond_skill_prop'])
        gem = svc._diamond(self.tw, kind, level, [refine], skill, bind)
        keys = []
        await self.edit(p, lambda s: keys.append(svc._instance(s, DIAMONDS, gem)))
        return keys[0]

    async def test_scroll_sacrifices_only_the_source_and_returns_installed_gem(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 2, STONE: 3, BOOK: 1})
        src, dst, gem = await self.build(p), await self.build(p), await self.forge(p)
        view = self.state(p)[BAG][src]
        await self.call(p, INLAY, src, 1, gem)
        await self.call(p, 'rpc_shenbing_engrave', src)
        bag = self.state(p)[BAG]
        self.assertNotIn(src, bag)
        self.assertIn(gem, self.state(p)[DIAMONDS])
        scroll, = [k for k, row in entries(bag) if row['No'] == SCROLL]
        await self.call(p, 'rpc_shenbing_view_apply', scroll, dst)
        self.assertNotIn(scroll, self.state(p)[BAG])
        for field in ('shenbing_view_param1', 'shenbing_view_param2', 'shenbing_view_param3'):
            self.assertEqual(self.state(p)[BAG][dst][field], view[field])
        await self.call(p, 'rpc_shenbing_view_apply', scroll, dst, code=svc.BAD_ID)

    async def test_shop_price_funds_expiry_and_rollback_of_withdraw(self):
        seller = await self.player(level=109, gold=99999)
        buyer = await self.player(level=108, diamond=999)
        gem = await self.gem(seller, refine=4)
        await self.call(seller, 'sell', gem, 1, 1000, code=trade.ERR_TANWEI_COST)
        await self.edit(seller, lambda s: s['base'].update(gold=100000))
        sale = await self.call(seller, 'sell', gem, 1, 1000)
        sid = sale['ID']
        args = (self.wire(seller), support.HOST, sid, 1, 1000, sale['No'])
        await self.call(buyer, SHOP, *args, code=150184)
        await self.edit(buyer, lambda s: s['base'].update(level=109))
        await self.edit(buyer, lambda s: s[REPUTATION].update(score=1200))
        await self.edit(seller, lambda s: s[REPUTATION].update(score=1200))
        await self.call(seller, SHOP, *args, code=trade.ERR_SELF)
        await self.call(buyer, SHOP, 'bad', *args[1:], code=150127)
        await self.call(buyer, SHOP, args[0], 999, *args[2:], code=150127)
        await self.call(buyer, SHOP, *args[:-2], 2000, sale['No'], code=150128)
        await self.call(buyer, SHOP, *args[:-1], 3168012, code=150127)
        await self.call(buyer, SHOP, *args[:3], 2, 1000, sale['No'], code=trade.ERR_COUNT)
        await self.call(buyer, 'unsell', sid, code=150127)
        self.now += 168 * 3600
        await self.call(buyer, SHOP, *args, code=150127)
        await self.edit(seller, lambda s: s[DIAMONDS].update(capacity=1))
        await self.stock(seller, {STONE: 1})
        await self.call(seller, 'unsell', sid, code=150154)
        self.assertEqual((await self.db.chat(store.listing, svc.SHOP, sid))['wc'], 1)
        await self.edit(seller, lambda s: s[DIAMONDS].update(capacity=50))
        await self.call(seller, 'unsell', sid)
        self.assertEqual(self.held(seller, sale['No']), 1)
        self.assertEqual(self.base(seller)['gold'], 0)
        self.assertIsNone(await self.db.chat(store.listing, svc.SHOP, sid))
        await self.call(seller, 'unsell', sid, code=150127)

    async def test_two_buyers_read_one_listing_and_only_one_pays(self):
        # Real second category: 机巧灵羽·神厨. The achievement gate is jade-only.
        seller = await self.player(level=109)
        key = await self.give(seller, 3188058)
        sale = await self.call(seller, 'sell', key, 1, 2500)
        self.now += 8 * 3600
        args = (self.wire(seller), support.HOST, sale['ID'], 1, 2500, 3188058)
        buyers = [await self.player(level=109, diamond=2499) for _ in range(2)]
        for buyer in buyers:
            await self.edit(buyer, lambda s: s[REPUTATION].update(score=1200))
            await self.call(buyer, SHOP, *args, code=trade.ERR_LACK_YUANBAO)
            await self.edit(buyer, lambda s: s['base'].update(diamond=2500))
        reads, both = [], asyncio.Event()
        original = self.db.chat

        async def overlap(fn, *params):
            result = await original(fn, *params)
            if fn is store.listing:
                reads.append(result['wc'])
                if len(reads) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 5)
            return result

        with mock.patch.object(self.db, 'chat', overlap):
            replies = await asyncio.gather(*(self.send(p, SHOP, *args) for p in buyers))
        self.assertEqual(reads, [1, 1])
        self.assertCountEqual([reply[0][1][1] for reply in replies], [0, 150127])
        self.assertCountEqual([(self.base(p)['diamond'], self.held(p, 3188058, bind=1))
                               for p in buyers], [(2500, 0), (0, 1)])
        escrow = await self.db.chat(store.listing, svc.SHOP, sale['ID'])
        self.assertEqual((escrow['wc'], escrow['money']), (0, 2300))
        await self.call(buyers[0], SHOP, *args, code=150127)
        self.assertEqual(len(await self.db.chat(store.history, seller.session.char.id,
                                                svc.SHOP, 'sell')), 1)

    async def test_full_bags_and_incomplete_materials_cancel_entire_commit(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 2, STONE: 2, BOOK: 2})
        await self.call(p, FORGE, BOOK, STONE, code=150162)
        await self.stock(p, {STONE: 4})
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=2))
        await self.call(p, FORGE, BOOK, STONE, code=150154)
        await self.edit(p, lambda s: s[BAG].update(capacity=1))
        await self.call(p, BUILD, WOOD, 1, 0, code=150145)
        p = await self.relogin(p)
        self.assertEqual([self.held(p, no) for no in (WOOD, STONE, BOOK)], [2, 6, 2])
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 0)
        self.assertEqual(self.state(p)[DIAMONDS]['_forge_records'], [])

    async def test_same_frame_preserves_one_outcome_and_recovers_lost_receipt(self):
        p = await self.player(level=109)
        await self.stock(p, {BOOK: 2, STONE: 6})
        p.session.session_id, p.session.frame_number = 'forge-session', 1
        key = await self.forge(p)
        revision = p.actor.properties.revision
        self.assertEqual(await self.forge(p), key)
        await self.call(p, FORGE, BOOK + 1, STONE, code=svc.BAD_INPUT)
        await self.call(p, BUILD, WOOD, 1, 0, code=svc.BAD_INPUT)
        self.assertEqual(p.actor.properties.revision, revision)
        self.assertEqual(self.held(p, STONE), 3)
        p.session.frame_number += 1
        with mock.patch.object(p.session, 'reply', side_effect=ConnectionError('interrupted')):
            with self.assertRaises(ConnectionError):
                await self.forge(p)
        actor = p.session.char.id

        async def outstanding():
            return [r for r in await self.db.pending(actor) if r.operation.startswith('p10a.')]

        lost, = await outstanding()
        self.assertEqual(store.unpack(lost.result.decode())[0], FORGE)
        p = await self.relogin(p)
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 2)
        self.assertEqual(self.held(p, STONE), 0)
        await member.confirm_snapshot(p.session, actor, lost.revision - 1)
        self.assertEqual(len(await outstanding()), 1)
        await member.confirm_snapshot(p.session, actor, p.actor.properties.revision)
        self.assertEqual(await outstanding(), [])

    async def test_decompose_lost_reply_replays_after_id_is_gone_without_refunding_twice(self):
        p = await self.player(level=109)
        gem, other = await self.gem(p, level=3, bind=1), await self.gem(p)
        p.session.session_id, p.session.frame_number = 'decompose', 7
        name = 'rpc_decompose_stuff'
        with mock.patch.object(p.session, 'reply', side_effect=ConnectionError('interrupted')):
            with self.assertRaises(ConnectionError):
                await self.send(p, name, gem, 1, 0)
        self.assertNotIn(gem, self.state(p)[DIAMONDS])
        revision = p.actor.properties.revision
        await self.call(p, name, other, 1, 0, code=svc.BAD_INPUT)
        for _ in range(2):
            self.assertEqual(await self.send(p, name, gem, 1, 0), [
                ('rpc_stuff_operation_back', [4, 0, {'No': 3168012}]),
                ('rpc_clear_equip_by_decompose_back', [0, {'stuffs': {JADE: 13}}])])
        self.assertEqual(revision, p.actor.properties.revision)
        self.assertFalse([r for r in await self.db.pending(p.session.char.id)
                          if r.operation.startswith('p10a.')])
        p.session.frame_number += 1
        self.assertFalse(await member.try_shared(p.session, name, [gem, 1, 0]))
        p = await self.relogin(p)
        self.assertIn(other, self.state(p)[DIAMONDS])
        self.assertEqual(self.held(p, JADE, bind=1), 13)

    async def test_concurrent_forge_last_book_and_stale_session(self):
        p = await self.player(level=109)
        await self.stock(p, {BOOK: 1, STONE: 3})
        handler = member.ROUTES[FORGE].handler
        args = [BOOK, STONE]
        p.session.sent.clear()
        await asyncio.gather(*(handler(p.session, FORGE, args) for _ in range(2)))
        replies = [support.text(a)[0] for rpc, a in p.session.sent if rpc == 'shenbing_do_event']
        self.assertCountEqual([x['errcode'] for x in replies], [0, 150162])
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 1)
        restored = await self.relogin(p)
        await self.stock(restored, {BOOK: 1, STONE: 3})
        self.assertFalse(await self.send(p, FORGE, *args))
        self.assertEqual(self.held(restored, BOOK), 1)

    async def test_rolling_eight_kinds_uses_weighted_pools_and_history_cap(self):
        p = await self.player(level=109)
        await self.stock(p, {STONE: 72, **{BOOK + i: 3 for i in range(8)}})
        rng = random.Random(109)
        rolled = []

        def roll(state):
            for _ in range(3):
                for kind, cfg in self.tw.rows['dragon_diamond_forge'].items():
                    reply = svc.operate(state, self.tw, svc.Workshop.forge_gem,
                                        (cfg['book_id'], cfg['stone_id']), now=self.now, rng=rng)
                    gem = state[DIAMONDS][reply['ID']]
                    self.assertEqual(self.tw.get('shenbing_stuff_cfg', gem['No'])['kind'], kind)
                    self.assertIn(kind, self.tw.get('dragon_diamond_refine',
                                                    gem['refine_info'][0])['kind'])
                    rolled.append((gem['No'], gem['refine_info'][0], gem['diamond_skill']))

        await self.edit(p, roll)
        owner = p.actor.properties.snapshot_root(DIAMONDS, View.OWNER)
        self.assertEqual(owner['cumulate_forge_times'], 24)
        self.assertEqual(owner['forge_times_per_day'], 24)
        self.assertEqual([(rec['diamond_no'], rec['refine_no'], rec['skill_no'])
                          for rec in owner['forge_history']], rolled[-20:])
        stars = {self.tw.get('shenbing_stuff_cfg', number)['level'] for number, _, _ in rolled}
        self.assertGreaterEqual(len(stars), 3)
        self.assertTrue(any(skill for _, _, skill in rolled))
        self.assertEqual(self.held(p, STONE), 0)
        await self.stock(p, {BOOK: 1, STONE: 3})
        self.now += 86400
        await self.forge(p)
        self.assertEqual(self.state(p)[DIAMONDS]['forge_times_per_day'], 1)

    async def test_limited_event_ten_then_one_free_and_no_free_achievement_progress(self):
        p = await self.player(level=109)
        self.now = svc._timestamp(self.tw.get('shenbing_prob_up', 1)['up_start_time'])
        await self.stock(p, {BOOK: 10, STONE: 30})
        for _ in range(10):
            await self.forge(p)
        self.assertEqual(self.state(p)[DIAMONDS]['forge_up_times'], 10)
        free = await self.forge(p)
        bag = self.state(p)[DIAMONDS]
        self.assertEqual((bag['cumulate_forge_times'], bag['forge_up_times']), (10, 0))
        roll = self.tw.get('dragon_diamond_refine', bag[free]['refine_info'][0])
        self.assertEqual(roll['xilian_kind'], 4)
        self.assertEqual(bag[free]['bind'], 1)
        self.assertNotIn(1060103, self.state(p)['achievement']['finish_achievements'])
        await self.call(p, FORGE, BOOK, STONE, code=150162)
        await self.edit(p, lambda s: s[DIAMONDS].update(forge_up_times=10))
        self.now = support.MORNING
        await self.call(p, FORGE, BOOK, STONE, code=150162)

    async def test_enhance_inherit_overflow_and_achievement_do_not_duplicate(self):
        p = await self.player(level=109)
        src = await self.gem(p, level=3)
        dst = await self.gem(p)
        wrong = await self.gem(p, kind=2, refine=44)
        await self.stock(p, {JADE: 7350}, bind=1)
        await self.call(p, ENHANCE, src, STONE, 1, code=150157)
        await self.call(p, ENHANCE, src, JADE, -1, code=svc.BAD_INPUT)
        await self.call(p, ENHANCE, src, JADE, 7351, code=150159)
        await self.call(p, ENHANCE, src, JADE, 36)
        self.assertEqual(self.state(p)[DIAMONDS][src]['enhance_level'], 0)
        await self.call(p, ENHANCE, src, JADE, 1)
        self.assertEqual(self.state(p)[DIAMONDS][src]['enhance_level'], 1)
        await self.call(p, ENHANCE, src, JADE, 7313)
        await self.call(p, ENHANCE, src, JADE, 1, code=150158)
        inherit = 'rpc_dragon_diamond_inherit_enhance'
        await self.call(p, inherit, src, wrong, code=150161)
        await self.call(p, inherit, src, dst)
        await self.call(p, inherit, src, dst, code=150156)
        after = self.state(await self.relogin(p))
        self.assertEqual((after[DIAMONDS][src]['enhance_progress'],
                          after[DIAMONDS][dst]['enhance_progress']), (0, 3150))
        self.assertEqual(svc.achievement_counts(after, self.tw)['lsy_qianghua'][1], 50)
        self.assertEqual(self.held(p, JADE, bind=1), 4200)
        for ach in (1060201, 1060202):
            self.assertEqual(after['achievement']['finish_achievements'].count(ach), 1)
            self.assertNotIn('reward', after['achievement']['achievements'][str(ach)])

    async def test_decomposition_reimbursement_mixed_rollback_and_equipped_refusal(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1, BOOK: 1, STONE: 3, JADE: 37})
        key, gem = await self.build(p), await self.forge(p)
        await self.call(p, ENHANCE, gem, JADE, 37)
        await self.call(p, INLAY, key, 1, gem)
        await self.call(p, 'rpc_equip_stuff', key)
        single, many = 'rpc_decompose_stuff', 'rpc_decompose_multi_stuffs'
        await self.call(p, single, key, 1, 0, code=150192)
        await self.call(p, single, gem, 1, 0, code=150136)
        await self.call(p, 'rpc_take_off_shenbing')
        number = self.state(p)[BAG][key]['No']
        await self.call(p, single, key, 1, 0, code=svc.BAD_INPUT)
        self.assertEqual(self.state(p)[BAG][key]['No'], number)
        await self.call(p, REMOVE, key, 1)
        await self.call(p, many, [gem, gem], code=svc.BAD_INPUT)
        await self.call(p, many, [gem], [2], code=svc.BAD_INPUT)
        ordinary = await self.give(p, 324001)
        await self.call(p, many, [gem, ordinary], code=150136)
        self.assertEqual(await self.send(p, single, gem, 1, 0), [
            ('rpc_stuff_operation_back', [4, 0, {'No': 3168012}]),
            ('rpc_clear_equip_by_decompose_back', [0, {'stuffs': {JADE: 50}}])])
        self.assertEqual(self.held(p, JADE, bind=1), 50)
        pair = [await self.gem(p), await self.gem(p, level=2)]
        self.assertEqual(await self.send(p, many, pair, [1, 1]), [
            ('rpc_stuff_operation_back', [18, 0, {}]),
            ('rpc_clear_equip_by_decompose_back', [0, {'stuffs': {JADE: 14}}])])
        self.assertEqual(self.held(p, JADE, bind=0), 14)

    async def test_fusion_affixes_skill_retention_and_forbidden_inputs(self):
        p = await self.player(level=109)
        left = await self.gem(p, skill=3168001)
        right = await self.gem(p, level=2, refine=4, bind=1)
        wrong = await self.gem(p, kind=2, refine=44)
        purple = await self.gem(p, skill=3168009)
        fusion = 'rpc_dragon_diamond_sym'
        await self.call(p, fusion, left, left, code=svc.BAD_INPUT)
        await self.call(p, fusion, left, wrong, code=150161)
        await self.call(p, fusion, left, purple, code=150244)
        received = await self.call(p, fusion, left, right)
        self.assertEqual(received['revert_num'], 0)
        bag = self.state(p)[DIAMONDS]
        new = bag[received['ID']]
        self.assertNotIn(left, bag)
        self.assertNotIn(right, bag)
        self.assertIn(new['No'], (3168010, 3168011))
        self.assertEqual((new['diamond_skill'], new['bind']), (3168001, 1))
        self.assertTrue(1 <= len(new['refine_info']) <= 2)
        self.assertLessEqual(set(new['refine_info']), {3, 4})
        await self.stock(p, {JADE: 1})
        await self.call(p, ENHANCE, received['ID'], JADE, 1)
        await self.call(p, fusion, received['ID'], await self.gem(p), code=150155)

    async def test_active_passive_reserve_and_skill_collection(self):
        p = await self.player(level=109)
        await self.stock(p, {WOOD: 1})
        key = await self.build(p)
        await self.call(p, 'rpc_shenbing_open_slot', key, 2)
        await self.call(p, 'rpc_equip_stuff', key)
        a = await self.gem(p, skill=3168001)
        b = await self.gem(p, kind=2, refine=44, skill=3168002)
        c = await self.gem(p, skill=3168016)
        inherit = 'rpc_dragon_diamond_inherit_skill'
        await self.call(p, inherit, c, a, 0, 1)
        self.assertEqual(self.state(p)[DIAMONDS][c]['diamond_skill'], 0)
        self.assertEqual(self.state(p)[DIAMONDS][a]['own_skills'], {1: 3168016})
        self.assertEqual(self.state(p)[DIAMONDS][a]['bind'], 1)
        await self.call(p, INLAY, key, 1, a)
        await self.call(p, INLAY, key, 2, b)
        await self.call(p, 'rpc_shenbing_skill_switch', key, b)
        self.assertEqual(self.state(p)[BAG]['initiative_skill'], 3168002)
        switch = 'rpc_change_dragon_diamond_teji'
        await self.call(p, switch, a, 3, code=150238)
        await self.call(p, switch, a, 2, code=150237)
        await self.call(p, switch, a, 1)
        self.assertEqual(self.state(p)[BAG]['passive_skill_map'], {3168016: 1})
        await self.call(p, 'rpc_shenbing_skill_switch', key, a, code=150152)
        await self.call(p, switch, a, 1)
        await self.call(p, 'rpc_shenbing_skill_switch', key, a)
        self.assertEqual(self.state(p)[WORN]['initiative_skill'], 3168001)
        d = await self.gem(p, skill=3168001)
        await self.call(p, inherit, d, c)
        self.assertEqual(self.state(p)[DIAMONDS][c]['diamond_skill'], 3168001)
        level = 'rpc_dragon_diamond_skill_collection_up'
        await self.call(p, level, 3168002, [c], code=150241)
        before = svc.bonuses(self.state(p), self.tw)
        await self.call(p, level, 3168001, [c])
        after = self.state(p)
        self.assertNotIn(c, after[DIAMONDS])
        self.assertEqual(after[DIAMONDS]['skill_collection'], {3168001: 2})
        self.assertEqual(svc.bonuses(after, self.tw)['HP_MAX'], before.get('HP_MAX', 0) + 66)
        spare = await self.gem(p, skill=3168001)
        await self.call(p, level, 3168001, [spare] * 3, code=150241)

    async def test_all_box_templates_keep_fixed_positions_stars_affixes_and_skills(self):
        rng = random.Random(109)
        boxes = [v for v in self.tw.rows['stuff_items'].values() if v.get('lsy_openbox_kind')]
        self.assertEqual(len(boxes), 789)
        for row in boxes:
            gem = svc._box_gem(self.tw, row, 1, rng)
            cfg = self.tw.get('shenbing_stuff_cfg', gem['No'])
            self.assertIn(cfg['kind'], row['lsy_openbox_kind'])
            self.assertIn(cfg['level'], row.get('lsy_openbox_star', (1, 2, 3, 4)))
            if row.get('lsy_openbox_xilian'):
                self.assertEqual(tuple(gem['refine_info']), row['lsy_openbox_xilian'])
            if row.get('xilian_random'):
                self.assertIn(gem['refine_info'][0], dict(row['xilian_random']))
            if 'lsy_openbox_skill' in row:
                self.assertEqual(gem['diamond_skill'], max(0, row['lsy_openbox_skill']))
            self.assertGreater(svc.diamond_score(self.tw, gem), 0)

    async def test_exchange_both_skill_pairs_one_sided_and_two_sided_progress(self):
        p = await self.player(level=109)
        level_up = 'rpc_dragon_diamond_skill_collection_up'
        await self.call(p, EXCHANGE, 3168001, code=150266)
        await self.call(p, EXCHANGE, 3168011, code=150266)
        for first, second in ((3168011, 3168015), (3168045, 3168046)):
            active = await self.gem(p, skill=first)
            await self.call(p, level_up, first, [await self.gem(p, skill=first)])
            await self.call(p, EXCHANGE, first, code=svc.LACK_MATERIAL)
            await self.stock(p, {TALISMAN: 2}, bind=1)
            await self.call(p, EXCHANGE, first)
            levels = self.state(p)[DIAMONDS]['skill_collection']
            self.assertNotIn(first, levels)
            self.assertEqual(levels[second], 2)
            await self.call(p, level_up, first, [await self.gem(p, skill=first)])
            await self.call(p, EXCHANGE, second, code=150266)
            self.assertEqual(self.held(p, TALISMAN, bind=1), 1)
            await self.call(p, level_up, second, [await self.gem(p, skill=second)])
            p.session.session_id, p.session.frame_number = f'exchange-{first}', 1
            await self.call(p, EXCHANGE, second)
            await self.call(p, EXCHANGE, second)
            p = await self.relogin(p)
            bag = self.state(p)[DIAMONDS]
            levels = bag['skill_collection']
            self.assertEqual((levels[first], levels[second]), (3, 2))
            self.assertEqual(bag[active]['diamond_skill'], first)
            self.assertEqual(self.held(p, TALISMAN), 0)

    async def test_decompose_equipped_and_spare_skills_keeps_the_original_jade(self):
        p = await self.player(level=129)
        await self.stock(p, {WOOD: 1, TALISMAN: 2, JADE: 16})
        key, jade = await self.build(p), await self.gem(p, skill=3168045)
        reserve = await self.gem(p, skill=3168051)
        await self.call(p, 'rpc_dragon_diamond_inherit_skill', reserve, jade, 0, 2)
        await self.call(p, ENHANCE, jade, JADE, 16)
        await self.call(p, INLAY, key, 1, jade)
        await self.call(p, 'rpc_equip_stuff', key)
        self.assertEqual(self.state(p)[BAG]['passive_skill_map'], {3168045: 1})
        original = self.state(p)[WORN]['dragon_diamonds'][jade]
        await self.call(p, BREAK_SKILL, jade, 3, code=150238)
        await self.call(p, BREAK_SKILL, jade, 1, code=150237)
        await self.call(p, BREAK_SKILL, jade, 2)
        self.assertEqual(self.state(p)[BAG]['passive_skill_map'], {3168045: 1})
        self.assertEqual(self.held(p, TOKEN, bind=1), 15)
        p = await self.relogin(p)
        await self.call(p, BREAK_SKILL, jade, 2, code=150237)
        await self.call(p, BREAK_SKILL, jade, 0)
        p = await self.relogin(p)
        state = self.state(p)
        self.assertEqual(state[BAG]['passive_skill_map'], {})
        self.assertEqual(state[WORN]['dragon_diamonds'][jade],
                         dict(original, diamond_skill=0, own_skills={}))
        self.assertEqual((self.held(p, TOKEN, bind=1), self.held(p, TALISMAN)), (30, 0))

    async def test_skill_decomposition_full_bag_missing_cost_and_validated_whitelist(self):
        p = await self.player(level=109)
        wrong = await self.gem(p, skill=3168011)
        await self.call(p, BREAK_SKILL, wrong, 0, code=150266)
        jade = await self.gem(p, skill=3168047)
        await self.call(p, BREAK_SKILL, jade, 0, code=svc.LACK_MATERIAL)
        await self.stock(p, {TALISMAN: 2})
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=3))
        await self.call(p, BREAK_SKILL, jade, 0, code=150154)
        p = await self.relogin(p)
        self.assertEqual(self.held(p, TALISMAN), 2)
        self.assertEqual(self.state(p)[DIAMONDS][jade]['diamond_skill'], 3168047)
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=4))
        p.session.session_id, p.session.frame_number = 'decompose-skill', 1
        await self.call(p, BREAK_SKILL, jade, 0)
        await self.call(p, BREAK_SKILL, jade, 0)
        p = await self.relogin(p)
        self.assertEqual(self.held(p, TOKEN, bind=0), 15)
        self.assertEqual(self.held(p, TALISMAN), 1)
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=5))
        other = await self.gem(p, skill=3168046)
        await self.edit(p, lambda s: s['base'].update(level=130))
        await self.call(p, BREAK_SKILL, other, 0, code=svc.BAD_INPUT)
        await self.call(p, EXCHANGE, 3168046, code=svc.BAD_INPUT)
        await self.edit(p, lambda s: s['base'].update(level=109))
        await self.call(p, BREAK_SKILL, other, 0)
        self.assertEqual((self.held(p, TOKEN), self.held(p, TALISMAN)), (30, 0))

    async def test_daily_gift_skip_rows_free_weights_and_distinct_refresh_at_five(self):
        self.assertEqual({k: row['skip'] for k, row in self.tw.rows['longshouyu_npc_shop'].items()},
                         {1: 1, 2: 1})
        self.assertEqual(self.tw.get('stuff_items', 507617)['related_box_num'], (45028,))
        self.assertEqual(self.tw.get('rewards', 45028)['random_stuff_list'],
                         (((13168042, 2, 80), (13168042, 5, 12), (13168042, 10, 8)),))
        p = await self.player(level=109, diamond=120)
        self.now = svc._timestamp((2027, 1, 15, 4, 59, 59))
        await self.edit(p, lambda s: s['activity_info'].update(
            small_gift={10086: {'free_gift_ts': self.now}}))
        for pick, amount in ((1, 2), (80, 2), (81, 5), (92, 5), (93, 10), (100, 10)):
            before = self.held(p, JADE, bind=1)
            with mock.patch.object(svc.consumables, '_randint', return_value=pick) as roll:
                self.assertEqual(await self.call(p, FREE), {})
                await self.call(p, FREE, code=150205)
                roll.assert_called_once_with(1, 100)
            self.assertEqual(self.held(p, JADE, bind=1), before + amount)
            self.assertEqual(self.held(p, JADE, bind=0), 0)
            for no in (507617, 507718, 507618):
                self.assertEqual(self.held(p, no), 0)
            if pick in (1, 80):
                await self.call(p, PAID, 2, 1)
                await self.call(p, PAID, 2, 1, code=150206)
            p = await self.relogin(p)
            activity = self.state(p)['activity_info']
            self.assertEqual(activity['shenbing_gift'][1],
                             dict(ts_last_refresh=self.now, fetch_count=1))
            self.assertIn(10086, activity['small_gift'])
            await self.call(p, FREE, code=150205)
            self.now += 1 if pick == 1 else 86400
        self.assertEqual(self.base(p)['diamond'], 0)
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 0)
        self.assertNotIn('activity_info', p.actor.properties.snapshot(View.OBSERVER))

    async def test_daily_choice_all_positions_and_limited_star_affix_pools(self):
        p = await self.player(level=129, diamond=480)
        choices = self.tw.rows['longshouyu_npc_shop_item']
        self.assertEqual(set(choices), set(range(1, 9)))
        for no, row in choices.items():
            with self.subTest(position=no):
                before = self.state(p)[DIAMONDS]
                result = await self.call(p, PAID, 2, no)
                self.assertEqual(result.keys(), {'dragon_diamond'})
                gem = result['dragon_diamond']
                key = gem['ID']
                self.assertEqual((gem['wc'], gem['bind'], gem['diamond_skill']), (1, 0, 0))
                cfg = self.tw.get('shenbing_stuff_cfg', gem['No'])
                self.assertEqual(cfg['kind'], row['kind'])
                self.assertIn(cfg['level'], (1, 2))
                refine, = gem['refine_info']
                attr = self.tw.get('dragon_diamond_refine', refine)
                self.assertEqual(attr['xilian_kind'], 3)
                self.assertIn(row['kind'], attr['kind'])
                p = await self.relogin(p)
                after = self.state(p)[DIAMONDS]
                self.assertEqual(after.keys() - before.keys(), {key})
                self.assertEqual(gem, sync.project_item(key, after[key], in_bag=True))
                self.assertEqual(after['_forge_records'], [])
                self.now += 86400
        self.assertEqual(self.base(p)['diamond'], 0)
        with mock.patch.object(svc.RANDOM, 'choices', side_effect=lambda xs, **_: [xs[-1]]) as draw:
            out = svc._daily_jade(self.tw, choices[1], False, svc.RANDOM)
            self.assertEqual(draw.call_args_list[0].kwargs['weights'], [90, 10])
            self.assertEqual(self.tw.get('shenbing_stuff_cfg', out['No'])['level'], 2)
            self.assertEqual(draw.call_count, 2)

    async def test_daily_payment_eligibility_amount_and_full_bag_rollback(self):
        p = await self.player(level=108, diamond=10)
        for name, args in [(FREE, ()), (PAID, (2, 1))]:
            await self.call(p, name, *args, code=150204)
        await self.edit(p, lambda s: s['base'].update(level=130))
        await self.call(p, PAID, 2, 1, code=svc.BAD_INPUT)
        await self.edit(p, lambda s: s['base'].update(level=109, free_diamond=49))
        for index in (0, 1, 3, '2'):
            await self.call(p, PAID, index, 1, code=150200)
        for kind in (0, 9, '1', [1]):
            await self.call(p, PAID, 2, kind, code=150199)
        await self.call(p, PAID, 2, 8, code=21)
        await self.edit(p, lambda s: s['base'].update(free_diamond=50))
        await self.stock(p, {STONE: 1})
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=1))
        await self.call(p, PAID, 2, 8, code=150154)
        await self.call(p, FREE, code=150154)
        p = await self.relogin(p)
        self.assertNotIn('shenbing_gift', self.state(p)['activity_info'])
        self.assertEqual((self.base(p)['diamond'], self.base(p)['free_diamond']), (10, 50))
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=3))
        result = await self.call(p, PAID, 2, 8)
        self.assertEqual(result['dragon_diamond']['bind'], 1)
        self.assertEqual((self.base(p)['diamond'], self.base(p)['free_diamond']), (0, 0))
        await self.call(p, FREE)

    async def test_daily_bound_funds_concurrency_and_lost_reply_keep_one_roll(self):
        p = await self.player(level=109, diamond=75)
        await self.edit(p, lambda s: s['base'].update(free_diamond=120))
        p.session.session_id, p.session.frame_number = 'gift', 1
        with mock.patch.object(p.session, 'reply', side_effect=ConnectionError('interrupted')):
            with self.assertRaises(ConnectionError):
                await self.send(p, PAID, 2, 6)
        snapshot = self.state(p)
        revision = p.actor.properties.revision
        await self.call(p, PAID, 2, 5, code=svc.BAD_INPUT)
        paid = await self.call(p, PAID, 2, 6)
        self.assertIn(paid['dragon_diamond']['ID'], snapshot[DIAMONDS])
        self.assertEqual(self.state(p), snapshot)
        self.assertEqual(p.actor.properties.revision, revision)
        self.assertEqual((self.base(p)['diamond'], self.base(p)['free_diamond']), (75, 60))
        p = await self.relogin(p)
        self.now += 86400
        handler = self.registry.by_name[PAID].handler
        await asyncio.gather(*(handler(p.session, PAID, [2, k]) for k in (1, 2)))
        replies = [v for name, v in p.session.sent if name == PAID + '_back']
        self.assertEqual(sorted(v[1] for v in replies), [0, 150206])
        p = await self.relogin(p)
        self.assertEqual(len(dict(entries(self.state(p)[DIAMONDS]))), 2)
        self.assertEqual((self.base(p)['diamond'], self.base(p)['free_diamond']), (75, 0))

    async def test_box_bind_selection_ten_draw_rollback_and_result_map(self):
        p = await self.player(level=109)
        name = 'rpc_dragon_diamond_free_treasure_box'
        await self.give(p, 507800 + day_play.BIND_OFFSET)
        await self.give(p, 507952, 10)
        await self.call(p, name, 507800, 0, 1, False, code=150298)
        await self.call(p, name, BOOK, 0, 1, False, code=150222)
        await self.call(p, name, 507952, 0, 11, True, code=svc.BAD_INPUT)
        await self.call(p, name, 507952, 0, 10, False, code=svc.BAD_INPUT)
        result = await self.call(p, name, 507800, 1, 1, False)
        gem, = result['dragon_diamond'].values()
        self.assertEqual((gem['No'], gem['bind'], gem['wc'], gem['diamond_skill']),
                         (3168010, 1, 1, 3168001))
        self.assertIn(gem['ID'], self.state(p)[DIAMONDS])
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=10))
        await self.call(p, name, 507952, 0, 10, True, code=150154)
        self.assertEqual(self.held(p, 507952), 10)
        await self.edit(p, lambda s: s[DIAMONDS].update(capacity=50))
        result = await self.call(p, name, 507952, 0, 10, True)
        self.assertEqual(result['stuff_no'], 507952)
        self.assertEqual(len(result['dragon_diamond']), 10)
        for key, item in result['dragon_diamond'].items():
            self.assertEqual(key, item['ID'])
            self.assertEqual(item['refine_info'], [4, 4, 4, 4])
            self.assertEqual(item['diamond_skill'], 0)
        self.assertEqual(self.held(p, 507952), 0)
        self.assertEqual(self.state(p)[DIAMONDS]['cumulate_forge_times'], 0)
