"""Explicit TW placements, shared aggro and one incarnation per local spawn."""
from dataclasses import dataclass, field
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.avatar import PUBLIC
from hjyy.sync.battle import BUFFS
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION
from hjyy.sync.schema import Rule
from . import battle_effects as buffs
from .battle_math import monster_attrs, within
from .tables import TableError, positive, position
from .visibility import Actor, Stationary, distance


# common_prop/attr_base exposes HP and HP_MAX (mask 12), even though the
# enclosing Monster.attr branch is marked SERVER_ONLY. See monster/combat.py.
MONSTER = Rule(dict, PUBLIC, children={
    'No': Rule(int, PUBLIC), 'serial_id': Rule(int, PUBLIC),
    'task_data': Rule(dict, PUBLIC, children={'task_id': Rule(str, PUBLIC)}),
    'base': Rule(dict, PUBLIC, children={'level': Rule(int, PUBLIC)}),
    'attr': Rule(dict, PUBLIC, children={'HP': Rule(int, PUBLIC), 'HP_MAX': Rule(int, PUBLIC)}),
    'combat': Rule(dict, PUBLIC, children={
        'in_battle': Rule(bool, PUBLIC), 'max_aggro_entity_id': Rule(bytes, PUBLIC),
    }),
    'buffs_data': BUFFS,
})


def _attack(tw, proto):
    """Select the first direct, repeatable attack from the prototype's positive skills."""
    for no in proto.get('posi_skill', ()):
        row = tw.rows['skill'].get(f'{no}_1')
        if not row or not row.get('atk_type'):
            continue
        delay = max(row.get('cd', 0), row.get('common_cd', 0))
        points = tw.rows['hit_points']
        # Some story prototypes (e.g. 23108) omit the array even though
        # hit_points contains a single cue with this exact skill_id.
        numbers = row.get('hitpoint') or tuple(p['hit_point'] for p in points.values()
                                                if p.get('skill_id') == no)
        for number in numbers:
            point = points.get(f'{no}_1_{number}')
            if not point or not point.get('damage_pct') or point['skill_id'] != no:
                continue
            radius = row.get('attack_distance_horizontal') or point.get('radius') or point.get('length')
            if radius and point.get('height') and delay > 0:
                return row, point, radius, delay


@dataclass(frozen=True, slots=True)
class MonsterPoint:
    scene: int
    serial: int
    number: int
    location: Stationary
    template: object
    attrs: dict
    innate: tuple
    attack: tuple | None
    corpse_time: float
    refresh: float | None
    task_id: str | None = None

    @classmethod
    def load(cls, tw, scene, serial, reservation=False):
        # An explicit local diagnostic creates a single actor at the exact
        # placement or reservation centre. Never guess scatter or dungeon waves.
        if not positive(scene) or not positive(serial):
            raise TableError('monsters', reason='invalid_lookup')
        table = f'spaces.s{scene}.' + ('reservation' if reservation else 'monster')
        point = tw.get(table, serial)
        xyz, yaw = point.get('position'), point.get('orientation')
        refresh = None
        if reservation:
            numbers, counts = point.get('monsters_No', ()), point.get('monster_num', ())
            refresh = point.get('refresh_time')
            if (not point.get('is_loaded') or len(numbers) != 1 or len(counts) != 1
                    or not positive(counts[0]) or not yaw or len(yaw) != 1
                    or not refresh or refresh <= 0):
                raise TableError(table, serial, reason='unsupported_reservation')
            number, yaw = numbers[0], yaw[0]
        else:
            number = point.get('monster_no')
        if (point.get('serial_id') != serial or not positive(number) or not position(xyz)
                or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau):
            raise TableError(table, serial, reason='invalid_placement')
        return cls.template_at(tw, scene, serial, number, xyz, yaw, refresh=refresh)

    @classmethod
    def template_at(cls, tw, scene, serial, number, xyz, yaw, *, refresh=None, task_id=None):
        template = tw.get('monsters', number)
        display = tw.get('monsters_show', number)
        if (template.get('No') != number or display.get('No') != number
                or not positive(display.get('model_id'))):
            raise TableError('monsters', number, reason='invalid_template')
        proto = tw.get('proto_monsters', template['prototype_id'])
        innate = tuple(tw.get('buffs', f'{n}_1') for n in template.get('birth_buff', ()))
        # monster/sync_die.py also enforces an eight-second cleanup timeout.
        return cls(scene, serial, number, Stationary(xyz, yaw), template,
                   monster_attrs(tw, template), innate, _attack(tw, proto),
                   proto.get('death_remain_time', 8), refresh, task_id)

    @property
    def key(self):
        # Separate internal key spaces. Never put a negative serial on the wire.
        return self.scene, -self.serial if self.refresh else self.serial

    def create(self, app):
        entity = app.entity('Monster', new_id())
        body = Monster(self, self.location.position, self.location.yaw, self.attrs.copy())
        data = dict(No=self.number, serial_id=self.serial, base=dict(level=self.attrs['level']))
        if self.task_id:
            data['task_data'] = {'task_id': self.task_id}
        data.update(body.public())
        state = Properties(entity.guid, MONSTER, LIVE_VERSION, data)
        return Actor(entity, state, body, self.serial, self.number)


@dataclass(slots=True)
class Monster:
    point: MonsterPoint
    position: tuple
    yaw: float
    attrs: dict
    effects: dict = field(default_factory=dict)
    hate: dict = field(default_factory=dict)
    target: bytes = b''
    died: float | None = None
    expires: float | None = None
    retired: bool = False
    returning: bool = False
    resolving: bool = False
    last_step: float = 0
    next_attack: float = 0
    sequence: int = 0
    taunt_by: int | None = None
    taunt_until: float = 0.0
    boss_state: object | None = None

    def public(self):
        return dict(attr={k: self.attrs[k] for k in ('HP', 'HP_MAX')},
                    combat=dict(in_battle=bool(self.target), max_aggro_entity_id=self.target),
                    buffs_data=buffs.fields(self.effects, self.point.innate))

    def publish(self, actor):
        with actor.properties.edit() as state:
            state.update(self.public())

    def provoke(self, actor, skill, amount, now):
        if not self.hate:
            self.last_step = now
        hate = amount * skill.get('skill_hate_para', 1) + skill.get('skill_hate', 0)
        self.hate[actor.guid] = self.hate.get(actor.guid, 0) + hate
        if self.hate[actor.guid] >= max(self.hate.values()):
            self.target = actor.entity.wire_id
        self.returning = False

    def _move(self, destination, elapsed):
        x, y, z = self.position
        a, b, c = destination
        span = math.dist(destination, self.position)
        if span:
            if not self.point.template.get('run_move_speed'):
                return False
            self.yaw = math.atan2(a - x, c - z)
            scale = self.point.template['run_move_speed'] * elapsed / span
            if scale < 1:
                self.position = tuple(v + (t - v) * scale for v, t in zip(self.position, destination))
                return False
        self.position = destination
        return True

    def _eligible(self, player):
        if (not player or player.pending or player.combat.dead
                or player.actor.body.spaceno != self.point.scene
                or buffs.has(player.combat.effects, 'invisible_self')):
            return False
        pos = player.actor.body.position
        row = self.point.template
        return (distance(self.point.location.position, pos) <= row['reservation_range']
                and distance(self.position, pos) <= row['release_range'])

    def advance(self, world, viewer, actor, now):
        """At most the selected player's locked watcher can land an attack."""
        if self.resolving or self.died is not None:
            return False
        effects = buffs.active(self.effects, now, self.point.scene, battle=bool(self.target))
        changed = effects != self.effects
        self.effects = effects
        before = self.target
        for guid in list(self.hate):
            if not self._eligible(world.players.get(guid)):
                del self.hate[guid]
        leader = None
        if self.taunt_by is not None:
            taunter = world.players.get(self.taunt_by)
            if now < self.taunt_until and self._eligible(taunter):
                leader = taunter
                self.hate.setdefault(taunter.actor.guid,
                                     max(self.hate.values(), default=0) + 1)
                self.target = taunter.actor.entity.wire_id
            else:
                self.taunt_by = None
                self.taunt_until = 0.0
        if leader is None:
            if self.hate:
                leader = world.players[max(self.hate, key=self.hate.get)]
                self.target = leader.actor.entity.wire_id
            elif self.target:
                self.target, self.returning = b'', True
        if before != self.target or changed:
            self.publish(actor)
        elapsed = max(now - self.last_step, 0)
        self.last_step = now
        if self.returning:
            if self._move(self.point.location.position, elapsed):
                self.returning = False
                self.yaw = self.point.location.yaw
                self.attrs['HP'] = self.attrs['HP_MAX']
                self.effects.clear()
                if self.boss_state is not None:
                    self.boss_state.reset()
                self.publish(actor)
            return False
        if not self.target or not self.point.attack or leader is None:
            return False
        _, point, radius, _ = self.point.attack
        destination = leader.actor.body.position
        if not within(self.position, destination, radius, point['height']):
            if not buffs.has(self.effects, 'fb_move'):
                self._move(destination, elapsed)
            return False
        if distance(self.position, destination):
            self.yaw = math.atan2(destination[0] - self.position[0], destination[2] - self.position[2])
        return (leader is viewer and actor.guid in viewer.view.members
                and now >= self.next_attack and not buffs.has(self.effects, 'fb_skill')
                and not buffs.has(leader.combat.effects, 'pt_attack'))


def refresh(world, now):
    """Advance corpse removal and scheduled replacements, independent of viewer count."""
    for key, actor in list(world.monsters.items()):
        body = actor.body
        if body.died is None or body.resolving:
            continue
        elapsed = now - body.died
        point = body.point
        if elapsed < point.corpse_time:
            continue
        body.retired = True
        if not point.refresh:
            del world.monsters[key]
        elif elapsed >= point.refresh:
            world.monsters[key] = point.create(world.app)
