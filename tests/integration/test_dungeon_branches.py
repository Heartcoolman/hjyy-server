"""Additional full TCP runs for every selectable room and either twin victory.

The ordinary 15 runs choose the first free room and the nearest enemy. This
suite changes only those two inputs. Each case logs in as a fresh character
and uses the same movement, combat, settlement and exit checks as Playable.
"""
from tests.integration import test_dungeon_playable_all15 as solo


class AlternatePaths(solo.DungeonPlayer):
    report_environment = 'HJYY_DUNGEON_BRANCH_REPORT'
    preferred_room = None
    preferred_boss = None

    def choose_room(self, rooms):
        state, occupants = rooms[self.preferred_room]
        self.assertEqual(state, 1)
        self.assertFalse(occupants)
        return self.preferred_room

    async def fight(self, enemies):
        if self.preferred_boss and any(e.number in self.twins for e in enemies):
            preferred = [e for e in self.peer.entries.values()
                         if e.kind == 'Monster' and e.number == self.preferred_boss and e.hp]
            enemies = preferred or enemies
        await super().fight(enemies)

    async def twins_route(self, index):
        # Inspect the actual shared one-of-two gate and use the actor ids
        # announced by the gateway, never a test-side monster or death call.
        scene = 2127
        gate = self.tw.get(f'spaces.s{scene}.event', 81)
        self.assertEqual(gate['number_killed'], 1)
        self.twins = [self.tw.get(f'spaces.s{scene}.monster', i)['monster_no']
                      for i in gate['monsters_id_detected']]
        self.assertEqual(len(set(self.twins)), 2)
        self.preferred_boss = self.twins[index]
        await self.play(scene)
        actors = {n: wire for m, kind, _, n, wire in self.peer.created
                  if m == scene and kind == 'Monster' and n in self.twins}
        self.assertCountEqual(actors, self.twins)
        self.assertEqual(set(actors.values()) & self.peer.kills, {actors[self.preferred_boss]})
        self.assertLessEqual(set(actors.values()), self.peer.gone)

    async def test_2127_first_twin(self):
        await self.twins_route(0)

    async def test_2127_second_twin(self):
        await self.twins_route(1)


def _room_case(scene, room):
    async def play_room(self):
        self.preferred_room = room
        await self.play(scene)
        dest = self.tw.get('subspace_options', 1)[f'room{room}_no']
        self.assertEqual([n for n, _ in self.peer.teleports], [scene, dest, scene, self.start_map])
    return play_room


for _scene in (2050, 2060, 2070):
    for _room in range(2, 6):
        setattr(AlternatePaths, f'test_{_scene}_room_{_room}', _room_case(_scene, _room))
