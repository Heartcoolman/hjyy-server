"""63.1.1.79 server-only draft. Identity, calendar and purchase boundaries."""
from collections import ChainMap
from copy import deepcopy
from datetime import datetime
import unittest

from hjyy.protocol.entity_id import IdCodec, new_id, validate_client_id
from hjyy.services import b2_guild_force, day_play, guild
from hjyy.services import p11_treasure_guild_war as wars, p12_pvp_guild_gaps as gaps
from hjyy.services.tw_data import TwData


class Protocols(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_cave_numeric_id_migration_keeps_prior_claim(self):
        old = wars.cave_npcs(self.tw)
        npc = next(iter(old.values()))
        npc.pop('ID')
        npc['state'] = 2
        state = {wars.LEDGER: {new_id().hex(): npc}}
        wars.restore_treasure(state)
        key, = state[wars.CAVE]['npcs']
        validate_client_id(key.encode('ascii'))
        self.assertEqual(str(int(key)), key)
        self.assertEqual(state[wars.CAVE]['npcs'][key]['ID'], key)
        self.assertEqual(state[wars.CAVE]['npcs'][key]['state'], 2)
        once = deepcopy(state)
        wars.restore_treasure(state)
        self.assertEqual(state, once)

    def test_cave_mismatched_or_non_decimal_id_is_refused_before_payment(self):
        state = {wars.LEDGER: wars.cave_npcs(self.tw)}
        wars.restore_treasure(state)
        key, other, *_ = state[wars.CAVE]['npcs']
        state[wars.LEDGER][key]['ID'] = other
        before = deepcopy(state)
        for value in (key, int(key), key + ' ', new_id().hex(), [], None):
            with self.assertRaises(wars.Refuse) as refused:
                wars.cave_action(state, self.tw, 'rpc_treasure_cave_sacrifice', value)
            self.assertEqual(refused.exception.code, wars.CAVE_ID)
        self.assertEqual(state, before)

    def test_missing_battle2_space_tables_do_not_open_an_empty_room(self):
        tw = TwData(ChainMap({'spaces.s10005.monster': {}}, self.tw.rows))
        def at(day):
            return datetime(2026, 12, day, 20, 0, tzinfo=day_play.TZ).timestamp()
        self.assertIsNone(wars.scheduled_scene(tw, at(22)))
        self.assertEqual(wars.scheduled_scene(tw, at(24)), wars.FORCE_SPACE)
        self.assertEqual(wars.scheduled_scene(tw, at(27)), wars.FORCE_SPACE)

    def test_battle2_upgrade_and_construction_do_not_mint_materials(self):
        shop = b2_guild_force.battle_shop(self.tw)
        self.assertEqual({v['button_type'] for v in shop.values()}, {1, 3})
        funds = dict(shop[1]['cost'])
        data = dict(shop=shop, level=1, resource=funds, material={}, builds={})
        gaps._force_buy(self.tw, data, 'up_level', (), 10)
        self.assertEqual((data['level'], sum(funds.values())), (2, 0))
        codec, gid = IdCodec(), new_id()
        offer = self.tw.get('guild_battle2_shop', 3)
        funds.update(offer['cost'])
        number = next(iter(self.tw.rows['guild_battle2_stronghold_position']))
        war = dict(scene=10005)
        before = deepcopy(data)
        with self.assertRaises(guild.GuildError):
            gaps._force_buy(self.tw, data, 'buy_material', (offer['item_id'], 1), 12)
        with self.assertRaises(guild.GuildError):
            gaps._use_material(self.tw, codec, war, gid, data, {number: {'owner': new_id()}},
                               None, (offer['item_id'], number), 12)
        self.assertEqual(data, before)
        owner = {number: {'owner': codec.wire(gid)}}
        for count in range(offer['count_max']):
            funds.update(offer['cost'])
            gaps._use_material(self.tw, codec, war, gid, data, owner, None,
                               (offer['item_id'], number), 12 + count)
            self.assertEqual(sum(funds.values()), 0)
        funds.update(offer['cost'])
        before = deepcopy(data)
        with self.assertRaises(guild.GuildError):
            gaps._use_material(self.tw, codec, war, gid, data, owner, None,
                               (offer['item_id'], number), 12 + offer['count_max'])
        self.assertEqual(data, before)
        self.assertEqual(data['material'], {})
