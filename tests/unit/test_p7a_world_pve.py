"""江湖匪患 and 世界首领 server drafts on the locked TW 63.1.1.79 rows (server-only draft).

A real property database and the real character commit; every reply is encoded by
the real Avatar entity. The clock is injected and damage is handed to the record
hooks, because nothing spawns these bosses yet.
"""
from dataclasses import replace
from datetime import datetime
import time
import unittest
from unittest.mock import patch

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_world_pve
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import bandit_boss, mail, world_boss
from hjyy.services.day_play import TZ
from hjyy.services.task_items import NORMAL_BAG
from hjyy.storage import emails
from hjyy.sync import p7_pve
from hjyy.sync.schema import View
from scripts import build_rpc_catalog as rpc_tool
from tests.unit import test_piaomiaolu_p4d as harness

ARITY = {'bandit_boss_get_current_state': 0, 'bandit_boss_get_boss_info': 0,
         'bandit_boss_get_damage_info': 1, 'rpc_world_boss_fetch_boss_info': 0,
         'rpc_world_boss_xbb_interact_with_npc': 0, 'world_boss_auction_bid': 4}


def setUpModule():
    global TW, SCHEMA
    harness.setUpModule()
    TW = harness.TW
    SCHEMA = replace(harness.SCHEMA,
                     children={**harness.SCHEMA.children, **p7_pve.ROOTS})


def at(day, hour, minute=0):
    return datetime(2026, 3, day, hour, minute, tzinfo=TZ).timestamp()


class Case(harness.Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = at(2, 12)
        self.world.app.world = self.world
        self.world.bandit_boss = bandit_boss.BanditBoss(TW, clock=lambda: self.now)
        self.world.world_boss = world_boss.WorldBoss(TW, clock=lambda: self.now)

    async def login(self, char, *, guid):
        initialize = harness.sync.initialize

        def both(data, tw):
            initialize(data, tw)
            p7_pve.initialize(data, tw)

        with patch.object(harness, 'SCHEMA', SCHEMA), patch.object(harness.sync, 'initialize', both):
            player = await super().login(char, guid=guid)
        player.mail_login_task = None       # inbox not loaded: mail is stored, not pushed
        return player

    async def call(self, player, name, *args):
        start = len(player.sent)
        await imp_world_pve.request(player.session, name, args)
        return [item for item in player.sent[start:] if item[0] != 'flush']

    async def mails(self, player):
        return await self.db.chat(emails.list_emails, mail.owner_key(player.session.char.id),
                                  mail.SYS_EMAIL, int(time.time()))


class Routes(unittest.TestCase):
    def test_six_client_methods_are_registered_with_the_archive_catalog(self):
        routes = Registry(load_rpc_names(rpc_tool.INSTALLED),
                          catalog=RpcCatalog.load(rpc_tool.EXPORT)).current.by_name
        self.assertEqual(set(imp_world_pve.ROUTES), set(ARITY))
        for name, arity in ARITY.items():
            self.assertEqual(routes[name].handler.__module__, imp_world_pve.__name__)
            self.assertEqual(routes[name].signatures, {(arity, 0)})
            self.assertEqual(routes[name].requires, 'catalog')

    def test_root_defaults_match_the_schema_and_keep_stored_values(self):
        rule = p7_pve.ROOTS['world_boss']
        self.assertEqual(set(p7_pve.defaults()), set(rule.children))
        data = {'world_boss': {'score': 9}}
        p7_pve.initialize(data, TW)
        self.assertEqual((data['world_boss']['score'], data['world_boss']['state']), (9, 0))


class Bandits(Case):
    async def data(self, player, name, *args):
        (rpc, (event, code, data)), = await self.call(player, name, *args)
        self.assertEqual((rpc, code, set(data)), ('bandit_boss_do_event', 0, {'data'}))
        return event, data['data']

    def hit(self, player, no, damage, guild=None):
        return self.world.bandit_boss.record_damage(
            no, player.session.char.id, player.session.char.nickname, damage, guild=guild)

    async def test_queries_open_a_round_at_the_table_spawn_points(self):
        player = await self.character()
        self.assertEqual(await self.data(player, 'bandit_boss_get_current_state'),
                         ('e_get_stage_info', {'stage': 1, 'gameplay_no': 1}))
        event, bosses = await self.data(player, 'bandit_boss_get_boss_info')
        self.assertEqual(event, 'e_get_boss_info')
        rows = TW.rows['bandit_boss_junior']
        self.assertEqual([b['boss_no'] for b in bosses], list(rows))
        self.assertEqual({b['status'] for b in bosses}, {bandit_boss.PEACE})
        self.assertEqual(len({(b['space_no'], tuple(b['pos'])) for b in bosses}), len(rows))
        for boss in bosses:
            row = rows[boss['boss_no']]
            self.assertEqual(boss['space_no'], row['shuaxin_scene'])
            points = [TW.get(f'spaces.s{boss["space_no"]}.trap', n)['position']
                      for n in row['shuaxin_changjing_pos']]
            self.assertIn(tuple(boss['pos']), [tuple(p) for p in points])
        self.assertEqual(await self.data(player, 'bandit_boss_get_damage_info', 28122),
                         ('e_get_damage_info', []))

    async def test_juniors_then_senior_with_guild_chests(self):
        first, second = await self.character(), await self.character(number=2)
        alpha, beta = (b'g1', '甲幫'), (b'g2', '乙幫')
        manager = self.world.bandit_boss
        self.assertIsNone(self.hit(first, 28122, 10_000, alpha))
        _, ranks = await self.data(first, 'bandit_boss_get_damage_info', 28122)
        self.assertEqual(ranks, [{'guild_name': '甲幫', 'percent': 20.0, 'damage': 10_000}])
        self.assertEqual(manager.boss_infos()[0]['status'], bandit_boss.FIGHTING)

        kills = [self.hit(first, no, 10 ** 9, alpha) for no in TW.rows['bandit_boss_junior']]
        self.assertEqual([k.boss_no for k in kills], list(TW.rows['bandit_boss_junior']))
        self.assertEqual(kills[0].awards, ((first.session.char.id, 1),))
        self.assertEqual(manager.refresh(), bandit_boss.SENIOR_ALREADY)
        (senior,) = manager.boss_infos()
        self.assertEqual((senior['boss_no'], senior['space_no']), (28125, 28))

        self.assertIsNone(self.hit(first, 28125, 200_000, alpha))
        kill = self.hit(second, 28125, 10 ** 9, beta)
        self.assertEqual(sorted(kill.awards),
                         sorted([(first.session.char.id, 2), (second.session.char.id, 2),
                                 (first.session.char.id, 4), (second.session.char.id, 5)]))
        self.assertEqual(manager.refresh(), bandit_boss.JUNIOR_READY)
        self.assertIsNone(self.hit(first, 28125, 1))

        self.assertEqual(await bandit_boss.settle_kill(self.world, kill), 4)
        self.assertEqual(await bandit_boss.settle_kill(self.world, kill), 4)    # replayed
        self.assertEqual([len(await self.mails(p)) for p in (first, second)], [2, 2])
        self.assertEqual(self.world.errors, [])

    async def test_round_expires_and_reopens_after_the_table_lifetime(self):
        manager = self.world.bandit_boss
        life = TW.get('bandit_boss_config', 1)['max_life_time']
        self.assertEqual(manager.refresh(), bandit_boss.JUNIOR_ALREADY)
        opened = manager.round_id
        self.now += life
        self.assertEqual((manager.refresh(), manager.boss_infos()), (bandit_boss.JUNIOR_READY, []))
        self.now += life - 1
        self.assertEqual(manager.refresh(), bandit_boss.JUNIOR_READY)
        self.now += 1
        self.assertEqual(manager.refresh(), bandit_boss.JUNIOR_ALREADY)
        self.assertNotEqual(manager.round_id, opened)

    async def test_only_positive_damage_on_a_living_boss_counts(self):
        manager, cid = self.world.bandit_boss, b'x' * 12
        for no, who, damage in ((28122, cid, 0), (28122, cid, -5), (28122, cid, 1.5),
                                (28122, 'x', 5), (1, cid, 5), (28125, cid, 5)):
            self.assertIsNone(manager.record_damage(no, who, 'n', damage))
        self.assertEqual({b['status'] for b in manager.boss_infos()}, {bandit_boss.PEACE})


class WorldBossCase(Case):
    async def fighters(self, *damage):
        """Characters that hit the boss during the fight."""
        self.now = at(2, 19, 36)
        players = []
        for number, amount in enumerate(damage, 1):
            player = await self.character(number=number)
            self.world.world_boss.record_hit(player, amount)
            players.append(player)
        return players

    def root(self, player):
        return player.actor.properties.snapshot_root('world_boss', View.OWNER)

    def held(self, player, number):
        bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)
        return sum(item['wrap_count'] for key, item in bag.items()
                   if key != 'capacity' and item['No'] == number)


class Schedule(WorldBossCase):
    async def test_states_follow_the_world_boss_row(self):
        manager = self.world.world_boss
        self.assertEqual((manager.space_no, manager.boss_no), (5, 81052))
        for clock, state in ((at(2, 12), 1), (at(2, 19, 30), 2), (at(2, 19, 35), 3),
                             (at(2, 19, 44), 3), (at(2, 19, 45), 4), (at(2, 19, 50), 5),
                             (at(3, 12), 1)):
            self.now = clock
            self.assertEqual(manager.state(), state, datetime.fromtimestamp(clock, TZ))

    async def test_fetch_syncs_the_root_and_adds_the_boss_only_during_the_fight(self):
        player = await self.character()
        notice = int(at(2, 19, 30))
        self.assertEqual(await self.call(player, 'rpc_world_boss_fetch_boss_info'),
                         [('worldboss_change_state', ({'state': 1, 'delta_time': notice},))])
        self.assertEqual((self.root(player)['state'], self.root(player)['boss_id']), (1, b''))

        self.now = at(2, 19, 36)
        sent = dict(await self.call(player, 'rpc_world_boss_fetch_boss_info'))
        self.assertEqual(set(sent), {'worldboss_change_state', 'worldboss_broadcast_boss_id',
                                     'worldboss_broadcast_boss_pos',
                                     'worldboss_sync_score_and_rank'})
        self.assertEqual(sent['worldboss_broadcast_boss_pos'], (1,))
        self.assertEqual(sent['worldboss_sync_score_and_rank'], (0, [], [], [], 0, 0, 0))
        root = self.root(player)
        self.assertEqual((root['state'], root['boss_pos']), (3, 1))
        self.assertEqual((root['boss_id'],), sent['worldboss_broadcast_boss_id'])

    async def test_hits_rank_the_kill_and_pay_each_dealer_once(self):
        first, second = await self.character(), await self.character(number=2)
        manager = self.world.world_boss
        self.assertFalse(manager.record_hit(first, 100))        # not fighting yet
        self.assertEqual(manager.dealers, {})
        await self.edit(first, lambda state: state.update(guild={'gid': b'g1', 'name': '甲幫'}))
        self.now = at(2, 19, 36)
        total_hp = manager.hp_max
        self.assertEqual(total_hp, 3_282_000_000)
        first_hit = total_hp * 3 // 5
        self.assertFalse(manager.record_hit(first, first_hit))
        self.assertTrue(manager.record_hit(second, total_hp))
        self.assertFalse(manager.record_hit(second, 1))
        self.assertEqual(manager.state(), 4)

        score, personal, team, guilds, guild_score, total, dead = manager.ranks(
            self.world, first.session.char.id)
        self.assertEqual((score, team, guild_score, total, dead), (first_hit, [], first_hit, total_hp, 0))
        self.assertEqual([row['score'] for row in personal], [first_hit, total_hp - first_hit])
        self.assertEqual(personal[0]['pid'], [first.session.char.id])
        self.assertEqual(guilds, [{'ud': {'nickname': '甲幫'}, 'score': first_hit}])

        self.assertEqual(await manager.settle_kill(self.world), 2)
        self.assertEqual(await manager.settle_kill(self.world), 2)
        for player in (first, second):
            self.assertEqual(len(await self.mails(player)), 1)
            self.assertEqual([item for item in player.sent if item[0] == 'worldboss_boss_killed'],
                             [('worldboss_boss_killed', ())])
        self.assertEqual(self.world.errors, [])


class Auction(WorldBossCase):
    async def test_a_dealer_buys_a_lot_once_and_gets_it_by_mail(self):
        dealer, = await self.fighters(world_boss.base_health(TW, 81052))
        outsider = await self.character(number=2)
        manager = self.world.world_boss
        misc = TW.get('world_boss_auction_misc', 1)
        lots = manager.auction_entries()
        self.assertEqual(len(lots), misc['total_item'])
        lot = lots[0]
        row = TW.get('world_boss_auction', lot['serial_id'])
        self.assertEqual((lot['money_type'], lot['price']), tuple(row['starting_price']))
        self.assertEqual((lot['flag'], lot['count']), ('world_boss_', 1))

        async def bid(player, price=lot['price'], count=1, money=lot['money_type']):
            sent = await self.call(player, 'world_boss_auction_bid', lot['id'].encode(),
                                   price, count, money)
            return sent, sent[-1][1][0]

        self.assertEqual((await bid(outsider))[1], world_boss.NO_QUALIFIED)
        self.assertEqual((await bid(dealer, price=1))[1], world_boss.PRICE_CHANGED)
        self.assertEqual((await bid(dealer, count=2))[1], world_boss.EXCEEDED_LIMIT)
        before = self.store(dealer)
        self.assertEqual((await bid(dealer))[1], world_boss.MONEY_NOT_ENOUGH)
        self.assertEqual(self.store(dealer), before)
        self.assertEqual(await self.mails(dealer), [])
        self.assertEqual(len(manager.auction_entries()), misc['total_item'])

        await self.edit(dealer, lambda state: state['base'].update(black_coin=lot['price'] + 7))
        sent, code = await bid(dealer)
        self.assertEqual(code, 0)
        self.assertEqual([name for name, _ in sent],
                         ['rpc_email_receive_email', 'rpc_email_unread_num_changed',
                          'auction_rpc_event'])
        self.assertEqual(sent[-1][1][1],
                         {'event': 1, 'data': {'auction': dict(lot, count=0)}})
        self.assertEqual(self.read(dealer, 'base')['black_coin'], 7)
        self.assertEqual(len(await self.mails(dealer)), 1)
        self.assertEqual((await bid(dealer))[1], world_boss.SOLD_OUT)
        self.assertEqual(len(manager.auction_entries()), misc['total_item'] - 1)

        self.now += misc['end_time']
        self.assertEqual((await bid(dealer))[1], world_boss.AUCTION_END)
        self.assertEqual(manager.auction_entries(), [])
        self.assertEqual(self.world.errors, [])


class Xbb(WorldBossCase):
    async def test_one_gift_per_character_per_day(self):
        player = await self.character()
        for _ in range(2):
            await self.call(player, 'rpc_world_boss_xbb_interact_with_npc')
        self.assertEqual(self.held(player, world_boss.XBB_GIFT), 1)
        self.assertEqual(self.world.gaps, [('world_boss', 'rpc_world_boss_xbb_interact_with_npc',
                                            'already_claimed')])
        self.now = at(3, 12)
        await self.call(player, 'rpc_world_boss_xbb_interact_with_npc')
        self.assertEqual(self.held(player, world_boss.XBB_GIFT), 2)


if __name__ == '__main__':
    unittest.main()
