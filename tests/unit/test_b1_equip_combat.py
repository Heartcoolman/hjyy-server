"""B1 equipment, armory and combat against the reviewed local TW tables."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b1_equip_combat as imp
from hjyy.protocol.entity_id import new_id
from hjyy.services import b1_equip_combat as b, battle_effects, combat, equipment
from hjyy.services import equip_upgrade as upgrade, p9_zongpai as z
from hjyy.services.item_routing import destination
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b1_equip_combat as sync, p12_growth_trade as plans
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit import test_p9b_zongpai_cap129 as arm

NOW = arm.NOW


def fresh(tw, level=129, *, gold=0):
    s = arm.avatar(level=level, gold=gold)
    plans.restore(s)
    sync.restore(s)
    equipment.initialize(s, tw)
    b.diamonds.DiamondItems.load(tw).initialize(s)
    return s


def routed_count(state, no):
    root = destination(arm.data(), no)
    return sum(item['wrap_count'] for _, item in item_entries(state[root]) if item['No'] == no)


def fake_player(tw):
    # Position and attributes come from a reviewed scene and the character.
    actor = NS(entity=NS(wire_id=new_id()), body=NS(spaceno=2127, position=(
        tw.get('spaces.s2127.monster', 2)['position'])))
    actor.properties = Mock()
    actor.properties.snapshot_root.return_value = {'HP': 1}
    return NS(actor=actor, combat=combat.Combat(), view=NS(epoch=1, members={}, private_monsters={}), space_id=new_id(),
              session=NS(reply=AsyncMock(), log=Mock(), is_simulator=True))


class Contracts(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = arm.data()
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.schema = sync.extend(CATALOG)

    def test_all_names_arities_and_keyword_forms(self):
        self.assertEqual(len(imp.ROUTES), 47)
        for name, route in imp.ROUTES.items():
            self.assertEqual(route.requires, 'catalog')
            row = self.catalog.get(name)
            self.assertIn('C2S', row.directions)
            self.assertEqual(route.signatures, set(row.sampled_arities), name)
        self.assertEqual(imp.ROUTES['buff_rpc_add'].arity, (1, 3))
        query = imp.ROUTES['query_player_equips']
        for key in ('callback', 'callback_id'):
            self.assertEqual(query.match_keywords(0, dict.fromkeys(('pid', key, 'hostnum'))),
                             ('pid', key, 'hostnum'))
        with self.assertRaises(ValueError):
            query.match_keywords(0, dict.fromkeys(('player', 'callback', 'hostnum')))

    def test_equipment_failure_and_success_shapes(self):
        types = {int: 'Int', dict: 'Dict', str: 'Str', list: 'List'}
        for method in imp._EQUIP:
            for code in (0, upgrade.NO_EQUIP):
                msg = imp.reply(method, code, {})
                if msg is None:
                    continue
                self.assertIn(tuple(types[type(value)] for value in msg[1:]),
                              [d.arg_types for d in self.catalog.get(msg[0]).s2c_decls], method)

    def test_owner_settings_masks_unknown_flags_and_old_saves(self):
        verify_permissions(self.schema)
        s = sync.restore({'base': {}})
        self.assertEqual(sync.restore(deepcopy(s)), s)
        b.gear(s, self.tw, 'rpc_select_target_config', (3,), NOW)
        b.gear(s, self.tw, 'rpc_set_auto_diamond_to_com_token', (False,), NOW)
        for view in (View.STORE, View.OWNER):
            data = self.schema.project(s, view)
            self.assertEqual(data['select_target_config'], 3)
            self.assertEqual(data['base']['auto_diamond_to_com_token'], 0)
        hidden = self.schema.project(s, View.OBSERVER)
        self.assertNotIn('select_target_config', hidden)
        self.assertNotIn('auto_diamond_to_com_token', hidden.get('base', {}))
        for tag in (-1, 16, True, {}):
            with self.assertRaises(b.Refused):
                b.gear(s, self.tw, 'rpc_select_target_config', (tag,), NOW)

    def test_archive_only_lookups(self):
        self.assertEqual(b.pattern_root(self.tw, 1443), 1382)
        self.assertEqual(self.tw.get('equip_suits_info', 1110)['item_ids'][0], 103101)
        self.assertTrue(self.tw.get('equip_star_standard', 1)['standard_best'])
        self.assertIn(self.tw.get('equip_suit_table', 1)['head'], self.tw.rows['equip_views'])
        self.assertIn(self.tw.get('school_level_type_to_diamond', '1_10_0')['diamond_no'],
                      self.tw.rows['stuff_items'])


class Equipment(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = arm.data()
        cls.items = NormalItems.load(cls.tw)

    def test_kezi_checks_color_item_and_cost(self):
        s = fresh(self.tw)
        key = equipment.grant(s, self.tw, 103101)
        row = self.tw.get('equip_kezi', 1)
        no, qty = row['cost_stuff_no']
        args = key.encode(), '江湖'.encode(), 1, row['color'][0].encode()
        for invalid in (args, (*args[:3], b''), (key, b'', 1, args[-1]),
                        (key, b'\x00', 1, args[-1]), (key, b'\xff', 1, args[-1])):
            before = deepcopy(s)
            with self.assertRaises(b.Refused):
                b.inscription(s, self.tw, invalid)
            self.assertEqual(s, before)
        self.items.grant(s, no, qty)
        b.inscription(s, self.tw, args)
        target = s[BAG][key]
        self.assertEqual(routed_count(s, no), 0)
        self.assertEqual(b.saved_fields(target, self.tw, {})['kezi']['content'], '江湖')
        target['kezi']['rule_id'] = True
        with self.assertRaises(FieldError):
            b.saved_fields(target, self.tw, {})

    def test_engrave_consumes_only_exact_source(self):
        s = fresh(self.tw)
        key = equipment.grant(s, self.tw, 103101)
        with self.assertRaises(b.Refused):
            b.engrave(s, self.tw, key, 2)
        self.assertIn(key, s[BAG])
        target = self.tw.get('equips', 103101)['engrave_prop_num']
        self.assertEqual(b.engrave(s, self.tw, key, 1), {target: 1})
        self.assertEqual(routed_count(s, target), 1)
        with self.assertRaises(b.Refused):
            b.engrave(s, self.tw, key, 1)
        self.assertEqual(routed_count(s, target), 1)

    def test_stage_roundtrip_bound_material_refund_once(self):
        recipe = self.tw.get('equip_stage', 102)
        s = fresh(self.tw, gold=recipe['cost_coin'])
        key = equipment.grant(s, self.tw, 102103)
        materials = dict(zip(recipe['cost_stuff_no_list'], recipe['cost_stuff_num_list']))
        for no, amount in materials.items():
            self.items.grant(s, no, amount)
        self.assertEqual(b.growth.upstage(s, self.tw, key), 0)
        self.assertEqual(s['base']['gold'], 0)
        info = b.clear(s, self.tw, key, stages_only=True)
        self.assertEqual(info['stuffs'], materials)
        self.assertEqual(s['base']['gold'], recipe['cost_coin'])
        self.assertTrue(all(v['bind'] == 1 for _, v in item_entries(s[b.NORMAL_BAG])))
        with self.assertRaises(b.Refused):
            b.clear(s, self.tw, key, stages_only=True)

    def test_pile_split_conserves_count_and_normalized_roll(self):
        s = fresh(self.tw)
        a, c = [equipment.grant(s, self.tw, 103007) for _ in range(2)]
        before = deepcopy(s)
        with self.assertRaises(b.Refused):
            b.pile(s, self.tw, [a, a])
        self.assertEqual(s, before)
        b.pile(s, self.tw, [a, c])
        self.assertNotIn(c, s[BAG])
        item = s[BAG][a]
        self.assertEqual((item['pile_up_count'], item['durability']), (2, 1))
        self.assertEqual(b.saved_fields(item, self.tw, self.tw.get('equips', 103007)),
                         {'pile_up_count': 2, 'is_piled': 1})
        from hjyy.services import bag_decompose, trade
        stacked = deepcopy(s)
        with self.assertRaises(FieldError):
            equipment.move(s, self.tw, a, remove=False)
        with self.assertRaises(trade.Refused):
            trade.take_from_bag(s, self.tw, trade.PEDDLER, a, 1)
        with self.assertRaises(bag_decompose._Refused):
            bag_decompose._source(self.tw, s, a, 1)
        self.assertEqual(s, stacked)
        with self.assertRaises(b.Refused):
            b.unpile(s, a, 3)
        b.unpile(s, a, 2)
        equipment.validate(s, self.tw)
        self.assertEqual(len(s[BAG]) - 1, 2)
        for _, obj in item_entries(s[BAG]):
            self.assertNotIn('pile_up_count', obj)
            self.assertEqual(obj['BASE_ATTR'], item['BASE_ATTR'])

    def test_pile_rejects_non_default_and_preserves_binding(self):
        s = fresh(self.tw)
        a, c = [equipment.grant(s, self.tw, 103007) for _ in range(2)]
        for field in ('diamond_info', 'refine_info', 'mingzhui_slot', 'enhance_level', 'kezi'):
            s[BAG][c][field] = 1
            with self.assertRaises(b.Refused):
                b.pile(s, self.tw, [a, c])
            self.assertNotIn('is_piled', s[BAG][a])
            del s[BAG][c][field]
        s[BAG][c]['bind'] = 1
        b.pile(s, self.tw, [a, c])
        self.assertEqual(s[BAG][a]['pile_up_count'], 1)
        self.assertEqual(s[BAG][c]['pile_up_count'], 1)

    def test_diamond_plan_atomic_fee_and_cooldown(self):
        cost = b.trade.plan_cost(self.tw, 'diamond', 2)[0]
        s = fresh(self.tw, gold=cost - 1)
        before = deepcopy(s)
        with self.assertRaises(b.Refused):
            b.diamond_plan(s, self.tw, 2, NOW, unlock=True)
        self.assertEqual(s, before)
        s['base']['gold'] += 1
        b.diamond_plan(s, self.tw, 2, NOW, unlock=True)
        self.assertEqual(s['base']['gold'], 0)
        with self.assertRaises(b.Refused):
            b.diamond_plan(s, self.tw, 2, NOW, unlock=True)
        b.diamond_plan(s, self.tw, 2, NOW, unlock=False)
        with self.assertRaises(b.Refused):
            b.diamond_plan(s, self.tw, 1, NOW, unlock=False)
        cd = self.tw.get('diamond_fangan', 1)['diamonds_config_switch_cd']
        b.diamond_plan(s, self.tw, 1, NOW + cd, unlock=False)
        self.assertEqual(s[plans.PLANS]['current_fangan'], 1)

    def test_refine_plan_detached_preview_and_activation(self):
        cost, goods = b.trade.plan_cost(self.tw, 'refine', 2)
        row = self.tw.get('refine_attr', 1)
        s = fresh(self.tw, gold=cost + row['cost_refining'])
        key = equipment.grant(s, self.tw, 102103).encode()
        with self.assertRaises(b.Refused):
            b.refine_plan(s, self.tw, (key, 1), unlock=True)
        for no, qty in goods:
            self.items.grant(s, no, qty)
        b.refine_plan(s, self.tw, (key, 1), unlock=True)
        with self.assertRaises(b.Refused):
            b.refine_plan(s, self.tw, (key, 1), unlock=True)
        self.items.grant(s, row['refining_material_no'], row['material_num'])
        self.assertEqual(b.refine_preview(s, self.tw, key, 1, -1, [], 1,
                                          now=NOW, created=NOW), 0)
        self.assertEqual(b.refine_confirm(s, self.tw, key, 1, 1), 0)
        item = s[BAG][key.decode()]
        self.assertFalse(item.get('refine_info'))
        pending = deepcopy(item['refine_info_cand'][1])
        self.assertTrue(pending)
        b.refine_plan(s, self.tw, (key, 1), unlock=False)
        self.assertEqual(item['refine_info'], pending)
        self.assertEqual(item['refine_info_cand'][1], {})
        self.assertEqual(s['base']['gold'], 0)

    def test_hidden_bag_and_candidate_do_not_leak_to_inspection(self):
        s = fresh(self.tw)
        key = equipment.grant(s, self.tw, 103101)
        unworn = equipment.grant(s, self.tw, 103007)
        equipment.move(s, self.tw, key, remove=False)
        gear = b.public_equips(s[WORN])
        self.assertEqual(gear[key]['No'], 103101)
        self.assertNotIn(unworn, gear)
        self.assertNotIn('BASE_ATTR_RATE', gear[key])
        self.assertNotIn('refine_info_cand', gear[key])
        b.gear(s, self.tw, 'rpc_take_off_all_equips_at_once', (), NOW)
        equipment.validate(s, self.tw)
        self.assertEqual(b.public_equips(s[WORN]), {})

    def test_golden_upgrade_real_costs_and_template(self):
        target, coin, costs = b.gold_recipe(self.tw, 102103)
        self.assertEqual(target, 102173)
        s = fresh(self.tw, gold=coin)
        key = equipment.grant(s, self.tw, 102103)
        with self.assertRaises(b.Refused):
            b.auto_upgrade(s, self.tw, key)
        self.assertEqual(s['base']['gold'], coin)
        for no, count in costs:
            self.items.grant(s, no, count)
        result = b.auto_upgrade(s, self.tw, key)
        self.assertEqual(s['base']['gold'], 0)
        self.assertNotIn(key, s[BAG])
        self.assertEqual(s[BAG][result['equip_id']]['No'], target)
        equipment.validate(s, self.tw)

    def test_swap_cross_school_rejects_forged_destination(self):
        fee = self.tw.get('school_change_data', 1)['equip_change_cost']
        s = fresh(self.tw, gold=fee)
        key = equipment.grant(s, self.tw, 102203)
        with self.assertRaises(b.Refused):
            b.swap(s, self.tw, key, 102173)
        b.swap(s, self.tw, key, 102103)
        self.assertEqual(s['base']['gold'], 0)
        self.assertEqual(s[BAG][key]['No'], 102103)

    def test_rebuild_help_expiry_tamper_charge_and_replay(self):
        row = self.tw.get('equips', 102103)
        s = fresh(self.tw, gold=row['rebuild_cost_coin'])
        key = equipment.grant(s, self.tw, 102103)
        self.items.grant(s, row['rebuild_cost_stuff_no'], row['rebuild_cost_stuff_num'])
        ticket = b.rebuild_offer(s, self.tw, (key, 0), NOW, uuid4().hex)
        payload = ticket[1]
        args = (new_id(), 1, row['id'], key, payload['base_attr'],
                payload['attr_not_reach_full'], 0, payload['auth'])
        before = deepcopy(s)
        for altered, moment in ((args, ticket[0]), ((*args[:-1], b''), NOW),
                                ((*args[:4], {}, *args[5:]), NOW)):
            with self.assertRaises(b.Refused):
                b.rebuild_other(s, self.tw, altered, moment, ticket, '同伴')
            self.assertEqual(s, before)
        b.rebuild_other(s, self.tw, args, NOW, ticket, '同伴')
        self.assertTrue(s[BAG][key]['REBUILD_BASE_ATTR'])
        self.assertEqual(s['base']['gold'], 0)
        with self.assertRaises(b.Refused):
            b.rebuild_other(s, self.tw, args, NOW, ticket, '同伴')

    def test_fate_consumes_and_clamps(self):
        s = fresh(self.tw)
        no, row = next(iter(self.tw.rows['refine_fate_stuffs'].items()))
        with self.assertRaises(b.Refused):
            b.add_fate(s, self.tw, no)
        self.items.grant(s, no, 1)
        result = b.add_fate(s, self.tw, no, rng=lambda a, b: b)
        self.assertEqual(routed_count(s, no), 0)
        self.assertEqual(result['add_fate'], row['luck_change'][1])
        b.request_fate(s, self.tw, NOW)
        helper = fresh(self.tw)
        self.items.grant(helper, no, 1)
        delta = b.help_fate(helper, s, self.tw, 3, no, NOW, rng=lambda a, b: a)
        self.assertEqual(routed_count(helper, no), 0)
        self.assertEqual(delta, self.tw.get('refine_hudong', 1)['help_change_3'][0][0])


class Armory(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = arm.data()

    def test_first_ring_stays_below_both_real_breakthroughs(self):
        for level, expected in ((119, 121304), (120, 0), (129, 0), (130, 121304)):
            s = fresh(self.tw, min(level, 129))
            s['base']['level'] = level
            self.assertEqual(z.armory_home(s, self.tw), expected)
            if not expected:
                for ring, error in ((2, z.B_BREAK1), (3, z.B_BREAK2)):
                    before = deepcopy(s)
                    with self.assertRaises(b.Refused) as denied:
                        b.armory(s, self.tw, 'rpc_bqk_unlock_point', (10, 1001, ring, 1001101))
                    self.assertEqual(denied.exception.code, error)
                    self.assertEqual(s, before)

    def test_first_ring_book_and_point_debit_real_bags_only_once(self):
        s = fresh(self.tw, 120)
        source = self.tw.get('bingqiku_weapons', 1001)
        no, qty = source['unlock_cost1']
        NormalItems.load(self.tw).grant(s, no, qty)
        with self.assertRaises(b.Refused):
            b.armory(s, self.tw, 'rpc_bqk_unlock_jianpu', (10, 1001, 1))
        self.assertEqual(routed_count(s, no), qty)
        b.armory(s, self.tw, 'rpc_bqk_unlock_jianpu', (10, 1001, 0))
        self.assertEqual(routed_count(s, no), 0)
        self.assertTrue(s['bqk_data'][10][1001][1]['unlock_data']['unlocked'])
        self.assertEqual(z.armory_attrs(s, self.tw), {})
        self.assertNotIn('homeworld', s)
        point = source['c1_points_data'][0]
        action = ('rpc_bqk_unlock_point', (10, 1001, 1, point))
        costs = self.tw.get('bingqiku_points', point)['cost']
        for index, (material, due) in enumerate(costs, 1):
            stack = dict(No=material, wrap_count=due, index=index, bind=1)
            if index == 1:
                stack.update(wrap_count=due + 1, _paid_count=due + 1)
            s[plans.XINDE][new_id().hex()] = stack
            if index < len(costs):
                before = deepcopy(s)
                with self.assertRaises(b.Refused):
                    b.armory(s, self.tw, *action)
                self.assertEqual(s, before)
        b.armory(s, self.tw, *action)
        _, leftover = next(item_entries(s[plans.XINDE]))
        self.assertEqual((leftover['wrap_count'], leftover['_paid_count']), (1, 1))
        self.assertEqual(z.armory_attrs(s, self.tw), z.point_attrs(self.tw, s['base'], point))
        before = deepcopy(s)
        with self.assertRaises(b.Refused):
            b.armory(s, self.tw, *action)
        self.assertEqual(s, before)

    async def test_locked_handler_failure_and_duplicate_leave_revision_unchanged(self):
        env = arm.Routes()
        env.addCleanup = self.addCleanup
        env.schema = CATALOG
        no, qty = self.tw.get('bingqiku_weapons', 1001)['unlock_cost1']
        for supply, expected in ((qty - 1, z.NO_STUFF), (qty, 0)):
            current = env.environment(arm.avatar(level=120, bag={no: supply}))

            async def call():
                async with current.player.lock:
                    await imp.armory_locked(current.world, current.player,
                                            'rpc_bqk_unlock_jianpu', (10, 1001, 0))

            await asyncio.gather(call(), call())
            replies = [entry for entry in current.log if entry != 'flush']
            self.assertEqual(replies[0][0:3], ('rpc_bqk_back', 'EVENT_BQK_JIANPU_UNLOCKED', expected))
            self.assertNotEqual(replies[1][2], 0)
            self.assertEqual(current.props.revision, int(supply == qty))
            self.assertEqual(routed_count(current.props.snapshot(View.STORE), no),
                             0 if supply == qty else supply)


class Combat(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = arm.data()

    async def asyncSetUp(self):
        self.player = fake_player(self.tw)
        self.world = NS(tw=self.tw, change_locked=AsyncMock(), candidates=lambda *a, **kw: {})
        self.pid = self.player.actor.entity.wire_id

    async def call(self, name, *args):
        return await b.combat_locked(self.world, self.player, name, args, NOW)

    async def test_no_cast_no_effect_no_position_change(self):
        no = self.tw.get('wanfa_jqg_funv', 2806001)['protect_boss1_buff']
        pos = self.player.actor.body.position
        for name, args in (
                ('buff_rpc_add', ([no],)), ('buff_rpc_add', (no, 1, 0)),
                ('buff_rpc_remove', ([no], b'')), ('remove_buff_immediate', (no,)),
                ('remove_other_buff_immediate', (new_id(), no)),
                ('rpc_sync_pos_by_buff', (self.pid, list(pos))),
                ('combat_report_skill_cue', (self.pid, 1, 1, b'101', 104, {}, pos, 0)),
                ('rpc_add_hit_from', ([no], new_id())),
                ('ai_callback', (1,)), ('ai_report_collision_change', (new_id(), 1))):
            with self.subTest(name=name):
                self.assertFalse(await self.call(name, *args))
        self.assertFalse(self.player.combat.effects)
        self.assertEqual(self.player.actor.body.position, pos)
        self.world.change_locked.assert_not_awaited()

    async def test_only_active_buff_ack_no_refresh_or_early_dispel(self):
        no = self.tw.get('wanfa_jqg_funv', 2806001)['protect_boss1_buff']
        active = self.player.combat.effects
        battle_effects.apply(active, self.tw, no, NOW - 1, 2127, battle=True)
        before = active[no]
        self.assertTrue(await self.call('buff_rpc_add', no, 1, before.duration))
        self.assertFalse(await self.call('buff_rpc_add', no, 1, before.duration + 1))
        self.assertFalse(await self.call('remove_buff_immediate', no))
        self.assertIs(active[no], before)

    async def test_callback_one_shot_token_expiry_and_view(self):
        b.register_callback(self.player, 'ai_callback', 1, self.pid, NOW + 1)
        self.assertFalse(await self.call('ai_callback', True))
        self.assertTrue(await self.call('ai_callback', 1))
        self.assertFalse(await self.call('ai_callback', 1))
        b.register_callback(self.player, 'ai_callback', 2, self.pid, NOW)
        self.assertFalse(await self.call('ai_callback', 2))
        b.register_callback(self.player, 'ai_callback', 3, self.pid, NOW + 1)
        self.player.view.epoch += 1
        self.assertFalse(await self.call('ai_callback', 3))

    async def test_skill_cue_checks_cast_sequence_and_never_strikes(self):
        state = self.player.combat
        row = self.tw.get('skill', '101_1')
        state.cast = combat.Cast(row, None, row['id'], 1, self.player.view.epoch, b'', NOW + 1)
        state.last_tid = 1
        state.reported_cd = (row['id'], 1)
        args = (self.pid, 1, 1, b'101', 105, b'', self.player.actor.body.position, 0)
        self.assertFalse(await self.call('combat_report_skill_cue', new_id(), *args[1:]))
        self.assertTrue(await self.call('combat_report_skill_cue', *args))
        self.assertFalse(await self.call('combat_report_skill_cue', *args))
        self.assertEqual(state.cast.points, set())
        self.world.change_locked.assert_not_awaited()

    async def test_disallowed_weather_sneak_and_empty_guild_boss(self):
        self.assertFalse(await self.call('rpc_set_fuben_weather', 0, 0))
        self.player.session.reply.assert_awaited_with('rpc_notice_pop', 116940, [])
        self.assertFalse(await self.call('ai_report_is_qian_xing', 1))
        self.player.session.reply.assert_awaited_with('ai_report_is_qian_xing_back', 0)
        self.assertTrue(await self.call('rpc_get_guild_boss_info'))
        self.player.session.reply.assert_awaited_with('rpc_get_guild_boss_info_back', {})
        self.world.change_locked.assert_not_awaited()

    async def test_kill_and_leave_require_real_room(self):
        self.world.dungeons = NS(instance_for_player=lambda player: None)
        self.world.teams = NS(by_member={})
        for name in ('rpc_kill_self', 'revive_inplace_and_leave', 'bot_leader_enter_real_kill_monsters'):
            self.assertFalse(await self.call(name))
        self.player.session.reply.assert_awaited_with('rpc_kill_self_back', b.INVALID)
        self.assertFalse(self.player.combat.dead)
        self.world.change_locked.assert_not_awaited()

    def boss(self, no, serial):
        pos = self.tw.get('spaces.s2127.monster', serial)['position']
        body = NS(attrs={'HP': 100, 'HP_MAX': 100}, position=pos,
                  effects={}, hate={self.pid: 1}, boss_state=None, point=NS(innate=()), died=None,
                  publish=Mock())
        return NS(template=no, guid=serial, entity=NS(wire_id=new_id()), body=body)

    def test_jqg_and_rage_use_server_identity_not_a_client_finish(self):
        cfg = self.tw.get('wanfa_jqg_funv', 2806001)
        first, second = self.boss(cfg['boss1_no'], 2), self.boss(cfg['boss2_no'], 3)
        second.body.position = first.body.position
        first.body.attrs['HP'] //= 2
        actors = [first, second, self.boss(28071, 5), self.boss(28073, 6)]
        inst = NS(spaceno=2127, hard_level=1, boss_actors={a.template: a for a in actors},
                  b1_encounters={}, destroyed=False, wipe_in_progress=False)
        b.tick_bosses(self.tw, inst, NOW)
        self.assertIn(cfg['min_dis_boss1_buff'], first.body.effects)
        self.assertNotIn(cfg['protect_boss1_buff'], first.body.effects)
        b.tick_bosses(self.tw, inst, NOW + cfg['life_warning_time'])
        self.assertIn(cfg['protect_boss1_buff'], first.body.effects)
        self.assertEqual(inst.b1_encounters[28060]['cd'], cfg['life_warning_time'])
        self.assertEqual(inst.b1_encounters[28073]['fields'], 0)
        self.assertEqual(inst.b1_encounters[28071]['skill_count'],
                         self.tw.get('wanfa_jqg_lqh', 2807101)['random_skill'])
        first.body.attrs['HP'] = second.body.attrs['HP']
        b.tick_bosses(self.tw, inst, NOW + cfg['life_warning_time'] + 1)
        self.assertNotIn(cfg['protect_boss1_buff'], first.body.effects)
        rage = self.tw.get('boss_rage_buff', 22161)
        mob = self.boss(rage['monster_id'], 2)
        inst.boss_actors = {mob.template: mob}
        b.tick_bosses(self.tw, inst, NOW)
        b.tick_bosses(self.tw, inst, NOW + rage['deadline_duration'])
        self.assertNotIn(rage['buff_id'], mob.body.effects)
        inst.spaceno = rage['space_id']
        inst.b1_encounters.clear()
        b.tick_bosses(self.tw, inst, NOW)
        b.tick_bosses(self.tw, inst, NOW + rage['deadline_duration'])
        self.assertIn(rage['buff_id'], mob.body.effects)
