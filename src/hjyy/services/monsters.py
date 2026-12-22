"""Explicit local spawns at TW scene placements, with no automatic dungeon waves."""
from dataclasses import dataclass
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.avatar import PUBLIC
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION
from hjyy.sync.schema import Rule
from .tables import TableError, positive, position
from .visibility import Actor, Stationary


# common/property_define/monster/__init__.py:26 marks No and serial_id
# ALL_CLIENTS. base, attr and buffs_data have SERVER_ONLY roots.
MONSTER = Rule(dict, PUBLIC, children={
    'No': Rule(int, PUBLIC), 'serial_id': Rule(int, PUBLIC),
})


@dataclass(frozen=True, slots=True)
class MonsterPoint:
    scene: int
    serial: int
    number: int
    location: Stationary

    @classmethod
    def load(cls, tw, scene, serial):
        # spaces.s74.monster is empty. All s2104 points have is_loaded=0.
        # Treat these as operator-selected diagnostics only, never auto-spawn.
        if not positive(scene) or not positive(serial):
            raise TableError('monsters', reason='invalid_lookup')
        table = f'spaces.s{scene}.monster'
        point = tw.get(table, serial)
        number = point.get('monster_no')
        xyz, yaw = point.get('position'), point.get('orientation')
        if (point.get('serial_id') != serial or not positive(number) or not position(xyz)
                or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau):
            raise TableError(table, serial, reason='invalid_placement')
        # client/net/entities/monster.py:32 resolves monsters[No] before creation.
        template = tw.get('monsters', number)
        display = tw.get('monsters_show', number)
        if (template.get('No') != number or display.get('No') != number
                or not positive(display.get('model_id'))):
            raise TableError('monsters', number, reason='invalid_template')
        return cls(scene, serial, number, Stationary(xyz, yaw))

    def create(self, app):
        entity = app.entity('Monster', new_id())
        data = {'No': self.number, 'serial_id': self.serial}
        state = Properties(entity.guid, MONSTER, LIVE_VERSION, data)
        return Actor(entity, state, self.location, self.serial, self.number)
