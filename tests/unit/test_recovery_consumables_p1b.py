"""P1-B recovery, quick-drug, auto-use and ordinary box consumables on real TW data."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities.avatar_members import imp_player_setting, imp_quick_drug, imp_stacks
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import consumables, equipment, growth, item_settings, mail, recovery, stacks
from hjyy.services.combat import Combat
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.recovery import TIMERS
from hjyy.sync.schema import View


class ConsumablesHarness(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def make_state(self, level=1):
        state = dict(base=dict(school=1, level=level, exp=self.tw.level_start(level)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        self.items.initialize(state)
        recovery.advance(state, self.tw, 1000, login=True)
        return state

    def add(self, state, no, count):
        self.items.grant(state, no, count)
        from hjyy.services.item_routing import destination
        return next(key for key, entry in item_entries(state[destination(self.tw, no)]) if entry['No'] == no)

    def bag(self, props):
        return props.snapshot_root(NORMAL_BAG, View.STORE)

    def wrap(self, props, key):
        return self.bag(props)[key]['wrap_count']

    def make_world(self, props):
        class World:
            def __init__(self):
                self.tw = self_cls.tw
                self.props = props
                self.flushed = 0
                self.receipts = []
                self.players = {}
                self.app = SimpleNamespace(
                    db=SimpleNamespace(delivered=AsyncMock()),
                    config=SimpleNamespace(catalog_items=True, level_cap=None),
                )
                self.app.world = self

            async def change_locked(self, player, operation, mutate, *, extra_commit=None):
                with self.props.edit() as state:
                    result = mutate(state)
                    growth.recalculate(state, self.tw)
                    recovery.cancel_on_death(state, self.tw)
                    item_settings.validate(state, self.tw)
                    self_cls.items.validate(state)
                receipt = f'receipt-{len(self.receipts)}'
                self.receipts.append((operation, receipt))
                return receipt

            async def flush_owner(self, player):
                self.flushed += 1

        self_cls = self
        return World()

    def make_player(self, state):
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        world = self.make_world(props)
        session = SimpleNamespace(
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()), state='IN_GAME',
            app=world.app, log=Mock(), is_simulator=False,
            entity=SimpleNamespace(guid=1),
        )
        actor = SimpleNamespace(
            properties=props, body=SimpleNamespace(spaceno=74, level=state['base']['level']),
            entity=SimpleNamespace(wire_id=b'id'), sync=Mock(), guid=1,
        )
        player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False,
            combat=Combat(), view=SimpleNamespace(epoch=1), manual_epoch=None,
        )
        world.players[1] = player
        return world, player, props, session

    def fill_bag(self, state, count=39, excluded=()):
        excluded = {397133, 500326, 3112025, 339886, 500322, 505385,
                    3188058, 3188059, 3188060, 3188061,
                    3391384, 3391385, 3391386, *excluded}
        used = []
        for no, row in sorted(self.tw.rows['stuff_items'].items()):
            if len(used) >= count:
                break
            if (row.get('wraplimit') == 1 and row.get('type') == 3
                    and row.get('subtype') != 3 and no not in excluded
                    and mail.item_kind(self.tw, no) == 'normal'):
                self.items.grant(state, no, 1)
                used.append(no)
        self.assertEqual(len(used), count)
        self.assertEqual(len(list(item_entries(state[NORMAL_BAG]))), count)
        return used

    def prefs(self, *groups, level=1):
        values = {}
        for name, slots in groups:
            held = {no for no in slots if no > 0}
            values.update(item_settings.updated(
                self.tw, name, [1, 0.5, list(slots)], level, held, values))
        return values


class Routes(ConsumablesHarness):
    def test_quick_drug_and_choose_box_routes_are_registered_in_their_own_member(self):
        registry = Registry().current
        self.assertEqual(set(registry.modules['imp_quick_drug']),
                         {'rpc_set_quick_drug', 'rpc_use_stuff_multi_by_choose_reward'})
        self.assertEqual(registry.by_name['rpc_set_quick_drug'].arity, (1,))
        self.assertEqual(registry.by_name['rpc_set_quick_drug'].requires, 'catalog')
        choose = registry.by_name['rpc_use_stuff_multi_by_choose_reward']
        self.assertEqual(choose.arity, (3,))
        self.assertEqual(choose.requires, 'catalog')
        self.assertNotIn('rpc_set_quick_drug', registry.modules['imp_player_setting'])
        self.assertNotIn('rpc_use_stuff_multi_by_choose_reward',
                         registry.modules['imp_player_setting'])


class Foods(ConsumablesHarness):
    async def test_nine_formerly_rejected_foods_consume_and_heal_over_time(self):
        foods = (314002, 314003, 314004, 314005, 314006, 314007, 314008,
                 326107, 326109)
        for no in foods:
            with self.subTest(no=no):
                row = self.tw.rows['stuff_items'][no]
                self.assertTrue(recovery.supports(self.tw, row))
                level = row.get('level_require') or 1
                state = self.make_state(level)
                resource = 'HP' if row['subtype'] == 13 else 'MP'
                state['attr'][resource] = 1
                key = self.add(state, no, 2)
                world, player, props, session = self.make_player(state)
                with patch('hjyy.services.recovery.wall_ms', return_value=1000):
                    self.assertTrue(await recovery.use_locked(world, player, key, 1))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, 0, {'No': no}))
                self.assertEqual(self.wrap(props, key), 1)
                self.assertEqual(props.snapshot_root('attr', View.OWNER)[resource], 1)
                self.assertIn(row['subtype'], props.snapshot_root(TIMERS, View.STORE))
                maximum = props.snapshot_root('attr', View.OWNER)[resource + '_MAX']
                per_second = row['hp_recover_per_sec' if resource == 'HP' else 'mp_recover_per_sec']
                with patch('hjyy.services.recovery.wall_ms', return_value=4000):
                    await recovery.tick(world, player)
                self.assertEqual(props.snapshot_root('attr', View.OWNER)[resource],
                                 min(maximum, 1 + 3 * per_second))

    async def test_food_level_gate_uses_missing_level_require_as_one(self):
        state = self.make_state(1)
        key = self.add(state, 314002, 1)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            await recovery.use_locked(world, player, key, 1)
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, recovery.LOW_LEVEL, {'No': 314002}))
        self.assertEqual(props.snapshot(View.STORE), before)
        # 326107 has no level_require and is usable at level 1.
        state = self.make_state(1)
        row = self.tw.rows['stuff_items'][326107]
        self.assertIsNone(row.get('level_require'))
        state['attr']['HP'] = 1
        key = self.add(state, 326107, 1)
        world, player, props, session = self.make_player(state)
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            self.assertTrue(await recovery.use_locked(world, player, key, 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 326107}))

    async def test_buff_foods_apply_effects_and_consume_one_stack_atomically(self):
        for no, level, buff_no in ((313050, 30, 19020), (314059, 1, 18005)):
            with self.subTest(no=no):
                row = self.tw.rows['stuff_items'][no]
                self.assertEqual(row['subtype'], 26)
                self.assertTrue(recovery.supports(self.tw, row))
                state = self.make_state(level)
                key = self.add(state, no, 2)
                world, player, props, session = self.make_player(state)
                self.assertTrue(await recovery.use_locked(world, player, key, 1))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, 0, {'No': no}))
                buffs = props.snapshot_root('buffs_data', View.OWNER)
                self.assertIn(str(buff_no), buffs['oc_buffs'])
                self.assertIn(buff_no, player.combat.effects)
                self.assertEqual(self.wrap(props, key), 1)
                # Only one serving is allowed at a time.
                before = props.snapshot(View.STORE)
                self.assertTrue(await recovery.use_locked(world, player, key, 2))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, stacks.BAD_COUNT, {'No': no}))
                self.assertEqual(props.snapshot(View.STORE), before)
        # 313050 requires level 30; 314059 is level 1.
        state = self.make_state(1)
        key = self.add(state, 313050, 1)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        self.assertTrue(await recovery.use_locked(world, player, key, 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, recovery.LOW_LEVEL, {'No': 313050}))
        self.assertEqual(props.snapshot(View.STORE), before)


class NaturalRecovery(ConsumablesHarness):
    async def test_regen_heals_five_percent_every_two_seconds_and_clamps_to_max(self):
        state = self.make_state(1)
        state['attr']['HP'] = 10
        state['attr']['MP'] = 10
        world, player, props, session = self.make_player(state)
        now = 1000
        with patch('hjyy.services.recovery.wall_ms', side_effect=lambda: now):
            await recovery.tick(world, player)
            attr = props.snapshot_root('attr', View.OWNER)
            hp_max, mp_max = attr['HP_MAX'], attr['MP_MAX']
            hp_gain, mp_gain = max(1, hp_max // 20), max(1, mp_max // 20)
            self.assertEqual((attr['HP'], attr['MP']), (10, 10))
            now = 2999
            await recovery.tick(world, player)
            attr = props.snapshot_root('attr', View.OWNER)
            self.assertEqual((attr['HP'], attr['MP']), (10, 10))
            expected_hp, expected_mp = 10, 10
            for step in range(25):
                now = 3000 + step * 2000
                await recovery.tick(world, player)
                expected_hp = min(hp_max, expected_hp + hp_gain)
                expected_mp = min(mp_max, expected_mp + mp_gain)
                attr = props.snapshot_root('attr', View.OWNER)
                self.assertEqual((attr['HP'], attr['MP']), (expected_hp, expected_mp))
                self.assertLessEqual(attr['HP'], hp_max)
                self.assertLessEqual(attr['MP'], mp_max)
            self.assertEqual((attr['HP'], attr['MP']), (hp_max, mp_max))
            revision, flushed = props.revision, world.flushed
            now += 2000
            await recovery.tick(world, player)
            self.assertEqual((props.revision, world.flushed), (revision, flushed))

    async def test_regen_stops_in_battle_death_and_resets_baseline(self):
        # Battle freezes regeneration and resets the interval on leaving it.
        state = self.make_state(1)
        state['attr']['HP'] = 10
        state['attr']['MP'] = 10
        world, player, props, _ = self.make_player(state)
        now = 1000
        with patch('hjyy.services.recovery.wall_ms', side_effect=lambda: now):
            await recovery.tick(world, player)
            now = 3000
            await recovery.tick(world, player)
            hp_after_one = props.snapshot_root('attr', View.OWNER)['HP']
            self.assertGreater(hp_after_one, 10)
            player.combat.in_battle = True
            now = 5000
            await recovery.tick(world, player)
            now = 7000
            await recovery.tick(world, player)
            self.assertEqual(props.snapshot_root('attr', View.OWNER)['HP'], hp_after_one)
            player.combat.in_battle = False
            now = 8000
            await recovery.tick(world, player)
            self.assertEqual(props.snapshot_root('attr', View.OWNER)['HP'], hp_after_one)
            now = 9000
            await recovery.tick(world, player)
            self.assertGreater(props.snapshot_root('attr', View.OWNER)['HP'], hp_after_one)
        # Dead flag and zero HP both stop natural recovery.
        state = self.make_state(1)
        state['attr']['HP'] = 10
        state['attr']['MP'] = 10
        world, player, props, _ = self.make_player(state)
        player.combat.dead = True
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            await recovery.tick(world, player)
        with patch('hjyy.services.recovery.wall_ms', return_value=4000):
            await recovery.tick(world, player)
        attr = props.snapshot_root('attr', View.OWNER)
        self.assertEqual((attr['HP'], attr['MP']), (10, 10))
        state = self.make_state(1)
        state['attr']['HP'] = 0
        state['attr']['MP'] = 10
        world, player, props, _ = self.make_player(state)
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            await recovery.tick(world, player)
        with patch('hjyy.services.recovery.wall_ms', return_value=4000):
            await recovery.tick(world, player)
        attr = props.snapshot_root('attr', View.OWNER)
        self.assertEqual(attr['HP'], 0)
        self.assertEqual(attr['MP'], 10)


class AutoUse(ConsumablesHarness):
    async def test_auto_drug_in_battle_uses_first_priority_slot_once_per_cooldown(self):
        state = self.make_state(160)
        state['attr']['HP'] = 10
        state['attr']['MP'] = 10
        first = self.add(state, 315000, 2)
        second = self.add(state, 315012, 1)
        magic = self.add(state, 316001, 2)
        food = self.add(state, 313001, 2)
        state[item_settings.DATA] = self.prefs(
            ('rpc_set_drug_blood', [315000, 315012, -1, -1]),
            ('rpc_set_drug_magic', [316001, -1, -1, -1]),
            ('rpc_set_food_blood', [313001, -1, -1, -1]),
            level=160,
        )
        world, player, props, _ = self.make_player(state)
        player.combat.in_battle = True
        now = 1000
        with patch('hjyy.services.recovery.wall_ms', side_effect=lambda: now):
            await recovery.tick(world, player)
            timers = props.snapshot_root(TIMERS, View.STORE)
            self.assertEqual(set(timers), {15, 16})
            self.assertEqual(timers[15]['No'], 315000)
            self.assertEqual(timers[16]['No'], 316001)
            self.assertEqual(self.wrap(props, first), 1)
            self.assertEqual(self.wrap(props, second), 1)
            self.assertEqual(self.wrap(props, magic), 1)
            self.assertEqual(self.wrap(props, food), 2)
            now = 1100
            await recovery.tick(world, player)
            self.assertEqual(self.wrap(props, first), 1)
            self.assertEqual(self.wrap(props, second), 1)
            self.assertEqual(self.wrap(props, magic), 1)
            self.assertEqual(self.wrap(props, food), 2)

    async def test_auto_food_out_of_battle_uses_food_not_drug_and_respects_cooldown(self):
        state = self.make_state(1)
        state['attr']['HP'] = 10
        state['attr']['MP'] = 10
        hp_food = self.add(state, 313001, 2)
        mp_food = self.add(state, 314001, 2)
        drug = self.add(state, 315000, 2)
        state[item_settings.DATA] = self.prefs(
            ('rpc_set_food_blood', [313001, -1, -1, -1]),
            ('rpc_set_food_magic', [314001, -1, -1, -1]),
            ('rpc_set_drug_blood', [315000, -1, -1, -1]),
        )
        world, player, props, _ = self.make_player(state)
        now = 1000
        with patch('hjyy.services.recovery.wall_ms', side_effect=lambda: now):
            await recovery.tick(world, player)
            timers = props.snapshot_root(TIMERS, View.STORE)
            self.assertEqual(set(timers), {13, 14})
            self.assertEqual(self.wrap(props, hp_food), 1)
            self.assertEqual(self.wrap(props, mp_food), 1)
            self.assertEqual(self.wrap(props, drug), 2)
            now = 1100
            await recovery.tick(world, player)
            self.assertEqual(self.wrap(props, hp_food), 1)
            self.assertEqual(self.wrap(props, mp_food), 1)

    async def test_auto_use_is_skipped_at_or_above_threshold(self):
        state = self.make_state(1)
        state['attr']['HP'] = (state['attr']['HP_MAX'] + 1) // 2  # >= 0.5 ratio.
        state['attr']['MP'] = 2500
        key = self.add(state, 313001, 2)
        state[item_settings.DATA] = self.prefs(
            ('rpc_set_food_blood', [313001, -1, -1, -1]),)
        world, player, props, _ = self.make_player(state)
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            await recovery.tick(world, player)
        self.assertEqual(self.wrap(props, key), 2)
        self.assertNotIn(13, props.snapshot_root(TIMERS, View.STORE))


class QuickDrug(ConsumablesHarness):
    async def test_android_drug_settings_refresh_each_slot_after_owner_sync(self):
        state = self.make_state()
        self.add(state, 315000, 1)
        self.add(state, 316001, 1)
        world, _, props, session = self.make_player(state)
        events = []
        session.reply.side_effect = lambda *args: events.append((world.flushed, *args))
        for name, no in (('rpc_set_drug_blood', 315000), ('rpc_set_drug_magic', 316001)):
            await imp_player_setting.set_items(session, name, (0, 0.5, [no]))
        self.assertEqual(events, [(1, 'rpc_set_drug_blood_back', 0, 0),
                                  (2, 'rpc_set_drug_magic_back', 0, 0)])
        data = props.snapshot_root(item_settings.DATA, View.OWNER)
        self.assertEqual((data['drug_blood_1'], data['drug_magic_1']), (315000, 316001))

    async def test_quick_drug_fills_defaults_and_clears_later_duplicate_slots(self):
        # Empty player_setting_data: both groups get all six defaults.
        state = self.make_state(1)
        self.add(state, 315000, 1)
        self.add(state, 316001, 1)
        world, player, props, session = self.make_player(state)
        await imp_quick_drug.set_quick_drug(session, 'rpc_set_quick_drug', ([315000, 316001],))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_set_quick_drug_back', 0, 0))
        data = props.snapshot_root(item_settings.DATA, View.OWNER)
        for prefix, chosen in (('drug_blood', 315000), ('drug_magic', 316001)):
            self.assertIs(data[prefix + '_auto'], False)
            self.assertEqual(data[prefix + '_rat'], 0.5)
            self.assertEqual(data[prefix + '_1'], chosen)
            for slot in (2, 3, 4):
                self.assertEqual(data[prefix + f'_{slot}'], -1)
        item_settings.validate(props.snapshot(View.OWNER), self.tw)

        # Existing groups keep their own flags and duplicates in slots 2..4 clear.
        state = self.make_state(1)
        self.add(state, 315000, 1)
        self.add(state, 316001, 1)
        existing = {}
        existing.update(item_settings.updated(
            self.tw, 'rpc_set_drug_blood', [True, 0.5, [-1, 315000, -1, -1]], 1, {315000}, {}))
        existing.update(item_settings.updated(
            self.tw, 'rpc_set_drug_magic', [False, 0.5, [-1, -1, 316001, -1]], 1, {316001}, {}))
        state[item_settings.DATA] = existing
        world, player, props, session = self.make_player(state)
        await imp_quick_drug.set_quick_drug(
            session, 'rpc_set_quick_drug', ([315000, 316001, 0],))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_set_quick_drug_back', 0, 0))
        data = props.snapshot_root(item_settings.DATA, View.OWNER)
        self.assertTrue(data['drug_blood_auto'])
        self.assertEqual(data['drug_blood_rat'], 0.5)
        self.assertEqual(data['drug_blood_1'], 315000)
        self.assertFalse(data['drug_magic_auto'])
        self.assertEqual(data['drug_magic_1'], 316001)
        for prefix in ('drug_blood', 'drug_magic'):
            for slot in (2, 3, 4):
                self.assertEqual(data[prefix + f'_{slot}'], -1)
        item_settings.validate(props.snapshot(View.OWNER), self.tw)

    async def test_quick_drug_rejects_invalid_selections_without_mutation(self):
        cases = (
            ([315000, -1], None, 'not held'),
            ([313001, -1], 313001, 'wrong subtype'),
            ([315000], 315000, 'not a two-entry list'),
            ([315000, -1, -1, -1], 315000, 'too many entries'),
            ([315000, False], 315000, 'non-integer slot'),
            ([True, -1], 315000, 'bool slot'),
            ({0: 315000, 1: -1}, 315000, 'not a list'),
        )
        for drug_list, held, reason in cases:
            with self.subTest(reason=reason):
                state = self.make_state(1)
                if held:
                    self.add(state, held, 1)
                world, player, props, session = self.make_player(state)
                before = props.snapshot(View.STORE)
                revision = props.revision
                await imp_quick_drug.set_quick_drug(
                    session, 'rpc_set_quick_drug', (drug_list,))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_set_quick_drug_back', 0, 105097))
                self.assertEqual(props.revision, revision)
                self.assertEqual(props.snapshot(View.STORE), before)


class Boxes(ConsumablesHarness):
    async def test_normal_boxes_open_single_and_multi_with_fixed_random_and_currency(self):
        state = self.make_state(1)
        key = self.add(state, 301002, 2)
        world, player, props, session = self.make_player(state)
        with patch('hjyy.services.consumables.randint', side_effect=lambda low, high: low):
            self.assertTrue(await consumables.use_box_locked(world, player, key, 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 301002}))
        self.assertEqual(self.wrap(props, key), 1)
        stacks = {entry['No']: entry['wrap_count'] for _, entry in item_entries(self.bag(props))}
        self.assertEqual(stacks[512003], 4)
        self.assertNotIn(320023, stacks)
        books = props.snapshot_root('secret_book_stuffs_data', View.STORE)
        self.assertEqual([(v['No'], v['wrap_count']) for _, v in item_entries(books)], [(320023, 1)])
        self.assertEqual(props.snapshot_root('base', View.OWNER)['gold'], 10000)

        state = self.make_state(1)
        key = self.add(state, 301002, 2)
        world, player, props, session = self.make_player(state)
        with patch('hjyy.services.consumables.randint', side_effect=lambda low, high: low):
            self.assertTrue(await consumables.use_box_locked(world, player, key, 2))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 301002}))
        self.assertNotIn(key, self.bag(props))
        stacks = {entry['No']: entry['wrap_count'] for _, entry in item_entries(self.bag(props))}
        self.assertEqual(stacks[512003], 8)
        self.assertNotIn(320023, stacks)
        books = props.snapshot_root('secret_book_stuffs_data', View.STORE)
        self.assertEqual([(v['No'], v['wrap_count']) for _, v in item_entries(books)], [(320023, 2)])
        self.assertEqual(props.snapshot_root('base', View.OWNER)['gold'], 20000)

        for no, gold, silver in ((507402, 50000, 1000), (501117, 10000000, 0)):
            with self.subTest(no=no):
                state = self.make_state(1)
                key = self.add(state, no, 1)
                world, player, props, session = self.make_player(state)
                self.assertTrue(await consumables.use_box_locked(world, player, key, 1))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, 0, {'No': no}))
                self.assertNotIn(key, self.bag(props))
                base = props.snapshot_root('base', View.OWNER)
                self.assertEqual(base.get('gold', 0), gold)
                self.assertEqual(base.get('silver', 0), silver)

    async def test_box_count_is_validated_without_mutation(self):
        state = self.make_state(1)
        key = self.add(state, 301002, 1)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        revision = props.revision
        for count in (0, -1, 2, True, 1.0):
            with self.subTest(count=count):
                self.assertTrue(await consumables.use_box_locked(world, player, key, count))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, stacks.BAD_COUNT, {'No': 301002}))
                self.assertEqual(props.revision, revision)
                self.assertEqual(props.snapshot(View.STORE), before)

    async def test_choose_box_grants_selected_indices(self):
        state = self.make_state(1)
        key = self.add(state, 505385, 2)
        world, player, props, session = self.make_player(state)
        await imp_quick_drug.use_choose_reward(
            session, 'rpc_use_stuff_multi_by_choose_reward',
            (key.encode(), 2, {0: 1, 2: 1}))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 505385}))
        self.assertNotIn(key, self.bag(props))
        stacks = {entry['No']: entry['wrap_count'] for _, entry in item_entries(self.bag(props))}
        self.assertEqual(stacks, {3391384: 1, 3391386: 1})

        state = self.make_state(1)
        key = self.add(state, 505357, 1)
        world, player, props, session = self.make_player(state)
        await imp_quick_drug.use_choose_reward(
            session, 'rpc_use_stuff_multi_by_choose_reward',
            (key.encode(), 1, {1: 1}))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 505357}))
        self.assertNotIn(key, self.bag(props))
        stacks = {entry['No']: entry['wrap_count'] for _, entry in item_entries(self.bag(props))}
        self.assertFalse(stacks)
        chef = props.snapshot_root('elite_chef_stuffs_data', View.STORE)
        self.assertEqual([(v['No'], v['wrap_count']) for _, v in item_entries(chef)], [(3188059, 1)])

    async def test_choose_box_rejects_bad_choices_and_ordinary_box_path(self):
        state = self.make_state(1)
        key = self.add(state, 505385, 2)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        revision = props.revision
        cases = (
            ({0: 1}, 2, stacks.BAD_INPUT),
            ({0: 0, 1: 2}, 2, stacks.BAD_INPUT),
            ({0: 1, 1: 1, 2: 1}, 2, stacks.BAD_INPUT),
            ({5: 1}, 1, stacks.BAD_INPUT),
            ({0: 1, 5: 1}, 2, stacks.BAD_INPUT),
            ([], 2, stacks.BAD_INPUT),
            ({0: 3}, 3, stacks.BAD_COUNT),
        )
        for choose, count, expected in cases:
            with self.subTest(choose=choose, count=count):
                await imp_quick_drug.use_choose_reward(
                    session, 'rpc_use_stuff_multi_by_choose_reward',
                    (key.encode(), count, choose))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('rpc_stuff_operation_back', 1, expected, {'No': 505385}))
                self.assertEqual(props.revision, revision)
                self.assertEqual(props.snapshot(View.STORE), before)
        # The ordinary box path must not open a choose-reward box.
        with patch('hjyy.services.consumables.randint', side_effect=lambda low, high: low):
            self.assertTrue(await consumables.use_box_locked(world, player, key, 2))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, stacks.BAD_ITEM, {'No': 505385}))
        self.assertEqual(props.snapshot(View.STORE), before)

    async def test_full_bag_returns_30_atomically_and_keeps_the_box(self):
        state = self.make_state(1)
        self.fill_bag(state, 39)
        key = self.add(state, 397133, 1)
        self.assertEqual(len(list(item_entries(state[NORMAL_BAG]))), 40)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        revision = props.revision
        self.assertTrue(await consumables.use_box_locked(world, player, key, 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, consumables.FULL, {'No': 397133}))
        self.assertEqual(props.revision, revision)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(self.wrap(props, key), 1)
        self.assertEqual(world.receipts, [])
        self.assertEqual(world.flushed, 0)

        state = self.make_state(1)
        self.fill_bag(state, 39)
        key = self.add(state, 505385, 2)
        self.assertEqual(len(list(item_entries(state[NORMAL_BAG]))), 40)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        revision = props.revision
        await imp_quick_drug.use_choose_reward(
            session, 'rpc_use_stuff_multi_by_choose_reward',
            (key.encode(), 1, {0: 1}))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, consumables.FULL, {'No': 505385}))
        self.assertEqual(props.revision, revision)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(self.wrap(props, key), 2)

        # Removing the last box frees its slot, so a one-item choose box fits.
        state = self.make_state(1)
        self.fill_bag(state, 39)
        key = self.add(state, 505357, 1)
        world, player, props, session = self.make_player(state)
        await imp_quick_drug.use_choose_reward(
            session, 'rpc_use_stuff_multi_by_choose_reward',
            (key.encode(), 1, {0: 1}))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 505357}))
        self.assertNotIn(key, self.bag(props))
        stacks = {entry['No']: entry['wrap_count'] for _, entry in item_entries(self.bag(props))}
        self.assertNotIn(3188058, stacks)
        chef = props.snapshot_root('elite_chef_stuffs_data', View.STORE)
        self.assertEqual([(v['No'], v['wrap_count']) for _, v in item_entries(chef)], [(3188058, 1)])

    async def test_consumables_returns_false_for_non_box_items(self):
        state = self.make_state(1)
        key = self.add(state, 313001, 1)
        world, player, props, session = self.make_player(state)
        self.assertFalse(await consumables.use_box_locked(world, player, key, 1))
        self.assertFalse(await consumables.use_box_locked(world, player, 'unknown', 1))
        self.assertEqual(session.reply.await_count, 0)

    async def test_multi_use_routes_recovery_and_boxes_by_item_type(self):
        state = self.make_state(1)
        state['attr']['HP'] = 10
        box = self.add(state, 301002, 1)
        food = self.add(state, 313001, 2)
        world, player, props, session = self.make_player(state)
        with patch('hjyy.services.consumables.randint', side_effect=lambda low, high: low):
            await imp_stacks.arrange(
                session, 'rpc_use_stuff_multi', (box.encode(), 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 301002}))
        self.assertIn('gold', props.snapshot_root('base', View.OWNER))
        with patch('hjyy.services.recovery.wall_ms', return_value=1000):
            await imp_stacks.arrange(
                session, 'rpc_use_stuff_multi', (food.encode(), 1))
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('rpc_stuff_operation_back', 1, 0, {'No': 313001}))
        self.assertEqual(self.wrap(props, food), 1)
        self.assertIn(13, props.snapshot_root(TIMERS, View.STORE))


class AuditRegressions(ConsumablesHarness):
    async def test_real_bound_choose_rewards_enter_bag_with_base_number(self):
        for no, expected in ((391022, 321026), (505231, 363054)):
            with self.subTest(no=no):
                state = self.make_state()
                key = self.add(state, no, 2)
                world, player, props, session = self.make_player(state)
                self.assertEqual(await consumables.use_choose_locked(
                    world, player, key, 2, {0: 2}), stacks.OK)
                root = 'secret_book_stuffs_data' if expected == 321026 else NORMAL_BAG
                entries = list(item_entries(props.snapshot_root(root, View.STORE)))
                self.assertEqual([(v['No'], v['wrap_count'], v['bind']) for _, v in entries], [(expected, 2, 1)])

    async def test_real_random_bound_reward_enters_bag(self):
        state = self.make_state()
        key = self.add(state, 301186, 1)
        world, player, props, session = self.make_player(state)
        with patch('hjyy.services.consumables._randint', return_value=1):
            self.assertTrue(await consumables.use_box_locked(world, player, key))
        self.assertEqual(session.reply.await_args.args[2], stacks.OK)
        entries = {r['No']: r['wrap_count'] for _, r in item_entries(self.bag(props))}
        self.assertEqual(entries, {305003: 1})

    def test_normalization_preserves_known_and_unknown_numbers(self):
        for table in ('stuff_items', 'equips', 'task_stuffs'):
            no = next(n for n in self.tw.rows[table] if type(n) is int and 0 < n < 10_000_000)
            with self.subTest(table=table):
                self.assertEqual(consumables._normalize_item_no(self.tw, no), no)
                self.assertEqual(consumables._normalize_item_no(self.tw, no + 10_000_000), no)
        self.assertEqual(consumables._normalize_item_no(self.tw, 10_000_000), 10_000_000)
        self.assertEqual(consumables._normalize_item_no(self.tw, 99_999_999), 99_999_999)

    async def test_quick_drug_preserves_empty_configured_slot_when_other_changes(self):
        for name, selected, held in (
                ('rpc_set_drug_blood', [315000, 316001], 316001),
                ('rpc_set_drug_magic', [315000, 316001], 315000)):
            with self.subTest(name=name):
                state = self.make_state(40)
                fields = item_settings.FIELDS[name]
                old = selected[0 if name.endswith('blood') else 1]
                state[item_settings.DATA] = {fields[2]: old}
                self.add(state, held, 1)
                world, player, props, session = self.make_player(state)
                await imp_quick_drug.set_quick_drug(session, 'rpc_set_quick_drug', (selected,))
                self.assertEqual(session.reply.await_args.args, ('rpc_set_quick_drug_back', 0, 0))
                self.assertEqual(props.snapshot_root(item_settings.DATA, View.OWNER)[fields[2]], old)
                self.assertIsNone(imp_quick_drug._quick_drug_update(
                    self.tw, selected, 40, {held}, {}))
