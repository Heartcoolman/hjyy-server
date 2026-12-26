"""TW 63.1.1.79. Real typed rows, protobuf arguments, temporary SQLite."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b1_skills_wuxue as member
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import b1_skills_wuxue as svc, equipment, growth, mounts, qinggong
from hjyy.services import cycled_tasks, item_routing, secret_book as books, task_items
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b1_skills_wuxue as props, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from tests.unit import test_trade_auction_p6b as support

SCHEMA = props.extend(CATALOG)
GOLD = 'rpc_skill_intensify_by_gold'
ITEM = 'rpc_skill_intensify_by_stuff'
RANK = 'rpc_skill_intensify'
STEP = 'rpc_memory_wuxue_shengduan'
GRADE = 'rpc_memory_wuxue_upgrade'
SLOT = 'rpc_memory_wuxue_inlay'
FREE = 'rpc_exchange_secret_book_point'
BOUND = 'rpc_exchange_bind_secret_book_point'
SWAP = 'rpc_secret_book_swap_book'
ENLIGHTEN = 'rpc_secret_book_dunwu'


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_wire_arities_and_existing_receivers(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(member.ROUTES), 24)
        for name, method in member.ROUTES.items():
            row = catalog.get(name)
            self.assertEqual(method.requires, 'catalog')
            self.assertIn('C2S', row.directions)
            self.assertEqual(method.signatures, set(row.sampled_arities))
            if name not in (*member._CHARGE, svc.FAIL):
                reply = member._reply(name, 0, {})
                self.assertIn('S2C', catalog.get(reply[0]).directions)

    def test_project_owner_only_and_upgrade_old_save(self):
        with patch.dict(tw_permissions._GROUPS, props.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)
        old = dict(base={'secret_book_point_zhen': 1}, anqi_data={'life_equip_no': 0})
        props.restore(old)
        before = deepcopy(old)
        self.assertEqual(props.restore(old), before)
        self.assertEqual(old['base']['secret_book_point_zhen'], 1)
        old[props.ACU][1] = dict(is_unlocked=1, level=1)
        old['skills'] = {1201: dict(intensify_level_1=1, intensify_exp_2=0)}
        own = SCHEMA.project(old, View.OWNER)
        self.assertNotIn(props.ACU, own)
        self.assertIn(props.MEMORY, own)
        self.assertNotIn('skills', SCHEMA.project(old, View.OBSERVER))
        self.assertIn(props.ACU, SCHEMA.project(old, View.STORE))

    def test_real_damage_and_effect_without_changing_catalog(self):
        skill = dict(skill_id=1201, intensify_level_0=1, intensify_level_1=1, intensify_level_2=1)
        origin = self.tw.get('skill_dmg', '1201_1')
        before = dict(origin)
        value = svc.intensified_damage(self.tw, skill, origin)
        damage, effect, cost = svc.intensify_effects(self.tw, skill)
        self.assertEqual(value['SKILL_POWER'], (origin.get('SKILL_POWER') or 0) + damage['SKILL_POWER'])
        self.assertEqual(before, origin)
        self.assertEqual(effect['stage'], 1)
        self.assertGreater(cost['qinggong_reduce'], 0)
        self.assertIs(svc.intensified_damage(self.tw, {}, origin), origin)

    def test_fly_quote_and_self_buff_use_the_learned_branch(self):
        tw = self.tw
        skill = dict(skill_id=1201)
        row = tw.get('jump_cost', '1_skill_1201')
        attrs = dict(m_school=1, QINGGONG_VALUE=tw.get('jump_resume', 1)['QP_total'])
        now = support.MORNING
        jump = dict(JP=float(row['QP_pve_consume']), JP_resume_speed=0.,
                    JP_resume_accelerated_speed=0., JP_resume_ts=float(now))
        self.assertEqual(svc.fly_debit(tw, skill, attrs, jump, now, battle=True)['JP'], 0.)
        self.assertIsNone(svc.fly_debit(tw, skill, attrs, jump, now, battle=True, pvp=True))
        before = deepcopy(jump)
        effects = {}
        svc.apply_fly_self_buff(tw, skill, effects, now, 74, True)
        self.assertEqual(effects, {})
        skill.update(intensify_level_1=1, intensify_level_2=1)
        _, effect, cost = svc.intensify_effects(tw, skill)
        self.assertEqual(svc.fly_debit(tw, skill, attrs, jump, now, battle=True)['JP'],
                         cost['qinggong_reduce'])
        self.assertEqual(jump, before)
        svc.apply_fly_self_buff(tw, skill, effects, now, 74, True)
        self.assertEqual(set(effects), {effect['buff1_no']})
        self.assertEqual(effects[effect['buff1_no']].duration, effect['buff1_duration'])
        self.assertEqual(effects[effect['buff1_no']].row['level'], effect['buff1_level'])
        for no in tw.rows['skill_intensify']:
            key = dict(skill_id=no, intensify_level_1=1, intensify_level_2=1)
            school = tw.get('skill', f'{no}_1')['school']
            self.assertIsNotNone(svc.fly_debit(tw, key, dict(attrs, m_school=school),
                                               jump, now, battle=False))
            if no != 1201:
                other = {}
                svc.apply_fly_self_buff(tw, key, other, now, 74, True)
                self.assertFalse(other)

    def test_charge_is_ephemeral_and_cannot_change_cooldowns_or_damage(self):
        from hjyy.services.combat import Combat
        base = dict(school=8, level=129)
        data = {'base': base, 'skills': Combat.skills(self.tw, base)}
        player = SimpleNamespace(actor=SimpleNamespace(properties=SimpleNamespace(
            snapshot_root=lambda key, view: data[key])), combat=Combat(), view=SimpleNamespace(epoch=1),
            b1_skill_runtime={})
        before = deepcopy(data)
        start, stop = member._CHARGE
        svc.xuli(player, self.tw, start, 811, support.MORNING)
        with self.assertRaises(svc.Refused):
            svc.xuli(player, self.tw, start, 811, support.MORNING)
        with self.assertRaises(svc.Refused):
            svc.xuli(player, self.tw, stop, 8201, support.MORNING)
        svc.xuli(player, self.tw, stop, 811, support.MORNING)
        self.assertFalse(player.b1_skill_runtime)
        with self.assertRaises(svc.Refused):
            svc.xuli(player, self.tw, stop, 811, support.MORNING)
        self.assertEqual(data, before)
        self.assertFalse(player.combat.deadlines)


class Skills(unittest.IsolatedAsyncioTestCase):
    """Use the P6 temporary database harness and World.change_locked."""
    setUpClass = classmethod(support.TradeCase.setUpClass.__func__)
    tearDown = support.TradeCase.tearDown
    player = support.TradeCase.player
    edit = support.TradeCase.edit
    base = support.TradeCase.base
    count = support.TradeCase.count
    state = support.TradeCase.state
    relogin = support.TradeCase.relogin

    async def asyncSetUp(self):
        await support.TradeCase.asyncSetUp(self)
        self.book_bag = books.SecretBookBag.load(self.tw)
        # Also run in the isolated module worktree before registration.
        self.enterContext(patch.object(task_items, 'CATALOG', SCHEMA))

    def connect(self, char, document):
        player = support.TradeCase.connect(self, char, document)
        player.actor.body.school = char.school
        player.view = SimpleNamespace(epoch=1)
        player.combat = SimpleNamespace(dead=False)
        player.b1_skill_runtime = {}
        return player

    async def load(self, char, guid, base):
        data = defaults(char, guid, support.HOST)
        data['base'].update(base, exp=self.tw.level_start(char.level))

        def restore(state):
            props.restore(state)
            self.normal_items.initialize(state)
            self.book_bag.initialize(state)
            equipment.initialize(state, self.tw)
            growth.initialize(state, self.tw)
            qinggong.initialize(state, self.tw, self.now)
            mounts.initialize(state, self.tw, char.spaceno, self.now)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=restore)

    async def call(self, player, name, *args):
        values, _ = decode_args(encode_args(list(args), {}))
        old = len(player.session.sent)
        await member.ROUTES[name].handler(player.session, name, values)
        replies = [(key, support.text(data)) for key, data in player.session.sent[old:]
                   if key != 'properties']
        return replies[-1] if replies else None

    async def fails(self, player, name, code, *args):
        before, version = self.state(player), player.actor.properties.revision
        rpc, values = await self.call(player, name, *args)
        expected = member._reply(name, code, {})
        self.assertEqual((rpc, *values), expected)
        self.assertEqual(self.state(player), before)
        self.assertEqual(player.actor.properties.revision, version)

    async def grant(self, player, no, count=1, *, book=False, bind=0):
        bag = self.book_bag if book else self.normal_items
        await self.edit(player, lambda state: bag.grant(state, no, count, bind=bind))
        return next(k for k, item in task_items.item_entries(self.state(player)[item_routing.destination(self.tw, no)])
                    if item['No'] == no and item.get('bind', 0) == bind)

    async def activate(self, player, no, level=1, enhanced=0):
        await self.grant(player, no, book=True)

        def active(state):
            self.assertEqual(books.activate(state, self.tw, no), 0)
            book = next(v for v in books._book_items(state[books.BOOK_ROOT]).values() if v['No'] == no)
            book.update(level=level, enhance_level=enhanced)

        await self.edit(player, active)
        return next(k for k, item in books._book_items(self.state(player)[books.BOOK_ROOT]).items()
                    if item['No'] == no)

    async def test_cash_then_rank_once_and_restart(self):
        fee = self.tw.get('skill_intensify_setting', 1)['gold_consumption']
        p = await self.player(level=69, gold=fee)
        await self.fails(p, RANK, svc.EXP, 3201, 0)
        await self.fails(p, GOLD, svc.GOLD, 3201, 0, 10)
        await self.fails(p, GOLD, svc.INVALID_SKILL, 3201, 3, 1)
        await self.fails(p, GOLD, svc.SKILL_ID, 1201, 0, 1)
        self.assertEqual(await self.call(p, GOLD, 3201, 0, 1),
                         ('rpc_skill_manager', ['intensify_by_gold', 0, {}]))
        self.assertEqual(self.base(p)['gold'], 0)
        self.assertEqual(await self.call(p, RANK, 3201, 0),
                         ('rpc_skill_manager', ['skill_intensify', 0, {}]))
        await self.fails(p, RANK, svc.EXP, 3201, 0)
        again = await self.relogin(p)
        skill = self.state(again)['skills'][3201]
        self.assertEqual((skill['intensify_level_0'], skill['intensify_exp_0']), (1, 0))
        self.assertEqual(self.base(again)['gold'], 0)

    async def test_only_the_selected_pill_and_exact_frame_replay(self):
        p = await self.player(level=69)
        key = await self.grant(p, 329001, 2)
        other = await self.grant(p, 301401)
        await self.fails(p, ITEM, svc.STUFF, 3201, 2, other)
        p.session.session_id = p.session.char.id.hex()
        p.session.frame_number = 1
        first = await self.call(p, ITEM, 3201, 2, key)
        self.assertEqual(first[1][1], 0)
        rev = p.actor.properties.revision
        self.assertEqual(await self.call(p, ITEM, 3201, 2, key), first)
        await self.fails(p, ITEM, svc.quotes.INVALID, 3201, 1, key)
        self.assertEqual(p.actor.properties.revision, rev)
        self.assertEqual(self.count(p, 329001), 1)
        self.assertEqual(self.count(p, 301401), 1)

    async def test_skill_level_and_rebirth_gate(self):
        p = await self.player(level=19)
        await self.fails(p, GOLD, svc.PLAYER_LEVEL, 3201, 0, 1)
        p = await self.player(level=129)
        await self.edit(p, lambda s: s['skills'][3201].update(intensify_level_1=6))
        await self.fails(p, GOLD, svc.PLAYER_LEVEL, 3201, 1, 1)
        await self.edit(p, lambda s: s['skills'][3201].update(intensify_level_1=8))
        await self.fails(p, GOLD, svc.PLAYER_LEVEL, 3201, 1, 1)

    async def test_acupoint_needs_real_task_and_upgrade_spends_once(self):
        row = self.tw.get('acupoints', 2)
        p = await self.player(level=69, gold=row['upgrade_cost_2'])
        await self.fails(p, 'acupoint_upgrade', svc.LOCKED, 2)
        await self.fails(p, 'acupoint_unlock', svc.TASK, 2)
        await self.edit(p, lambda s: s.update(treasure_data={'mine_count_day': 1}))
        self.assertEqual(await self.call(p, 'acupoint_unlock', 1), ('rpc_acupoint', ['unlock', 0, {}]))
        await self.fails(p, 'acupoint_upgrade', svc.TASK, 1)

        def finish_round(state):
            state[cycled_tasks.CYCLED] = {}
            entry = cycled_tasks.refresh_day(state, self.tw, self.now)
            entry['total_cnt'] = self.tw.get('loop_task', entry['No'])['loop_num_in_each_round']

        await self.edit(p, finish_round)
        self.assertEqual(await self.call(p, 'acupoint_unlock', 2), ('rpc_acupoint', ['unlock', 0, {}]))
        await self.fails(p, 'acupoint_unlock', svc.UNLOCK, 2)
        self.assertEqual(await self.call(p, 'acupoint_upgrade', 2), ('rpc_acupoint', ['upgrade', 0, {}]))
        self.assertEqual(self.base(p)['gold'], 0)
        await self.fails(p, 'acupoint_upgrade', svc.GOLD, 2)
        again = await self.relogin(p)
        state = self.state(again)
        self.assertEqual(state[props.ACU][2]['level'], 2)
        self.assertEqual(svc.source_totals(state, self.tw)['acupoints']['VQI'],
                         row['upgrade_award_num_2'][1])

    async def test_anqi_ownership_and_slot(self):
        p = await self.player(level=69)
        key = await self.grant(p, 902001)
        await self.fails(p, 'rpc_anqi_equip', svc.ANQI_LACK, 1, 902002, key)
        await self.fails(p, 'rpc_anqi_equip', svc.ANQI_LACK, 2, 902001, key)
        self.assertEqual(await self.call(p, 'rpc_anqi_equip', 1, 902001, key), ('anqi_equip', [0, {}]))
        self.assertEqual(self.state(p)['anqi_data']['slot_1']['ID'], key)
        self.assertEqual(self.count(p, 902001), 1)

    async def test_steps_are_atomic_while_two_requests_compete(self):
        row = self.tw.get('memory_wuxue_cost', '0_1_1')
        p = await self.player(level=69, gold=row['cost_gold'])
        await self.fails(p, STEP, svc.STEP_STUFF, 0, 1)
        await self.grant(p, row['cost_stuff_no'], row['cost_stuff_num'])
        await self.fails(p, STEP, svc.STAGE, 0, 2)
        await self.fails(p, STEP, svc.STAGE, 2, 1)
        await self.fails(p, GRADE, svc.STEPS, 2)
        a, b = await asyncio.gather(self.call(p, STEP, 0, 1), self.call(p, STEP, 0, 1))
        self.assertCountEqual([a[1][0]['errcode'], b[1][0]['errcode']], [0, svc.STEP_GOLD])
        self.assertEqual(self.base(p)['gold'], 0)
        self.assertEqual(self.count(p, row['cost_stuff_no']), 0)
        again = await self.relogin(p)
        state = self.state(again)
        self.assertEqual(state[props.MEMORY]['wuxue_level'], {0: {1: 1}})
        expected = self.tw.get('memory_wuxue_prop_v1', '3_0_1_1')
        self.assertEqual(svc.source_totals(state, self.tw)['memory_wuxue'],
                         {k: expected[k] for k in expected['valid_attrs']})

    async def test_role_level_and_advanced_training(self):
        p = await self.player(level=68)
        await self.fails(p, STEP, svc.ENTRY, 0, 1)
        p = await self.player(level=69)
        row = self.tw.get('memory_wuxue_cost', '1_1_1')
        await self.grant(p, row['cost_stuff_no'], row['cost_stuff_num'])
        self.assertEqual(await self.call(p, STEP, 1, 1),
                         ('memory_do_event', [dict(event='e_memory_shengduan', errcode=0,
                                                   data={'stage_no': 1})]))
        self.assertEqual(self.state(p)[props.MEMORY]['wuxue_level'][1][1], 1)

    async def test_grade_consumes_current_stage_and_high_entry_stays_closed(self):
        p = await self.player(level=129)
        row = self.tw.get('memory_wuxue_upgrade', '3_1')
        await self.edit(p, lambda s: s[props.MEMORY].update(wuxue_level={0: {1: row['need_step']}}))
        await self.fails(p, GRADE, svc.STAGE, 3)
        await self.fails(p, GRADE, svc.GRADE_STUFF, 2)
        await self.grant(p, row['cost_stuff_no'], row['cost_stuff_num'])
        self.assertEqual((await self.call(p, GRADE, 2))[1][0]['errcode'], 0)
        self.assertEqual(self.state(p)[props.MEMORY]['stage'], 2)
        self.assertEqual(self.count(p, row['cost_stuff_no']), 0)
        await self.fails(p, GRADE, svc.STAGE, 2)
        await self.edit(p, lambda s: s[props.MEMORY].update(stage=8))
        await self.fails(p, GRADE, svc.ENTRY, 9)

    async def test_holes_require_previous_slot_and_full_ring(self):
        p = await self.player(level=129)
        row = self.tw.get('memory_wuxue_hole', '3_1_1')
        await self.fails(p, SLOT, svc.INLAY_STUFF, 1)
        await self.grant(p, row['cost_stuff_no'], row['cost_stuff_num'])
        await self.fails(p, SLOT, svc.PREREQ, 2)
        self.assertEqual(await self.call(p, SLOT, 1),
                         ('memory_do_event', [dict(event='e_memory_inlay', errcode=0,
                                                   data={'hole_idx': 1})]))
        await self.fails(p, SLOT, svc.PREREQ, 1)
        self.assertEqual(self.state(p)[props.MEMORY]['slots'], {1: 1})
        await self.edit(p, lambda s: s[props.MEMORY].update(slots={k: 4 for k in range(1, 11)}))
        await self.fails(p, SLOT, svc.ENTRY, 1)

    async def test_teaching_needs_accepted_cast_in_the_same_epoch_and_consumes_it(self):
        p = await self.player(level=69)
        await self.fails(p, svc.TEACH, svc.SPACE)
        scene, patterns, _ = svc._LESSONS[p.actor.body.school]
        p.actor.body.spaceno = scene
        await self.fails(p, svc.TEACH, svc.STEPS)
        svc.note_cast(p, patterns[0][0], self.now)
        p.view.epoch += 1
        await self.fails(p, svc.TEACH, svc.STEPS)
        svc.note_cast(p, patterns[0][0], self.now)
        self.assertIsNone(await self.call(p, svc.FAIL, 1, False))
        await self.fails(p, svc.TEACH, svc.STEPS)
        svc.note_cast(p, patterns[0][0], self.now)
        self.assertEqual(await self.call(p, svc.TEACH),
                         ('rpc_slot_skill_get_rewards', [0, {'level': 1}]))
        await self.fails(p, svc.TEACH, svc.STEPS)
        self.assertEqual(self.count(p, 322004, bind=1), 50)
        self.assertEqual(self.count(p, 322005, bind=1), 5)
        self.assertEqual(self.state(await self.relogin(p))[props.MEMORY]['teach_stage'], 1)

    async def test_enlightenment_debits_all_three_or_none_then_refunds_exactly_once(self):
        no = 320012
        row = self.tw.get('secret_book_dunwu', f'{no}_1')
        book = self.tw.get('secret_book', no)
        amount = row['upgrade_money'][1]
        p = await self.player(level=129, gold=amount)
        key = await self.activate(p, no)
        await self.fails(p, ENLIGHTEN, books.E_SECRET_BOOK_CANNOT_ENHANCE, key)
        level = book['enhanced_secret_level'][row['enhanced_level'] - 1]
        await self.edit(p, lambda s: s[books.BOOK_ROOT][key].update(level=level, enhance_level=level))
        materials = list(zip(row['upgrade_stuff_no'], row['upgrade_stuff_num']))
        for stuff, count in materials[:-1]:
            await self.grant(p, stuff, count)
        await self.fails(p, ENLIGHTEN, books.E_SECRET_BOOK_NO_ENOUGH_PIECE, key)
        await self.grant(p, *materials[-1])
        self.assertEqual(await self.call(p, ENLIGHTEN, key), ('rpc_secret_book_operation_back', [15, 30101, {}]))
        self.assertEqual(self.base(p)['gold'], 0)
        self.assertEqual(self.state(p)[books.BOOK_ROOT][key]['dunwu_level'], 1)
        self.assertEqual(svc.source_totals(self.state(p), self.tw)['dunwu_collection'], 1)
        again = await self.relogin(p)
        self.assertEqual(await self.call(again, ENLIGHTEN + '_revert', key),
                         ('rpc_secret_book_operation_back', [18, 30101, {}]))
        self.assertEqual(self.state(again)[books.BOOK_ROOT]['dunwu_total_times'], 0)
        for no, count in zip(row['upgrade_stuff_no'], row['return_number']):
            self.assertEqual(self.count(again, no, 1), count)
            self.assertEqual(self.count(again, no), 0)
        await self.fails(again, ENLIGHTEN + '_revert', books.E_SECRET_BOOK_CANNOT_ENHANCE, key)

    async def test_refine_only_confirmed_server_rolls_and_insufficient_pieces_undo_gold(self):
        no = 320012
        row = self.tw.get('secret_book', no)
        price = svc.quotes.book_refine_spec(self.tw, no)
        p = await self.player(level=129, gold=price['gold'])
        key = await self.activate(p, no, row['level'], row['level'])
        confirm = 'rpc_secret_book_comfirm_refine'
        await self.fails(p, confirm, svc.REFINE_FAILED, key)
        await self.fails(p, 'rpc_secret_book_refine', books.E_SECRET_BOOK_NO_ENOUGH_PIECE, key)
        await self.grant(p, *price['pieces'], book=True)
        self.assertEqual((await self.call(p, 'rpc_secret_book_refine', key))[1], [6, 30101, {}])
        self.assertEqual(self.base(p)['gold'], 0)
        book = self.state(p)[books.BOOK_ROOT][key]
        self.assertFalse(book['refine_attr'])
        roll = book['temp_refine_attr']
        self.assertTrue(roll)
        self.assertEqual(len(roll) % 2, 0)
        options = {k: (a, b) for k, a, b, _ in price['options']}
        for no, value in zip(roll[::2], roll[1::2]):
            low, high = options[no]
            self.assertTrue(low <= value <= high)
        self.assertEqual((await self.call(p, confirm, key))[1], [7, 30101, {}])
        await self.fails(p, confirm, svc.REFINE_FAILED, key)
        self.assertEqual(self.state(p)[books.BOOK_ROOT][key]['refine_attr'], roll)
        again = await self.relogin(p)
        own = again.actor.properties.snapshot_root(books.BOOK_ROOT, View.OWNER)[key]
        self.assertEqual(own['refine_attr'][::2],
                         [self.tw.get('attr_name_consts', no)['prop_name_en'] for no in roll[::2]])
        self.assertEqual(own['refine_attr'][1::2], roll[1::2])
        state = self.state(again)
        self.assertFalse(svc.refine_bonuses(state, self.tw))
        state[books.BOOK_ROOT][key]['equiped'] = 1
        self.assertEqual(sum(svc.refine_bonuses(state, self.tw).values()), sum(roll[1::2]))

    async def test_school_conversion_single_book_replay_and_paired_books(self):
        p = await self.player(level=129)
        await self.edit(p, lambda s: s['base'].update(school_change_info={'last_main_school': 1}))
        old = await self.activate(p, 320001, level=2)
        new_no, scroll, count = svc.quotes.school_books(self.tw, 1, 3)[320001]
        self.assertEqual((new_no, scroll, count), (320012, 301644, 150))
        await self.grant(p, scroll, count - 1)
        await self.fails(p, SWAP + '_with_No', svc.NO_SCROLL, old, new_no)
        await self.grant(p, scroll)
        self.assertEqual((await self.call(p, SWAP + '_with_No', old, new_no))[1], [11, 30101, {}])
        self.assertEqual(self.state(p)[books.BOOK_ROOT][old]['No'], new_no)
        self.assertEqual(self.count(p, scroll), 0)
        await self.fails(p, SWAP + '_with_No', svc.NO_CHANGE, old, new_no)
        key = await self.activate(p, 320001)
        await self.grant(p, scroll, count)
        await self.fails(p, SWAP + '_with_No', svc.NO_CHANGE, key, new_no)
        self.assertEqual((await self.call(p, SWAP, old, key))[1], [11, 30101, {}])
        records = self.state(await self.relogin(p))[books.BOOK_ROOT]
        self.assertEqual((records[old]['level'], records[key]['level']), (1, 2))
        self.assertEqual(self.count(p, scroll), 0)

    async def test_bound_and_free_single_and_multi_are_disjoint(self):
        p = await self.player(level=129)
        no, other = 321001, 321035
        free = await self.grant(p, no, 2, book=True)
        bound = await self.grant(p, no, 2, book=True, bind=1)
        free_other = await self.grant(p, other, 1, book=True)
        bound_other = await self.grant(p, other, 1, book=True, bind=1)
        await self.fails(p, BOUND, svc.NO_BOUND, free, 1)
        await self.fails(p, FREE, svc.NO_FREE, no, 3)
        await self.fails(p, BOUND + '_multi', svc.NO_BOUND, {bound: 1, free_other: 1})
        await self.fails(p, FREE + '_multi', svc.NO_FREE, {no: 1, other: 2})
        self.assertEqual((await self.call(p, BOUND, bound, 1))[1], [10, 0, {}])
        self.assertEqual((await self.call(p, FREE, no, 1))[1], [9, 0, {}])
        self.assertEqual((await self.call(p, BOUND + '_multi', {bound: 1, bound_other: 1}))[1],
                         [17, 0, {}])
        self.assertEqual((await self.call(p, FREE + '_multi', {no: 1, other: 1}))[1], [16, 0, {}])
        first = self.tw.get('secret_book_piece_points', no)['repay_score']
        second = self.tw.get('secret_book_piece_points', other)['repay_score']
        self.assertEqual(self.base(p)['secret_book_point_zhen'], 2 * first)
        self.assertEqual(self.base(p)['secret_book_point_fan'], second)
        self.assertEqual(self.count(p, 301401, bind=1), 2 * first + second)
        await self.fails(p, FREE, svc.NO_FREE, no, 1)

    async def test_box_without_a_real_publisher_cannot_grant_items(self):
        p = await self.player(level=129)
        box = next(n for n in self.tw.rows['bao_xia_bang_kai']
                   if p.actor.body.school in self.tw.get('stuff_items', n)['school_require'])
        key = await self.grant(p, box)
        await self.fails(p, svc.BOX, 260009, p.session.char.id, support.HOST, box, 1, key)
