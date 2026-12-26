"""TW 63.1.1.79. Offline C2S/S2C codec, real Registry, temporary SQLite only."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest import mock

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p10_inventory as member
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol import rpc_index
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import consumables, diamonds, equipment, mail, stacks, trade
from hjyy.services import p10_inventory as svc, p10_shenbing as artifact
from hjyy.services.task_items import TaskItems
from hjyy.services.tw_export import EXPORT
from hjyy.storage import emails
from hjyy.sync import daily, p8_achieve_book, p10_inventory as sync, p10_shenbing, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults, replacements
from hjyy.sync.p10_inventory import BANK, GEM, NORMAL, TEMP
from hjyy.sync.p10_shenbing import BAG, DIAMONDS, entries
from hjyy.sync.schema import View
from tests.unit import test_p10a_shenbing as prior
from tests.unit import test_trade_auction_p6b as support

_ACT = CATALOG.children['activity_info']
SCHEMA = replace(prior.SCHEMA, children={
    **prior.SCHEMA.children, **sync.ROOTS,
    'activity_info': replace(_ACT, children={**_ACT.children, **sync.ACTIVITY_CHILDREN}),
    GEM: daily.bound_bag(CATALOG.children[GEM]),
    'task_stuffs_data': daily.bound_bag(CATALOG.children['task_stuffs_data'])})
CART = 'rpc_shopping_cart_settle_stuffs'
MULTI = 'rpc_use_multi_stuffs'
BOX, SINGLE, BOUND, MATERIAL = 516001, 201003, 10360064, 360064


class Inventory(unittest.IsolatedAsyncioTestCase):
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
    give_gear = support.TradeCase.give_gear
    state = support.TradeCase.state

    def count(self, player, no, bind=0):
        # These assertions distinguish the ordinary bag from the typed one.
        return sum(item['wrap_count'] for _, item in entries(self.state(player)[NORMAL])
                   if item['No'] == no and item.get('bind', 0) == bind)

    base = support.TradeCase.base
    query = support.TradeCase.query
    mails = support.TradeCase.mails
    relogin = prior.ShenbingTests.relogin
    stock = prior.ShenbingTests.stock
    held = prior.ShenbingTests.held

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base)

        def restore(state):
            self.normal_items.initialize(state)
            diamonds.DiamondItems.load(self.tw).initialize(state)
            TaskItems.load(self.tw).initialize(state)
            equipment.initialize(state, self.tw)
            state.setdefault('silver_bank_data', {'principal': 0})
            support.sync.initialize(state, self.tw)
            initial = {}
            p8_achieve_book.restore(initial)
            state.setdefault('achievement', initial['achievement'])
            p10_shenbing.restore(state)
            sync.restore(state)
            svc.refresh_cart(state, self.tw, self.now)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=restore)

    def owner(self, player, root):
        return player.actor.properties.snapshot_root(root, View.OWNER)

    async def dispatch(self, player, name, *args):
        index = rpc_index.calculate_rpc_index(name)
        method = self.registry.by_name[self.registry.by_index[index]]
        args, kw = decode_args(encode_args(list(args), {}))
        method.match_keywords(len(args), kw)
        await method.handler(player.session, name, args)

    async def call(self, player, name, *args, code=0):
        start = len(player.session.sent)
        if code:
            before = self.state(player)
            revision = player.actor.properties.revision
        await self.dispatch(player, name, *args)
        replies = [(k, support.text(v)) for k, v in player.session.sent[start:] if k != 'properties']
        self.assertEqual(len(replies), 1, replies)
        rpc, result = replies[0]
        if name == CART:
            self.assertEqual(rpc, 'rpc_shopping_cart_event')
            self.assertEqual(result, [{'event': 'e_shopping_cart_settle_stuffs', 'err_code': code}])
        elif name in (MULTI, 'rpc_use_stuff_multi'):
            self.assertEqual((rpc, *result[:2]), ('rpc_stuff_operation_back', 1, code))
        else:
            bank = name.startswith('bank_')
            event = name.removeprefix('bank_' if bank else 'temp_bag_')
            event = {'store_all': 'store', 'clear_bag': 'discard'}.get(event, event)
            self.assertEqual((rpc, result), ('rpc_bank' if bank else 'rpc_temp_bag', [event, code, {}]))
        if code:
            self.assertEqual(self.state(player), before)
            self.assertEqual(player.actor.properties.revision, revision)
        return result[-1]

    async def award(self, player, op, reward, *, fail=False):
        plan = svc.Overflow(self.world, player.session.char.id, op, self.now)

        def apply(state):
            plan.apply(state, reward)
            return b'award'

        def extra(db, entity, saved):
            plan.commit(db, entity, saved)
            if fail:
                raise trade.Refused(30)

        async with player.lock:
            receipt = await self.world.change_locked(player, op, apply, extra_commit=extra)
            await trade.deliver(player.session, player, [receipt], plan.messages())
        return plan

    async def fill(self, player, slots=40):
        await self.edit(player, lambda s: self.normal_items.grant(s, SINGLE, slots))
        return [k for k, row in entries(self.state(player)[NORMAL]) if row['No'] == SINGLE]

    def test_registry_uses_only_locked_names_and_exact_client_signatures(self):
        names = set(json.loads((ROOT / 'data/rpc_names.json').read_text())['names'])
        self.assertEqual(len(member.ROUTES), 11)
        self.assertFalse((set(member.ROUTES) | {'rpc_temp_bag', 'rpc_bank',
                         'rpc_shopping_cart_event', 'rpc_stuff_operation_back'}) - names)
        self.assertEqual(len(self.registry.by_name), len(self.registry.by_index))
        self.assertIn('rpc_use_stuff_multi', self.registry.modules['imp_stacks'])
        for name, route in member.ROUTES.items():
            index = rpc_index.calculate_rpc_index(name)
            self.assertEqual(self.registry.by_index[index], name)
            self.assertEqual(set(self.catalog.get(index).sampled_arities), route.signatures)
            self.assertEqual(self.registry.by_name[name].requires, 'catalog')
        with mock.patch.dict(tw_permissions._GROUPS,
                             {**sync.PERMISSIONS_GROUPS, **p10_shenbing.PERMISSIONS_GROUPS}):
            tw_permissions.verify_permissions(SCHEMA)

    async def test_bank_pages_fees_level_and_private_persistence(self):
        p = await self.player(level=1)
        await self.call(p, 'bank_unlock', 1, code=svc.LEVEL)
        p = await self.player(level=2, gold=3_000_000)
        self.assertEqual([b['is_unlocked'] for b in self.owner(p, BANK)], [1, 0, 0, 0, 0])
        self.assertNotIn(BANK, p.actor.properties.snapshot(View.OBSERVER))
        self.assertNotIn(TEMP, p.actor.properties.snapshot(View.OBSERVER))
        await self.call(p, 'bank_unlock', 2, code=svc.BANK_ID)
        await self.call(p, 'bank_expand_capacity', 1, 5, code=svc.LOCKED)
        # The wire encodes True as 1. Check Python-only bool before encoding.
        with self.assertRaises(svc.Refused):
            svc.bank(self.state(p), self.tw, 'bank_unlock', True)
        for bad in (-1, 5, 1.0, '0'):
            await self.call(p, 'bank_unlock', bad, code=svc.BANK_ID)
        for bad in (0, 1, -5, True, 4):
            await self.call(p, 'bank_expand_capacity', 0, bad, code=svc.EXPAND_NUM)
        await self.call(p, 'bank_expand_capacity', 0, 10)
        self.assertEqual(self.base(p)['gold'], 2_700_000)
        self.assertEqual(self.owner(p, BANK)[0]['capacity'], 35)
        await self.call(p, 'bank_expand_capacity', 0, 20, code=svc.CAPACITY)
        for n in range(1, 5):
            await self.call(p, 'bank_unlock', n)
        await self.call(p, 'bank_unlock', 4, code=svc.BANK_ID)
        p = await self.relogin(p)
        self.assertEqual(self.base(p)['gold'], 800_000)
        self.assertEqual(self.state(p)['silver_bank_data'], {'principal': 0})
        self.assertEqual([b['capacity'] for b in self.owner(p, BANK)], [35, 25, 25, 25, 25])
        await self.call(p, 'bank_expand_capacity', 0, 15, code=svc.GOLD)

    async def test_bank_store_batch_sort_merge_bound_fetch_and_relogin(self):
        p = await self.player()
        box = await self.give(p, BOX, 3)
        free = await self.give(p, MATERIAL, 1)
        bound = await self.give(p, BOUND, 2)
        await self.call(p, 'bank_store', 0, box)
        await self.call(p, 'bank_store_all', 0, [free, bound])
        another = await self.give(p, BOUND, 3)
        await self.call(p, 'bank_store', 0, another)
        await self.call(p, 'bank_clear_up', 0)
        page = self.owner(p, BANK)[0]
        self.assertNotIn('count', page)  # BankStuffs:97, unlike TempBag:44
        self.assertEqual({key for key, _ in entries(page)}, {box, free, bound})
        self.assertEqual((page[bound]['wc'], page[bound]['bind']), (5, 1))
        self.assertEqual((page[free]['wc'], page[free]['bind']), (1, 0))
        self.assertEqual(page[box]['index'], 2)
        self.assertNotIn(another, page)
        p = await self.relogin(p)
        self.assertEqual(self.owner(p, BANK)[0], page)
        await self.call(p, 'bank_fetch', 0, bound)
        self.assertEqual(self.count(p, MATERIAL, 1), 5)
        self.assertIn(bound, self.state(p)[NORMAL])
        await self.call(p, 'bank_fetch', 0, bound, code=svc.BANK_ITEM)

    async def test_bank_forbidden_ambiguous_and_full_roll_back_every_stack(self):
        p = await self.player()
        ids = await self.fill(p, 26)
        await self.edit(p, lambda s: TaskItems.load(self.tw).grant(s, 400211, 2))
        task, = (k for k, _ in entries(self.state(p)['task_stuffs_data']))
        await self.call(p, 'bank_store', 0, task, code=svc.FORBIDDEN)
        for bad in ([ids[0], ids[0]], [ids[0], 'a' * 24], [], [b''], 1):
            await self.call(p, 'bank_store_all', 0, bad, code=svc.BANK_ITEM)
        await self.call(p, 'bank_store_all', 0, ids, code=svc.CAPACITY)
        await self.call(p, 'bank_store_all', 0, ids[:25])
        self.assertEqual({key for key, _ in entries(self.owner(p, BANK)[0])}, set(ids[:25]))
        await self.fill(p, 39)
        await self.call(p, 'bank_fetch', 0, ids[0], code=svc.BAG_FULL)
        await self.call(p, 'bank_store', 0, ids[-1], code=svc.CAPACITY)
        self.assertEqual(self.count(p, SINGLE), 40)
        other = await self.player()
        await self.call(other, 'bank_fetch', 0, ids[0], code=svc.BANK_ITEM)
        draft = self.state(p)
        draft[GEM][ids[-1]] = dict(No=303001, wrap_count=1, index=1)
        with self.assertRaises(svc.Refused):
            svc.bank(draft, self.tw, 'bank_store', 0, ids[-1])

    async def test_legacy_out_of_range_index_does_not_expand_capacity_on_fetch(self):
        p = await self.player(level=109)
        await self.stock(p, {prior.STONE: 1}, bind=0)
        await self.stock(p, {prior.STONE: 1}, bind=1)
        a, b = (key for key, _ in entries(self.state(p)[DIAMONDS]))
        await self.call(p, 'bank_store', 0, a)
        def old_indices(state):
            state[DIAMONDS]['capacity'] = 1
            state[DIAMONDS][b]['index'] = 2
        await self.edit(p, old_indices)
        await self.call(p, 'bank_fetch', 0, a, code=svc.BAG_FULL)
        state = self.state(p)
        self.assertIn(a, state[BANK][0])
        self.assertEqual(state[DIAMONDS][b]['index'], 2)
        self.assertNotIn(a, state[DIAMONDS])
        state[TEMP][b] = {'index': self.now, BAG: {'dragon_diamonds': {a: {'ID': a}}}}
        self.assertCountEqual(list(svc._owners(state, a)), [artifact.WORN, 0])

    async def test_store_equipment_materials_and_gems_retains_instances_and_details(self):
        p = await self.player()
        gear = await self.give_gear(p)
        await self.stock(p, {prior.WOOD: 2, prior.STONE: 3}, bind=1)
        await self.edit(p, lambda s: diamonds.DiamondItems.load(self.tw).grant(s, 303001, 2))
        state = self.state(p)
        ids = {name: next(entries(state[name]))[0] for name in (BAG, DIAMONDS, GEM)}
        ids[equipment.BAG] = gear
        await self.call(p, 'bank_store_all', 0, list(ids.values()))
        page = self.owner(p, BANK)[0]
        self.assertEqual(page[gear]['extra']['BASE_ATTR'], state[equipment.BAG][gear]['BASE_ATTR'])
        self.assertEqual(page[ids[DIAMONDS]]['bind'], 1)
        self.assertFalse(set(page[gear]) & set(sync.SOURCES))
        p = await self.relogin(p)
        for root, key in ids.items():
            await self.call(p, 'bank_fetch', 0, key)
            self.assertEqual(self.state(p)[root][key], state[root][key])
        equipment.validate(self.state(p), self.tw)

    async def test_clear_and_merge_special_tabs_respect_metadata_and_binding(self):
        p = await self.player()
        await self.stock(p, {prior.WOOD: 2, prior.STONE: 3}, bind=1)
        await self.stock(p, {prior.WOOD: 1, prior.STONE: 2})
        for root, kind in ((BAG, 3167), (DIAMONDS, 3168)):
            key, other = [k for k, _ in entries(self.state(p)[root])]
            new = 'a' * 23 + str(kind % 10)

            def split(s):
                item = s[root][key]
                item['wrap_count'] -= 1
                s[root][new] = dict(item, index=9, wrap_count=1)
            await self.edit(p, split)
            await self.dispatch(p, 'rpc_clear_up_stuff', kind)
            bag = self.state(p)[root]
            self.assertNotIn(new, bag)
            self.assertEqual(bag[other]['bind'], 0)
            self.assertEqual(bag[key]['bind'], 1)
            self.assertEqual(bag[key]['wrap_count'], 2 if root == BAG else 3)
            self.assertIn('passive_skill_map' if root == BAG else '_forge_records', bag)

    async def test_temp_pick_one_all_and_drop_keep_bind_and_time(self):
        p = await self.player()
        ids = await self.fill(p)
        for no in (BOUND, BOUND, MATERIAL):
            self.now += 1
            await self.award(p, f'temp.{self.now}', {'stuffs': [(no, 1)]})
        bag = self.owner(p, TEMP)
        self.assertEqual((bag['count'], bag['capacity']), (3, 12))
        keys = sorted((k for k, _ in entries(bag)), key=lambda k: bag[k]['index'])
        self.assertEqual([bag[k]['bind'] for k in keys], [1, 1, 0])
        self.assertEqual(bag[keys[0]]['index'], self.now - 2)
        self.assertNotIn('capacity', self.state(p)[TEMP])
        await self.call(p, 'temp_bag_fetch', '', code=svc.FULL)
        await self.call(p, 'temp_bag_fetch', keys[0], code=svc.FULL)
        await self.call(p, 'bank_store', 0, ids[0])
        await self.call(p, 'temp_bag_fetch', '', code=svc.FULL)
        await self.call(p, 'temp_bag_fetch', keys[0])
        self.assertEqual(self.count(p, MATERIAL, 1), 1)
        await self.call(p, 'temp_bag_fetch', keys[0], code=stacks.BAD_ID)
        await self.call(p, 'temp_bag_discard', keys[2])
        p = await self.relogin(p)
        self.assertEqual(self.owner(p, TEMP)['capacity'], 12)
        await self.call(p, 'temp_bag_fetch', '')
        self.assertEqual(self.count(p, MATERIAL, 1), 2)
        self.assertEqual(self.count(p, MATERIAL), 0)
        self.assertEqual(self.owner(p, TEMP)['count'], 0)

    async def test_temp_clear_does_not_touch_other_bags(self):
        p = await self.player()
        await self.fill(p)
        await self.award(p, 'bulk', {'stuffs': [(SINGLE, 2)]})
        self.assertEqual(self.owner(p, TEMP)['count'], 2)
        await self.call(p, 'temp_bag_clear_bag')
        self.assertEqual(self.owner(p, TEMP)['count'], 0)
        self.assertEqual(self.count(p, SINGLE), 40)
        await self.call(p, 'temp_bag_discard', '', code=stacks.BAD_ID)
        await self.call(p, 'temp_bag_clear_bag', code=stacks.BAD_ID)

    async def test_overflow_fills_existing_stack_and_temp_then_mails_bound_remainder(self):
        p = await self.player()
        ids = await self.fill(p, 39)
        await self.give(p, 201043, 9)
        plan = await self.award(p, 'cap.1', {'stuffs': [(201043, 11), (SINGLE, 12),
                                                         (BOUND, 3)], 'tokens': [(3, 321)]})
        self.assertEqual(self.count(p, 201043), 10)
        self.assertEqual(self.base(p)['gold'], 1_000_321)
        self.assertEqual(self.owner(p, TEMP)['count'], 12)
        self.assertEqual(len(await self.mails(p)), 1)
        self.assertEqual((await self.mails(p))[0][1], {'stuffs': [[201043, 10], [BOUND, 3]]})
        self.assertEqual(plan.messages(), [('rpc_temp_bag', 'on_bag_full', 0, {})])
        eid = plan.records[0]['eid']
        with mock.patch.object(mail, 'time') as clock:
            clock.time.return_value = self.now
            err, _, _ = await mail.claim_reward(self.world, p, mail.SYS_EMAIL, eid)
            self.assertEqual(err, mail.ERR_EMAIL_RECEIVE_REWARD_FAILED)
            self.assertEqual(self.count(p, MATERIAL, 1), 0)
            await self.call(p, 'bank_store_all', 0, ids[:2])
            claims = await asyncio.gather(*(mail.claim_reward(self.world, p, 3, eid)
                                            for _ in range(2)))
            self.assertEqual(sorted(row[0] for row in claims), [0, mail.ERR_EMAIL_RECEIVE_AGAIN])
            p = await self.relogin(p)
            err, _, _ = await mail.claim_reward(self.world, p, 3, eid)
            self.assertEqual(err, mail.ERR_EMAIL_RECEIVE_AGAIN)
        self.assertEqual(self.count(p, 201043), 20)
        self.assertEqual(self.count(p, MATERIAL, 1), 3)
        self.assertEqual(self.count(p, MATERIAL), 0)
        self.assertEqual(self.owner(p, TEMP)['count'], 12)

    async def test_overflow_and_checkpoint_commit_or_rollback_together_and_replay_once(self):
        p = await self.player()
        before = self.state(p)
        reward = {'stuffs': [(SINGLE, 55)], 'tokens': {1: 41, 3: 301, 1126: 22}}
        with self.assertRaises(trade.Refused):
            await self.award(p, 'overflow.rollback', reward, fail=True)
        self.assertEqual(self.state(p), before)
        self.assertEqual(await self.mails(p), [])
        await self.award(p, 'overflow.rollback', reward)
        saved = self.state(p)
        self.assertEqual(self.count(p, SINGLE), 40)
        self.assertEqual(self.owner(p, TEMP)['count'], 12)
        self.assertEqual((await self.mails(p))[0][1], {'stuffs': [[SINGLE, 3]]})
        await self.award(p, 'overflow.rollback', reward)
        p = await self.relogin(p)
        self.assertEqual(self.state(p), saved)
        self.assertEqual(len(await self.mails(p)), 1)
        self.assertEqual((self.base(p)['black_coin'], self.base(p)['festival_coins'][1126]),
                         (41, 22))

    async def test_expired_daily_reward_retains_encoded_ids_through_mail_and_claim(self):
        # day_play.refresh collects the old day's unclaimed level in expired_rewards.
        from hjyy.services import day_play
        p = await self.player()
        await self.give(p, MATERIAL, 4)
        old = {}
        daily.initialize(old, self.tw)
        data = old['day_play']
        data.update(refresh_time=self.now - 86400, rewards={5: 2013}, reward_details={
            5: {'stuffs': {no: low for no, low, high in self.tw.get('rewards', 2013)['fixed_stuff']
                           if low == high}, 'tokens': {}}})
        self.assertTrue(day_play.refresh(old, self.tw, self.now))
        self.assertIn(BOUND, data['expired_rewards'])
        fields = mail.prepare_record(
            self.tw, p.session.char.id, title='系统邮件', content='系统邮件',
            source='day_play', idempotency_key='day.2013', now=self.now,
            reward={'stuffs': data['expired_rewards']})
        self.assertIn([BOUND, 1], json.loads(fields['reward_json'])['stuffs'])

        def insert(db, entity, projection):
            self.assertEqual(mail.insert_prepared_in_transaction(db, fields), fields['eid'])
            self.assertEqual(mail.insert_prepared_in_transaction(db, fields), fields['eid'])

        async with p.lock:
            await self.world.change_locked(p, 'day.2013', lambda _: b'daily', extra_commit=insert)
        self.assertEqual(len(await self.mails(p)), 1)
        with mock.patch.object(mail, 'time') as clock:
            clock.time.return_value = self.now
            err, _, _ = await mail.claim_reward(self.world, p, 3, fields['eid'])
            self.assertEqual(err, 0)
            err, _, _ = await mail.claim_reward(self.world, p, 3, fields['eid'])
            self.assertEqual(err, mail.ERR_EMAIL_RECEIVE_AGAIN)
        p = await self.relogin(p)
        self.assertEqual(self.count(p, MATERIAL), 4)
        self.assertEqual(self.count(p, MATERIAL, 1), 1)
        self.assertFalse(day_play.refresh(old, self.tw, self.now))

    async def test_claim_does_not_resurrect_expired_or_foreign_mail(self):
        p = await self.player()
        other = await self.player()
        fields = mail.prepare_record(self.tw, p.session.char.id, title='系统邮件', content='系统邮件',
                                     source='daily', idempotency_key='expired.1',
                                     reward={'stuffs': [[BOUND, 2]]}, now=self.now, expire_days=1)
        await self.db.chat(lambda db: emails.insert_email(db, **fields))
        with mock.patch.object(mail, 'time') as clock:
            clock.time.return_value = self.now + 1
            self.assertEqual((await mail.claim_reward(self.world, other, 3, fields['eid']))[0],
                             mail.ERR_EMAIL_EID_INVALID)
            clock.time.return_value = self.now + 86400
            self.assertEqual((await mail.claim_reward(self.world, p, 3, fields['eid']))[0],
                             mail.ERR_EMAIL_EID_INVALID)
        self.assertEqual(self.count(p, MATERIAL, 1) + self.count(other, MATERIAL, 1), 0)

    async def test_bound_special_material_overflow_and_equipment_binding(self):
        p = await self.player()
        await self.stock(p, {prior.STONE: 50 * 9999})
        await self.award(p, 'special.1', {'stuffs': [(13_168_001, 2), (10_100_155, 1)]})
        key, row = next(entries(self.owner(p, TEMP)))
        self.assertEqual((row['No'], row['wc'], row['bind']), (prior.STONE, 2, 1))
        self.assertEqual(next(entries(self.state(p)[equipment.BAG]))[1]['bind'], 1)
        await self.call(p, 'temp_bag_fetch', key, code=svc.FULL)
        free, _ = next(entries(self.state(p)[DIAMONDS]))
        await self.call(p, 'bank_store', 0, free)
        await self.call(p, 'temp_bag_fetch', key)
        self.assertEqual(self.held(p, prior.STONE, 1), 2)
        self.assertEqual(self.count(p, prior.STONE, 1), 0)

    async def test_cart_settles_verified_price_rebate_once_and_resets_at_five(self):
        p = await self.player(diamond=1_000)
        await self.edit(p, lambda s: s['base'].update(free_diamond=200))
        selected = {1: 5, 2: 1, 3: 1}
        await self.call(p, CART, selected)
        # 5*60 + 400 + 100 = 800. Apply the 40 rebate without also applying 15.
        self.assertEqual((self.base(p)['free_diamond'], self.base(p)['diamond']), (0, 440))
        self.assertEqual(self.base(p)['festival_coins'][1386], 800)
        self.assertEqual(self.count(p, 507560), 5)
        self.assertEqual(self.count(p, 301002), 1)
        self.assertEqual((self.held(p, prior.STONE), self.count(p, prior.STONE)), (1, 0))
        cart = self.owner(p, 'activity_info')['shopping_cart']
        self.assertEqual(cart, {'sale_map': selected, 'last_sales': {}})
        await self.call(p, CART, {1: 1}, code=svc.CART_USED)
        self.now += 19 * 3600 - 1  # support.MORNING is 10:00 Taipei.
        p = await self.relogin(p)
        await self.call(p, CART, {1: 1}, code=svc.CART_USED)
        self.now += 1
        p = await self.relogin(p)
        self.assertNotIn(1386, self.base(p)['festival_coins'])
        await self.call(p, CART, {2: 1})
        self.assertEqual(self.base(p)['diamond'], 55)
        self.assertEqual(self.owner(p, 'activity_info')['shopping_cart'],
                         {'sale_map': {2: 1}, 'last_sales': selected})

    async def test_cart_rejects_injected_price_bad_counts_over_limit_insufficient_and_full(self):
        p = await self.player(diamond=300)
        for selection, failure in (
                ({}, svc.CART_ID), ([1, 1], svc.CART_ID), ({999: 1}, svc.CART_ID),
                ({'1': 1}, svc.CART_ID), ({1: 1, 'price': 1}, svc.CART_ID),
                ({1: 0}, svc.CART_LIMIT), ({3: -5}, svc.CART_LIMIT),
                ({2: 6}, svc.CART_LIMIT), ({1: 2.0}, svc.CART_LIMIT),
                ({3: 26}, svc.CART_LIMIT), ({2: 1}, svc.CART_MONEY)):
            await self.call(p, CART, selection, code=failure)
        await self.fill(p)
        await self.call(p, CART, {3: 1, 1: 2}, code=svc.FULL)
        self.assertEqual(self.held(p, prior.STONE), 0)
        self.assertEqual(self.owner(p, TEMP)['count'], 0)
        self.assertEqual(await self.mails(p), [])
        await self.call(p, CART, {3: 1})
        self.assertEqual(self.base(p)['diamond'], 200)

    async def test_cart_concurrent_requests_only_debit_once_and_retain_bound_goods(self):
        p = await self.player(diamond=8_000)
        selected = {1: 40, 2: 5, 3: 25, 4: 1, 10: 200}
        # 2400+2000+2500+100+1000 = 8000. One rebate of 2400.
        await asyncio.gather(*(self.dispatch(p, CART, selected) for _ in range(2)))
        results = [support.text(values)[0]['err_code'] for rpc, values in p.session.sent
                   if rpc == 'rpc_shopping_cart_event']
        self.assertEqual(sorted(results), [0, svc.CART_USED])
        p = await self.relogin(p)
        self.assertEqual(self.base(p)['diamond'], 2_400)
        self.assertEqual(self.base(p)['festival_coins'][1386], 8_000)
        self.assertEqual(self.count(p, 3151019, 1), 0)
        key, row = next(entries(self.owner(p, sync.FORMATION)))
        self.assertEqual((row['No'], row['wc'], row['index'], row['bind']), (3151019, 200, 0, 1))
        await self.call(p, 'bank_store', 0, key)
        await self.call(p, 'bank_fetch', 0, key)
        await self.dispatch(p, 'rpc_clear_up_stuff', 3147)
        self.assertEqual(self.owner(p, sync.FORMATION)[key], row)

    async def test_cart_replay_lost_response_does_not_double_charge(self):
        p = await self.player(diamond=400)
        p.session.session_id = 'first'
        p.session.frame_number = 11
        with mock.patch.object(p.session, 'reply', side_effect=OSError):
            with self.assertRaises(OSError):
                await self.dispatch(p, CART, {2: 1})
        pending = await self.db.pending(p.session.char.id)
        self.assertEqual([r.operation for r in pending], ['p10items.first.11'])
        before = self.state(p)
        self.assertEqual(before['base']['diamond'], 15)
        await self.call(p, CART, {2: 1})
        self.assertEqual(before, self.state(p))
        self.assertFalse(await self.db.pending(p.session.char.id))
        self.assertEqual(self.count(p, 301002), 1)

    async def test_jifeng_first_floor_delivers_box_then_three_currencies_once(self):
        p = await self.player(level=109)
        row = self.tw.get('rewards', 94301)
        self.assertEqual(self.tw.get('stuff_items', BOX)['item_box'], 93001)
        reward = consumables.roll_reward(self.tw, row, 1, level=109)
        self.assertEqual(reward, {'stuffs': [[508096, 5], [BOX, 1]]})
        self.assertEqual(consumables.roll_reward(self.tw, row, 1, level=108),
                         {'stuffs': [[BOX, 1]]})
        await self.award(p, 'first-floor', reward)
        self.assertEqual(self.base(p)['black_coin'], 0)
        key = next(k for k, v in entries(self.state(p)[NORMAL]) if v['No'] == BOX)
        await self.call(p, 'rpc_use_stuff_multi', key, 1)
        p = await self.relogin(p)
        base = self.base(p)
        self.assertEqual((base['gold'], base['black_coin'], base['festival_coins'][1126]),
                         (1_000_301, 41, 22))
        self.assertEqual(self.count(p, BOX), 0)
        self.assertEqual(self.count(p, 508096), 5)
        self.assertFalse(any(self.count(p, no) for no in (501010, 501012, 501118)))

    async def test_multi_consumes_distinct_ids_aggregates_once_and_uses_real_random_pool(self):
        p = await self.player()
        first = await self.give(p, BOX, 3)
        second = await self.give(p, 301186, 1)
        third = await self.give(p, 507402, 2)
        await self.give(p, 305003, 1)
        p.session.session_id = 'batch'
        p.session.frame_number = 9
        with mock.patch.object(consumables, '_randint', return_value=1) as roll:
            for _ in range(2):
                extra = await self.call(p, MULTI, [first, second, third], [2, 1, 2])
                self.assertEqual(extra, {'No': BOX})
            self.assertEqual(roll.call_count, 1)
        p = await self.relogin(p)
        self.assertEqual(self.count(p, BOX), 1)
        self.assertEqual((self.count(p, 305003), self.count(p, 305003, 1)), (1, 1))
        base = self.base(p)
        self.assertEqual((base['gold'], base['black_coin'], base['silver'],
                          base['festival_coins'][1126]), (1_250_602, 82, 2000, 44))

    async def test_multi_bad_ids_limits_unsupported_choice_and_level_never_debit(self):
        p = await self.player(level=108)
        key = await self.give(p, BOX, 301)
        choice = await self.give(p, 505385, 1)
        gated = await self.give(p, 301868, 1)
        restricted = await self.give(p, 508930, 2)
        not_box = await self.give(p, MATERIAL, 1)
        foreign = await self.give(await self.player(), BOX, 1)
        for ids, counts, code in (
                (key, 1, stacks.BAD_INPUT), ([], [], stacks.BAD_COUNT),
                ([key], [2, 3], stacks.BAD_COUNT), ([key], [301], stacks.BAD_COUNT),
                ([key], [0], stacks.BAD_COUNT), ([key], [1.0], stacks.BAD_COUNT),
                ([key] * 6, [1] * 6, stacks.BAD_COUNT),
                ([key, key], [1, 2], stacks.BAD_INPUT), ([key, foreign], [1, 1], stacks.BAD_ID),
                ([key, choice], [1, 1], stacks.BAD_ITEM),
                ([key, not_box], [1, 1], stacks.BAD_ITEM),
                ([key, gated], [1, 1], trade.ERR_LACK_LEVEL),
                ([key, restricted], [1, 2], stacks.BAD_COUNT)):
            await self.call(p, MULTI, ids, counts, code=code)

    async def test_multi_full_rolls_back_currency_random_items_and_consumption(self):
        p = await self.player()
        await self.fill(p, 38)
        key = await self.give(p, BOX, 1)
        other = await self.give(p, 397133, 2)
        await self.call(p, MULTI, [key, other], [1, 1], code=svc.FULL)
        self.assertEqual(self.count(p, BOX), 1)
        self.assertEqual(self.count(p, 397133), 2)
        self.assertEqual(self.base(p)['black_coin'], 0)
        self.assertEqual(self.owner(p, TEMP)['count'], 0)

    async def test_owner_delta_updates_bank_and_temporary_grid_without_internal_keys(self):
        from tests.simulator.protocol import apply_area_updates
        from hjyy.protocol.area_props import assignments
        from hjyy.sync.snapshot import owner_fields
        p = await self.player()
        ids = await self.fill(p)
        doc = p.actor.properties
        props = {}
        apply_area_updates(props, assignments(owner_fields(doc.snapshot(View.OWNER))))

        async def send_update(player):
            batch = doc.prepare(player.owner)
            if batch is None:
                return
            self.assertIsNone(batch.snapshot)
            apply_area_updates(props, replacements(doc, batch).props)
            doc.sent(batch)

        with mock.patch.object(self.world, 'flush_owner', send_update):
            await self.award(p, 'wire', {'stuffs': [[BOUND, 2]]})
            key, item = next(entries(props[TEMP]))
            self.assertEqual(support.text(item),
                             dict(ID=key, index=self.now, wc=2, No=MATERIAL, bind=1, extra={}))
            await self.call(p, 'bank_store', 0, ids[0])
            self.assertEqual(props[BANK][0][ids[0]]['index'], 0)
            await self.call(p, 'temp_bag_fetch', key)
            self.assertEqual(props[TEMP]['count'], 0)
            self.assertNotIn(key, props[TEMP])
            self.assertEqual(props[NORMAL][key]['bind'], 1)
            self.assertEqual(props[NORMAL][key]['wc'], 2)

    async def test_bank_does_not_expose_hidden_enhancement_costs_or_reroll_inlaid_gem(self):
        p = await self.player(level=109)
        await self.stock(p, {prior.WOOD: 1, prior.BOOK: 1, prior.STONE: 3})
        await self.stock(p, {prior.DUST: 2}, bind=1)
        await self.dispatch(p, prior.BUILD, prior.WOOD, 1, 0)
        key = next(k for k, item in entries(self.state(p)[BAG]) if item.get('enhance_info'))
        slot = next(iter(self.state(p)[BAG][key]['enhance_info']))
        await self.dispatch(p, 'rpc_shenbing_enhance', key, slot, 2)
        await self.dispatch(p, prior.FORGE, prior.BOOK, prior.STONE)
        gem = next(k for k, item in entries(self.state(p)[DIAMONDS]) if item.get('refine_info'))
        await self.dispatch(p, prior.INLAY, key, 1, gem)
        item = self.state(p)[BAG][key]
        self.assertEqual(item['enhance_info'][slot]['spent_bound'], 2)
        await self.call(p, 'bank_store', 0, gem, code=svc.FORBIDDEN)
        await self.call(p, 'bank_store', 0, key)
        extra = self.owner(p, BANK)[0][key]['extra']
        self.assertNotIn('spent_bound', extra['enhance_info'][slot])
        self.assertEqual(extra['dragon_diamonds'][gem]['ID'], gem)
        p = await self.relogin(p)
        await self.call(p, 'bank_fetch', 0, key)
        self.assertEqual(self.state(p)[BAG][key], item)

    async def test_cart_all_operands_are_real_and_receipt_balances_match(self):
        from hjyy.storage import trade as store
        p = await self.player(diamond=2000)
        p.session.session_id, p.session.frame_number = 'cart', 12
        await self.edit(p, lambda s: s['base'].update(free_diamond=180))
        selected = {n: 1 for n in range(1, 12)}
        await self.call(p, CART, selected)
        result, = await self.query("SELECT result FROM sync_results WHERE operation='p10items.cart.12'")
        name, _, wire, audit = store.unpack(result[0].decode())
        self.assertEqual((name, wire, audit['sales']), (CART, {}, selected))
        self.assertEqual((audit['gross'], audit['rebate']), (1025, 40))
        self.assertEqual((audit['free_diamond'], audit['diamond']), (180, 805))
        self.assertEqual(self.base(p)['diamond'], 1195)
        self.assertEqual(audit['stuffs'], {no: 1 for no in (
            507560, 301002, 3168001, 311001, 366003, 3118022, 357001, 501003, 209004,
            13151019, 301180)})
        await self.call(p, CART, {3: 2}, code=stacks.BAD_INPUT)

    async def test_multi_draw_failure_never_pays_a_subset_of_mixed_rewards(self):
        p = await self.player()
        first = await self.give(p, BOX)
        blocked = await self.give(p, 505030)  # rewards[44001] has unsupported mentorship_exp.
        await self.call(p, MULTI, [first, blocked], [1, 1], code=stacks.BAD_ITEM)
        before = self.state(p)
        trial = deepcopy(before)
        with self.assertRaises(mail.MailError):
            mail.apply_reward(self.world, trial, {'tokens': [(3, 30), (1, 2), (99999, 1)]})
        self.assertEqual(trial, before)
        with self.assertRaises(mail.MailError):
            mail.apply_reward(self.world, trial, {'tokens': [(3, mail.INT64_MAX)]})
        self.assertEqual(trial, before)

    def test_all_300_jifeng_box_rows_pay_exact_triplet_and_no_display_icons(self):
        found = set()
        for row in self.tw.rows['stuff_items'].values():
            no = row.get('item_box', 0)
            if not 93001 <= no <= 93300:
                continue
            reward = self.tw.get('rewards', no)
            (token, score, last), = reward['gamescore']
            self.assertEqual((token, score), (1126, last))
            self.assertEqual(reward['gold'][0], reward['gold'][1])
            self.assertEqual(reward['blackcoin'][0], reward['blackcoin'][1])
            self.assertEqual(consumables.box_reward(self.tw, row, 1, 109), {'tokens': [
                [1, reward['blackcoin'][0]], [3, reward['gold'][0]], [1126, score]]})
            found.add(no)
        self.assertEqual(found, set(range(93001, 93301)))

    def test_level_groups_and_weighted_child_are_aggregated_once(self):
        row = self.tw.get('rewards', 2013)
        self.assertEqual(self.tw.get('day_play_reward', 5)['props_id'], (2013,))
        with mock.patch.object(consumables, '_randint', return_value=100):
            result = dict(consumables.roll_reward(self.tw, row, 1, level=109)['stuffs'])
        self.assertEqual(result, {
            503131: 1, 304003: 1, 3169107: 1, BOUND: 1, 508054: 1, 509055: 1})

    def test_all_134_formation_templates_use_the_same_typed_bag(self):
        bag = svc.FormationItems.load(self.tw)
        self.assertEqual((bag.slots, bag.max_slots), (50, 2000))
        rows = [no for no, route in self.tw.rows['stuff_item_no_to_type'].items()
                if route['stuff_type'] == 3147]
        self.assertEqual(len(rows), 134)
        for no in rows:
            self.assertEqual(mail.item_kind(self.tw, no), sync.FORMATION)
            self.assertEqual(bag.limits(no), (9999, None))

    async def test_bound_gem_and_task_mail_use_declared_bind_flags(self):
        # Simulate Merger's daily.bound_bag for the two existing shared roots.
        from hjyy.services import task_items
        with mock.patch.object(task_items, 'CATALOG', SCHEMA):
            p = await self.player()
            await self.award(p, 'bind', {'stuffs': {10_303_001: 2, 303001: 1, 10_400_211: 3}})
            p = await self.relogin(p)
            self.assertEqual(sorted((v.get('bind', 0), v['wrap_count'])
                                    for _, v in entries(self.state(p)[GEM])), [(0, 1), (1, 2)])
            _, task = next(entries(self.state(p)['task_stuffs_data']))
            self.assertEqual((task['No'], task['bind'], task['wrap_count']), (400211, 1, 3))

    async def test_catalog_token_mail_rejects_unknown_currency_and_restores_both_bindings(self):
        p = await self.player()
        reward = {'tokens': [(1, 41), (1126, 22), (3, 301)],
                  'stuffs': [(MATERIAL, 1), (BOUND, 2), (BOUND, 1)]}
        fields = mail.prepare_record(
            self.tw, p.session.char.id, title='系统邮件', content='系统邮件', catalog_tokens=True,
            now=self.now, reward=reward, idempotency_key='combo')
        self.assertEqual(json.loads(fields['reward_json'])['stuffs'], [[MATERIAL, 1], [BOUND, 3]])
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, {'tokens': [(99999, 1)]}, catalog_tokens=True)
        await self.db.chat(lambda db: emails.insert_email(db, **fields))
        with mock.patch.object(mail, 'time') as clock:
            clock.time.return_value = self.now
            err, _, _ = await mail.claim_reward(self.world, p, 3, fields['eid'])
            self.assertEqual(err, 0)
        p = await self.relogin(p)
        base = self.base(p)
        self.assertEqual((base['black_coin'], base['festival_coins'][1126], base['gold']),
                         (41, 22, 1_000_301))
        self.assertEqual((self.count(p, MATERIAL), self.count(p, MATERIAL, 1)), (1, 3))

    async def test_overflow_splits_large_nonstackable_grant_into_claimable_mails(self):
        p = await self.player()
        plan = await self.award(p, 'bulk.overflow', {'stuffs': [(SINGLE, 93)]})
        self.assertEqual(self.count(p, SINGLE), 40)
        self.assertEqual(self.owner(p, TEMP)['count'], 12)
        self.assertEqual([m[1] for m in await self.mails(p)],
                         [{'stuffs': [[SINGLE, 40]]}, {'stuffs': [[SINGLE, 1]]}])
        await self.award(p, 'bulk.overflow', {'stuffs': [(SINGLE, 93)]})
        self.assertEqual(len(await self.mails(p)), 2)
        await self.call(p, 'bank_expand_capacity', 0, 15)
        ids = [key for key, _ in entries(self.state(p)[NORMAL])]
        await self.call(p, 'bank_store_all', 0, ids)
        with mock.patch.object(mail, 'time') as clock:
            clock.time.return_value = self.now
            result = await mail.claim_reward(self.world, p, 3, plan.records[0]['eid'])
            self.assertEqual(result[0], 0)
        self.assertEqual(self.count(p, SINGLE), 40)
        self.assertEqual(sum(1 for _ in entries(self.owner(p, BANK)[0])), 40)

    async def test_multi_dungeon_clear_tokens_are_not_boxes_and_never_pay_first_clear(self):
        p = await self.player()
        token = await self.give(p, 3118001)
        box = await self.give(p, BOX)
        self.assertEqual(self.tw.get('stuff_items', 3118001)['clear_instance_no'], 2040)
        await self.call(p, MULTI, [box, token], [1, 1], code=stacks.BAD_TYPE)
        draft = self.state(p)
        self.assertIn(token, draft['saodang_fuben_stuffs_data'])
        self.assertNotIn(token, draft[NORMAL])
        before = deepcopy(draft)
        with self.assertRaises(svc.Refused) as caught:
            svc.use_multi(self.world, draft, [token], [1])
        self.assertEqual(caught.exception.code, stacks.BAD_TYPE)
        self.assertEqual(draft, before)
