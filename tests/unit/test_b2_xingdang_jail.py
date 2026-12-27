"""TW 63.1.1.79, disposable SQLite checkpoints. No live player or phone."""
import asyncio
import unittest
from unittest import mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b2_xingdang_jail as imp
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import b1_bag_daily, b2_xingdang_jail as rules, equipment, item_routing, mounts, qinggong, trade
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b2_xingdang_jail as fields, p7_xingdang, teams, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from tests.unit import test_trade_auction_p6b as support


SCHEMA = fields.extend(CATALOG)


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.now = support.MORNING
        self.cfg = self.tw.get('jail_data', 1)
        self.s = dict(base=dict(level=43, school=3, body_type=0, gold=0), attr={'HP': 1}, combat={})
        fields.restore(self.s)
        rules.login(self.s, self.tw, self.now)

    def test_registered_signatures_and_privacy(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(imp.ROUTES), 40)
        for name, method in imp.ROUTES.items():
            self.assertEqual(method.requires, 'catalog')
            self.assertEqual(method.signatures, set(catalog.get(name).sampled_arities))
            reply = imp.reply(name, 0, [] if name == 'rpc_get_finished_offline_work' else {})
            if reply:
                self.assertIn('S2C', catalog.get(reply[0]).directions, name)
        with mock.patch.dict(tw_permissions._GROUPS, fields.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)
        self.assertFalse(set(fields.ROOTS) & SCHEMA.project(self.s, View.OBSERVER).keys())
        self.assertNotIn(fields.LOCAL, SCHEMA.project(self.s, View.OWNER))
        self.assertNotIn('last_refresh_ts', SCHEMA.project(self.s, View.OWNER)['offline_work'])

    def test_crime_boundaries_and_arrest_protection(self):
        for index in (1, 2, 3):
            bound = self.cfg[f'crime_{index}']
            self.assertEqual(rules.crime_level(self.tw, bound), index)
            self.assertEqual(rules.crime_level(self.tw, bound + 1), index + 1)
        with self.assertRaises(rules.Refused):
            rules.prison(self.s, self.tw, self.now, 'jail_caught_into_prison')
        level = rules.record_kill(self.s, self.tw, self.now, safe_area=True, victim='player')
        rules.prison(self.s, self.tw, self.now, 'jail_caught_into_prison')
        j = self.s['jail']
        self.assertEqual(j['non_rescue_time'], self.cfg['non_rescue_time'][level - 1] * 60)
        with self.assertRaises(rules.Refused) as err:
            rules.prison(self.s, self.tw, self.now, 'jail_buy_out')
        self.assertEqual(err.exception.code, self.cfg['non_rescue_text1'])
        self.assertEqual(j['evil'], self.cfg['in_kill_player'])
        rules.login(self.s, self.tw, self.now + self.tw.get('jail_red_kill_base', 1)['count_day'] * rules.DAY)
        self.assertFalse(j['is_in_jail'])
        self.assertFalse(j['pvp_kill_peroid'])

    def test_cheat_guard_failure_and_cooldown(self):
        rules._sentence(self.s, self.now, self.cfg['time'] * 60, 0)
        def attempt(clock, roll):
            return rules.prison(self.s, self.tw, clock, 'jail_cheat_guard', roll=lambda: roll)
        self.assertEqual(attempt(self.now, self.cfg['cheat_rate']), 30129)
        with self.assertRaises(rules.Refused) as err:
            attempt(self.now, 0)
        self.assertEqual(err.exception.code, 108009)
        self.assertEqual(attempt(self.now + self.cfg['cheat_fail_cd'] * 60, 0), 30128)
        self.assertEqual(self.s['jail']['jail_exist_time'],
                         (self.cfg['time'] + self.cfg['cheat_fail_time'] - self.cfg['cheat_suc_time']) * 60)

    def test_rescue_requires_team_and_authoritative_key(self):
        tw = self.tw
        self.s['team'] = {}
        owner, target = new_id(), new_id()
        prisoners = {target: (dict(nickname='俠客'), 0)}
        def act(name, args):
            return rules.rescue(self.s, tw, self.now, name, args, owner=owner, prisoners=prisoners)
        with self.assertRaises(rules.Refused):
            act('jieyu_start_jieyu', [target])
        row = tw.get('jieyu_data', 1)
        minimum = tw.get('scene_info', row['scene'])['team_min_num']
        self.s['team'] = dict(team_id=new_id(), leader_id=owner,
                              members=[owner] + [new_id() for _ in range(minimum-1)])
        self.s['base']['gold'] = row['real_money']
        with self.assertRaises(rules.Refused) as err:
            act('jieyu_start_jieyu', [target])
        self.assertEqual(err.exception.code, 29)
        self.assertEqual(self.s['base']['gold'], row['real_money'])
        self.assertFalse(self.s['jieyu']['in_jieyu'])
        self.assertNotIn('rescue_phase', self.s[fields.LOCAL])
        # A pre-existing instance still requires an authoritative boss/key state.
        self.s['jieyu'].update(in_jieyu=True, is_guard=False)
        self.s[fields.LOCAL].update(rescue_phase=0, rescue_ts=self.now, rescue_pid=target)
        key = row['key_random'][0]
        with self.assertRaises(rules.Refused):
            act('jieyu_start_collect', [key])
        self.s[fields.LOCAL].update(rescue_phase=2, rescue_key=key)
        # A trap serial never substitutes for the live CollectedEntity wire id.
        with self.assertRaises(rules.Refused):
            act('jieyu_start_collect', [key])
        self.assertFalse(self.s['jieyu']['jieyu_has_key'])
        act('jieyu_leave', [])
        self.assertFalse(self.s['jieyu']['in_jieyu'])

    def test_normal_market_uses_only_table_prices_and_rejects_invalid_credits(self):
        tw = self.tw
        cfg = tw.get('xingshang_config', 1)
        skill = tw.get('identity_craft_skill_data', 30101)
        self.s['identity'].update(identity=skill['job_id'], craft_skill_level={skill['skill_no']: 1})
        self.s['guild'] = dict(gid=new_id())
        npc, no = next(tuple(map(int, key.split('_'))) for key, row in
                       tw.rows['paoshang_price_base'].items() if row.get('buy_exp'))
        scene = tw.get('xingshang_npc_space', npc)['space_no']
        def run(name, *args):
            return rules.market(self.s, tw, self.now, name, args, scene)
        data = run('xingshang_get_npc_inventory', npc, 0)
        price = tw.get('paoshang_price_base', f'{npc}_{no}')['buy_exp']
        self.assertEqual(data['buy_price'][no], price)
        run('paoshang_guild_money_exchange')
        tid = self.s[fields.LOCAL]['market_task']
        self.assertEqual(self.s['tasks_data'][tid]['No'], cfg['link_paoshang_task'])
        self.assertEqual(self.s['base']['baochao'], cfg['guild_money_exchange_quota'])
        with self.assertRaises(rules.Refused):
            run('paoshang_guild_money_exchange')
        with self.assertRaises(rules.Refused):
            run('xingshang_buy_goods', npc, no, 1, price + 1, 0, 0)
        run('xingshang_buy_goods', npc, no, 1, price, 0, 0)
        self.assertEqual(self.s['base']['baochao'], cfg['guild_money_exchange_quota'] - price)
        with self.assertRaises(rules.Refused) as err:
            run('xingshang_sell_goods', npc, {'1' * 5000: 1}, price, 0, 0)
        self.assertEqual(err.exception.code, 10)
        self.assertEqual(self.s['paoshang']['basic_goods_inventory'], {no: 1})

    def test_collection_window_and_life_nodes(self):
        cfg = self.tw.get('collect_accelerate_conf', 1)
        row = next(iter(self.tw.rows['collection_tools'].values()))
        window = rules.collect_window(self.tw, cfg['task_no'][0], row['id'], row['level'])
        self.assertEqual(window['stuff_no'], row['stuff_no'])
        self.assertEqual(window['window'], cfg['result_speedup'])
        self.assertTrue(cfg['cd_speedup'][0] <= window['delay'] <= cfg['cd_speedup'][1])
        for job in self.tw.rows['identity_choose']:
            self.assertTrue(rules.profession_nodes(self.tw, job, 1))


class Transactions(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(support.TradeCase.setUpClass.__func__)
    asyncSetUp = support.TradeCase.asyncSetUp
    tearDown = support.TradeCase.tearDown
    player = support.TradeCase.player
    edit = support.TradeCase.edit
    give = support.TradeCase.give
    state = support.TradeCase.state
    base = support.TradeCase.base

    def connect(self, char, doc):
        p = support.TradeCase.connect(self, char, doc)
        p.actor.body.spaceno = char.spaceno
        p.actor.body.position = self.tw.get('jail_data', 1)['location']
        p.space_id = None
        return p

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base)

        def restore(s):
            self.normal_items.initialize(s)
            equipment.initialize(s, self.tw)
            support.sync.initialize(s, self.tw)
            qinggong.initialize(s, self.tw, self.now)
            mounts.initialize(s, self.tw, char.spaceno, self.now)
            s.setdefault('combat', {})
            s.setdefault('identity', {'new_identity': 0})
            p7_xingdang.initialize(s, self.tw)
            b1_bag_daily.refresh(s, self.tw, self.now)
            fields.restore(s)
            rules.login(s, self.tw, self.now)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data, post_restore=restore)

    async def call(self, player, name, *args):
        offset = len(player.session.sent)
        await imp.handle(player.session, name, decode_args(encode_args(args))[0])
        replies = [(k, v) for k, v in player.session.sent[offset:] if k != 'properties']
        return replies[-1] if replies else None

    async def test_rescue_start_fails_with_intact_party_balances(self):
        rescue = self.tw.get('jieyu_data', 1)
        self.assertEqual(rescue['real_money'], 10000)
        size = self.tw.get('scene_info', rescue['scene'])['team_min_num']
        team = [await self.player(level=43, gold=rescue['real_money']) for _ in range(size)]
        leader = team[0]
        target = await self.player(level=43)
        wire = self.world.app.codec.wire
        ids = [wire(p.session.char.id) for p in team]
        await self.edit(leader, lambda s: s.setdefault('team', teams.empty()).update(
            team_id=wire(new_id()), leader_id=ids[0], members=ids))
        await self.edit(target, lambda s: rules._sentence(
            s, self.now, self.tw.get('jail_data', 1)['time'] * 60, 0))
        before = [self.state(p) for p in (*team, target)]
        for _ in range(2):
            method, args = await self.call(leader, 'jieyu_start_jieyu', wire(target.session.char.id))
            self.assertEqual((method, args), ('rpc_jieyu_event', [dict(event=2, errcode=29, data={})]))
            self.assertEqual([self.state(p) for p in (*team, target)], before)
        for p in team:
            again = await support.TradeCase.relogin(self, p)
            self.assertEqual(self.base(again)['gold'], rescue['real_money'])
            self.assertFalse(self.state(again)['jieyu']['in_jieyu'])

    async def test_bail_exact_minute_and_restart(self):
        c = self.tw.get('jail_data', 1)
        fee = 2*c['buy_out_money']
        p = await self.player(level=43, gold=fee - 1)
        await self.edit(p, lambda s: s['jail'].update(
            is_in_jail=True, evil=c['crime_1'], jail_start_time=self.now, jail_exist_time=61))
        saved = self.state(p)
        resp = await self.call(p, 'jail_buy_out')
        self.assertEqual(resp[1][0]['error_code'], 30127)
        self.assertEqual(self.state(p), saved)
        await self.edit(p, lambda s: s['base'].update(gold=fee))
        await asyncio.gather(self.call(p, 'jail_buy_out'), self.call(p, 'jail_buy_out'))
        again = await support.TradeCase.relogin(self, p)
        self.assertEqual(self.base(again)['gold'], 0)
        self.assertEqual(self.state(again)['jail']['evil'], 0)
        self.assertFalse(self.state(again)['jail']['is_in_jail'])

    async def test_special_release_requires_real_pardon(self):
        p = await self.player(level=43)
        cfg = self.tw.get('jail_data', 1)
        await self.edit(p, lambda s: rules._sentence(s, self.now, cfg['time']*60, 0))
        saved = self.state(p)
        self.assertEqual((await self.call(p, 'jail_special_release'))[1][0]['error_code'], 30130)
        self.assertEqual(saved, self.state(p))
        key = await self.give(p, cfg['free_no'])
        with mock.patch.object(item_routing, 'consume_material', wraps=item_routing.consume_material) as take:
            await self.call(p, 'jail_special_release')
        self.assertEqual(take.call_count, 1)
        self.assertNotIn(key, self.state(p)['normal_stuffs_data'])

    async def test_job_needs_logout_and_earned_pack_only_once(self):
        p = await self.player(level=43)
        self.assertEqual((await self.call(p, 'rpc_receive_offline_work', 5, 1))[1][0], 0)
        self.assertEqual((await self.call(p, 'rpc_receive_offline_work', 5, 1))[1][0], 120082)
        self.now += rules.DAY
        await self.call(p, 'offline_work_refresh')
        self.assertFalse(self.state(p)['offline_work']['reward_to_be_received_map'])
        await self.edit(p, rules.logout_change(p, self.now))
        self.now += rules.DAY
        again = await support.TradeCase.relogin(self, p)
        await self.call(again, 'offline_work_refresh')
        self.assertEqual(self.state(again)['offline_work']['reward_to_be_received_map'], {5: rules.WORK_REWARD})
        await self.edit(again, lambda s: b1_bag_daily.recover(self.world, s, [5]))
        if fields.LOCAL in CATALOG.children:
            bag = self.state(again)[fields.BAG]
            self.assertTrue(any(type(x) is dict for x in bag.values()))
        with self.assertRaises(trade.Refused):
            await self.edit(again, lambda s: b1_bag_daily.recover(self.world, s, [5]))
        await self.call(again, 'offline_work_refresh')
        self.assertFalse(self.state(again)['offline_work']['work_mode_saving'][5]['has_reward'])

    async def begging(self):
        p = await self.player(level=43, gold=0)
        key = await self.give(p, rules.BOWL)
        await self.edit(p, lambda s: s['normal_stuffs_data'][key].update(stuff_add_ts=self.now))
        name, args = await self.call(p, 'rpc_online_work_use_stuff', key)
        self.assertEqual((name, args[0]), ('rpc_online_work_enter_beg', 0))
        return p, args[1]['interactive_com_bowl_id']

    async def test_giving_once_atomic_credit_and_self_refusal(self):
        worker, bowl = await self.begging()
        amount = self.tw.get('online_begging_config', 1)['shishe_coin']
        sender = await self.player(level=43, gold=2*amount)
        for _ in range(2):
            await self.call(sender, 'rpc_online_work_shishe', bowl, amount, '')
        self.assertEqual(self.base(worker)['gold'], amount)
        self.assertEqual(self.base(sender)['gold'], amount)
        await self.call(worker, 'rpc_online_work_shishe', bowl, amount, '')
        self.assertEqual(self.base(worker)['gold'], amount)
        self.assertFalse(self.state(sender)['online_work']['is_in_begging'])
        await self.call(worker, 'rpc_online_work_leave_beg')
        self.assertFalse(self.state(worker)['online_work']['is_in_begging'])

    async def test_kidnap_acceptance_and_frozen_home(self):
        worker, bowl = await self.begging()
        p = await self.player(level=43)
        self.assertEqual((await self.call(p, 'rpc_online_work_kidnap', bowl, 3))[1][0], 122220)
        self.assertEqual((await self.call(p, 'rpc_online_work_kidnap', bowl, 2))[1][0], 0)
        await self.call(worker, 'rpc_online_work_kidnap_choice', 1)
        self.assertEqual(self.state(worker)['jail']['jail_exist_time'],
                         self.tw.get('online_begging_kidnap_event', 2)['jail_time'])
        self.assertEqual(self.state(worker)['jail']['evil'], 0)
        self.assertTrue(self.state(worker)['jail']['is_in_jail'])
        self.now += self.tw.get('online_begging_kidnap_event', 2)['jail_time']
        await self.call(worker, 'jail_release_from_offlinework')
        self.assertFalse(self.state(worker)['jail']['is_in_jail'])

    async def test_identity_fee_coefficients_and_reset(self):
        fee = self.tw.get('identity_clear', 1)
        price = self.tw.get('identity_attr_base', 1)
        p = await self.player(level=43, gold=fee['change_money_count']+price['fee'])
        await self.edit(p, lambda s: s['base'].update(yueli=price['yueli_fee']))
        await self.call(p, 'identity_confirm_identity', 3)
        await self.call(p, 'identity_upgrade', 'attr_atk', 1)
        self.assertEqual(rules.legacy_stats(self.state(p), self.tw),
                         {'ATK_SF': self.tw.get('identity_attr_atk_sf', 1)['ACC']})
        await self.call(p, 'identity_clear_identity', 1)
        self.assertEqual(self.base(p)['gold'], 0)
        self.assertEqual(self.state(p)['identity']['identity'], 0)
