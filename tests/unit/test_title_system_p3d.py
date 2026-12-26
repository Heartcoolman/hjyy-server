"""TW 63.1.1.79 titles on detached states and on a disposable loopback server.

Every id is a locked table row. 88/89/10 are permanent titles, 2039/5004/686 are
limited, 36208 is limited with no duration, and item 339001 names a missing title.
"""
import asyncio
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services import equipment, growth, stacks, title
from hjyy.services.console import Console
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import avatar
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION, validate_live
from hjyy.sync.schema import Rule, View
from hjyy.sync.title import TITLE, blank
from hjyy.sync.tw_permissions import verify_permissions
from scripts.emulator_report import world_report
from tests.e2e.world_case import WorldCase
from tests.simulator.client import CHARACTER
from tests.simulator.peer import public_fields
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop

PUBLIC = {'equip_title', 'auto', 'speed'}
NOW = 1_800_000_000


def wire(value):
    """Entity snapshots carry string values as UTF-8 bytes; map keys decode to str."""
    if type(value) is dict:
        return {key: wire(item) for key, item in value.items()}
    if type(value) is list:
        return [wire(item) for item in value]
    return value.encode() if type(value) is str else value


class TitleRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def character(self, school=3):
        state = dict(base=dict(level=20, school=school, exp=self.tw.level_start(20)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        return state

    def grant(self, state, *ids, now=NOW):
        for tid in ids:
            self.assertIsNone(title.grant_title(state, self.tw, tid, now), tid)

    def test_private_fields_stay_with_the_owner_and_title_keys_are_str(self):
        state = self.character()
        self.grant(state, '88')
        self.assertEqual(title.equip_title(state, self.tw, 0, '88', NOW), (0, {}))
        self.assertEqual(set(state['title']), set(blank()))
        self.assertEqual(len(blank()), 13)
        seen = CATALOG.project(state, View.OBSERVER)['title']
        self.assertEqual(set(seen), PUBLIC)
        self.assertEqual(seen['equip_title'], [{'tid': '88', 'type': 'system'}])
        for view in (View.OWNER, View.STORE):
            self.assertEqual(CATALOG.project(state, view)['title'], state['title'])
        state['title']['title'][89] = {}
        with self.assertRaisesRegex(ValueError, '89'):
            Properties(1, CATALOG, LIVE_VERSION, state)

    def test_permission_check_reads_each_title_child_declaration(self):
        verify_permissions(CATALOG)
        leaked = replace(TITLE, children={
            **TITLE.children, 'equip_buff_tid': Rule(str, avatar.PUBLIC | avatar.KEEP)})
        with self.assertRaisesRegex(TableError, 'private_field'):
            verify_permissions(replace(CATALOG, children={**CATALOG.children, 'title': leaked}))

    def test_state_without_the_root_computes_then_backfills(self):
        saved = self.character()
        del saved['title']
        self.assertEqual(title.title_bonuses(saved, self.tw), {})
        self.assertEqual(title.equip_buff_bonuses(saved, self.tw), {})
        growth.recalculate(saved, self.tw)
        self.assertNotIn('title', saved)
        growth.initialize(saved, self.tw)
        self.assertEqual(saved['title'], blank())
        saved['title'] = {'speed': 9}
        growth.initialize(saved, self.tw)
        self.assertEqual(saved['title'], dict(blank(), speed=9))

    def test_grants_follow_the_table_time_columns(self):
        state = self.character()
        grant = lambda tid, now: title.grant_title(state, self.tw, tid, now)
        self.assertEqual(grant('1', NOW), 'unknown_title')
        self.assertEqual(grant('36208', NOW), 'unknown_duration')
        self.assertIsNone(grant('88', NOW))
        self.assertEqual(grant('88', NOW), 'already_owned')
        self.assertIsNone(grant('5004', NOW))
        self.assertEqual(state['title']['title'],
                         {'88': {}, '5004': {'remove_time': NOW + 259200}})
        self.assertEqual(grant('5004', NOW), 'already_owned')
        self.assertIsNone(grant('5004', NOW + 60))
        self.assertEqual(state['title']['title']['5004'], {'remove_time': NOW + 60 + 259200})

    def test_wearing_slots_and_error_codes(self):
        state = self.character()
        root = state['title']
        wear = lambda idx, tid: title.equip_title(state, self.tw, idx, tid, NOW)[0]
        self.assertEqual(wear(0, '88'), 113010)
        self.assertEqual(wear(0, '1'), 113016)
        self.grant(state, '88', '89', '10')
        self.assertEqual(wear(-1, '88'), 113017)
        self.assertEqual(wear(1, '88'), 113017)
        self.assertEqual(wear(0, '88'), 0)
        self.assertEqual(wear(0, '88'), 113022)
        self.assertEqual(wear(1, '89'), 113017)
        root['equip_title_grid_num'] = 3
        self.assertEqual(wear(2, '89'), 0)  # Past the end appends.
        self.assertEqual(wear(0, '10'), 0)  # An occupied slot is replaced.
        self.assertEqual([e['tid'] for e in root['equip_title']], ['10', '89'])
        self.assertEqual(title.unequip_title(state, self.tw, 2, NOW)[0], 113018)
        self.assertEqual(title.unequip_title(state, self.tw, -1, NOW)[0], 113018)
        self.assertEqual(title.unequip_title(state, self.tw, 0, NOW)[0], 0)
        self.assertEqual([e['tid'] for e in root['equip_title']], ['89'])

    def test_custom_titles_follow_the_client_name_rule(self):
        state = self.character()
        root = state['title']
        create = lambda name: title.create_custom_title(state, self.tw, name, NOW)
        for name, code in (('', 113014), ('江' * 9, 113014), ('ab', 113015), ('江 湖', 113015)):
            self.assertEqual(create(name), (code, {}), name)
        self.assertEqual(create('江' * 8), (0, {'tid': 'custom_0'}))
        self.assertEqual(create('江湖'), (113013, {}))
        root['custom_title_grid_num'] = 2
        self.assertEqual(create('江' * 8), (113015, {}))
        self.assertEqual(create('江湖'), (0, {'tid': 'custom_1'}))
        self.assertEqual(title.equip_title(state, self.tw, 0, 'custom_1', NOW)[0], 0)
        rename = lambda tid, name: title.rename_custom_title(state, self.tw, tid, name, NOW)
        self.assertEqual(rename('88', '大梦'), (113016, {}))
        self.assertEqual(rename('custom_1', '江' * 8), (113015, {}))
        self.assertEqual(rename('custom_1', '大梦'), (0, {'tid': 'custom_1'}))
        self.assertEqual(root['custom_title']['custom_1'], {'idx': 1, 'name': '大梦'})
        self.assertEqual(root['equip_title'],
                         [{'tid': 'custom_1', 'type': 'custom', 'name': '大梦'}])

    def test_owned_and_chosen_titles_reach_the_player_formula(self):
        state = self.character()
        now = int(time.time())
        base = state['attr']['CRI']
        self.grant(state, '10', now=now)
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['CRI'], base + 3)
        self.assertEqual(growth.formula_inputs(state, self.tw)['TITLE_CRI'], 3)
        self.assertEqual(title.set_equip_buff(state, self.tw, '10', now)[0], 0)
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['CRI'], base + 3 + 25)
        self.assertEqual(growth.formula_inputs(state, self.tw)['BUFF_CRI'], 25)
        self.assertEqual(title.remove_equip_buff(state, self.tw, now)[0], 0)
        self.assertEqual(title.remove_equip_buff(state, self.tw, now)[0], 113018)
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['CRI'], base + 3)
        self.assertEqual(title.set_equip_buff(state, self.tw, '88', now)[0], 113010)
        self.assertEqual(title.set_equip_buff(state, self.tw, '1', now)[0], 113016)
        self.grant(state, '1001', now=now)  # Owned, but the row has no equip_buff.
        self.assertEqual(title.set_equip_buff(state, self.tw, '1001', now)[0], 113016)

    def test_main_element_buff_follows_the_school(self):
        for school, key in ((1, 'PRO_ATK_C'), (3, 'PRO_ATK_E'), (8, 'PRO_ATK_D')):
            state = self.character(school)
            self.grant(state, '686')
            self.assertEqual(title.set_equip_buff(state, self.tw, '686', NOW)[0], 0)
            self.assertEqual(title.equip_buff_bonuses(state, self.tw, NOW), {key: 50}, school)

    def test_expired_titles_leave_every_slot(self):
        state = self.character()
        root = state['title']
        self.grant(state, '686', '88', now=1)
        root['equip_title_grid_num'] = 2
        for idx, tid in enumerate(('686', '88')):
            self.assertEqual(title.equip_title(state, self.tw, idx, tid, 2)[0], 0)
        self.assertEqual(title.set_equip_buff(state, self.tw, '686', 2)[0], 0)
        end = 1 + 604200
        self.assertEqual(title.prune_expired(root, self.tw, end - 1), [])
        self.assertEqual(title.equip_buff_bonuses(state, self.tw, end), {})
        growth.recalculate(state, self.tw)
        self.assertEqual(set(root['title']), {'88'})
        self.assertEqual(root['equip_title'], [{'tid': '88', 'type': 'system'}])
        self.assertEqual(root['equip_buff_tid'], '')

    def test_play_settings_stay_inside_the_slider(self):
        state = self.character()
        for auto, speed in ((0, 4), (1, 20)):
            self.assertEqual(title.set_play_info(state, self.tw, auto, speed, NOW), (0, {}))
        for auto, speed in ((2, 8), (1, 3), (1, 21)):
            self.assertEqual(title.set_play_info(state, self.tw, auto, speed, NOW), (None, {}))
        self.assertEqual((state['title']['auto'], state['title']['speed']), (1, 20))


class TitleRequests(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def until(self, client, name):
        """Apply this owner's property packets and collect RPCs up to `name`."""
        calls = []
        async with asyncio.timeout(5):
            while not calls or calls[-1][0] != name:
                index, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                if index == 11:
                    calls.append((msg.method.md5.decode(), read_prop(msg.param) or []))
                elif msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
        return calls

    async def drain(self, client):
        await client.call('time_sync', time.time())
        return (await self.until(client, 'client_sync'))[:-1]

    async def request(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)
        return dict(await self.drain(client))

    async def title_event(self, client, name, *args):
        event, = (await self.request(client, name, *args))['title_do_event']
        return event['event'], event['errcode'], event['data']

    async def use(self, client, number):
        key, = [key for key, item in item_entries(client.properties[NORMAL_BAG])
                if item['No'] == number]
        calls = await self.request(client, 'rpc_use_stuff', key.encode())
        op, code, info = calls['rpc_stuff_operation_back']
        self.assertEqual((op, info), (stacks.USE, {'No': number}))
        events = [(e['event'], e['errcode'], e['data']) for e in calls.get('title_do_event', [])]
        return code, events

    def count(self, client, number):
        return sum(item['wc'] for _, item in item_entries(client.properties[NORMAL_BAG])
                   if item['No'] == number)

    async def settle(self, client, ready):
        """Console changes reach the owner on the next watch tick."""
        async with asyncio.timeout(5):
            while not ready():
                await self.drain(client)

    async def give(self, client, guid, number, amount=1):
        await self.admin.execute(f'@add {number} {amount}', guid=guid)
        await self.settle(client, lambda: self.count(client, number) == amount)

    async def test_items_wearing_buff_panel_observer_and_relogin(self):
        await self.start()
        balances = Console(self.world, test_balances=True)
        async with self.client() as a, self.client() as b:
            with patch.dict(CHARACTER, school=3, body_type=0):
                player = await self.enter(a)
            viewer = (await self.enter(b, 2)).session.session_id
            await self.appears(a, b)
            await b.expect(9, pb.AoiGuid)
            created = await b.expect(12, pb.AreaCreateEntityMsg)
            public_names = {'title.' + name for name in PUBLIC}
            self.assertLessEqual(public_names, set(public_fields(
                created.props.props, initial=True, catalog=True)))
            seen = read_area_fields(created.props.props)
            self.assertEqual(seen['title'], {'equip_title': [], 'auto': 0, 'speed': 0})
            self.assertEqual(a.properties['title'], wire(blank()))
            guid, target = player.actor.guid, a.entity.guid
            await self.give(a, guid, 338001, 6)
            self.assertEqual(await self.use(a, 338001), (stacks.BAD_ITEM, []))  # level 20
            await balances.execute('@lv 20', guid=guid)
            await self.settle(a, lambda: a.properties['base']['level'] == 20)
            for number in (39563, 339138, 337001, 339001, 3391414):
                await self.give(a, guid, number)
            panel, = (await self.request(a, 'rpc_get_attr', [b'HP_MAX', b'STR']))['rpc_get_attr_back']

            for number in (339001, 3391414):
                self.assertEqual(await self.use(a, number), (stacks.BAD_ITEM, []))
                self.assertEqual(self.count(a, number), 1)
            self.assertEqual(a.properties['title'], wire(blank()))

            self.assertEqual(await self.use(a, 39563), (0, [(1, 0, {'tid': b'88'})]))
            self.assertEqual(self.count(a, 39563), 0)
            self.assertEqual(a.properties['title']['title'], {'88': {}})
            self.assertEqual(a.properties['attr']['HP_MAX'], panel['HP_MAX'] + 10)
            before = int(time.time())
            self.assertEqual(await self.use(a, 339138), (0, [(1, 0, {'tid': b'2039'})]))
            remove_time = a.properties['title']['title']['2039']['remove_time']
            self.assertTrue(before + 2592000 <= remove_time <= time.time() + 2592000)
            for expected in range(2, 7):
                self.assertEqual(await self.use(a, 338001), (0, [(8, 0, {})]))
                self.assertEqual(a.properties['title']['equip_title_grid_num'], expected)
            self.assertEqual(await self.use(a, 338001), (113021, []))
            self.assertEqual(self.count(a, 338001), 1)
            self.assertEqual(await self.use(a, 337001), (0, [(7, 0, {})]))
            self.assertEqual(a.properties['title']['custom_title_grid_num'], 2)

            self.assertEqual(await self.title_event(a, 'title_equip_title', 0, b'88'), (3, 0, {}))
            self.assertEqual(await self.title_event(a, 'title_equip_title', 1, b'2039'), (3, 0, {}))
            self.assertEqual(await self.title_event(
                a, 'title_create_custom_title', '江湖'.encode()), (0, 0, {'tid': b'custom_0'}))
            self.assertEqual(await self.title_event(
                a, 'title_equip_title', 1, b'custom_0'), (3, 0, {}))
            self.assertEqual(await self.title_event(
                a, 'title_change_custom_title_name', b'custom_0', '大梦'.encode()),
                (9, 0, {'tid': b'custom_0'}))
            self.assertEqual(await self.title_event(a, 'title_set_play_info', 1, 8), (10, 0, {}))
            strength = a.properties['attr']['STR']
            calls = await self.request(a, 'title_add_equip_buff', b'2039')
            self.assertEqual(calls['title_do_event'], [dict(event=5, errcode=0, data={})])
            self.assertEqual(calls['rpc_get_attr_back'][0]['STR'], strength + 24)
            self.assertEqual(a.properties['attr']['STR'], strength + 24)

            saved = dict(title=a.properties['title'], STR=strength + 24)
            self.assertEqual(await self.title_event(a, 'title_add_title', b'89'), (1, 113010, {}))
            self.assertEqual(await self.title_event(a, 'title_unequip_title', 5), (4, 113018, {}))
            revision = player.actor.properties.revision
            for name, args in (('title_equip_title', (b'0', b'88')),
                               ('title_add_equip_buff', (b'\xff',)),
                               ('title_set_play_info', (2, 8))):
                self.assertNotIn('title_do_event', await self.request(a, name, *args))
            self.assertEqual(revision, player.actor.properties.revision)

            public = wire(dict(equip_title=[{'tid': '88', 'type': 'system'},
                                            {'tid': 'custom_0', 'type': 'custom', 'name': '大梦'}],
                               auto=1, speed=8))
            self.assertEqual({k: a.properties['title'][k] for k in PUBLIC}, public)
            audited = set()
            async with asyncio.timeout(5):
                while seen['title'] != public:
                    index, msg = await b.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                    if index == 10 and msg.guid == target:
                        audited.update(public_fields(msg.props, initial=False, catalog=True))
                        apply_area_updates(seen, msg.props)
                    elif index == 11:
                        self.assertNotIn(msg.method.md5, (b'title_do_event', b'rpc_get_attr_back'))
            self.assertEqual(set(seen['title']), PUBLIC)
            self.assertLessEqual(public_names, audited)
        await self.wait_empty()
        report = world_report(self.root / 'logs', viewer)['world']['peers'][guid]
        self.assertEqual(report['field_issues'], [])
        self.assertLessEqual(public_names, set(report['updates']))

        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['title'], saved['title'])
            self.assertEqual(a.properties['attr']['STR'], saved['STR'])
            self.assertEqual(await self.title_event(a, 'title_remove_equip_buff'), (6, 0, {}))
            self.assertEqual(a.properties['attr']['STR'], saved['STR'] - 24)
            self.assertEqual(await self.title_event(a, 'title_unequip_title', 0), (4, 0, {}))
            self.assertEqual([e['tid'] for e in a.properties['title']['equip_title']], [b'custom_0'])

    async def test_character_saved_before_titles_gets_the_root_on_login(self):
        await self.start()
        with patch.object(title, 'initialize', lambda *args, **kwargs: None):
            async with self.client() as a:
                player = await self.enter(a)
                self.assertNotIn('title', a.properties)
                # Live validation uses the canonical state. The owner projection
                # carries wire-only shapes, e.g. boat_info is a positional list.
                validate_live(player.actor.properties.fork()._state, CATALOG)
                self.assertEqual(a.properties['interactcom']['boat_info'], [])
                self.assertNotIn('title', player.actor.properties.snapshot(View.STORE))
            await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['title'], wire(blank()))
            self.assertEqual(await self.title_event(
                a, 'title_create_custom_title', '江湖'.encode()), (0, 0, {'tid': b'custom_0'}))


if __name__ == '__main__':
    unittest.main()
