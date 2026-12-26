"""Wire-level TW potential allocation, plans, washing, exchange and relogin."""
from copy import deepcopy
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services import potential
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase

PRIVATE_FIELDS = (
    'diamond', 'free_diamond', 'total_potential_point', 'potential_point',
    'potential_plan', 'open_potential_plan', 'used_potential_plan',
    'last_potential_plan', 'wash_time', 'exp_potential',
    'gold', 'silver', 'exp', 'max_xiuwei', 'rebirth_level', 'old_school',
)


class PotentialFlow(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, level_cap=129)

    async def update(self, client):
        packet = await client.expect(10, pb.AoiProp)
        self.assertEqual(packet.guid, client.entity.guid)
        return apply_area_updates(client.properties, packet.props)

    def rpc_index(self, name):
        return self.server.rpc_catalog.get(name).index

    async def rpc_reply(self, client, name):
        msg = await client.expect(11, pb.AreaMessage)
        self.assertEqual((msg.guid, msg.method.index), (client.entity.guid, self.rpc_index(name)))
        return read_prop(msg.param)

    async def event(self, client, event_id, errcode):
        self.assertEqual(await self.rpc_reply(client, 'rpc_potential_do_event'),
                         [{'event': event_id, 'errcode': errcode, 'data': {}}])

    async def panel(self, client):
        values, = await self.rpc_reply(client, 'rpc_get_attr_back')
        return values

    async def prepare(self, player, operation, **fields):
        def mutate(state):
            state['base'].update(fields)
            return operation.encode('ascii')

        await self.world.change(player.actor.guid, operation, mutate)

    def stacks(self, client, number=306001):
        return [value for key, value in client.properties[NORMAL_BAG].items()
                if key not in ('capacity', 'count') and value.get('No') == number]

    async def test_potential_flow_dual_client_panel_callbacks_and_restart(self):
        tw = None
        async with Server(self.config) as server:
            self.attach(server)
            tw = self.world.tw
            admin = Console(self.world, test_balances=True, test_inventory=True)
            async with self.client() as a, self.client() as b:
                owner = await self.enter(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                peer = await self.appears(b, a)
                self.assertFalse(set(peer['base']) & set(PRIVATE_FIELDS))
                self.assertNotIn('XIUWEI', peer['attr'])
                self.assertNotIn('STR', peer['attr'])
                peer_props = deepcopy(peer)
                guid, props = owner.actor.guid, owner.actor.properties

                # Level 68 grants the real avatar_attrs total of 196 points.
                await admin.execute(f'@exp {tw.level_start(68)}',
                                    guid=guid, operation='potential_level68')
                change = await self.update(a)
                self.assertEqual(change['base']['level'], 68)
                self.assertEqual(change['base']['total_potential_point'], 196)
                self.assertEqual(change['base']['potential_point'], {0: 196})
                b_update = await b.expect(10, pb.AoiProp)
                apply_area_updates(peer_props, b_update.props)
                self.assertFalse(set(peer_props['base']) & set(PRIVATE_FIELDS))
                self.assertNotIn('XIUWEI', peer_props['attr'])
                event = await b.expect(11, pb.AreaMessage)
                self.assertEqual(read_prop(event.param), [a.entity.id, 39, [{'No': 44}]])
                self.assertEqual(props.snapshot_root('base', View.OBSERVER).keys(),
                                 {'nickname', 'level', 'school', 'body_type'})

                await a.call(self.rpc_index('rpc_get_attr'),
                             [b'XIUWEI', b'CON', b'STR', b'VQI', b'END', b'GUA'])
                baseline = await self.panel(a)
                self.assertEqual(baseline['CON'], 68)
                self.assertEqual(baseline['XIUWEI'], a.properties['attr']['XIUWEI'])

                # A rejected request does not commit, publish attributes or advance revisions.
                rev = props.revision
                await a.call(self.rpc_index('allocate_potential'), 0, {b'CON': 197})
                await self.event(a, 1, potential.ERR_MORE_THAN_POTENTIAL)
                self.assertEqual(props.revision, rev)
                await b.time_sync()

                # Allocate active plan 0 and verify AoiProp + panel + event ordering.
                await a.call(self.rpc_index('allocate_potential'),
                             0, {b'STR': 10, b'END': 5})
                change = await self.update(a)
                self.assertEqual(change['base']['potential_plan'],
                                 {0: {'STR': 10, 'END': 5}})
                self.assertEqual(change['base']['potential_point'], {0: 181})
                self.assertEqual(a.properties['base']['potential_plan'][0],
                                 {'STR': 10, 'END': 5})
                panel = await self.panel(a)
                self.assertEqual(panel['CON'], baseline['CON'])
                self.assertEqual(panel['STR'], baseline['STR'] + 10)
                self.assertEqual(panel['END'], baseline['END'] + 5)
                self.assertGreater(panel['XIUWEI'], baseline['XIUWEI'])
                self.assertEqual(await self.rpc_reply(a, 'rpc_xiuwei_increase'),
                                 [{'old_xiuwei': baseline['XIUWEI'],
                                   'new_xiuwei': panel['XIUWEI']}])
                await self.event(a, 1, potential.ERR_OK)
                self.assertEqual(a.properties['base']['max_xiuwei'], panel['XIUWEI'])
                self.assertGreater(a.properties['attr']['XIUWEI'], baseline['XIUWEI'])
                await b.time_sync()

                # Plan 2 costs 100000 gold.
                await admin.execute('@fixture gold 100000', guid=guid)
                await self.update(a)
                await a.call(self.rpc_index('open_potential_plan'), 1)
                change = await self.update(a)
                self.assertEqual(change['base']['gold'], 0)
                self.assertEqual(change['base']['open_potential_plan'], {1: True})
                self.assertEqual(change['base']['potential_plan'][1], {})
                self.assertEqual(change['base']['potential_point'][1], 196)
                await self.event(a, 3, potential.ERR_OK)
                await b.time_sync()

                # Plan 3 costs 300 diamonds, spending free_diamond first.
                await self.prepare(owner, 'potential_funds',
                                   free_diamond=120, diamond=500)
                change = await self.update(a)
                self.assertEqual(change['base']['free_diamond'], 120)
                self.assertEqual(change['base']['diamond'], 500)
                await a.call(self.rpc_index('open_potential_plan'), 2)
                change = await self.update(a)
                self.assertEqual((change['base']['free_diamond'], change['base']['diamond']),
                                 (0, 320))
                self.assertEqual(change['base']['open_potential_plan'], {1: True, 2: True})
                self.assertEqual(change['base']['potential_plan'][2], {})
                self.assertEqual(change['base']['potential_point'][2], 196)
                await self.event(a, 3, potential.ERR_OK)
                await b.time_sync()

                # Prepare a different allocation in plan 1, then switch the active plan.
                await a.call(self.rpc_index('allocate_potential'), 1, {b'STR': 20})
                change = await self.update(a)
                self.assertEqual(change['base']['potential_plan'][1], {'STR': 20})
                self.assertEqual(change['base']['potential_point'][1], 176)
                self.assertEqual(change['base']['used_potential_plan'], 0)
                await self.event(a, 1, potential.ERR_OK)
                await a.call(self.rpc_index('use_potential_plan'), 1)
                change = await self.update(a)
                self.assertEqual((change['base']['used_potential_plan'],
                                  change['base']['last_potential_plan']), (1, 0))
                switched_score = change['attr']['XIUWEI']
                self.assertGreater(switched_score, panel['XIUWEI'])
                switched = await self.panel(a)
                self.assertEqual(switched['CON'], baseline['CON'])
                self.assertEqual(switched['END'], baseline['END'])
                self.assertEqual(switched['STR'], baseline['STR'] + 20)
                self.assertEqual(switched['XIUWEI'], switched_score)
                self.assertEqual(await self.rpc_reply(a, 'rpc_xiuwei_increase'),
                                 [{'old_xiuwei': panel['XIUWEI'],
                                   'new_xiuwei': switched_score}])
                await self.event(a, 4, potential.ERR_OK)
                await b.time_sync()

                # First wash is free; the added 306001 stays in the bag.
                await self.admin.execute('@add 306001 1', guid=guid)
                await self.update(a)
                self.assertEqual(len(self.stacks(a)), 1)
                await a.call(self.rpc_index('wash_potenttial_plan'), 1)
                change = await self.update(a)
                self.assertEqual(change['base']['wash_time'], 1)
                self.assertEqual(change['base']['potential_plan'][1], {})
                self.assertEqual(change['base']['potential_point'][1], 196)
                self.assertEqual(len(self.stacks(a)), 1)
                washed = await self.panel(a)
                self.assertEqual(washed['CON'], baseline['CON'])
                self.assertEqual(washed['STR'], baseline['STR'])
                self.assertLess(washed['XIUWEI'], switched['XIUWEI'])
                await self.event(a, 5, potential.ERR_OK)
                await b.time_sync()

                # Allocate again, then the second wash consumes one 306001.
                await a.call(self.rpc_index('allocate_potential'), 1, {b'GUA': 5})
                change = await self.update(a)
                self.assertEqual(change['base']['potential_plan'][1], {'GUA': 5})
                await self.panel(a)
                await self.rpc_reply(a, 'rpc_xiuwei_increase')
                await self.event(a, 1, potential.ERR_OK)
                await a.call(self.rpc_index('wash_potenttial_plan'), 1)
                change = await self.update(a)
                self.assertEqual(change['base']['wash_time'], 2)
                self.assertEqual(change['base']['potential_plan'][1], {})
                self.assertEqual(change['base']['potential_point'][1], 196)
                self.assertEqual(self.stacks(a), [])
                final_panel = await self.panel(a)
                self.assertEqual(final_panel['XIUWEI'], baseline['XIUWEI'])
                await self.event(a, 5, potential.ERR_OK)
                await b.time_sync()

                # TW exp_potential_open_config[1] requires rebirth at 160.
                # A live Lv129 realm rejects the old 160 test grant atomically.
                prior = owner.actor.properties.snapshot(View.STORE)
                with self.assertRaisesRegex(FieldError, 'level_cap'):
                    await self.prepare(owner, 'potential_level160',
                                       level=160, rebirth_level=1, exp=tw.level_start(160))
                self.assertEqual(owner.actor.properties.snapshot(View.STORE), prior)
                floor = tw.level_start(129)
                await self.prepare(owner, 'potential_level129', level=129, exp=floor + 360000)
                change = await self.update(a)
                self.assertEqual(change['base']['level'], 129)
                self.assertEqual(change['base']['total_potential_point'], 440)
                self.assertEqual(change['base']['potential_point'],
                                 {0: 425, 1: 440, 2: 440})
                self.assertEqual(change['base']['potential_plan'][0],
                                 {'STR': 10, 'END': 5})
                high = await self.panel(a)
                await self.rpc_reply(a, 'rpc_xiuwei_increase')
                self.assertGreater(high['XIUWEI'], final_panel['XIUWEI'])
                b_update = await b.expect(10, pb.AoiProp)
                apply_area_updates(peer_props, b_update.props)
                self.assertEqual(peer_props['base']['level'], 129)
                self.assertFalse(set(peer_props['base']) & set(PRIVATE_FIELDS))
                event = await b.expect(11, pb.AreaMessage)
                self.assertEqual(read_prop(event.param), [a.entity.id, 39, [{'No': 44}]])

                prior = owner.actor.properties.snapshot(View.STORE)
                await a.call(self.rpc_index('exp_to_potential'), 2)
                await self.event(a, 2, potential.ERR_ERROR_LEVEL)
                self.assertEqual(owner.actor.properties.snapshot(View.STORE), prior)
                self.assertEqual(a.properties['base']['exp'], floor + 360000)
                self.assertEqual(a.properties['attr']['XIUWEI'], high['XIUWEI'])
                self.assertEqual(a.properties['base']['max_xiuwei'], high['XIUWEI'])
                await b.time_sync()
                expected = deepcopy(a.properties['base'])
                expected_xiuwei = a.properties['attr']['XIUWEI']
                expected_max = a.properties['base']['max_xiuwei']

            await self.wait_empty()

        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                base = a.properties['base']
                for field in ('open_potential_plan', 'potential_plan', 'potential_point',
                              'used_potential_plan', 'last_potential_plan', 'wash_time',
                              'exp_potential', 'total_potential_point', 'exp'):
                    self.assertEqual(base[field], expected[field], field)
                self.assertEqual(base['open_potential_plan'], {1: True, 2: True})
                self.assertEqual(base['potential_plan'],
                                 {0: {'STR': 10, 'END': 5}, 1: {}, 2: {}})
                self.assertEqual(base['potential_point'], {0: 425, 1: 440, 2: 440})
                self.assertEqual((base['used_potential_plan'], base['last_potential_plan']),
                                 (1, 0))
                self.assertEqual(base['wash_time'], 2)
                self.assertEqual(base['exp_potential'], 0)
                self.assertEqual(base['total_potential_point'], 440)
                self.assertEqual(a.properties['attr']['XIUWEI'], expected_xiuwei)
                self.assertEqual(base['max_xiuwei'], expected_max)
                self.assertEqual(self.stacks(a), [])
                await a.call(self.rpc_index('rpc_get_attr'), [b'XIUWEI', b'CON', b'STR'])
                self.assertEqual(await self.panel(a),
                                 dict(XIUWEI=expected_xiuwei,
                                      CON=a.properties['attr']['CON'],
                                      STR=a.properties['attr']['STR']))
            await self.wait_empty()
