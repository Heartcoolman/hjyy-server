"""TW 63.1.1.79 server-only draft. Archive and owner/epoch boundaries for Wave 10A."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import chapter, chapter_rules as rules, lunjian_battle as duel
from hjyy.services import p8_renwuzhi as story, story_engine
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import CATALOG
from tests.unit import test_p9d_story_129 as routes


class Contracts(unittest.IsolatedAsyncioTestCase):
    setup_player = routes.TaskRoutes.setup_player
    props = routes.TaskRoutes.props
    call = routes.TaskRoutes.call
    item = routes.TaskRoutes.item

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.routes = Registry(catalog=cls.catalog).current.by_name
        cls.schema = CATALOG

    def test_solo_and_arena_timers_use_different_sources(self):
        for rpc in ('rpc_dmj_single_failed', 'rpc_dmj_single_update_state', 'arena_leave_battle_space'):
            self.assertEqual(self.catalog.get(rpc).directions, ('C2S',))
            self.assertEqual(self.catalog.get(rpc).sampled_arities, ((0, 0),))
            self.assertEqual(self.routes[rpc].arity, (0,))
        self.assertEqual(self.tw.get('dmj_single_param', 1)['gameover_countdown'], 10)
        self.assertEqual(self.tw.get('lunjian', 1)['back_time'], 3)
        self.assertEqual(duel.RESULT_SECONDS, 10)  # LunjianResultUI.__init__:23
        # P15615 returned beside the loaded entrance NPC, at ground height.
        npc = self.tw.get('spaces.s21.npc', 904)
        self.assertEqual((npc['npc_no'], npc['is_loaded']), (417003, 1))
        self.assertLess(math.dist(npc['position'], (680.390, -145.31764, 702.4351)), rules.NPC_RADIUS)

    def test_only_bad_mowen_fetch_uses_the_indoor_entrance(self):
        first, bad = (self.tw.get('tasks', n) for n in (42181, 42185))
        self.assertEqual(first['fetch_space_position'], bad['fetch_space_position'])
        self.assertEqual(story._entry_target(self.tw, first)[:2], (21054, first['fetch_space_position']))
        room = self.tw.get('scene_info', 21045)
        self.assertEqual(story._entry_target(self.tw, bad), (21045, room['entrance'], room['orientation']))
        self.assertLess(math.dist(room['entrance'], bad['target_position']), rules.NPC_RADIUS)
        self.assertEqual(story_engine.transfer_target(self.tw, bad)[1], first['fetch_space_position'])
        later = self.tw.get('tasks', 42198)
        self.assertEqual(story_engine.finish_transfer_target(self.tw, later)[:2],
                         (21045, later['finish_space_position']))

    async def test_standalone_or_stale_movie_callback_never_implies_hand_in(self):
        for request in (False, True):
            with self.subTest(request=request):
                self.setup_player(31457, level=40, school=3)
                await self.call('finish_task_position')
                if request:
                    await self.call('finish_task')
                    self.session.reply.assert_awaited_once_with('task_play_finish_animation', {'task_no': 31457})
                    self.player.view.epoch += 1
                await self.call('finish_task_animation')
                self.assertTrue(self.item()[rules.CUTSCENE])
                revision = self.props.revision
                await self.call('finish_task_animation')
                self.assertEqual(self.props.revision, revision)
                self.assertEqual(self.item()['No'], 31457)
