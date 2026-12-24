"""TW phone startup and jump cleanup, using the archived C2S and S2C catalog."""
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services.tw_export import EXPORT
from hjyy.sync.schema import View
from tests.unit.test_recovery_consumables_p1b import ConsumablesHarness


class PhoneCleanup(ConsumablesHarness):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.routes = Registry(catalog=RpcCatalog.load(EXPORT)).current.by_name

    async def invoke(self, session, name):
        route = self.routes[name]
        self.assertEqual((route.arity, route.requires), ((0,), 'catalog'))
        await route.handler(session, name, ())

    async def test_login_defaults_are_idempotent_and_pending_sessions_are_ignored(self):
        world, player, props, session = self.make_player(self.make_state())
        before = props.snapshot(View.STORE)
        for method in ('rpc_life_equip_unequip', 'rpc_life_equip_close_umbrella',
                       'rpc_interactcom_stand_up', 'damage_stat_clear_self'):
            await self.invoke(session, method)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertFalse(world.receipts)
        self.assertEqual(session.reply.await_count, 2)
        player.pending = True
        await self.invoke(session, 'damage_stat_clear_self')
        self.assertEqual(session.reply.await_count, 2)

    async def test_life_weapon_and_umbrella_are_separate_and_idempotent(self):
        state = self.make_state()
        state['anqi_data'] = dict(life_equip_no=348034, life_equip_open_umbrella=1)
        world, _, props, session = self.make_player(state)
        await self.invoke(session, 'rpc_life_equip_unequip')
        self.assertEqual(props.snapshot_root('anqi_data', View.STORE),
                         dict(life_equip_no=0, life_equip_open_umbrella=1))
        await self.invoke(session, 'rpc_life_equip_close_umbrella')
        self.assertEqual(props.snapshot_root('anqi_data', View.OWNER),
                         dict(life_equip_no=0, life_equip_open_umbrella=0))
        await self.invoke(session, 'rpc_life_equip_close_umbrella')
        self.assertEqual(world.flushed, 2)
        session.reply.assert_not_awaited()

    async def test_stand_up_clears_current_chair_before_reply(self):
        state = self.make_state()
        state['interactcom'] = {'chair_info': {b'chair': '(0,0,0,0)'}}
        world, _, props, session = self.make_player(state)

        async def check(name, code):
            self.assertEqual(world.flushed, 1)
            self.assertEqual(props.snapshot_root('interactcom', View.OWNER)['chair_info'], {})

        session.reply.side_effect = check
        await self.invoke(session, 'rpc_interactcom_stand_up')
        session.reply.assert_awaited_once_with('rpc_interactcom_stand_up_back', 0)

    async def test_clear_self_flushes_private_details_before_clean_event(self):
        state = self.make_state()
        state['damage_stat_data'] = {
            'xps': {'sum_damage': 1},
            'initiate_skill_data': {'401_0': {'skill_id': 401}},
            'bear_data': {'source_0': {'No': 81022}},
        }
        world, _, props, session = self.make_player(state)

        async def check(name, event):
            self.assertEqual(world.flushed, 1)
            self.assertEqual(props.snapshot_root('damage_stat_data', View.OWNER),
                             {'xps': {'sum_damage': 0}, 'initiate_skill_data': {}, 'bear_data': {}})

        session.reply.side_effect = check
        await self.invoke(session, 'damage_stat_clear_self')
        session.reply.assert_awaited_once_with('damage_stat_do_event',
                                             {'event': 'EVENT_SYNC_PLAYER_CLEAN_STAT', 'data': {}})
        for view in (View.OBSERVER, View.STORE):
            self.assertNotIn('damage_stat_data', props.snapshot(view))
