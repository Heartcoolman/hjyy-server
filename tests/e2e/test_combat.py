"""Local TW cast traffic. No fixture skills, fabricated hits or client damage."""
from dataclasses import replace
from unittest.mock import patch
from generated import common_pb2 as pb
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop
from .world_case import WorldCase


class Casts(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def test_skill_start_effect_expiry_and_cd_report(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            table = self.world.tw
            no = table.get('skill_panel', (player.actor.body.school, 1))['default_skill']
            self.assertEqual(no, 130)
            self.assertEqual(client.properties['skills']['slot'][1], no)
            self.assertEqual(client.properties['skills'][no]['cd'], table.get('skill', '130_1')['cd'])
            begin = self.server.rpc_catalog.get('combat_skill_begin').index

            async def response(expected):
                msg = await client.expect(11, pb.AreaMessage)
                self.assertEqual(msg.method.index, self.server.rpc_catalog.get(expected).index)
                return read_prop(msg.param)[0]

            async def cast(tid):
                await client.call(begin, [client.yaw, list(client.xyz), b'', 0, b'', b'', 0,
                                          1, no, tid, [], b'', []])

            await cast(1)
            await response('rpc_combat_skill_begin_error')
            level = table.get('skill', '130_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=player.actor.guid)
            apply_area_updates(client.properties, (await client.expect(10, pb.AoiProp)).props)
            await cast(2)
            self.assertEqual(await response('rpc_combat_skill_begin_succ'), {'skill_tid': 2})
            packet = await client.expect(10, pb.AoiProp)
            effects = apply_area_updates(client.properties, packet.props)['buffs_data']['oc_buffs']
            self.assertEqual({k: v['duration'] for k, v in effects.items()}, {'1040': 80, '540194': 100})
            start = player.combat.effects[1040][1]
            report = self.server.rpc_catalog.get('combat_skill_start_cd').index
            req = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=client.entity.id,
                                 guid=player.actor.guid, method=pb.Md5OrIndex(index=report),
                                 param=prop(dict(skill_id=[no], callback_id=-1)))
            await client.send(game_frame(9, req))
            await cast(3)
            self.assertEqual((await response('rpc_combat_skill_begin_report_in_cd'))['skill_id'], no)
            self.assertIn(no, player.combat.deadlines)
            async with player.lock:
                with patch('hjyy.services.combat.time.time', return_value=start + 10.1):
                    await player.combat.tick(player)
            packet = await client.expect(10, pb.AoiProp)
            self.assertEqual(apply_area_updates(client.properties, packet.props)['buffs_data']['oc_buffs'], {})
