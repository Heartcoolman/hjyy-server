"""P3-C durability repair and decompose on locked TW rows and the loopback server."""
from copy import deepcopy
from dataclasses import replace
import unittest
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol import rpc_index
from hjyy.services import bag_decompose as decompose
from hjyy.services import equip_repair as repair
from hjyy.services import equipment as gear
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, read_prop

SWORD, KNIFE, ARMOR = 101101, 101001, 100155    # decompose 8002, 8001, 53090
SWORD_STONE, ARMOR_STONE = 308100, 319100       # equip_repair_cost materials
BUNDLE, BUNDLE_OUT = 301015, 301016             # rewards 53977
BOUND_CLOTH, CLOTH_VIEW = 201594, 1349          # needs bind and the unlocked view
NO_REWARD_ROW, GAMESCORE_REWARD = 2231630, 201267
GOLD_ITEM, SILVER_ITEM = 301890, 201363          # rewards 45265 and 70539


class FixedRng:
    def __init__(self, value):
        self.value = value

    def random(self):
        return self.value


class _Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.world = type('World', (), dict(tw=cls.tw))()

    def state(self, gold=10_000):
        state = {'base': {'gold': gold, 'silver': 0, 'school': 1, 'level': 20}}
        self.items.initialize(state)
        gear.initialize(state, self.tw)
        return state

    def stack(self, state, number, count=1):
        before = set(state[NORMAL_BAG])
        self.items.grant(state, number, count)
        key, = set(state[NORMAL_BAG]) - before
        return key

    def worn(self, state, number, durability):
        key = gear.grant(state, self.tw, number)
        gear.move(state, self.tw, key, remove=False)
        state[gear.WORN][key]['durability'] = durability
        return key

    def held(self, state, number):
        return sum(item['wrap_count'] for key, item in state[NORMAL_BAG].items()
                   if key != 'capacity' and item['No'] == number)


class RepairTests(_Tables):
    def fix(self, state, key, kind=repair.SPECIAL, every=False, **kwargs):
        eid = key.encode() if type(key) is str else key
        return repair.repair(state, self.tw, eid, kind, every, **kwargs)[0]

    def test_recipe_follows_subtype_level_and_star(self):
        stone = lambda **row: repair.get_repair_sys_d(self.tw, row).get('repair_requireprop_no')
        self.assertEqual([stone(subtype=1, level_require=level, star=1) for level in (30, 31, 50)],
                         [SWORD_STONE, 308000, 308001])
        self.assertIsNone(stone(subtype=1, level_require=1, star=99))

    def test_zero_durability_is_valid_and_drops_the_bonus_until_repaired(self):
        state = self.state()
        self.stack(state, SWORD_STONE, 3)
        key = self.worn(state, SWORD, 220)
        full = gear.bonuses(state, self.tw)
        state[gear.WORN][key]['durability'] = 0
        gear.validate(state, self.tw)
        self.assertEqual(gear.bonuses(state, self.tw), {})
        self.assertEqual(self.fix(state, key), repair.OK)
        gear.validate(state, self.tw)
        self.assertEqual(gear.bonuses(state, self.tw), full)

    def test_validate_rejects_impossible_durability(self):
        for changes in (dict(durability=-1), dict(durability=221), dict(durability_max=221),
                        dict(durability_max=100), dict(durability=True)):
            state = self.state()
            key = self.worn(state, SWORD, 220)
            state[gear.WORN][key].update(changes)
            with self.subTest(changes), self.assertRaises(FieldError):
                gear.validate(state, self.tw)

    def test_single_repair_buys_one_unit_for_worn_or_bag_equipment(self):
        state = self.state()
        self.stack(state, SWORD_STONE, 5)
        key = self.worn(state, SWORD, 0)
        spare = gear.grant(state, self.tw, KNIFE)
        state[gear.BAG][spare]['durability'] = 150
        self.assertEqual(self.fix(state, key), repair.OK)
        self.assertEqual((state[gear.WORN][key]['durability'], state['base']['gold'],
                          self.held(state, SWORD_STONE)), (100, 9900, 4))
        self.assertEqual(self.fix(state, spare), repair.OK)
        self.assertEqual(state[gear.BAG][spare]['durability'], 200)
        for target in (spare, '0' * 24, b'', None):
            before = deepcopy(state)
            self.assertEqual(self.fix(state, target), repair.FAIL)
            self.assertEqual(state, before)

    def test_client_one_key_sends_one_worn_id_with_whole_units(self):
        state = self.state()
        self.stack(state, SWORD_STONE, 5)
        key = self.worn(state, SWORD, 5)
        other = self.worn(state, ARMOR, 0)
        self.assertEqual(self.fix(state, key, every=True), repair.OK)
        self.assertEqual((state[gear.WORN][key]['durability'], state[gear.WORN][other]['durability'],
                          state['base']['gold'], self.held(state, SWORD_STONE)), (205, 0, 9800, 3))
        before = deepcopy(state)
        self.assertEqual(self.fix(state, key, every=True), repair.FAIL)   # lack 15 < 100
        spare = gear.grant(state, self.tw, KNIFE)
        state[gear.BAG][spare]['durability'] = 0
        self.assertEqual(self.fix(state, spare, every=True), repair.FAIL)
        del state[gear.BAG][spare]
        self.assertEqual(state, before)

    def test_empty_id_repairs_all_worn_atomically(self):
        state = self.state()
        self.stack(state, SWORD_STONE, 2)
        sword = self.worn(state, SWORD, 0)
        armor = self.worn(state, ARMOR, 0)
        before = deepcopy(state)
        self.assertEqual(self.fix(state, b'', every=True), repair.FAIL)   # no armor stone
        self.assertEqual(state, before)
        self.stack(state, ARMOR_STONE, 2)
        state['base']['gold'] = 399
        before = deepcopy(state)
        self.assertEqual(self.fix(state, b'', every=True), repair.LACK_GOLD)
        self.assertEqual(state, before)
        state['base']['gold'] = 400
        self.assertEqual(self.fix(state, '', every=1), repair.OK)
        self.assertEqual([state[gear.WORN][key]['durability'] for key in (sword, armor)], [200, 200])
        self.assertEqual((state['base']['gold'], self.held(state, SWORD_STONE),
                          self.held(state, ARMOR_STONE)), (0, 0, 0))
        gear.validate(state, self.tw)

    def test_normal_repair_costs_gold_only_and_may_lower_the_ceiling(self):
        state = self.state(gold=1000)
        key = self.worn(state, SWORD, 0)
        item = state[gear.WORN][key]
        self.assertEqual(self.fix(state, key, repair.NORMAL, rng=FixedRng(0.99)), repair.OK)
        self.assertEqual((item['durability'], item['durability_max'], state['base']['gold']),
                         (100, 220, 900))
        self.assertEqual(self.fix(state, key, repair.NORMAL, rng=FixedRng(0.0)), repair.OK)
        self.assertEqual((item['durability'], item['durability_max']), (200, 217))
        gear.validate(state, self.tw)
        item.update(durability=0, durability_max=50)
        before = deepcopy(state)
        for every in (False, True):
            self.assertEqual(self.fix(state, key, repair.NORMAL, every), repair.CANNOT_NORMAL)
        self.assertEqual(state, before)
        for kind, every in ((2, False), (True, False), (repair.SPECIAL, 2), (repair.SPECIAL, None)):
            self.assertEqual(self.fix(state, key, kind, every), repair.FAIL)

    def test_combat_wear_touches_worn_equipment_only_and_stops_at_zero(self):
        state = self.state()
        sword, armor = self.worn(state, SWORD, 1), self.worn(state, ARMOR, 220)
        spare = gear.grant(state, self.tw, KNIFE)
        self.assertEqual(repair.apply_combat_wear(state, self.tw, rng=FixedRng(0.5)), [])
        self.assertEqual(repair.apply_combat_wear(state, self.tw, rng=FixedRng(0.0)), [sword, armor])
        self.assertEqual(repair.apply_combat_wear(state, self.tw, died=True, rng=FixedRng(0.0)),
                         [armor])
        self.assertEqual((state[gear.WORN][sword]['durability'],
                          state[gear.WORN][armor]['durability'],
                          state[gear.BAG][spare]['durability']), (0, 218, 200))
        gear.validate(state, self.tw)


class DecomposeTests(_Tables):
    def check(self, result, err, item_no, returned):
        self.assertEqual((result.err, result.item_no, result.returned), (err, item_no, returned))

    def one(self, state, key, count=1):
        return decompose.decompose_one(self.world, state, key.encode(), count)

    def many(self, state, keys, counts=None):
        return decompose.decompose_many(self.world, state, [key.encode() for key in keys], counts)

    def refused(self, state, action, err, gap=None):
        """`action` edits a copy, which the handler discards on any error."""
        result = action(deepcopy(state))
        self.assertEqual((result.err, result.gap, result.returned, result.commit),
                         (err, gap, {}, None))

    def test_equipment_and_partial_stack(self):
        state = self.state()
        sword = gear.grant(state, self.tw, SWORD)
        bundle = self.stack(state, BUNDLE, 3)
        self.check(self.one(state, sword), decompose.OK, SWORD, {302002: 1})
        self.assertNotIn(sword, state[gear.BAG])
        replay = deepcopy(state)
        result = self.one(state, bundle, 2)
        self.check(result, decompose.OK, BUNDLE, {BUNDLE_OUT: 2})
        result.commit(replay)
        self.assertEqual((replay[NORMAL_BAG][bundle], self.held(replay, BUNDLE_OUT)),
                         (state[NORMAL_BAG][bundle], 2))
        self.assertEqual((state[NORMAL_BAG][bundle]['wrap_count'], self.held(state, BUNDLE_OUT),
                          self.held(state, 302002)), (1, 2, 1))
        gear.validate(state, self.tw)
        for count in (0, 2, -1, True, None, '1'):
            self.refused(state, lambda d: self.one(d, bundle, count), decompose.BAD_COUNT)

    def test_currency_rewards_add_money_without_a_return_list(self):
        state = self.state(gold=0)
        keys = [self.stack(state, number) for number in (GOLD_ITEM, SILVER_ITEM)]
        result = self.many(state, keys)
        self.assertEqual((result.err, result.returned, state['base']['gold'],
                          state['base']['silver']), (decompose.OK, {}, 10_000, 16_000))

    def test_worn_task_and_unknown_items_are_refused(self):
        state = self.state()
        sword = self.worn(state, SWORD, 220)
        task = uuid4().hex[:24]
        state[BAG] = {task: dict(state[gear.WORN][sword])}
        for key in (sword, task):
            self.refused(state, lambda d: self.one(d, key), decompose.CANNOT_DECOMPOSE)
            self.refused(state, lambda d: self.many(d, [key]), decompose.CANNOT_DECOMPOSE)
        for key in ('0' * 24, 'short'):
            self.refused(state, lambda d: self.one(d, key), decompose.BAD_ID)

    def test_batch_rejects_repeats_and_defaults_to_whole_stacks(self):
        state = self.state()
        knives = [gear.grant(state, self.tw, KNIFE) for _ in range(2)]
        bundle = self.stack(state, BUNDLE, 4)
        self.refused(state, lambda d: self.many(d, [bundle, bundle]), decompose.BAD_INPUT)
        self.refused(state, lambda d: self.many(d, [bundle], [4, 4]), decompose.BAD_COUNT)
        self.refused(state, lambda d: self.many(d, [bundle], [5]), decompose.BAD_COUNT)
        self.refused(state, lambda d: self.many(d, [knives[0]], [2]), decompose.BAD_COUNT)
        self.refused(state, lambda d: decompose.decompose_many(self.world, d, []),
                     decompose.BAD_INPUT)
        result = self.many(state, [*knives, bundle])
        self.assertEqual((result.err, result.returned), (decompose.OK, {302001: 2, BUNDLE_OUT: 4}))
        self.assertEqual((set(state[gear.BAG]), self.held(state, BUNDLE)), ({'capacity'}, 0))

    def test_missing_or_ungrantable_rewards_keep_the_whole_batch(self):
        for number, gap in ((NO_REWARD_ROW, 'missing_reward'),
                            (GAMESCORE_REWARD, 'unsupported_reward')):
            state = self.state()
            good = gear.grant(state, self.tw, KNIFE)
            bad = self.stack(state, number)
            with self.subTest(number):
                self.refused(state, lambda d: self.many(d, [good, bad]),
                             decompose.CANNOT_DECOMPOSE, gap)

    def test_bound_cloth_needs_its_view_owned_for_good(self):
        state = self.state()
        cloth = self.stack(state, BOUND_CLOTH)
        state[NORMAL_BAG][cloth]['bind'] = 1
        for views in ({}, {CLOTH_VIEW: 2_000_000_000}):
            state['equip_views'] = {'has_views': views}
            self.refused(state, lambda d: self.one(d, cloth), decompose.CANNOT_DECOMPOSE)
        state['equip_views'] = {'has_views': {CLOTH_VIEW: -1}}
        state[NORMAL_BAG][cloth]['bind'] = 0
        self.refused(state, lambda d: self.one(d, cloth), decompose.CANNOT_DECOMPOSE)
        state[NORMAL_BAG][cloth]['bind'] = 1
        self.assertEqual(self.one(state, cloth).err, decompose.OK)

    def test_full_bag_reports_bag_too_full(self):
        state = self.state()
        bundle = self.stack(state, BUNDLE, 2)
        template = state[NORMAL_BAG][bundle]
        used = {template['index']}
        for index in range(1, state[NORMAL_BAG]['capacity'] + 1):
            if index not in used:
                state[NORMAL_BAG][f'{index:024x}'] = dict(template, index=index)
        self.refused(state, lambda d: self.one(d, bundle), decompose.FULL)


class Routes(unittest.TestCase):
    def test_three_catalog_routes_and_arities(self):
        methods = Registry().current.by_name
        self.assertEqual(
            {name: (methods[name].arity, methods[name].requires) for name in
             ('equip_repair', 'rpc_decompose_stuff', 'rpc_decompose_multi_stuffs')},
            {'equip_repair': ((3,), 'catalog'), 'rpc_decompose_stuff': ((3,), 'catalog'),
             'rpc_decompose_multi_stuffs': ((1, 2), 'catalog')})


class Loopback(WorldCase):
    NOTICES = {rpc_index.calculate_rpc_index(name) for name in
               ('rpc_stuff_fast_use', 'rpc_reward_recieve', 'rpc_stuff_got_new')}

    async def update(self, client):
        while True:
            kind, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                return apply_area_updates(client.properties, msg.props)
            self.assertIn(msg.method.index, self.NOTICES)

    async def reply(self, client, name):
        want = rpc_index.calculate_rpc_index(name)
        while True:
            message = await client.expect(11, pb.AreaMessage)
            if message.method.index in self.NOTICES and message.method.index != want:
                continue
            self.assertEqual(message.method.index, want)
            return read_prop(message.param)

    async def test_repair_restores_xiuwei_and_decompose_replies(self):
        self.config = replace(self.config, catalog_items=True)
        async with Server(self.config) as server:
            self.attach(server)
            index = lambda name: server.rpc_catalog.get(name).index
            async with self.client() as a:
                owner = await self.enter(a)
                guid = owner.actor.guid
                await self.admin.execute('@equip 101101', guid=guid)
                key, = (await self.update(a))[gear.BAG].keys() - {'capacity', 'count'}
                eid = a.properties[gear.BAG][key]['ID']
                await a.call(index('rpc_equip_stuff'), eid)
                await self.update(a)
                await self.reply(a, 'rpc_stuff_operation_back')
                peak = a.properties['attr']['XIUWEI']
                await self.admin.execute('@add 308100 2', guid=guid)
                await self.update(a)

                def wear_out(state):
                    state['base']['gold'] = 500
                    state[gear.WORN][key]['durability'] = 0
                    return b'test'

                async with owner.lock:
                    receipt = await self.world.change_locked(owner, uuid4().hex, wear_out)
                    await self.world.flush_owner(owner)
                await server.db.delivered(receipt)
                await self.update(a)
                self.assertLess(a.properties['attr']['XIUWEI'], peak)

                await a.call(index('equip_repair'), eid, 1, False)
                await self.update(a)
                self.assertEqual(await self.reply(a, 'rpc_equip_studio'), [b'repair', 0, {}])
                self.assertEqual((a.properties[gear.WORN][key]['durability'],
                                  a.properties['base']['gold'], a.properties['attr']['XIUWEI']),
                                 (100, 400, peak))

                await a.call(index('rpc_decompose_stuff'), eid, 1, 0)
                self.assertEqual(await self.reply(a, 'rpc_stuff_operation_back'), [4, 105108, {}])
                await a.call(index('rpc_take_off_equip'), eid)
                await self.update(a)
                await self.reply(a, 'rpc_equip_take_off')
                await a.call(index('rpc_decompose_stuff'), eid, 1, 0)
                await self.update(a)
                self.assertEqual(await self.reply(a, 'rpc_stuff_operation_back'),
                                 [4, 0, {'No': SWORD}])
                back = await self.reply(a, 'rpc_clear_equip_by_decompose_back')
                self.assertEqual(back, [0, {'stuffs': {302002: 1}}])
                self.assertNotIn(key, a.properties[gear.BAG])

                for counted in (False, True):
                    await self.admin.execute('@equip 101001', guid=guid)
                    await self.update(a)
                    spare, = a.properties[gear.BAG].keys() - {'capacity', 'count'}
                    args = [[a.properties[gear.BAG][spare]['ID']]] + [[1]] * counted
                    await a.call(index('rpc_decompose_multi_stuffs'), *args)
                    await self.update(a)
                    self.assertEqual(await self.reply(a, 'rpc_stuff_operation_back'), [18, 0, {'stuff_no': 101001}])
                    self.assertEqual(
                        await self.reply(a, 'rpc_clear_equip_by_decompose_back'),
                        [0, {'stuffs': {302001: 1}}])
            await self.wait_empty()


if __name__ == '__main__':
    unittest.main()
