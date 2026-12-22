"""World chat charges over real loopback connections and disposable SQLite state."""
import asyncio
from dataclasses import replace
import sqlite3
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from tests.simulator.protocol import INDEX, read_area_fields, read_prop
from .world_case import WorldCase


class ChatTariff(WorldCase):
    def setUp(self):
        super().setUp()
        self.assertFalse(self.config.chat_tariff)
        self.config = replace(self.config, chat_tariff=True)
        self.now = 1_800_000_000_000
        self.enterContext(patch('hjyy.services.chat.wall_ms', side_effect=lambda: self.now))

    def attach(self, server):
        super().attach(server)
        self.admin = Console(self.world, test_balances=True)

    async def appears(self, viewer, target):
        fields = await super().appears(viewer, target)
        self.assertFalse({'gold', 'silver'} & fields['base'].keys())
        return fields

    def check_delta(self, packet, owner, field, amount):
        self.assertEqual(packet.guid, owner.entity.guid)
        prop, = packet.props
        self.assertEqual([k.svalue for k in prop.path], [b'base'])
        self.assertEqual(read_area_fields(packet.props), {field: amount})

    async def fixture(self, owner, peer, *, level=None, gold=None):
        for field, value, command in (('level', level, '@lv'), ('gold', gold, '@fixture gold')):
            if value is None:
                continue
            await self.admin.execute(f'{command} {value}', guid=owner.entity.guid)
            self.check_delta(await owner.expect(10, pb.AoiProp), owner, field, value)
            owner.properties['base'][field] = value
            if field == 'level':
                self.check_delta(await peer.expect(10, pb.AoiProp), owner, field, value)
            else:
                await peer.time_sync()

    async def send(self, sender, key, text, channel='world', **extra):
        data = dict(c=channel, msg=text, **extra)
        if key is not None:
            data['request_id'] = key
        await sender.call('chat_send_message', data)

    async def revision(self, client):
        return (await self.admin.execute('@dump', guid=client.entity.guid))['revision']

    async def rejected(self, owner, peer, key, status, text='问路', **extra):
        before = await self.revision(owner)
        await self.send(owner, key, text, **extra)
        event, detail = await owner._receive_rpc('client_sync', 2)
        self.assertEqual((event, detail), (900003, {'status': status.encode()}))
        self.assertEqual(await self.revision(owner), before)
        # Ordered echoes must not be preceded by an accidental debit or broadcast.
        await owner.time_sync()
        await peer.time_sync()

    def check_message(self, data, owner, text, channel):
        self.assertEqual((data['c'], data['channel'], data['msg'], data['entity_id']),
                         (channel.encode(), channel.encode(), text.encode(), owner.entity.id))
        self.assertEqual(data['level'], owner.properties['base']['level'])
        self.assertFalse({'gold', 'silver', 'cost', 'request_id', 'base'} & data.keys())

    async def paid(self, owner, peer, key, remaining, text='问路'):
        before = await self.revision(owner)
        peer_before = await self.revision(peer)
        price = self.world.chat_tariff.price(owner.properties['base']['level'])
        self.assertEqual(owner.properties['base']['gold'], remaining + price)
        await self.send(owner, key, text)
        # The chat reply and the ordinary property tick are scheduled independently.
        packets = {}
        async with asyncio.timeout(5):
            for _ in range(2):
                method, packet = await owner.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                self.assertNotIn(method, packets)
                packets[method] = packet
        self.check_delta(packets[10], owner, 'gold', remaining)
        owner.properties['base']['gold'] = remaining
        echo = packets[11]
        name = 'chat_rpc_receive_chat_message'
        self.assertEqual((echo.id, echo.guid, echo.type),
                         (owner.entity.id, owner.entity.guid, pb.AreaMessage.MT_GAME_CLIENT))
        self.assertEqual((echo.method.index, echo.method.md5), (INDEX[name], name.encode()))
        data, = read_prop(echo.param)
        self.check_message(data, owner, text, 'world')
        self.assertEqual(await self.chat(peer), data)
        self.assertEqual(await self.revision(owner), before + 1)
        self.assertEqual(await self.revision(peer), peer_before)
        await owner.time_sync()
        await peer.time_sync()

    async def free(self, owner, peer, channel):
        before = await self.revision(owner)
        options = {'to_pid': peer.entity.id} if channel == 'personal' else {}
        await self.send(owner, 'free-' + channel, '借过', channel, **options)
        for viewer in (owner, peer):
            self.check_message(await self.chat(viewer), owner, '借过', channel)
            await viewer.time_sync()
        self.assertEqual(await self.revision(owner), before)

    async def test_disabled_tariff_keeps_world_free_without_seeding_gold(self):
        self.config = replace(self.config, chat_tariff=False)
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            self.assertNotIn('gold', a.properties['base'])
            await self.free(a, b, 'world')
        await self.wait_empty()
        async with self.client() as again:
            await self.enter(again)
            self.assertNotIn('gold', again.properties['base'])
        await self.wait_empty()

    async def test_level_and_exact_balance_gates_free_channels_and_reusable_rejections(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=2, gold=4000)
            await self.rejected(a, b, 'threshold', 'level_required')
            await self.free(a, b, 'space')
            await self.fixture(a, b, level=3, gold=1999)
            await self.rejected(a, b, 'threshold', 'insufficient_gold')
            await self.fixture(a, b, gold=2000)
            await self.paid(a, b, 'threshold', 0)
            await self.rejected(a, b, 'next', 'insufficient_gold')
            await self.free(a, b, 'personal')
        await self.wait_empty()

    async def test_missing_gold_is_not_replaced_by_silver_or_message_fields(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3)
            await self.admin.execute('@fixture silver 4000', guid=a.entity.guid)
            self.check_delta(await a.expect(10, pb.AoiProp), a, 'silver', 4000)
            await self.rejected(a, b, 'currency', 'insufficient_gold', gold=4000, cost=0)
            await self.fixture(a, b, gold=2000)
            await self.paid(a, b, 'currency', 0)
        await self.wait_empty()
        async with self.client() as again:
            await self.enter(again)
            base = again.properties['base']
            self.assertEqual((base['gold'], base['silver']), (0, 4000))
        await self.wait_empty()

    async def test_paid_request_survives_relogin_and_process_restart(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.pair(a, b)
                await self.fixture(a, b, level=3, gold=4000)
                await self.paid(a, b, 'retained', 2000)
                await self.rejected(a, b, 'retained', 'duplicate')
                pid = a.entity.id
            await self.wait_empty()
            async with self.client() as a, self.client() as b:
                await self.pair(a, b)
                self.assertEqual((a.entity.id, a.properties['base']['gold']), (pid, 2000))
                await self.rejected(a, b, 'retained', 'duplicate')
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.pair(a, b)
                self.assertEqual((a.entity.id, a.properties['base']['gold']), (pid, 2000))
                await self.rejected(a, b, 'retained', 'duplicate')
                self.assertNotIn('world_chat_ready_ms', a.properties)
                await self.rejected(a, b, 'fresh', 'rate_limited')
                self.now += 60000
                await self.paid(a, b, 'fresh', 0)
            await self.wait_empty()

    async def test_same_request_number_is_independent_per_character(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3, gold=4000)
            await self.fixture(b, a, level=3, gold=4000)
            await self.paid(a, b, 42, 2000, '甲')
            await self.paid(b, a, 42, 2000, '乙')
            await self.rejected(a, b, 42, 'duplicate', '甲')
            await self.rejected(b, a, 42, 'duplicate', '乙')
        await self.wait_empty()

    async def test_numeric_and_text_request_ids_remain_distinct_after_restart(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.pair(a, b)
                await self.fixture(a, b, level=3, gold=4000)
                await self.paid(a, b, 42, 2000)
                self.now += 60000
                await self.paid(a, b, '42', 0)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.pair(a, b)
                self.assertEqual(a.properties['base']['gold'], 0)
                for key in (42, '42'):
                    await self.rejected(a, b, key, 'duplicate')
            await self.wait_empty()

    async def test_identical_messages_without_request_id_are_charged_individually(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3, gold=4000)
            await self.paid(a, b, None, 2000)
            await self.rejected(a, b, None, 'rate_limited')
            self.now += 60000
            await self.paid(a, b, None, 0)
            await self.rejected(a, b, None, 'insufficient_gold')
        await self.wait_empty()

    async def test_exported_cooldown_and_price_by_level_just_before_and_at_expiry(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            for level, fee, seconds in ((3, 2000, 60), (11, 1000, 45), (21, 1000, 30)):
                with self.subTest(level=level):
                    await self.fixture(a, b, level=level, gold=fee * 2)
                    await self.paid(a, b, f'first-{level}', fee)
                    self.now += seconds * 1000 - 1
                    await self.rejected(a, b, f'again-{level}', 'rate_limited')
                    self.now += 1
                    await self.paid(a, b, f'again-{level}', 0)
                    self.now += seconds * 1000
        await self.wait_empty()

    async def test_storage_failure_neither_broadcasts_nor_claims_request_id(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3, gold=4000)
            with patch.object(self.server.db, 'commit_properties',
                              side_effect=sqlite3.OperationalError('fixture')) as commit:
                await self.rejected(a, b, 'retry', 'storage_unavailable')
                commit.assert_awaited_once()
            await self.paid(a, b, 'retry', 2000)
            await self.rejected(a, b, 'retry', 'duplicate')
        await self.wait_empty()

    async def test_failure_to_mark_delivery_does_not_repeat_the_charge_or_broadcast(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3, gold=4000)
            with patch.object(self.server.db, 'delivered',
                              side_effect=sqlite3.OperationalError('fixture')) as delivered:
                await self.paid(a, b, 'marked', 2000)
                delivered.assert_awaited_once()
            await self.rejected(a, b, 'marked', 'duplicate')
            self.assertEqual(self.server.counters['chat_receipt_pending'], 1)
        await self.wait_empty()

    async def test_moderation_and_bad_text_rejected_before_debit(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.fixture(a, b, level=3, gold=4000)
            await self.rejected(a, b, 'valid', 'invalid_text', '   ')
            await self.admin.execute('@mute 1', guid=a.entity.guid)
            await self.rejected(a, b, 'valid', 'muted')
            await self.admin.execute('@mute 0', guid=a.entity.guid)
            await self.paid(a, b, 'valid', 2000)
        await self.wait_empty()
