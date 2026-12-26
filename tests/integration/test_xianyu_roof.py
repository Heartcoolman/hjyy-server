"""Two scripted roof crossings through the real local gateway and trap checks."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.services import story_navigation, xianyu_roof
from hjyy.services.tw_contracts import sync_event
from tests.e2e.support import OfflineTest
from tests.integration import lv129_support
from tests.unit import test_p8e_dungeon_flow as dungeon


class RoofCrossings(OfflineTest):
    base = dungeon.P8EDungeonFlowTest
    asyncSetUp, asyncTearDown = base.asyncSetUp, base.asyncTearDown
    enter, new_peer, make_team = base.enter, base.new_peer, base.make_team
    _cancel_loop, open_peers = base._cancel_loop, base.open_peers
    move, press_trap, step = base.move, base.press_trap, base.step
    keyword_call = lv129_support.Loopback.keyword_call

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, framework=True, travel_checks=True, id_format='base64')

    async def cross(self, peer, player, inst, serial, *, seconds=1.5, samples=()):
        now = self.clock
        clock = SimpleNamespace(monotonic=lambda: now)
        point = inst.flow.navipoints[serial]
        dest = point['qinggong_coordinate']
        origin = player.actor.body.position
        middle = tuple((a+b)/2 for a, b in zip(origin, dest))
        school = self.world.tw.get('school_show', player.actor.body.school)
        model = dict(zip(school['bodytype'], school['model_id_2']))[player.actor.body.body_type]
        graph = self.world.tw.get('model', model)['navigation_fly_graph']
        data = dict(graph=graph, anim_name='qfly', flag=point['qinggong_choice'], dest=list(dest))
        with (patch.object(story_navigation, 'time', clock), patch.object(xianyu_roof, 'time', clock),
              patch.object(player_avatar, 'time', clock)):
            await self.keyword_call(peer, 'start_local_move', space_id=inst.space_id)
            await self.keyword_call(peer, 'call_other_clients', rpc_name='client_sync', args=[],
                                    kwargs=dict(event=sync_event('JumpDes'), data=[data]))
            await peer.call('jump_change_land_state', 0)
            await peer.wait_for(lambda: not player.air.on_land, desc='takeoff')
            self.assertTrue(player.air.scripted.armed)
            last = player.actor.stream.events[-1]
            self.assertEqual((last.number, last.data, last.owner, last.observers),
                             (sync_event('JumpDes'), data, False, True))
            for elapsed, pos in samples:
                now = self.clock + elapsed
                await peer.raw.send(peer.raw.movement(*pos))
                await peer.wait_for(lambda: player.air.scripted.last is not None
                                    and player.air.scripted.last[0] == pos[0], desc='R6 takeoff')
            now = self.clock + seconds / 2
            await peer.raw.send(peer.raw.movement(*middle, speed=0))
            await peer.wait_for(lambda: player.air.scripted.passed, desc='intermediate sample')
            self.assertEqual(player.actor.body.position, origin)
            now = self.clock + seconds
            await peer.raw.send(peer.raw.movement(*dest, speed=0))
            await self.keyword_call(peer, 'stop_local_move', pos=list(dest), b=True)
            await peer.call('jump_change_land_state', 1)
            await peer.wait_for(lambda: player.air.on_land, desc='contact')
            self.assertEqual(player.actor.body.position, dest)
            self.assertIsNone(player.air.scripted)
        await self.step(seconds)

    async def run_crossings(self, scene):
        self.routes = self.server.avatar_members.current
        peer, player, inst = await self.enter(scene, level=58)
        await self.press_trap(peer, player, inst, 50)
        await self.step(5.)
        self.assertEqual(inst.flow.quest, 32)
        # R6 protocol:16509,16510,16521,16534. Only the takeoff frame
        # survived, so use the table endpoint and an interpolated midpoint.
        if scene == 2040:
            self.move(player, (321.18109130859375, -217.75668334960938, 593.6092529296875))
            self.assertIsNone(xianyu_roof.route(player))  # regular paid jump stays strict
            frames = ((.126, (320.74066162109375, -217.38462829589844, 592.6485595703125)),)
            await self.cross(peer, player, inst, 50, seconds=1.518, samples=frames)
        else:
            await self.cross(peer, player, inst, 50)
        self.assertEqual(inst.flow.quest, 34)
        await self.cross(peer, player, inst, 51)
        prompt, _ = await peer.wait_rpc('rpc_trigger_interactive_trap', lambda a: a[1] == '20')
        self.assertEqual(inst.flow.quest, 34)
        self.assertNotIn(20, inst.flow.triggered_traps)
        await peer.call('rpc_instance_press_interactive_trap', prompt)
        await peer.wait_rpc('rpc_leave_interactive_trap', lambda a: a[1] == '20')
        await self.step()
        self.assertEqual(inst.flow.quest, 33)
        self.assertFalse(self.server.counters['rejected_moves'])

    async def test_rookie(self):
        await self.run_crossings(2040)

    async def test_adept(self):
        await self.run_crossings(2041)

    async def test_wanjie_r6_navigation_over_wall(self):
        self.routes = self.server.avatar_members.current
        peer, player, inst = await self.enter(2050, level=80)
        self.assertEqual(inst.flow.quest, 1)
        self.assertIsNone(xianyu_roof.route(player, scripted=True))
        # R6 protocol:17762–17770. The server rejected subsequent frames;
        # replace those only with the midpoint and the archive endpoint.
        self.move(player, (1036.865234375, -169.49993896484375, 892.0175170898438))
        frames = ((.159, (1038.2789306640625, -166.78163146972656, 892.4081420898438)),
                  (.402, (1039.837158203125, -163.16232299804688, 892.2195434570312)),
                  (.635, (1041.369384765625, -163.15045166015625, 892.0340576171875)))
        self.assertIsNone(xianyu_roof.route(player))
        await self.cross(peer, player, inst, 223, seconds=5.608, samples=frames)
        self.assertIn(1, inst.flow.triggered_traps)
        self.assertFalse(self.server.counters['rejected_moves'])
        self.move(player, inst.flow.navipoints[223]['position'])
        self.assertIsNone(xianyu_roof.route(player, scripted=True))
