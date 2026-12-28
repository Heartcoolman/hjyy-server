"""TW prologue exit, island checkpoints and the full Canghai chapter reward chain."""
import asyncio
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.services import recovery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from .chapter_case import ChapterCase


class IslandFlow(ChapterCase):
    client = ChapterCase.client_with_residents

    async def land(self, c, *, new=False):
        self.assertEqual(await c.transferred(), 23)
        await c.send(c.movement(*c.xyz, yaw=c.yaw, speed=0))
        if new:
            await self.delta(c)
            await self.notice(c, self.tid(c, 15400), 15400, 7970002)
        await self.call(c, 'loading_completed', {})
        await c.time_sync()

    async def mark(self, c, no, name, field):
        key = self.tid(c, no)
        if name:
            await self.call(c, name, key)
        await self.delta(c)
        await self.notice(c, key, no, 7970003, [field.encode()])

    async def blocked(self, c, no, code):
        key = self.tid(c, no)
        await self.call(c, 'finish_task', key)
        self.assertEqual(await self.packet(c, 'finish_task_back'), [0, code, {'task_no': no}, key])

    async def local_cue(self, c, player, npc_no):
        local = dict(npc_id=self.server.codec.wire(new_id()), npc_no=npc_no)
        revision = player.actor.properties.revision
        for name in ('chat_with_npc_begin', 'chat_with_npc_end'):
            await self.call(c, name, local)
            await c.time_sync()
            self.assertIsNone(player.view.dialog_npc)
            self.assertEqual(player.actor.properties.revision, revision)

    async def first_battle(self, c, player):
        await self.call(c, 'finish_task', self.tid(c, 15404))
        await c.expect(9, pb.AoiGuid)
        target = await c.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual(read_area_fields(target.props.props)['attr'], dict(HP=12, HP_MAX=12))
        await self.completed(c, self.tid(c, 15404), 15404)
        await self.packet(c, 'finish_task_back')
        key = self.tid(c, 15405)
        await self.notice(c, key, 15405, 7970002)
        self.assertEqual(set(player.view.private_monsters), {(key.decode(), 24050)})
        await self.blocked(c, 15405, 7)
        pos, yaw = list(player.actor.body.position), player.actor.body.yaw
        await self.call(c, 'combat_skill_begin',
                        [yaw, pos, b'', 0, target.id, b'', 0, 1, 601, 1, [], b'', []])
        with patch('hjyy.services.formula.random.random', return_value=.5):
            await self.call(c, 'combat_hit', 2, [601, b'601_1_60101', pos, yaw, [[target.id]], target.id],
                            dict(client_hit_ts=0, discard_entities_data=[]))
            died = False
            async with asyncio.timeout(5):
                while True:
                    kind, msg = await c.receive({8: pb.AoiInfo, 10: pb.AoiProp, 11: pb.AreaMessage})
                    if kind == 10 and msg.guid == c.entity.guid:
                        apply_area_updates(c.properties, msg.props)
                    if kind != 11:
                        continue
                    args = read_prop(msg.param)
                    if msg.id == target.id and msg.method.md5 == b'rpc_sync' and args[0] == 10:
                        died = True
                    if msg.method.index == self.server.rpc_catalog.get('task_event_from_server').index:
                        self.assertEqual(args, [key, {'task_no': 15405}, 7970003, [b'kill_special_monsters_num']])
                        break
        self.assertTrue(died)
        self.assertEqual(c.properties['tasks_data'][key.decode()]['kill_special_monsters_num'], {24050: 1})
        return target.guid

    async def test_letter_resumes_before_monologue_and_full_canghai_chain_pays_once(self):
        # Passive HP/MP regeneration can publish an unrelated owner delta and
        # sync_by_id between two quest packets. Keep just its clock fixed so
        # the ordered terminal state, removal and reward checks remain exact.
        self.enterContext(patch.object(recovery, 'wall_ms', return_value=recovery.wall_ms()))
        await self.start()
        async with self.client() as c:
            with patch.dict(CHARACTER, school=6, body_type=2):
                await self.enter(c)
            await self.admin.execute('@lv 68', guid=c.entity.guid)
            await self.delta(c)
            last = await self.last_stage(c)
            await self.call(c, 'loading_completed', {})
            await self.call(c, 'finish_task', last)
            await self.completed(c, last, 15250)
            await self.packet(c, 'finish_task_back')
            await self.land(c, new=True)
            gold, exp = (c.properties['base'][k] for k in ('gold', 'exp'))
            await self.call(c, 'finish_task', self.tid(c, 15400))
            self.assertEqual(await self.packet(c, 'task_play_finish_animation'), [{'task_no': 15400}])
            await self.mark(c, 15400, 'finish_task_animation', 'finish_animation')
            await self.finish(c, 15400, 15401)
            await self.approach(c)
            await self.mark(c, 15401, 'try_finish_task_event', 'finish_task_event')
            await self.packet(c, 'finish_task_event_back')
            await self.finish(c, 15401, 15402)
            letter = self.tid(c, 15402)
            await self.call(c, 'finish_npc_dialog', letter)
            await self.blocked(c, 15402, 50)
            await self.mark(c, 15402, 'finish_task_open_letter', 'finish_open_letter')
            await self.blocked(c, 15402, 10)
        await self.wait_empty()
        async with self.client() as c:
            player = await self.enter(c)
            self.assertEqual(self.tid(c, 15402), letter)
            self.assertEqual(c.properties['tasks_data'][letter.decode()]['finish_open_letter'], 1)
            await self.call(c, 'loading_completed', {})
            await self.land(c)
            await self.mark(c, 15402, 'finish_npc_dialog', 'finish_dialog')
            await self.finish(c, 15402, 15403)
            await self.call(c, 'finish_task_position', self.tid(c, 15403))
            await self.blocked(c, 15403, 24)
            await self.approach(c)
            await self.mark(c, 15403, None, 'finish_enter_trap')
            await self.blocked(c, 15403, 26)
            await self.approach(c)
            await self.mark(c, 15403, 'finish_task_position', 'finish_target_position')
            await self.finish(c, 15403, 15404)
            await self.local_cue(c, player, 15227)
            await self.blocked(c, 15404, 10)
            await self.mark(c, 15404, 'finish_npc_dialog', 'finish_dialog')
            monster = await self.first_battle(c, player)
            key = self.tid(c, 15405)
            self.assertEqual(c.properties['base']['exp'], exp + 350)
            self.assertEqual(c.properties['base']['gold'], gold + 8500)
            for _ in range(2):
                await self.call(c, 'finish_task', key)
            await self.completed(c, key, 15405)
            self.assertEqual(await self.packet(c, 'finish_task_back'), [1, 0, {'task_no': 15405}, key])
            await self.notice(c, self.tid(c, 15406), 15406, 7970002)
            await c.time_sync()
            self.assertEqual(c.properties['base']['exp'], exp + 420)
            self.assertEqual(c.properties['base']['gold'], gold + 10200)

            await self.approach(c)
            await self.local_cue(c, player, 15228)
            await self.blocked(c, 15406, 10)
            await self.mark(c, 15406, 'finish_npc_dialog', 'finish_dialog')
            await self.finish(c, 15406, 15407)
            await self.approach(c)
            await self.local_cue(c, player, 15228)
            await self.mark(c, 15407, 'finish_npc_dialog', 'finish_dialog')
            await self.finish(c, 15407, 15408)

            tid8 = self.tid(c, 15408)
            await self.call(c, 'finish_npc_dialog', tid8)
            await c.time_sync()
            self.assertNotIn('finish_dialog', c.properties['tasks_data'][tid8.decode()])
            await self.blocked(c, 15408, 24)
            await self.approach(c)
            notice = await c.expect(9, pb.AoiGuid)
            self.assertIn(monster, [*notice.leave, *notice.remove])
            await self.mark(c, 15408, None, 'finish_enter_trap')
            await self.blocked(c, 15408, 10)
            await self.approach(c)
            await self.local_cue(c, player, 15229)
            await self.mark(c, 15408, 'finish_npc_dialog', 'finish_dialog')
            await self.finish(c, 15408, 15409)

            await self.approach(c)
            await self.mark(c, 15409, 'try_finish_task_event', 'finish_task_event')
            self.assertEqual(await self.packet(c, 'finish_task_event_back'),
                             [1, 0, self.tid(c, 15409), {'task_no': 15409}])
            await self.finish(c, 15409, 15410)

            await self.approach(c)
            await self.local_cue(c, player, 15229)
            await self.blocked(c, 15410, 10)
            await self.mark(c, 15410, 'finish_npc_dialog', 'finish_dialog')
            tid10 = self.tid(c, 15410)
            await self.call(c, 'finish_task', tid10)
            self.assertEqual(await self.packet(c, 'task_play_finish_animation'), [{'task_no': 15410}])
            await self.mark(c, 15410, 'finish_task_animation', 'finish_animation')
            for _ in range(2):
                await self.call(c, 'finish_task', tid10)
            await self.completed(c, tid10, 15410)
            self.assertEqual(await self.packet(c, 'finish_task_back'), [1, 0, {'task_no': 15410}, tid10])
            await c.time_sync()
            self.assertEqual(c.properties['base']['exp'], exp + 770)
            self.assertEqual(c.properties['base']['gold'], gold + 18700)
            self.assertFalse(c.properties['tasks_data'])
            self.assertNotIn(15411, c.properties['tasks_finish_map'])
        await self.wait_empty()
        async with self.client() as c:
            player = await self.enter(c)
            await self.call(c, 'loading_completed', {})
            await self.land(c)
            self.assertFalse(player.view.private_monsters)
            self.assertFalse(c.properties['tasks_data'])
            self.assertEqual(c.properties['tasks_finish_map'][15410], 1)
            self.assertEqual(c.properties['base']['exp'], exp + 770)
            self.assertEqual(c.properties['base']['gold'], gold + 18700)
            self.assertCountEqual([v['No'] for _, v in item_entries(c.properties[BAG])],
                                  [101601, 105601, 104601])
            self.assertEqual({v['No']: v['wc'] for _, v in item_entries(c.properties[NORMAL_BAG])},
                             {3391049: 1, 830600: 1})
