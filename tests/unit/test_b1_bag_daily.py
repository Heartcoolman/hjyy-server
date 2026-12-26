"""TW 63.1.1.79 B1, private databases. No live sockets or player saves."""
import asyncio
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest import mock

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b1_bag_daily as imp
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b1_bag_daily as svc, day_play, equipment, mounts, qinggong, trade
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b1_bag_daily as fields, p10_shenbing, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from tests.unit import test_trade_auction_p6b as support
from tests.unit.test_p9b_zongpai_cap129 import face_args

SCHEMA = fields.extend(CATALOG)
SQL = (ROOT / 'migrations/019_b1_bag_daily.sql').read_text()
NOW = support.MORNING


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.world = SimpleNamespace(tw=cls.tw)

    def setUp(self):
        self.s = dict(base=dict(level=89, school=3, body_type=0, gold=200000, diamond=0,
                                free_diamond=0, silver=0, festival_coins={}))
        self.bag = svc.NormalItems.load(self.tw)
        self.bag.initialize(self.s)
        svc.refresh(self.s, self.tw, NOW, login=True)

    def test_registry_all_56_real_signatures_and_permissions(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(imp.ROUTES), 56)
        for name, method in imp.ROUTES.items():
            row = catalog.get(calculate_rpc_index(name))
            self.assertEqual(method.requires, 'catalog')
            self.assertIn('C2S', row.directions)
            self.assertEqual(method.signatures, set(row.sampled_arities), name)
        self.assertEqual(imp.ROUTES['wanfa_do_event'].keywords, ('mid', 'event', 'data'))
        with mock.patch.dict(tw_permissions._GROUPS, fields.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)

    def test_recycle_switch_is_not_a_stack_or_observer_data(self):
        svc.set_recycle(self.s, self.tw, '2_2_5', True)
        owner = SCHEMA.project(self.s, View.OWNER)
        self.assertEqual(owner[svc.NORMAL_BAG]['auto_recycle_stuffs'], {'2_2_5': 1})
        self.assertNotIn('auto_recycle_stuffs', SCHEMA.project(self.s, View.STORE)[svc.NORMAL_BAG])
        self.assertTrue(fields.ROOTS.keys().isdisjoint(SCHEMA.project(self.s, View.OBSERVER)))
        self.bag.validate(self.s)

    def test_recycle_only_new_approved_units(self):
        self.bag.grant(self.s, 304001, 2, bind=1)
        before = deepcopy(self.s[svc.NORMAL_BAG])
        svc.set_recycle(self.s, self.tw, '2_2_5', True)
        self.bag.grant(self.s, 304001, 1, bind=1)
        self.bag.grant(self.s, 304001, 1)
        self.bag.grant(self.s, 301205, 1)
        svc.apply_recycle(self.s, self.tw, before)
        self.assertEqual(self.s['base']['gold'], 201000)
        self.assertEqual(svc._totals(self.s[svc.NORMAL_BAG]), {(304001, True): 2, (304001, False): 1, (301205, False): 1})
        svc.apply_recycle(self.s, self.tw, deepcopy(self.s[svc.NORMAL_BAG]))
        self.assertEqual(self.s['base']['gold'], 201000)

    def test_recycle_does_not_relabel_locked_or_unmet_conditions(self):
        self.bag.grant(self.s, 301205, 1)
        svc.set_recycle(self.s, self.tw, '1_1_1', True)
        svc.apply_recycle(self.s, self.tw, {})
        self.assertEqual(svc._totals(self.s[svc.NORMAL_BAG])[301205, False], 1)
        with self.assertRaises(svc.Refused):
            svc.set_recycle(self.s, self.tw, '2_2_5', 2)

    def test_stall_quotes_bounds_and_scene(self):
        row = self.tw.get('stall_items', 3158000)
        self.assertEqual(svc.stall_quote(self.tw, 3158000, scene=21)['price'], 340)
        for price in (row['price_lower_limit'] - 1, row['price_upper_limit'] + 1):
            with self.assertRaises(svc.Refused):
                svc.stall_quote(self.tw, 3158000, price)
        with self.assertRaises(svc.Refused):
            svc.stall_quote(self.tw, 3158000, scene=7)
        with self.assertRaises(svc.Refused):
            svc.stall_quote(self.tw, 3158000, count=row['buy_once_limit'] + 1)

    def test_body_uses_school_and_pill_and_checks_packed_shape(self):
        args = face_args(3, 2)[1:] + (376001,)
        self.bag.grant(self.s, 376001, 1)
        before = deepcopy(self.s)
        with self.assertRaises(ValueError):
            svc.change_body(self.s, self.tw, (*args[:-2], args[-2] + 1, args[-1]))
        self.assertEqual(self.s, before)
        svc.change_body(self.s, self.tw, args)
        self.assertEqual((self.s['base']['school'], self.s['base']['body_type']), (3, 2))
        self.assertFalse(svc._totals(self.s[svc.NORMAL_BAG]))
        with self.assertRaises(svc.Refused):
            svc.change_body(self.s, self.tw, args)

    def test_resident_login_gap_does_not_repeat(self):
        self.s[svc.ONLINE] = dict(ts_last_cal=NOW)
        cfg = self.tw.get('resident_afk_conf', 1)
        moment = NOW + cfg['tag_id'][0][1] * 86400
        svc.refresh(self.s, self.tw, moment, login=True)
        before = deepcopy(self.s)
        svc.refresh(self.s, self.tw, moment + 1, login=True)
        self.assertEqual(self.s, before)
        self.assertEqual(self.s[svc.LOCAL]['resident_days'], 1)
        svc.afk_reward(self.world, self.s, 'afk_task_finish_rec_tasks_reward', 1)
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, 'afk_task_finish_rec_tasks_reward', 1)
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, 'afk_task_finish_rec_tasks_reward', 5)

    def test_resident_tokens_authoritative_and_reward_once(self):
        self.s[svc.ONLINE] = dict(ts_last_cal=NOW)
        svc.refresh(self.s, self.tw, NOW + 8 * 86400, login=True)
        name = 'afk_task_finish_resident_token'
        cfg = self.tw.get('resident_afk_conf', 1)
        threshold, _ = cfg['rwd_token'][0]
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, name, threshold)
        self.s['base']['festival_coins'][cfg['token']] = threshold
        svc.afk_reward(self.world, self.s, name, threshold)
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, name, threshold)

    def test_old_afk_switch_and_stage_limit(self):
        self.s[svc.ONLINE] = dict(ts_last_cal=NOW)
        self.s[svc.SCHOOL_PLAY] = dict(gongxun=0)
        svc.refresh(self.s, self.tw, NOW + 8 * 86400, login=True)
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, 'afk_receive_day_reward', 1)
        svc.afk_reward(self.world, self.s, 'afk_receive_reward', 1)
        self.assertEqual(self.s[svc.SCHOOL_PLAY]['gongxun'], 210)
        with self.assertRaises(svc.Refused):
            svc.afk_reward(self.world, self.s, 'afk_receive_reward', 1)

    def test_weekly_money_cap_needs_earned_counter(self):
        self.s['base']['festival_coins'][1027] = 600
        with self.assertRaises(svc.Refused):
            svc.weekly(self.world, self.s, 1)
        self.s['money_limit_data'] = {'bag': {1027: 600}}
        svc.weekly(self.world, self.s, 1)
        with self.assertRaises(svc.Refused):
            svc.weekly(self.world, self.s, 1)
        svc.refresh(self.s, self.tw, NOW + 7 * 86400)
        self.assertNotIn(1027, self.s['money_limit_data']['bag'])
        with self.assertRaises(svc.Refused):
            svc.weekly(self.world, self.s, 1)

    def test_pve_server_progress_and_box_only_once(self):
        self.s['pvp_level'] = dict(pve_level=1, pve_score=200, pve_tasks={1: 0})
        svc.pve_progress(self.world, self.s, 1, 1, take_box=3068)
        self.assertEqual(self.s['pvp_level']['pve_score'], 245)
        with self.assertRaises(svc.Refused):
            svc.pve_progress(self.world, self.s, 1, 1, take_box=3068)
        self.assertEqual(self.s['pvp_level']['pve_score'], 245)

    def test_keju_no_forged_question_or_free_pass(self):
        stamp = int(datetime(2027, 1, 16, 10, tzinfo=day_play.TZ).timestamp())
        for name, args in (('rpc_keju_renshi_answer_quest', ['', 1]),
                           ('rpc_keju_renshi_fetch_stuff', []), ('rpc_keju_dishi_try_to_start', [])):
            with self.assertRaises(svc.Refused):
                svc.exam(self.s, self.tw, name, args, stamp, 7)
        self.assertFalse(self.s[fields.REN]['has_fetch_stuff'])
        self.assertFalse(self.s[fields.DI]['start_ts'])

    def test_keju_navi_delay_pause_abandon(self):
        stamp = int(datetime(2027, 1, 16, 10, tzinfo=day_play.TZ).timestamp())
        self.s[fields.DI].update(start_ts=stamp, process=1, process_start_ts=stamp)
        delay = self.tw.get('keju_point', 1)['zidongxunlu_daojishi']
        def operate(verb, added):
            return svc.exam(self.s, self.tw, 'rpc_keju_dishi_' + verb, [], stamp + added, 7)
        with self.assertRaises(svc.Refused):
            operate('allow_navi', delay - 1)
        operate('allow_navi', delay)
        operate('temporary_exit', delay + 1)
        with self.assertRaises(svc.Refused):
            operate('allow_navi', delay + 2)
        operate('start_reconfirm', delay + 3)
        operate('abandon', delay + 4)
        self.assertFalse(self.s[fields.DI]['start_ts'])

    def test_weekly_yueli_is_a_ceiling_not_a_grant(self):
        now, before = NOW, deepcopy(self.s['base'])
        inc = self.tw.get('yueli_pursue_common', 1)['add_per_week']
        self.assertEqual(svc.pursue_limit(self.tw, now + 7 * 86400) - svc.pursue_limit(self.tw, now), inc)
        svc.refresh(self.s, self.tw, now + 7 * 86400)
        self.assertEqual(self.s['base'], before)


class Transactions(unittest.IsolatedAsyncioTestCase):
    """Real SQLite checkpoints, locks and PropValue encoding. No fixed ports."""
    setUpClass = classmethod(support.TradeCase.setUpClass.__func__)
    tearDown = support.TradeCase.tearDown
    player = support.TradeCase.player
    connect = support.TradeCase.connect
    edit = support.TradeCase.edit
    give = support.TradeCase.give
    state = support.TradeCase.state
    base = support.TradeCase.base
    wire = support.TradeCase.wire
    query = support.TradeCase.query
    count = support.TradeCase.count

    async def asyncSetUp(self):
        await support.TradeCase.asyncSetUp(self)
        await self.db.chat(lambda db: db.executescript(SQL))

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base)
        def restore(state):
            self.normal_items.initialize(state)
            equipment.initialize(state, self.tw)
            support.sync.initialize(state, self.tw)
            qinggong.initialize(state, self.tw, self.now)
            mounts.initialize(state, self.tw, char.spaceno, self.now)
            p10_shenbing.restore(state)
            svc.refresh(state, self.tw, self.now)
        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data, post_restore=restore)

    async def relogin(self, player):
        again = await support.TradeCase.relogin(self, player)
        again.base = player.base
        return again

    async def call(self, player, name, *values, **kwargs):
        method = imp.ROUTES[name]
        args, keys = decode_args(encode_args(values, kwargs))
        args.extend(keys[k] for k in method.match_keywords(len(args), keys))
        start = len(player.session.sent)
        await method.handler(player.session, name, args)
        return [(rpc, support.text(payload)) for rpc, payload in player.session.sent[start:]
                if rpc != 'properties']

    async def friends(self, a, b, *, verified_level=None):
        ids = sorted((a.session.char.id, b.session.char.id))
        def pair(db):
            with db:
                db.execute('INSERT INTO friend_pairs VALUES(?,?)', ids)
                if verified_level is not None:
                    db.execute('INSERT INTO b1_friend_favor VALUES(?,?,0,?)', (*ids, verified_level))
        await self.db.chat(pair)

    async def test_plan_cost_slot_name_apply_and_relogin(self):
        p = await self.player(level=89, gold=400000)
        await self.call(p, 'numerical_plan_unlock_one', 3)
        self.assertEqual(self.base(p)['gold'], 400000)
        for i in (2, 3):
            await self.call(p, 'numerical_plan_unlock_one', i)
            self.assertEqual(self.base(p)['gold'], 200000 * (3 - i))
        await self.call(p, 'rpc_numerical_plan_set_name', 2, '副本')
        await self.call(p, 'numerical_plan_apply_one', 2)
        plans = self.state(await self.relogin(p))['numerical_plan']
        self.assertEqual((plans['current_plan_no'], plans[2]['name']), (2, '副本'))

    async def test_plan_money_short_and_repeat(self):
        p = await self.player(level=89, gold=199999)
        before = self.state(p)
        replies = await self.call(p, 'numerical_plan_unlock_one', 2)
        self.assertEqual(replies[0][1][1], trade.ERR_LACK_GOLD)
        self.assertEqual(before, self.state(p))

    async def test_formula_uses_table_materials_and_preserves_binding(self):
        p = await self.player(level=89)
        await self.give(p, 364061)
        before = self.state(p)
        await self.call(p, 'rpc_formula_synthetic', 28, 5085, '-1')
        self.assertEqual(self.state(p), before)
        await self.give(p, 364493)
        reply = await self.call(p, 'rpc_formula_synthetic', 28, 5085, '-1')
        self.assertEqual(reply[0][1][:2], [13, 0])
        self.assertEqual([self.count(p, n) for n in (364061, 364493, 501092)], [0, 0, 1])

    async def test_daily_purchase_concurrent_and_day_boundary(self):
        p = await self.player(level=89, diamond=100)
        await asyncio.gather(*(self.call(p, imp._CHEAP) for _ in range(2)))
        self.assertEqual((self.base(p)['diamond'], self.count(p, 501003)), (50, 1))
        p = await self.relogin(p)
        self.now += 86400
        await self.call(p, imp._CHEAP)
        self.assertEqual((self.base(p)['diamond'], self.count(p, 501003)), (0, 2))

    async def test_same_frame_cannot_debit_twice(self):
        p = await self.player(level=89, diamond=100)
        p.session.session_id, p.session.frame_number = 'local', 1
        r = await self.call(p, imp._CHEAP)
        self.assertEqual(await self.call(p, imp._CHEAP), r)
        self.assertEqual(self.count(p, 501003), 1)
        await self.call(p, 'numerical_plan_unlock_one', 2)
        self.assertNotIn('numerical_plan', self.state(p))

    async def test_limited_shop_rolls_back_one_short(self):
        p = await self.player(level=89, diamond=539)
        await self.call(p, 'rpc_tlshop_open', '20001')
        before = self.state(p)
        reply = await self.call(p, 'rpc_tlshop_buy', '20001', 1)
        self.assertEqual(reply[0][1][0], trade.ERR_LACK_YUANBAO)
        self.assertEqual(self.state(p), before)

    async def test_limited_shop_paid_progress_rewards_and_relogin(self):
        p = await self.player(level=89, diamond=2000)
        await self.call(p, 'rpc_tlshop_open', '20001')
        for sid in ('20001', '20002'):
            await self.call(p, 'rpc_tlshop_buy', sid, 1)
        self.assertEqual(self.base(p)['festival_coins'][1086], 3)
        await self.call(p, 'rpc_tlshop_get_process_reward', 1)
        p = await self.relogin(p)
        before = self.state(p)
        await self.call(p, 'rpc_tlshop_get_process_reward', 1)
        await self.call(p, 'rpc_tlshop_buy', '20001', 1)
        self.assertEqual(before, self.state(p))
        self.assertEqual(self.count(p, 502006), 2)

    async def test_limited_end_boundary_and_forged_sid(self):
        p = await self.player(level=89, diamond=2000)
        await self.call(p, 'rpc_tlshop_open', '20001')
        before = self.state(p)
        await self.call(p, 'rpc_tlshop_buy', '10000', 1)
        self.now += self.tw.get('tlshop_settings', 1)['last_time']
        await self.call(p, 'rpc_tlshop_buy', '20001', 1)
        self.assertEqual(before, self.state(p))

    async def test_offline_work_must_be_owed_and_normal_premium_share_count(self):
        p = await self.player(level=89, gold=12000, diamond=10)
        await self.edit(p, lambda s: s[fields.WORK]['reward_back'].update({2: 1}))
        await asyncio.gather(*(self.call(p, 'offline_work_reward_back_get', 2, 1, mode)
                               for mode in (1, 2)))
        self.assertEqual(self.state(p)[fields.WORK]['reward_back'][2], 0)
        before = self.state(p)
        await self.call(p, 'offline_work_reward_back_get', 2, 1, 1)
        self.assertEqual(self.state(p), before)

    async def test_offline_work_failed_payment_preserves_claim(self):
        p = await self.player(level=89, gold=11999)
        await self.edit(p, lambda s: s[fields.WORK]['reward_back'].update({2: 1}))
        before = self.state(p)
        await self.call(p, 'offline_work_reward_back_get', 2, 1, 1)
        self.assertEqual(before, self.state(p))

    async def test_gift_debit_and_escrow_not_duplicated(self):
        a, b = await self.player(level=89), await self.player(level=89)
        await self.friends(a, b)
        await self.give(a, 397123, 2)
        args = (self.wire(b), support.HOST, 397123, 1, '', {})
        a.session.session_id, a.session.frame_number = 'local', 1
        first = await self.call(a, 'send_stuff_item_to_other', *args)
        self.assertEqual(first[0][1][0]['errcode'], 0)
        await self.call(a, 'send_stuff_item_to_other', *args)
        self.assertEqual((self.count(a, 397123), self.count(b, 397123)), (1, 1))
        self.assertEqual(await self.query('SELECT count(*) FROM b1_gifts'), [(1,)])

    async def test_missing_friend_rolls_back_sender_and_history(self):
        a, b = await self.player(level=89), await self.player(level=89)
        await self.give(a, 397123)
        before = self.state(a)
        await self.call(a, 'send_stuff_item_to_other', self.wire(b), support.HOST, 397123, 1, '', {})
        self.assertEqual(self.state(a), before)
        self.assertEqual(await self.query('SELECT count(*) FROM b1_gifts'), [(0,)])
        self.assertEqual(await self.query('SELECT count(*) FROM trade_parcels'), [(0,)])

    async def test_receiver_quota_is_atomic_across_senders(self):
        a, b, c = [await self.player(level=89) for _ in range(3)]
        for p in (a, b):
            await self.friends(p, c, verified_level=self.tw.get('present_config', 2)['min_favor'])
        keys = [await self.give(p, 302001, 2) for p in (a, b)]
        await asyncio.gather(*(self.call(p, 'rpc_present_send_present', self.wire(c),
                                        {key: 2}, '', '', 2, {})
                               for p, key in zip((a, b), keys)))
        self.assertEqual(self.count(c, 302001), 2)
        self.assertEqual(sorted(self.count(p, 302001) for p in (a, b)), [0, 2])
        self.assertEqual(sum(self.base(p)['gold'] for p in (a, b)), 1999000)

    async def test_friend_gift_points_both_owners_and_verified_level_is_separate(self):
        a, b = await self.player(level=89), await self.player(level=89)
        await self.friends(a, b)
        await self.give(a, 360006)
        await self.call(a, 'rpc_send_gift_send_gift', self.wire(b), support.HOST, 360006, 1, False)
        points = self.tw.get('stuff_items', 360006)['friend_value']
        self.assertEqual(self.count(a, 360006), 0)
        self.assertEqual(await self.query('SELECT points,verified_level FROM b1_friend_favor'),
                         [(points, 0)])
        for player, peer in ((a, b), (b, a)):
            view = player.actor.properties.snapshot(View.OWNER)
            self.assertEqual(view[fields.FAVOR]['favors'], {self.wire(peer).encode(): points})
        iid = await self.give(a, 302001)
        before = self.state(a)
        await self.call(a, 'rpc_present_send_present', self.wire(b), {iid: 1}, '', '', 2, {'level': 2})
        self.assertEqual(self.state(a), before)
        self.assertEqual(self.count(b, 302001), 0)

    async def test_request_cooldown_and_wrong_channel(self):
        a, b = await self.player(level=89), await self.player(level=89)
        await self.friends(a, b)
        for channel in (2, 2, 3):
            await self.call(a, 'request_send_stuff_item_message', 397123,
                            dict(to_pid=self.wire(b), channel=channel))
        self.assertEqual(await self.query("SELECT count(*) FROM b1_gifts WHERE kind='beg'"), [(1,)])

    async def test_invalid_payloads_do_not_create_claims(self):
        p = await self.player(level=89)
        before = self.state(p)
        for name, args in (('rpc_auto_recycle_stuff', ('2_2_5', -1)),
                           ('rpc_get_shop_recommend_price', (1, 3158000, support.HOST + 1)),
                           ('giftbag_query_giftbag', ('',)),
                           ('rpc_tlshop_buy', ('20001', -1)),
                           ('rpc_compound_stuff', (501092, 0)),
                           ('rpc_formula_synthetic', (28, [], '-1')),
                           ('rpc_keju_renshi_answer_quest', ('', 1))):
            await self.call(p, name, *args)
        self.assertEqual(before, self.state(p))
