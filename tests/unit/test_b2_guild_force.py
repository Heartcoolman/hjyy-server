"""TW 63.1.1.79 server-only draft. P4 disposable SQLite and real checkpoint writer."""
import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
import unittest
from time import time
from uuid import uuid4

from hjyy.entities.avatar_members.imp_b2_guild_force import ROUTES
from hjyy.services import b2_guild_force as svc, day_play, guild, item_routing
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage import guild as store
from hjyy.sync import b2_guild_force as fields
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from tests.unit import test_guild_p4c as fixture


class GuildForce(fixture.GuildCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.chat(lambda db: db.executescript(svc.SCHEMA))
        self.world.normal_items = NormalItems.load(self.tw)
        self.offer = self.tw.get('guild_mall_prop', 1101)
        self.leader = await self.player(level=80, gold=fixture.COST + self.offer['price1'][1],
                                        guild_dkp=self.offer['price2'][1])
        self.wire_id = await self.found(self.leader)
        self.gid = self.world.app.codec.parse(self.wire_id)
        self.member = await self.player(level=80)
        await self.admit(self.leader, self.wire_id, self.member)

    async def load(self, char, guid, base):
        state = fixture.defaults(char, guid, fixture.HOST)
        state['base'].update(base)
        schema = fields.extend(replace(fixture.SCHEMA, children={
            **fixture.SCHEMA.children,
            **{k: CATALOG.children[k] for k in ('normal_stuffs_data', 'diamond_stuffs_data',
                                                 'cycled_tasks_data', 'tasks_data')}}))

        def restore(data):
            fixture.sync.initialize(data, self.tw)
            fields.restore(data)
            data.setdefault('cycled_tasks_data', {})

        restore(state)
        return await self.db.load_properties(char.id, guid, schema, fixture.LIVE_VERSION, state,
                                             post_restore=restore)

    def connect(self, char, document, spaceno):
        player = super().connect(char, document, spaceno)
        player.session.is_simulator = True
        player.combat = SimpleNamespace(dead=False, in_battle=False)
        return player

    async def send(self, player, name, /, *args, **kwargs):
        route = ROUTES[name]
        keys = route.match_keywords(len(args), kwargs)
        start = len(player.session.sent)
        await route.handler(player.session, name, [*args, *(kwargs[k] for k in keys)])
        return [(n, args) for n, args in player.session.sent[start:] if n != 'properties']

    async def code(self, player, op, /, *args, **kwargs):
        name = 'rpc_guild_' + op
        responses = await self.send(player, name, *args, **kwargs)
        (method, values), = responses
        self.assertEqual(method, name + '_back')
        self.assertEqual(values[1], method.encode())
        return values[0]

    async def give(self, player, no, count):
        def change(state):
            item_routing.grant_stacks(state, self.tw, [(no, count)], bind=1)
            return b'given'

        async with player.lock:
            receipt = await self.world.change_locked(player, uuid4().hex, change)
            await self.db.delivered(receipt)

    async def funds(self, amount):
        await self.db.chat(store.atomic, store.add_assets, self.gid, amount, 0, 0,
                           self.tw.get('guild_level', 1)['fortune_storage_max'])

    def test_legacy_refresh_and_read_markers_are_independent(self):
        now = int(time())
        event = next(iter(self.tw.rows['forces_all_events']))
        for marker in ({}, {'refreshed': now}, {'read': {event: now}}):
            with self.subTest(keys=tuple(marker)):
                data = {'guild': {}, fields.LOCAL: dict(marker)}
                svc.refresh(data, self.tw, now)
                self.assertEqual(data[fields.LOCAL], {'refreshed': now, 'read': marker.get('read', {})})
                self.assertNotIn(fields.LOCAL, CATALOG.project(data, View.OWNER))
                self.assertNotIn(fields.LOCAL, CATALOG.project(data, View.OBSERVER))

    async def test_concurrent_shop_routes_combined_cost_to_diamonds_and_restores(self):
        player = self.leader
        name = 'rpc_guild_buy_stuff'
        start = len(player.session.sent)
        await asyncio.gather(*(self.send(player, name, num=1, prop_id=1101) for _ in range(2)))
        codes = [args[0] for n, args in player.session.sent[start:] if n == name + '_back']
        self.assertCountEqual(codes, [0, 22])
        self.offline(player)
        restored = await self.relogin(player)
        state = restored.actor.properties.snapshot(View.STORE)
        self.assertEqual((state['base']['gold'], state['base']['guild_dkp']), (0, 0))
        self.assertEqual([(v['No'], v['wrap_count']) for _, v in item_entries(
            state['diamond_stuffs_data'])], [(self.offer['prop_id'], 1)])
        self.assertFalse(list(item_entries(state['normal_stuffs_data'])))
        self.assertEqual(state['guild']['item_times'], {1101: 1})
        self.assertNotIn('guild', restored.actor.properties.snapshot(View.OBSERVER))
        self.assertNotIn('forces', restored.actor.properties.snapshot(View.OBSERVER))
        self.assertNotIn(fields.LOCAL, restored.actor.properties.snapshot(View.OWNER))
        self.assertEqual((await self.db.chat(svc._load, self.gid))['sold'], {1101: 1})

    async def test_sold_out_and_second_currency_failure_rollback_every_root(self):
        data = {}
        svc.reserve(self.tw, data, int(time()), 1101, self.offer['prop_num'])
        await self.db.chat(store.atomic, svc._save, self.gid, data)
        before = self.leader.actor.properties.snapshot(View.STORE)
        self.assertEqual(await self.code(self.leader, 'buy_stuff', prop_id=1101, num=1), svc.NO_STOCK)
        self.assertEqual(before, self.leader.actor.properties.snapshot(View.STORE))
        poor = await self.player(level=80, gold=self.offer['price1'][1])
        await self.admit(self.leader, self.wire_id, poor)
        self.assertEqual(await self.code(poor, 'buy_stuff', prop_id=1101, num=1), svc.NO_DKP)
        self.assertEqual(self.base(poor)['gold'], self.offer['price1'][1])
        for count in (True, 0, -1, self.offer['max_buy_per'] + 1):
            self.assertEqual(await self.code(self.leader, 'buy_stuff', prop_id=1101, num=count),
                             guild.NUM_INVALID)

    async def test_auto_join_demote_and_revoke_old_leader_rights(self):
        self.assertEqual(await self.code(self.member, 'set_applicant_auto_accept', True),
                         guild.PERMISSION_DENIED)
        self.assertEqual(await self.code(self.leader, 'set_applicant_auto_accept', True), 0)
        applicant = await self.player(level=80)
        self.assertEqual(await self.code(applicant, 'random_join_all'), 0)
        self.assertEqual(self.root(applicant)['gid'], self.wire_id)
        self.assertEqual(await self.code(self.leader, 'demise', self.wire(self.member)), 0)
        self.assertEqual(self.root(self.member)['gid_title'], guild.LEADER)
        self.assertEqual(await self.code(self.leader, 'change_bonus_rate', 0), 162006)

    async def test_guild_mail_permission_daily_fee_and_cooldown(self):
        async def send(player):
            (_, (result,)), = await self.send(player, 'guild_send_email', '帮派', '明日集合')
            return result['errcode']
        self.assertEqual(await send(self.member), 116380)
        self.assertEqual(await send(self.leader), 0)
        self.assertEqual(await send(self.leader), 116384)
        self.assertEqual(await self.query('SELECT COUNT(*) FROM character_emails WHERE etype=2'), [(2,)])
        self.assertEqual(self.leader.actor.properties.snapshot_root('forces', View.STORE)
                         ['guild_email_send_num'], {guild.LEADER: 1})
        limit = self.tw.get('guild_op_permission', guild.LEADER)['guild_mail_free_time']
        self.assertEqual(svc._mail_cost(self.tw, guild.LEADER, limit),
                         self.tw.get('guild_base', 1)['guild_mail_cost'][0][1:])

    async def test_follower_cost_lock_stock_and_no_duplicated_feed(self):
        row = self.tw.get('guild_force_follower_info', 2)
        await self.funds(row['hire_fee'] + row['uplevel_cost'][0])
        self.assertEqual(await self.code(self.member, 'hire_guest', 2), guild.PERMISSION_DENIED)
        self.assertEqual(await self.code(self.leader, 'hire_guest', 2), 0)
        self.assertEqual(await self.code(self.leader, 'hire_guest', 2), 109400)
        self.assertEqual(await self.code(self.leader, 'upgrade_guest', 2), 0)
        self.assertEqual(await self.code(self.leader, 'degrade_guest', 2), 209085)
        data = await self.db.chat(svc._load, self.gid)
        self.assertEqual(svc.stock(self.tw, data, fixture.NOW)[1005], row['prop_id'][1][0][1])
        self.assertEqual((await self.db.chat(store.assets, self.gid))[0], 0)
        no = next(iter(self.tw.rows['guild_force_follower_stuff_exp']))
        await self.give(self.member, no, 1)
        key, _ = next(iter(item_entries(self.member.actor.properties.snapshot_root(
            'normal_stuffs_data', View.STORE))))
        pack = {key: {'No': no, 'count': 1}}
        self.assertEqual(await self.code(self.member, 'hand_force_exp_stuff', pack), 0)
        self.assertEqual(await self.code(self.member, 'hand_force_exp_stuff', pack), 109118)
        self.assertEqual((await self.db.chat(svc._load, self.gid))['force_exp'],
                         self.tw.get('guild_force_follower_stuff_exp', no)['menke_exp'])

    async def test_donation_and_funded_bonus_is_held_once(self):
        conf = self.tw.get('guild_donate_info', 1)
        level = self.tw.get('guild_level', 1)
        self.assertEqual(await self.code(self.leader, 'daily_donate', 1), 0)
        self.assertEqual(self.root(self.leader)['donate_num'], {1: 1})
        await self.funds(level['fenhong_min'])
        with self.assertRaises(guild.GuildError):
            await self.db.chat(store.atomic, svc._update, self.tw, self.world.app.codec,
                               self.member.session.char.id, 'change_bonus_rate', (0,), fixture.NOW)
        self.assertEqual(await self.query('SELECT COUNT(*) FROM b2_guild_payouts'), [(0,)])
        (period,), = await self.query('SELECT period FROM b2_guild_earnings')
        for _ in range(2):
            await self.db.chat(store.atomic, svc.settle_bonus, self.tw, self.gid, level, {}, period)
        amount = min(level['fenhong_max_value'][0], int(
            (level['fenhong_min'] + dict(conf['donate_rewards'])[9]) * level['fenhong_percent']))
        self.assertEqual(await self.query('SELECT amount FROM b2_guild_payouts'), [(amount,)])
        before = self.base(self.leader)['gold']
        async with self.leader.lock:
            for _ in range(2):
                await svc.recover_locked(self.world, self.leader)
        self.assertEqual(self.base(self.leader)['gold'], before + amount)

    async def test_real_task_links_and_cannot_complete_without_kill(self):
        for event, row in self.tw.rows['force_richang_task'].items():
            force, = row['forces']
            task, _ = svc._cycle(self.tw, row['task'])
            self.assertIn(event, svc.force_tasks(self.tw, force))
            self.assertIn(force, dict(self.tw.get('rewards', task['reward_table_no'])['forces_value']))
        player = self.leader
        rpc = 'request_fetch_force_task'
        self.assertEqual(await self.send(player, rpc, 4, 1), [('rpc_request_fetch_force_task_back', [True, 0])])
        self.assertEqual((await self.send(player, rpc, 4, 1))[0][1], [False, 116040])
        state = player.actor.properties.snapshot(View.STORE)
        self.assertEqual(state['tasks_data']['93']['No'], 22138)
        with self.assertRaises(guild.GuildError):
            svc.finish_cycle(state, self.tw, '93', player.actor.body, int(time()))
        row = self.tw.get('tasks', 22138)
        state['tasks_data']['93']['kill_special_monsters_num'] = dict(zip(
            row['kill_special_monsters_no'], row['kill_special_monsters_num']))
        svc.finish_cycle(state, self.tw, '93', player.actor.body, int(time()))
        self.assertEqual(state['forces']['forces_score'][4],
                         self.tw.get('rewards', row['reward_table_no'])['forces_value'][0][1])

    async def test_only_a_settled_local_battle_credits_a_member_once(self):
        rival = await self.player(level=80, gold=fixture.COST)
        enemy = self.world.app.codec.parse(await self.found(rival, name='兰亭', force_id=5))
        pid = self.leader.session.char.id
        start = int(time())
        tier = self.tw.get('guild_battle2_treasure', 1)
        rules = self.tw.get('guild_battle2_base', 1)

        def create(db):
            war = db.execute("""INSERT INTO guild_conflicts
                (kind,host,guest,scene,starts,ends,cost,item,host_score)
                VALUES('force',?,?,?,?,?,0,0,?)""",
                (self.gid, enemy, svc.gaps.BATTLE2_SCENE, start,
                 start + rules['last_time'] * 60, tier['score'])).lastrowid
            db.execute('INSERT INTO guild_conflict_members(war,pid,gid) VALUES(?,?,?)',
                       (war, pid, self.gid))
            return war

        war = await self.db.chat(store.atomic, create)
        self.assertEqual(await self.db.chat(svc._pending, self.tw, pid), ([], []))
        await self.db.chat(store.atomic, svc.wars.close_due, start + rules['last_time'] * 60)
        reward = self.tw.get('guild_week_report_reward', 1)['text'][0][2]
        self.assertEqual(await self.db.chat(svc._pending, self.tw, pid), ([], [(war, reward)]))
        self.assertEqual(await self.db.chat(svc._pending, self.tw, self.member.session.char.id),
                         ([], []))
        async with self.leader.lock:
            for _ in range(2):
                await svc.recover_locked(self.world, self.leader)
        self.assertEqual(await self.query('SELECT war,pid,reward FROM b2_battle_reward'),
                         [(war, pid, reward)])
        expected = self.tw.get('rewards', reward)['fixed_stuff'][0][0]
        saved = self.leader.actor.properties.snapshot(View.STORE)
        self.assertEqual([(r['No'], r['wrap_count']) for _, r in item_entries(
            saved[item_routing.destination(self.tw, expected)])], [(expected, 1)])
        treasure, letter = svc.battle_vault(self.tw, tier['score'], True, 1, 1)
        cfg = self.tw.get('guild_battle2_rewards', 1)
        self.assertEqual(treasure[cfg['treasure_1']], tier['treasure_1_num'])
        self.assertEqual(letter, self.tw.get('guild_battle2_secret_treasure', 1)['treasure_1_mail'])

    async def test_schedules_and_battle_only_reads(self):
        stamp = int(datetime(2026, 12, 26, tzinfo=day_play.TZ).timestamp())
        times = svc._window(self.tw, stamp)
        self.assertEqual(datetime.fromtimestamp(times['start_time'], day_play.TZ).weekday(), 0)
        self.assertEqual(len(ROUTES), 78)
        self.assertEqual((await self.send(self.leader, 'get_all_cur_event'))[0][1], [{}])
        self.assertEqual((await self.send(self.leader, 'force_set_manifesto', '宣言'))[0][1][0], 116292)
        self.assertEqual((await self.send(self.member, 'navigate_guild_force_battle_to_pos'))[0][1],
                         [svc.wars.FORCE_TIME, []])
        self.assertEqual((await self.send(self.member, 'rpc_guild_get_force_battle2_player_list'))
                         [0][1][0]['event'], b'guild_battle_get_player_list')
        self.assertEqual(svc.relations(self.tw, 4)[5], svc.relations(self.tw, 5)[4])
        side = svc.battle_objects(self.tw, svc.gaps.BATTLE2_SCENE, 0, 'l', 5)
        self.assertEqual(len(side['points']), 6)
        self.assertEqual(len(side['offers']), 7)
        self.assertEqual(len(side['cooks']), 1)
        self.assertFalse(side['bosses'])
        self.assertIn(1, svc.battle_objects(self.tw, svc.gaps.BATTLE2_SCENE, 1200, 'l')['bosses'])


if __name__ == '__main__':
    unittest.main()
