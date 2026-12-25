"""Round-two playtest: guild stub pull, equipment rebuild / 传世, online mail push."""
import asyncio
import copy
import random
import time
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_equip_guild_r2 as routes
from hjyy.entities.avatar_members.registry import Registry
from hjyy.gm.service import GmService
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (diamonds, equip_growth, equip_rebuild, equipment, growth, guild,
                           mail)
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage import emails as email_store, guild as guild_store
from hjyy.sync.equipment import BAG, WORN
from scripts import build_rpc_catalog as rpc_tool
from tests.simulator.protocol import rpc_frame
# Module imports: their TestCase classes must not be collected a second time here.
from tests.unit import test_guild_p4c as guild_cases, test_mail_system as mail_cases

C2S = ('rpc_guild_pull_stub_data', 'equip_rebuild', 'equip_rebuild_confirm', 'rpc_cs_equip')
for _name in (*C2S, 'rpc_cs_equip_back', 'rpc_equip_studio'):
    mail_cases.NAME_BY_INDEX[calculate_rpc_index(_name)] = _name

CS_SOURCE, CS_TARGET = 101144, 1011106   # level 80, school 1
CS_COST = ((322001, 3), (309003, 30), (310002, 999))
CS_GOLD = 150000
REBUILDABLE = 101103                     # level 70, school 1
REBUILD_STUFF, PROTECTOR, REBUILD_GOLD = (310002, 8), (359001, 1), 10000


class Routes(unittest.TestCase):
    def test_routes_match_the_client_call_sites(self):
        catalog = rpc_tool.RpcCatalog.load(rpc_tool.EXPORT / 'rpc_catalog_full.json',
                                           compat=rpc_tool.EXPORT / 'rpc_names_compat.json')
        # Registry rejects duplicate names and signatures without a client call site.
        current = Registry(catalog=catalog).current
        self.assertEqual(set(C2S), set(current.modules['imp_equip_guild_r2']))
        self.assertEqual(current.by_name['rpc_guild_pull_stub_data'].signatures, {(0, 2), (0, 3)})
        self.assertEqual(current.by_name['equip_rebuild'].signatures, {(2, 0)})
        self.assertEqual(current.by_name['equip_rebuild_confirm'].signatures, {(1, 0)})


class GuildPull(guild_cases.GuildCase):
    def test_pull_keyword_names_and_order(self):
        method = routes.ROUTES[routes.PULL]
        self.assertEqual(method.match_keywords(0, dict(reason=b'panel', bank_type_list=[],
                                                       pull_pinfo=True)), routes.PULL_KEYS)
        for count, fields in ((0, ['reason']), (0, ['pull_pinfo', 'bank_type_list']),
                              (0, [*routes.PULL_KEYS, 'extra']), (1, routes.PULL_KEYS[:2])):
            with self.assertRaises(ValueError):
                method.match_keywords(count, dict.fromkeys(fields))

    async def pull(self, player, **kwargs):
        name = routes.PULL
        method = routes.ROUTES[name]
        keys = method.match_keywords(0, kwargs)
        start = len(player.session.sent)
        await method.handler(player.session, name, [kwargs[k] for k in keys])
        replies = [(n, a) for n, a in player.session.sent[start:] if n != 'properties']
        self.assertEqual([n for n, _ in replies], [name + '_back'])
        code, back, info = replies[0][1]
        self.assertEqual(back, (name + '_back').encode())
        return code, info

    async def test_outsider_gets_an_empty_guild_and_the_echoed_reason(self):
        player = await self.player()
        code, info = await self.pull(player, pull_pinfo=False, reason='cash_tree')
        self.assertEqual(code, guild.NO_GUILD_DATA)
        self.assertEqual(info['__cc_guild__'], {})
        self.assertEqual(info['__para__'], {'pull_pinfo': False, 'reason': b'cash_tree'})

    async def test_member_gets_the_guild_for_both_client_shapes(self):
        member = await self.player(gold=guild_cases.COST + 100)
        gid = await self.found(member)
        for extra in ({}, {'bank_type_list': []}):
            code, info = await self.pull(member, pull_pinfo=True, reason='panel', **extra)
            self.assertEqual(code, guild.OK)
            self.assertEqual(info['__cc_gid__'], gid)
            self.assertIn('__cc_guild__', info)
            self.assertEqual(set(info['__para__']), {'pull_pinfo', 'reason', *extra})

    async def test_stale_client_membership_is_cleared(self):
        member = await self.player(gold=guild_cases.COST + 100)
        await self.found(member)
        self.assertTrue(self.root(member).get('gid'))
        pid = member.session.char.id
        def remove(db):
            db.execute('DELETE FROM guild_members WHERE pid=?', (pid,))
            db.commit()

        await self.db.chat(remove)
        self.assertIsNone(await self.db.chat(guild_store.membership, pid))
        code, _ = await self.pull(member, pull_pinfo=False, reason='cash_tree')
        self.assertEqual(code, guild.NO_GUILD_DATA)
        self.assertFalse(self.root(member).get('gid'))


class Equipment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.gems = diamonds.DiamondItems.load(cls.tw)

    def fresh(self, level=89, gold=10 ** 7):
        state = dict(base=dict(school=1, level=level, exp=self.tw.level_start(level), gold=gold),
                     attr=dict(HP=100, HP_MAX=100))
        self.items.initialize(state)
        self.gems.initialize(state)
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        return state

    def grant(self, state, no, roll):
        with patch('hjyy.services.equipment.randint', side_effect=roll):
            return equipment.grant(state, self.tw, no)

    def stock(self, state, pairs):
        for no, amount in pairs:
            self.items.grant(state, no, amount)

    def count(self, state, no):
        return sum(s['wrap_count'] for _, s in item_entries(state[NORMAL_BAG]) if s['No'] == no)

    def test_chuanshi_keeps_the_instance_and_each_attribute_percentile(self):
        low, high = lambda a, b: a, lambda a, b: b
        for roll, pick in ((low, '_MIN'), (high, '_MAX')):
            state = self.fresh()
            key = self.grant(state, CS_SOURCE, roll)
            self.stock(state, CS_COST)
            self.assertEqual(equip_rebuild.chuanshi(state, self.tw, key.encode()), 0)
            item, row = state[BAG][key], self.tw.get('equips', CS_TARGET)
            self.assertEqual(item['No'], CS_TARGET)
            for name, value in item['BASE_ATTR'].items():
                if not name.endswith('_rat'):
                    self.assertEqual(value, row[name + pick], name)
            self.assertEqual(state['base']['gold'], 10 ** 7 - CS_GOLD)
            self.assertEqual([self.count(state, no) for no, _ in CS_COST], [0, 0, 0])
            equipment.validate(state, self.tw)

    def test_chuanshi_refusals_change_nothing(self):
        def refused(state, raw, code):
            before = copy.deepcopy(state)
            self.assertEqual(equip_rebuild.chuanshi(state, self.tw, raw), code)
            self.assertEqual(state, before)

        state = self.fresh()
        key = self.grant(state, CS_SOURCE, lambda a, b: a)
        refused(state, b'missing', equip_rebuild.NO_EQUIP)
        refused(state, key.encode(), equip_rebuild.NO_MATERIAL)
        self.stock(state, CS_COST)
        state['base']['gold'] = CS_GOLD - 1
        refused(state, key.encode(), equip_rebuild.NOT_ENOUGH_GOLD)
        state['base']['gold'] = CS_GOLD
        plain = self.grant(state, REBUILDABLE, lambda a, b: a)
        refused(state, plain.encode(), equip_rebuild.NO_MATERIAL_INFO)
        state['base']['level'] = 79
        refused(state, key.encode(), equip_rebuild.LEVEL_NOT_OPEN)

    def rebuild_state(self, roll):
        state = self.fresh()
        key = self.grant(state, REBUILDABLE, roll)
        self.stock(state, ((REBUILD_STUFF[0], 80), (PROTECTOR[0], 5)))
        return state, key

    def refused(self, state, key, protect, code):
        before = copy.deepcopy(state)
        self.assertEqual(equip_rebuild.preview(state, self.tw, key.encode(), protect), code)
        self.assertEqual(state, before)

    def test_rebuild_stores_the_pending_roll_the_item_schema_declares(self):
        state, key = self.rebuild_state(lambda a, b: a)
        before = copy.deepcopy(state[BAG][key]['BASE_ATTR'])
        for protect in (False, True):
            self.assertEqual(equip_rebuild.preview(state, self.tw, key.encode(), protect), 0)
            item = state[BAG][key]
            self.assertEqual(item['BASE_ATTR'], before)
            self.assertTrue(item['REBUILD_BASE_ATTR'])
            self.assertTrue(item['REBUILD_BASE_ATTR_RATE'])
            # The real item schema (not a patched validate) accepts the pending roll.
            equipment.validate(state, self.tw)
        self.assertEqual(self.count(state, REBUILD_STUFF[0]), 80 - 2 * REBUILD_STUFF[1])
        self.assertEqual(self.count(state, PROTECTOR[0]), 4)
        self.assertEqual(state['base']['gold'], 10 ** 7 - 2 * REBUILD_GOLD)

    def test_rebuild_material_and_ownership_errors(self):
        state = self.fresh()
        key = self.grant(state, REBUILDABLE, lambda a, b: a)
        self.refused(state, key, False, equip_rebuild.REBUILD_STUFF)
        self.stock(state, (REBUILD_STUFF,))
        self.refused(state, key, True, equip_rebuild.REBUILD_PROTECTOR)
        self.refused(state, 'missing', False, equip_rebuild.NO_EQUIP)
        with patch.object(equipment, 'validate'):
            state['base']['gold'] = REBUILD_GOLD - 1
            self.refused(state, key, False, equip_rebuild.NOT_ENOUGH_GOLD)
        state['base']['level'] = 72
        self.refused(state, key, False, equip_rebuild.LEVEL_NOT_OPEN)

    def test_rebuild_and_confirm_once_the_schema_accepts_it(self):
        state, key = self.rebuild_state(lambda a, b: (a + b) // 2)
        before = dict(state[BAG][key]['BASE_ATTR'])
        with patch.object(equipment, 'validate'):
            self.assertEqual(equip_rebuild.preview(
                state, self.tw, key.encode(), True, rng=random.Random(1)), 0)
            item = state[BAG][key]
            pending = item['REBUILD_BASE_ATTR']
            names = [n for n in before if not n.endswith('_rat')]
            self.assertEqual(item['BASE_ATTR'], before)
            self.assertTrue(all(pending[n] >= before[n] for n in names))
            self.assertTrue(any(pending[n] > before[n] for n in names))
            self.assertEqual(self.count(state, REBUILD_STUFF[0]), 80 - REBUILD_STUFF[1])
            self.assertEqual(self.count(state, PROTECTOR[0]), 4)
            self.assertEqual(state['base']['gold'], 10 ** 7 - REBUILD_GOLD)
            row = self.tw.get('equips', REBUILDABLE)
            self.assertEqual(equip_rebuild.saved_fields(item, self.tw, row), {
                k: item[k] for k in ('REBUILD_BASE_ATTR', 'REBUILD_BASE_ATTR_RATE')})

            self.assertEqual(equip_rebuild.confirm(state, self.tw, key.encode()), 0)
            self.assertEqual(state[BAG][key]['BASE_ATTR'], pending)
            self.assertEqual(state[BAG][key]['REBUILD_BASE_ATTR'], {})
            self.assertEqual(equip_rebuild.confirm(state, self.tw, key.encode()),
                             equip_rebuild.REBUILD_NO_ATTRS)

    def test_protector_has_nothing_to_raise_on_a_full_roll(self):
        state, key = self.rebuild_state(lambda a, b: b)
        with patch.object(equipment, 'validate'):
            self.refused(state, key, True, equip_rebuild.REBUILD_ATTRS_FULL)


class EquipmentWire(mail_cases._MailLoopback):
    async def rpc(self, c, name, *args):
        await c.send(rpc_frame(c.entity, calculate_rpc_index(name), *args))

    async def test_client_calls_reach_the_handlers(self):
        c, player, _ = await self.login(0)
        granted = {}

        def prepare(state):
            state['base'].update(level=89, exp=self.tw.level_start(89), gold=10 ** 6)
            with patch('hjyy.services.equipment.randint', side_effect=lambda a, b: b):
                granted['key'] = equipment.grant(state, self.tw, CS_SOURCE)
            for no, amount in CS_COST:
                self.world.normal_items.grant(state, no, amount)
            return b'r2b'

        await self.edit_state(player, 'r2b-prepare', prepare)
        key = granted['key'].encode()

        await self.rpc(c, 'equip_rebuild', b'missing', 0)
        args = await self.wait_rpc(c, 'rpc_equip_studio')
        self.assertEqual(args[:2], [b'rebuild', equip_rebuild.NO_EQUIP])
        await self.rpc(c, 'rpc_cs_equip', key)
        self.assertEqual(await self.wait_rpc(c, 'rpc_cs_equip_back'), [equip_growth.SUCCEED, 0, key])
        async with player.lock:
            state = player.actor.properties.snapshot(mail.View.STORE)
        items = {**state[BAG], **state[WORN]}
        self.assertEqual(items[granted['key']]['No'], CS_TARGET)
        self.assertEqual(state['base']['gold'], 10 ** 6 - CS_GOLD)

        await self.rpc(c, 'rpc_cs_equip', key)   # the heirloom is the next stage's source
        args = await self.wait_rpc(c, 'rpc_cs_equip_back')
        self.assertEqual(args[:2], [equip_growth.FAILED, equip_rebuild.NO_MATERIAL])


class OnlineMail(mail_cases._MailLoopback):
    async def asyncSetUp(self):
        interval = patch.object(mail, 'INBOX_WATCH_SECONDS', 0.05)
        interval.start()
        self.addCleanup(interval.stop)
        await super().asyncSetUp()

    async def assert_announced_once(self, c, eid, unread):
        _, em = await self.wait_rpc(c, 'rpc_email_receive_email')
        self.assertEqual(mail_cases.text(em['eid']), eid)
        self.assertEqual(await self.wait_rpc(c, 'rpc_email_unread_num_changed'), [0, 3, unread])
        await asyncio.sleep(0.2)   # several watcher passes
        await self.settle(c)
        self.assertEqual(self.drain_named(c, 'rpc_email_receive_email'), [])

    async def test_service_and_web_gm_sends_are_announced_once(self):
        c, _, raw_id = await self.login(0)
        eid = await mail.send_mail(self.server, raw_id, title='服务', content='在线')
        await self.assert_announced_once(c, eid, 1)
        gm = GmService(app=self.server, mode='live', repo_root=self.root, log_dir=self.root)
        result = await gm.send_mail(raw_id.hex(), '后台', '在线')
        await self.assert_announced_once(c, result['eid'], 2)

    async def test_rows_written_outside_the_server_are_announced(self):
        offline = await self.create_offline_character(1)
        c, player, raw_id = await self.login(0)

        def write(owner, eid):
            fields = mail.prepare_record(self.tw, owner, title='写库', content='外部')
            fields['eid'] = eid

            def operation():
                import sqlite3
                db = sqlite3.connect(self.config.database, timeout=10)
                db.row_factory = sqlite3.Row
                try:
                    email_store.insert_email(db, **fields)
                    db.commit()
                finally:
                    db.close()

            return asyncio.to_thread(operation)

        await write(offline, 'someone-else')
        await write(raw_id, 'external-1')
        await self.assert_announced_once(c, 'external-1', 1)
        watcher = player.mail_watch_task
        self.assertFalse(watcher.done())

        # Hold polling until the manual pull has populated the client cache.
        with patch.object(mail, '_rows_after', return_value=[]):
            await write(raw_id, 'external-pulled')
            await c.send(rpc_frame(c.entity, calculate_rpc_index('rpc_email_pull_emails'), 3, 0, 10))
            reply = await self.wait_rpc(c, 'rpc_email_pull_emails_back')
            self.assertIn('external-pulled', {mail_cases.text(em['eid']) for em in reply[1]})
        await asyncio.sleep(0.15)
        await self.settle(c)
        self.assertEqual(self.drain_named(c, 'rpc_email_receive_email'), [])
        await self._cancel_task(c._mail_reader)
        await c.__aexit__(None, None, None)
        async with asyncio.timeout(5):
            while not watcher.done():
                await asyncio.sleep(0.01)


if __name__ == '__main__':
    unittest.main()
