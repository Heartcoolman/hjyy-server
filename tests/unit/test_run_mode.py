"""TW MainPlayerService.set_run_mode and reset_run_mode, without a network server."""
from types import SimpleNamespace
from unittest.mock import Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import item_settings
from hjyy.services.movement import Travel
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import replacements
from hjyy.sync.schema import View
from tests.unit.test_recovery_consumables_p1b import ConsumablesHarness

MANUAL = 'rpc_run_set_mode_manually'
TEMP = 'rpc_run_set_mode'


class RunMode(ConsumablesHarness):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.registry = Registry(catalog=RpcCatalog.load(EXPORT)).current

    async def test_manual_switch_and_temporary_reset_send_owner_updates(self):
        self.assertEqual(self.registry.by_index.get(711357959), MANUAL)
        self.assertEqual(self.registry.by_index.get(818193785), TEMP)
        state = self.make_state()
        state['move_data'] = {'run_mode': 0}
        state[item_settings.DATA] = self.prefs(('rpc_set_drug_blood', [315000, -1, -1, -1]))
        world, player, props, session = self.make_player(state)
        player.air = SimpleNamespace(active=False)
        player.travel = Mock(spec=Travel)
        owner = props.join('owner', 1, 1)
        props.sent(props.prepare(owner))
        for method, mode, saved in ((MANUAL, 1, 1), (TEMP, 0, 1), (TEMP, 1, 1), (MANUAL, 0, 0)):
            await self.registry.by_name[method].handler(session, method, [mode])
            batch = props.prepare(owner)
            wire = replacements(props, batch)
            fields = {(tuple(k.svalue for k in p.path), p.name.svalue): p.value.ivalue for p in wire.props}
            self.assertEqual(fields[(b'move_data',), b'run_mode'], mode)
            if method == MANUAL:
                self.assertEqual(fields[(b'player_setting_data',), b'saved_run_mode'], saved)
            prefs = props.snapshot_root(item_settings.DATA, View.STORE)
            self.assertEqual((prefs['saved_run_mode'], prefs['drug_blood_1']), (saved, 315000))
            props.sent(batch)
        self.assertNotIn('move_data', props.snapshot(View.OBSERVER))
        self.assertEqual(world.flushed, 4)
        self.assertEqual(player.travel.reconcile_rate.call_count, 4)
        session.reply.assert_not_awaited()

    async def test_no_write_for_invalid_blocked_or_repeated_requests(self):
        self.assertEqual(self.registry.by_index.get(711357959), MANUAL)
        world, player, props, session = self.make_player(self.make_state())
        player.air = SimpleNamespace(active=False)
        player.travel = Mock(spec=Travel)
        switch = self.registry.by_name[MANUAL].handler
        for value in (-1, 2, True, '1', 1.0):
            await switch(session, MANUAL, [value])
        player.air.active = True
        await switch(session, MANUAL, [1])
        player.air.active = False
        player.combat.in_battle = True
        await switch(session, MANUAL, [1])
        player.combat.in_battle = False
        player.actor.body.spaceno = 21078
        self.assertTrue(self.tw.get('scene_info', 21078)['fb_run'])
        await switch(session, MANUAL, [1])
        self.assertFalse(world.receipts)
        player.travel.reconcile_rate.assert_not_called()
        player.actor.body.spaceno = 74
        await self.registry.by_name[TEMP].handler(session, TEMP, [1])
        self.assertFalse(props.has_root(item_settings.DATA))
        await switch(session, MANUAL, [1])
        await switch(session, MANUAL, [1])
        self.assertEqual(len(world.receipts), 2)
        self.assertEqual(player.travel.reconcile_rate.call_count, 2)
