from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.combat import _visible_target
from hjyy.services.tables import TableError
from tests.simulator.protocol import read_area_fields
from .world_case import WorldCase, transfer_for_test


class Monsters(WorldCase):
    async def test_only_explicit_points_on_the_current_map_enter_view(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a:
            await self.enter(a)
            with self.assertRaises(TableError):
                await self.admin.execute('@monster 74 1')
            spawn = await self.admin.execute('@monster 2104 1')
            self.assertEqual(await self.admin.execute('@monster 2104 1'), spawn)
            self.assertNotIn(spawn['guid'], self.world.candidates(74))
            await transfer_for_test(self.world, self.world.players[a.entity.guid], 2104)
            self.assertEqual(await a.transferred(), 2104)
            await a.send(a.movement(*a.xyz, yaw=a.yaw, speed=0))
            await a.time_sync()
            await self.admin.execute('@tp monster:1')
            await a.correction()
            point = self.world.tw.get('spaces.s2104.monster', 1)
            notice = await a.expect(9, pb.AoiGuid)
            self.assertEqual([*notice.init, *notice.enter], [spawn['guid']])
            created = await a.expect(12, pb.AreaCreateEntityMsg)
            self.assertEqual(created.name, b'Monster')
            data = read_area_fields(created.props.props)
            self.assertEqual(data['No'], point['monster_no'])
            self.assertEqual(data['serial_id'], point['serial_id'])
            self.assertEqual(data['base']['level'], 160)
            self.assertEqual(data['attr'], {'HP': 3282000, 'HP_MAX': 3282000})
            self.assertEqual(a.xyz, point['position'])
            player = self.world.players[a.entity.guid]
            attack = self.world.tw.get('skill_panel', (player.actor.body.school, 0))
            row = self.world.tw.get('skill', f"{attack['default_skill']}_1")
            self.assertTrue(_visible_target(self.world, player, created.id, row))
            await self.admin.execute('@unmonster 2104 1')
            self.assertFalse(_visible_target(self.world, player, created.id, row))
            self.assertEqual((await a.expect(4, pb.EntityInfo)).id, created.id)
            self.assertEqual(list((await a.expect(9, pb.AoiGuid)).remove), [spawn['guid']])
