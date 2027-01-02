from dataclasses import dataclass, field
import math

from hjyy.protocol.entity_id import new_id
from hjyy.storage.models import Character
from .movement import MoveError


@dataclass(slots=True)
class Space:
    number: int
    id: bytes = field(default_factory=new_id)
    occupants: dict[bytes, Character] = field(default_factory=dict)
    players: dict | None = field(default=None, repr=False, compare=False)

    def matches(self, player):
        """Login and return transfers use the same instance. Private copies do not."""
        return player.actor.body.spaceno == self.number and player.space_id == self.id

    def updates(self):
        from .airborne import save_position
        players = self.players or {}
        by_char = {p.session.char.id: p for p in players.values()
                   if getattr(p.session, 'char', None) is not None}
        rows = []
        for pid, char in self.occupants.items():
            player = by_char.get(pid)
            if player is not None and player.session.char is char:
                pos, yaw = save_position(player)
            else:
                pos, yaw = char.position, char.yaw
            rows.append((*pos, yaw, pid))
        return rows


def read_move(entity, char, msg):
    """Check ownership and parse a candidate without changing the current pose."""
    if msg.entityid != entity.wire_id:
        raise MoveError('wrong_entity')
    if not msg.HasField('pos'):
        raise MoveError('missing_pose')
    info = msg.pos
    if ((info.HasField('eid') and info.eid != entity.wire_id)
            or (info.HasField('guid') and info.guid != entity.guid)):
        raise MoveError('wrong_entity')
    if info.HasField('posxz') or info.HasField('posxyz'):
        # A compact vector needs a verified reference position.
        raise MoveError('compact_pose')
    xyz = char.position
    if info.HasField('pos'):
        pos = info.pos
        if not (pos.HasField('x') and pos.HasField('z')):
            raise MoveError('missing_position_component')
        xyz = pos.x, pos.y if pos.HasField('y') else xyz[1], pos.z
    elif not info.dir.HasField('yaw') and not (info.HasField('speed') and info.speed == 0):
        raise MoveError('missing_pose')
    yaw = info.dir.yaw if info.dir.HasField('yaw') else char.yaw
    if not all(map(math.isfinite, (*xyz, yaw, info.dir.pitch, info.dir.roll))):
        raise MoveError('invalid_coordinates')
    if not math.isfinite(info.speed) or info.speed < 0:
        raise MoveError('speed_range')
    return xyz, yaw
