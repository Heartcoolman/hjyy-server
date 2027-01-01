"""Revival during a boss fight, using the TW scene and revival rules."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from hjyy.services.combat import Combat
from hjyy.services.dungeon import DungeonManager
from hjyy.services.revive import revive
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.tw_data import TwData


class DungeonRevive(unittest.IsolatedAsyncioTestCase):
    async def test_inplace_preserves_item_and_death_until_boss_disengages(self):
        tw = TwData.load()
        scene = tw.get('scene_info', 2040)
        row = tw.get('dead_revive', 1)
        state = {
            'base': {'dead_client_info': {'is_monster': 1, 'killer': 18017}},
            'attr': dict(tw.get('avatar_attrs', '1_1_0'), HP=0),
            NORMAL_BAG: {b'item': {'No': row['i_revive_item'], 'wrap_count': 1}},
        }
        actor = Mock()
        actor.body = SimpleNamespace(spaceno=2040, position=scene['entrance'], yaw=scene['orientation'])
        actor.properties.snapshot_root.side_effect = lambda key, view: state[key]
        session = Mock(reply=AsyncMock())
        session.entity.wire_id = b'hero'
        player = SimpleNamespace(actor=actor, session=session, combat=Combat(dead=True),
                                 lock=asyncio.Lock(), pending=False, travel=None, view=SimpleNamespace(epoch=1))

        def commit(owner, operation, change):
            change(state)

        world = SimpleNamespace(tw=tw, flush_owner=AsyncMock(), change_locked=AsyncMock(side_effect=commit))
        world.dungeons = DungeonManager(world)
        inst = SimpleNamespace(spaceno=2040, destroyed=False, members={b'hero'},
                               members_in_space={b'hero'}, boss_in_combat=True)
        world.dungeons.instances[b'space'] = inst

        async with player.lock:
            self.assertEqual(await revive(world, player, 'revive_inplace', 1), 'boss_in_combat')
        world.change_locked.assert_not_awaited()
        self.assertTrue(player.combat.dead)
        self.assertEqual(state['attr']['HP'], 0)
        self.assertTrue(state['base']['dead_client_info'])
        self.assertEqual(state[NORMAL_BAG][b'item']['wrap_count'], 1)

        inst.boss_in_combat = False
        async with player.lock:
            self.assertIsNone(await revive(world, player, 'revive_inplace', 2))
        actor.stop_run.assert_called_once()
        session.reply.assert_not_awaited()
        self.assertFalse(player.combat.dead)
        self.assertEqual(state['attr']['HP'], state['attr']['HP_MAX'] * row['i_hp_ratio'] // 100)
        self.assertFalse(state['base']['dead_client_info'])
        self.assertFalse(state[NORMAL_BAG])
