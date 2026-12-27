"""P7-B 行当养成 (new identity growth and the older 职业 requests). server-only draft.

Rows are the locked TW 63.1.1.79 tables. The harness runs the real member
handlers, RPC codec, property schema and SQLite checkpoints with the roots of
sync/p7_xingdang.py composed on the live catalog. test_p7b_xingdang_plays.py
shares it.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_identity, imp_xingdang_growth
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, xingdang_growth as growth
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import daily
from hjyy.sync import p7_xingdang as p7
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from hjyy.sync.tw_permissions import verify_permissions

TW = TwData.load()
RPCS = RpcCatalog.load(EXPORT)
GUID, ENTITY = 424247, b'p7b-hang-001'
NOW = int(datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp())


def compose(schema):
    """What the merger does to the live catalog."""
    base, identity, bag = (schema.children[name] for name in ('base', 'identity', NORMAL_BAG))
    return replace(schema, children={
        **schema.children, **p7.ROOTS,
        'base': replace(base, children={**base.children, **p7.BASE_FIELDS}),
        'identity': replace(identity, children={**identity.children, **p7.IDENTITY_FIELDS}),
        NORMAL_BAG: replace(bag, item=replace(
            bag.item, children={**bag.item.children, **p7.ITEM_FIELDS})),
    })


LIVE = daily.with_bound_items(CATALOG)
SCHEMA = compose(LIVE)


def character(identity=0, level=100, *, integrated=True, **base):
    state = dict(base=dict(level=level, school=1, silver=0, gold=0, diamond=0, black_coin=0),
                 normal_stuffs_data={'capacity': 40},
                 equip_stuffs_data={'capacity': TW.get('stuff_config', 1)['initial_num']},
                 identity={'new_identity': identity, 'history_new_identity': []})
    state['base'].update(base)
    daily.initialize(state, TW)
    if integrated:
        p7.initialize(state, TW)
    return state


def put(state, number, amount=1, *, slot=1, bag=NORMAL_BAG, **extra):
    """Place one stack in a free-standing state; the slot also makes the id."""
    item_id = f'{number:012x}{slot:012x}'
    item = dict(No=number, index=slot, **extra)
    if bag != 'equip_stuffs_data':
        item['wrap_count'] = amount
    state.setdefault(bag, {})[item_id] = item
    return item_id


def count(state, number, bag=NORMAL_BAG):
    return sum(item.get('wrap_count', 1) for _, item in item_entries(state.get(bag, {}))
               if item['No'] == number)


class Harness:
    """One disposable character behind the real handlers and SQLite checkpoints."""
    def __init__(self, path, state, *, schema=SCHEMA, post_restore=None):
        self.path, self.tw, self.schema, self.defaults = path, TW, schema, state
        self.post_restore = post_restore
        self.codec = IdCodec()
        self.registry = Registry(catalog=RPCS)
        self.gaps, self.sent, self.now = [], [], NOW
        self.open()

    def open(self):
        self.db = Checkpoints(self.path).__enter__()
        properties = self.db.load(ENTITY, GUID, self.schema, 1, deepcopy(self.defaults),
                                  post_restore=self.post_restore)
        self.app = SimpleNamespace(world=self, db=self, gaps=self, codec=self.codec)
        self.session = SimpleNamespace(app=self.app, entity=SimpleNamespace(guid=ENTITY),
                                       state='IN_GAME', reply=self.reply)
        self.player = SimpleNamespace(session=self.session, lock=asyncio.Lock(), pending=False,
                                      actor=SimpleNamespace(guid=ENTITY, properties=properties,
                                                            entity=SimpleNamespace(wire_id=self.codec.wire(ENTITY))))
        self.players = {ENTITY: self.player}

    def relog(self):
        self.db.__exit__()
        self.open()

    def state(self, view=View.STORE):
        return self.player.actor.properties.snapshot(view)

    async def change_locked(self, player, operation, mutate):
        assert player.lock.locked()
        properties = player.actor.properties
        draft = properties.fork()
        receipt = self.db.execute(ENTITY, draft, operation, mutate)
        properties.publish(draft)
        return receipt

    async def server_event(self, operation, mutate):
        async with self.player.lock:
            def apply(state):
                mutate(state)
                return operation.encode()
            self.db.delivered(await self.change_locked(self.player, operation, apply))

    async def flush_owner(self, player):
        assert player.lock.locked()

    async def delivered(self, receipt):
        self.db.delivered(receipt)

    async def chat(self, operation, *args):
        return operation(self.db.db, *args)

    def record(self, category, subject, reason, *, session=None):
        self.gaps.append((subject, reason))

    async def reply(self, name, *args):
        assert 'S2C' in RPCS.get(calculate_rpc_index(name)).directions, name
        self.sent.append((name, decode_args(encode_args(args))[0]))

    async def call(self, name, *args):
        """Arguments arrive as they do from the wire: string values are bytes."""
        self.sent.clear()
        wire = decode_args(encode_args(args))[0]
        with patch.object(growth, 'time', SimpleNamespace(time=lambda: self.now)):
            await self.registry.current.by_name[name].handler(self.session, name, wire)
        return list(self.sent)


class Flow(unittest.IsolatedAsyncioTestCase):
    def harness(self, state, **kwargs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        harness = Harness(Path(temp.name) / 'hang.db', state, **kwargs)
        self.addCleanup(lambda: harness.db.__exit__())
        return harness

    def answer(self, sent, name):
        """The single argument list of the only reply, which must be `name`."""
        self.assertEqual([reply for reply, _ in sent], [name])
        return sent[0][1]


def event(sent_args):
    """A dict reply with its bytes strings left as the client gets them."""
    return sent_args[0]


class Contract(unittest.TestCase):
    ARITIES = {
        'rpc_elite_chef_shop_get_item_by_pid': 1,
        'new_identity_upgrade_level': 0, 'new_identity_upgrade_skill': 1,
        'new_identity_assign_attr': 1, 'new_identity_take_on_equip': 1,
        'new_identity_take_off_equip': 1, 'identity_upgrade': 2,
        'identity_upgrade_multi_level': 2, 'identity_upgrade_attr_to_max': 1,
        'identity_upgrade_craft_skill': 1, 'identity_reset_cultivate_level': 0,
        'identity_clear_identity': 1, 'identity_life_produce': 0, 'identity_use_skill': 2,
        'rpc_new_identity_steal_npc': 1, 'rpc_new_identity_rob_npc': 1,
    }

    def test_routes_match_client_calls(self):
        routes = Registry(catalog=RPCS).current.by_name
        self.assertEqual(set(imp_xingdang_growth.ROUTES), set(self.ARITIES))
        for name, arity in self.ARITIES.items():
            self.assertEqual((routes[name].arity, routes[name].requires), ((arity,), 'catalog'), name)
        self.assertFalse(set(imp_xingdang_growth.ROUTES) & set(imp_identity.ROUTES))
        for name in ('new_identity_do_event', 'identity_do_event'):
            self.assertEqual(RPCS.get(calculate_rpc_index(name)).directions, ('S2C',))

    def test_composed_schema_keeps_receipts_from_the_client(self):
        verify_permissions(SCHEMA)
        state = character(identity=1)
        SCHEMA.validate(state)
        owner = SCHEMA.project(state, View.OWNER)
        for root in p7.ROOTS:
            self.assertIn(root, owner)
        self.assertEqual((owner['base']['yueli'], owner['base']['yinbing']), (0, 0))
        self.assertFalse(set(p7.ROOTS) & set(SCHEMA.project(state, View.OBSERVER)))

    def test_initialize_never_replaces_stored_values(self):
        state = character()
        state['assassination']['bee_skill_level'] = 3
        state['base']['yueli'] = 7
        before = deepcopy(state)
        p7.initialize(state, TW)
        self.assertEqual(state, before)


class Growth(Flow):
    async def test_level_up_needs_identity_and_business_fee_and_survives_relog(self):
        none = self.harness(character())
        args = self.answer(await none.call('new_identity_upgrade_level'), 'new_identity_do_event')
        self.assertEqual(event(args)['error'], growth.ERR_NOT_NEW_IDENTITY)

        fee_type = TW.get('new_identity_select', 1)['business_fee_type']
        cost = TW.get('new_identity_attr', '1_2')['exp']
        point = TW.get('new_identity_attr_point', 1)['point']
        state = character(identity=1)
        state['identity'].update(new_identity_level=1, business_fee_value={fee_type: cost})
        game = self.harness(state)
        args = self.answer(await game.call('new_identity_upgrade_level'), 'new_identity_do_event')
        self.assertEqual(event(args), {'error': 0, 'event': growth.E_UPGRADE_LEVEL,
                                       'data': {'level': 2}})
        game.relog()
        saved = game.state()['identity']
        self.assertEqual((saved['new_identity_level'], saved['rest_attr_point'],
                          saved['business_fee_value'][fee_type]), (2, point, 0))
        args = self.answer(await game.call('new_identity_upgrade_level'), 'new_identity_do_event')
        self.assertEqual(event(args)['error'], growth.ERR_NOT_ENOUGH_BUNISS_TOKEN)
        self.assertEqual(game.state()['identity'], saved)

    async def test_skills_check_ownership_prerequisite_level_and_fee(self):
        fee_type = TW.get('new_identity_select', 1)['business_skill_fee_type']
        state = character(identity=1)
        state['identity'].update(new_identity_level=2, skill_fee_value={fee_type: 100})
        game = self.harness(state)

        async def upgrade(skill):
            args = self.answer(await game.call('new_identity_upgrade_skill', skill),
                               'new_identity_do_event')
            return event(args)['error']

        self.assertEqual(await upgrade(99), growth.ERR_NOT_HAS_SKILL)
        self.assertEqual(await upgrade(10), growth.ERR_NOT_ENOUGH_NEW_IDENTITY_LEVEL)
        await game.server_event('level', lambda s: s['identity'].update(new_identity_level=5))
        self.assertEqual(await upgrade(10), growth.ERR_UPGRADE_SKILL)
        self.assertEqual(await upgrade(11), growth.OK)
        self.assertEqual(await upgrade(10), growth.OK)
        saved = game.state()['identity']
        spent = (TW.get('new_identity_skill', '1_11_1')['upgrade_fee']
                 + TW.get('new_identity_skill', '1_10_1')['upgrade_fee'])
        self.assertEqual((saved['new_skill_cultivate'], saved['skill_fee_value'][fee_type]),
                         ({11: 1, 10: 1}, 100 - spent))

    async def test_attribute_points(self):
        state = character(identity=1)
        state['identity']['rest_attr_point'] = 3
        game = self.harness(state)

        async def assign(points):
            args = self.answer(await game.call('new_identity_assign_attr', points),
                               'new_identity_do_event')
            return event(args)['error']

        self.assertEqual(await assign({'flavor': 4}), growth.ERR_NOT_ENOUGH_POINT)
        self.assertEqual(await assign({'strength': 1}), growth.ERR_NOT_HAS_ATTR)
        self.assertEqual(await assign({'flavor': -1}), growth.ERR_ATTR_POINT_INVALID)
        self.assertEqual(await assign({'flavor': 2, 'duration': 1}), growth.OK)
        saved = game.state()['identity']
        self.assertEqual((saved['new_attr_cultivate'], saved['rest_attr_point']),
                         ({'flavor': 2, 'duration': 1}, 0))

    async def test_life_equip_moves_between_bags_and_swaps_by_type(self):
        rows = [(number, row) for number, row in sorted(TW.rows['equips'].items())
                if row.get('is_life') and row.get('business', 1) == 1
                and row.get('level_require', 0) <= 1 and not row.get('business_level')]
        first = rows[0][0]
        second = next(number for number, row in rows[1:] if row['type'] == rows[0][1]['type'])
        state = character(identity=1)
        a = put(state, first, slot=1, bag='equip_stuffs_data')
        b = put(state, second, slot=2, bag='equip_stuffs_data')
        game = self.harness(state)

        async def equip(name, item):
            args = self.answer(await game.call(name, item), 'new_identity_do_event')
            self.assertEqual(event(args)['error'], growth.OK)

        await equip('new_identity_take_on_equip', a)
        worn = game.state()['identity_equips_data']
        self.assertEqual(list(worn), [a])
        self.assertEqual(worn[a]['LIFE_ATTR'], growth.life_attributes(TW.get('equips', first)))
        self.assertNotIn(a, game.state()['equip_stuffs_data'])

        await equip('new_identity_take_on_equip', b)
        saved = game.state()
        self.assertEqual(list(saved['identity_equips_data']), [b])
        self.assertEqual(saved['equip_stuffs_data'][a], {'No': first, 'index': 2})

        await equip('new_identity_take_off_equip', b)
        game.relog()
        saved = game.state()
        self.assertEqual(saved['identity_equips_data'], {})
        self.assertEqual(saved['equip_stuffs_data'][b], {'No': second, 'index': 1})
        self.assertEqual(await game.call('new_identity_take_off_equip', b), [])
        self.assertEqual(game.gaps[-1], ('new_identity_take_off_equip', 'equip_not_worn'))

    async def test_craft_skill_uses_the_old_success_code_and_wallets(self):
        row = TW.get('identity_craft_skill_data', 10201)
        state = character(identity=1, gold=row['gold_quest'])
        game = self.harness(state)

        async def upgrade(skill):
            args = self.answer(await game.call('identity_upgrade_craft_skill', skill),
                               'identity_do_event')
            self.assertEqual(event(args)['event'], growth.E_CRAFT_SKILL_UPGRADE)
            return event(args)['errcode']

        self.assertEqual(await upgrade(999), growth.OLD_ERR_INVALID_SKILL)
        self.assertEqual(await upgrade(102), growth.OLD_ERR_CRAFT_LEVEL_LIMIT)
        await game.server_event('level', lambda s: s['identity'].update(
            craft_cultivate_level=row['job_level_req']))
        before = game.state()
        self.assertEqual(await game.call('identity_upgrade_craft_skill', 102), [])
        self.assertEqual(game.gaps[-1][1], 'identity_skill_effect_unknown')
        self.assertEqual(game.state(), before)

        other = self.harness(character(identity=2))
        args = self.answer(await other.call('identity_upgrade_craft_skill', 102),
                           'identity_do_event')
        self.assertEqual(event(args)['errcode'], growth.OLD_ERR_IDENTITY_NO)

    async def test_requests_without_client_rules_only_record_the_gap(self):
        game = self.harness(character(identity=1))
        before = game.state()
        for name, args, reason in (
                ('identity_upgrade', ('cutting', 1), 'identity_attr_base_not_loaded'),
                ('identity_upgrade_multi_level', ('cutting', 5), 'identity_attr_base_not_loaded'),
                ('identity_upgrade_attr_to_max', ('cutting',), 'identity_attr_base_not_loaded'),
                ('identity_reset_cultivate_level', (), 'cultivate_reset_rules_unknown'),
                ('identity_clear_identity', (True,), 'clear_identity_fee_unknown'),
                ('identity_life_produce', (), 'life_produce_output_unknown'),
                ('identity_use_skill', (101, {}), 'identity_skill_effect_unknown'),
                ('rpc_new_identity_steal_npc', ('npc-1',), 'npc_steal_rules_unknown'),
                ('rpc_new_identity_rob_npc', (7,), 'npc_rob_rules_unknown')):
            self.assertEqual(await game.call(name, *args), [], name)
            self.assertEqual(game.gaps[-1], (name, reason))
        self.assertEqual(await game.call('new_identity_upgrade_skill', 'eleven'), [])
        self.assertEqual(game.gaps[-1], ('new_identity_upgrade_skill', 'invalid_argument'))
        self.assertEqual(game.state(), before)

    async def test_live_schema_routes_are_integrated(self):
        game = self.harness(character(identity=1, integrated=False), schema=LIVE)
        result = await game.call('new_identity_upgrade_level')
        self.assertTrue(result)
        self.assertNotIn(('new_identity_upgrade_level', 'xingdang_roots_not_integrated'), game.gaps)


if __name__ == '__main__':
    unittest.main()
