"""TW 63.1.1.79 world placements and shared aggro. server-only draft.

scene_info.space_type/out_space_no distinguish public maps from copies.
spaces.s5.monster[1] has no timer. The archived region table is reservation:
s5[11,12] each give one monsters_No, monster_num=(3,), refresh_radius=4,
refresh_time=60 and one orientation. s47[2..28] give single soldiers.
proto_monsters.death_remain_time governs corpse removal. The precise scatter
within the circle is unknown. Keep a centre slot and space the others evenly
at half radius, at the table height. This is a local placement policy.
"""
from dataclasses import dataclass, field, replace
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.avatar import PUBLIC
from hjyy.sync.battle import BUFFS
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION
from hjyy.sync.schema import Rule
from . import airwalls, battle_effects as buffs, ground_motion, xianyu_roof
from .battle_math import monster_attrs, within
from .tables import TableError, positive, position
from .tw_contracts import sync_event
from .visibility import Actor, Stationary, distance
from .world_traps import load_world_monsters, load_world_reservations


# common_prop/attr_base exposes HP and HP_MAX (mask 12), even though the
# enclosing Monster.attr branch is marked SERVER_ONLY. See monster/combat.py.
MONSTER = Rule(dict, PUBLIC, children={
    'No': Rule(int, PUBLIC), 'serial_id': Rule(int, PUBLIC),
    'task_data': Rule(dict, PUBLIC, children={'task_id': Rule(str, PUBLIC)}),
    'base': Rule(dict, PUBLIC, children={
        'level': Rule(int, PUBLIC), 'VPlayer': Rule(bytes, PUBLIC),
        'residence': Rule(int, PUBLIC), 'from_reservation': Rule(bool, PUBLIC),
    }),
    'attr': Rule(dict, PUBLIC, children={'HP': Rule(int, PUBLIC), 'HP_MAX': Rule(float, PUBLIC)}),
    'combat': Rule(dict, PUBLIC, children={
        'in_battle': Rule(bool, PUBLIC), 'max_aggro_entity_id': Rule(bytes, PUBLIC),
        'max_aggro_entity_name': Rule(str, PUBLIC),
    }),
    'buffs_data': BUFFS,
})


def positive_skills(template, proto):
    # common/property_define/monster/skills.py:64–70 uses the combatant's
    # own list first. Several different AIs share the same prototype.
    return template.get('skill_list') or proto.get('posi_skill', ())


def _attack(tw, proto, template=None):
    """Select the first direct, repeatable attack from the prototype's positive skills."""
    for no in positive_skills(template or {}, proto):
        row = tw.rows['skill'].get(f'{no}_1')
        if not row or not row.get('atk_type'):
            continue
        if template and template.get('skill_list') and not row.get('SKILL_POWER'):
            # The school list can include Avatar moves with no monster
            # formula. Do not borrow a player's skill_dmg level.
            continue
        delay = max(row.get('cd', 0), row.get('common_cd', 0))
        points = tw.rows['hit_points']
        # Some story prototypes (e.g. 23108) omit the array even though
        # hit_points contains a single cue with this exact skill_id.
        numbers = row.get('hitpoint') or ()
        if not numbers or (template and template.get('skill_list')
                           and not any(f'{no}_1_{number}' in points for number in numbers)):
            # 201301 still lists the points of 200603. Keep only a direct
            # binding to the current skill's own hit_points.
            numbers = tuple(p['hit_point'] for p in points.values() if p.get('skill_id') == no)
        for number in numbers:
            point = points.get(f'{no}_1_{number}')
            if not point or not point.get('damage_pct') or point['skill_id'] != no:
                continue
            radius = row.get('attack_distance_horizontal') or point.get('radius') or point.get('length')
            if radius and point.get('height') and delay > 0:
                return row, point, radius, delay


def model_available(tw, model):
    # TW 63.1.1.79 monsters_show.model_id references model, including
    # model[0] (空). A positive ID alone is not a resource check.
    return type(model) is int and model >= 0 and tw.rows['model'].get(model, {}).get('model_id') == model


def check_template(tw, number, template):
    display = tw.get('monsters_show', number)
    if template.get('No') != number or display.get('No') != number:
        raise TableError('monsters', number, reason='invalid_template')
    if not model_available(tw, display.get('model_id')):
        raise TableError('monsters_show', number, 'model_id', 'missing_model')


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
    watch: bool = False
    residence: int | None = None
    world_space: bytes | None = None
    slot: int = 0

    @classmethod
    def load(cls, tw, scene, serial, reservation=False, *, world_space=None):
        # The explicit diagnostic and slot zero share the authored centre.
        if not positive(scene) or not positive(serial):
            raise TableError('monsters', reason='invalid_lookup')
        table = f'spaces.s{scene}.' + ('reservation' if reservation else 'monster')
        point = tw.get(table, serial)
        xyz, yaw = point.get('position'), point.get('orientation')
        refresh = None
        if reservation:
            numbers, counts = point.get('monsters_No', ()), point.get('monster_num', ())
            refresh = point.get('refresh_time')
            if (point.get('is_loaded') != 1 or len(numbers) != 1 or len(counts) != 1
                    or not positive(counts[0]) or not yaw or len(yaw) != 1
                    or type(refresh) not in (int, float) or not math.isfinite(refresh) or refresh <= 0):
                raise TableError(table, serial, reason='unsupported_reservation')
            number, yaw = numbers[0], yaw[0]
        else:
            number = point.get('monster_no')
        if (point.get('serial_id') != serial or not positive(number) or not position(xyz)
                or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau):
            raise TableError(table, serial, reason='invalid_placement')
        spawn = cls.template_at(tw, scene, serial, number, xyz, yaw, refresh=refresh,
                                world_space=world_space)
        return replace(spawn, watch=point.get('is_loaded') == 1 and 'weather_id' not in point)

    @classmethod
    def template_at(cls, tw, scene, serial, number, xyz, yaw, *, refresh=None, task_id=None,
                    world_space=None):
        template = tw.get('monsters', number)
        check_template(tw, number, template)
        proto = tw.get('proto_monsters', template['prototype_id'])
        innate = tuple(tw.get('buffs', f'{n}_1') for n in template.get('birth_buff', ()))
        if refresh is not None:
            # 81053 yields HP_MAX=0.12. Reuse the existing integral wire
            # conversion for 0 < cap < 1. Zero and negative remain errors.
            from .story_monsters import _story_attrs
            attrs = _story_attrs(tw, template)
        else:
            attrs = monster_attrs(tw, template)
        # monster/sync_die.py also enforces an eight-second cleanup timeout.
        return cls(scene, serial, number, Stationary(xyz, yaw), template,
                   attrs, innate, _attack(tw, proto, template if world_space is not None else None),
                   proto.get('death_remain_time', 8), refresh, task_id,
                   world_space=world_space, residence=serial if world_space is not None else None)

    @property
    def key(self):
        # positive() guarantees a 31-bit serial. Preserve the console's
        # (scene, -serial) key for slot zero and the real serial on the wire.
        return self.scene, -((self.slot << 31) | self.serial) if self.refresh else self.serial

    def in_space(self, player):
        return (self.world_space is None
                or self.world_space == (player.space_id or player.session.app.space.id))

    @property
    def attackable(self):
        return self.attack is not None and self.template.get('is_able_choosed') != 0

    def create(self, app, *, owner_id=None):
        entity = app.entity('Monster', new_id())
        body = Monster(self, self.location.position, self.location.yaw, self.attrs.copy())
        data = dict(No=self.number, serial_id=self.serial, base=dict(level=self.attrs['level']))
        if self.residence is not None:
            # BaseInfo:27–28, SyncCombatEffect._do_local_talk:514–554.
            # A local bubble reads the authored placement, even in a child
            # space. Dynamic summons have no corresponding local table row.
            data['base'].update(residence=self.residence, from_reservation=self.refresh is not None)
        if self.task_id:
            # monster/base.py:18 and entity_new/monster/monster.py:322.
            # Task monsters need VPlayer to use the dedicated billboard rules.
            if not owner_id:
                raise ValueError('Private monster requires its owner entity ID')
            data['base']['VPlayer'] = owner_id
            data['task_data'] = {'task_id': self.task_id}
        data.update(body.public())
        state = Properties(entity.guid, MONSTER, LIVE_VERSION, data)
        return Actor(entity, state, body, self.serial, self.number)


def public_map(tw, scene):
    # 101 (housing), 220117 and 230019 (showroom) also have type 0 but
    # refer back to Jiangnan through out_space_no. Never copy its population.
    info = tw.rows['scene_info'].get(scene, {})
    return info.get('space_type') == 0 and info.get('out_space_no', scene) == scene


def world_points(tw, scene, space):
    """Build the complete population before publishing any actor on the loop."""
    if not public_map(tw, scene):
        return ()
    points = []
    for region, rows in ((False, load_world_monsters(tw, scene)),
                         (True, load_world_reservations(tw, scene))):
        for row in rows:
            if region and not row.get('refresh_time'):  # e.g. s5[10010]
                continue
            try:
                point = MonsterPoint.load(tw, scene, row['serial_id'], region, world_space=space)
            except TableError as exc:
                if exc.reason != 'missing_model':
                    raise
                continue  # Keep the rest of the map available.
            if not point.attackable:
                continue  # s35[5..8] sand tornadoes 20007 have no direct attack
            points.append(point)
            if not region or (count := row['monster_num'][0]) == 1:
                continue
            radius = row.get('refresh_radius')
            if type(radius) not in (int, float) or not math.isfinite(radius) or radius <= 0:
                raise TableError(f'spaces.s{scene}.reservation', point.serial,
                                 'refresh_radius', 'invalid_radius')
            x, y, z = point.location.position
            for slot in range(1, count):
                angle = point.location.yaw + math.tau * (slot - 1) / (count - 1)
                xyz = x + radius / 2 * math.sin(angle), y, z + radius / 2 * math.cos(angle)
                points.append(replace(point, slot=slot, location=Stationary(xyz, point.location.yaw)))
    return tuple(points)


@dataclass(slots=True)
class Monster:
    point: MonsterPoint
    position: tuple
    yaw: float
    attrs: dict
    effects: dict = field(default_factory=dict)
    hate: dict = field(default_factory=dict)
    target: bytes = b''
    target_name: str = ''
    died: float | None = None
    expires: float | None = None
    retired: bool = False
    returning: bool = False
    resolving: bool = False
    resolution: object | None = None
    moved: bool = False
    last_step: float = 0
    next_attack: float = 0
    sequence: int = 0
    taunt_by: int | None = None
    taunt_until: float = 0.0
    boss_state: object | None = None
    story_ally: Actor | None = None
    drops: dict = field(default_factory=dict)   # kill_rewards rolls of this incarnation
    private_space: bytes | None = None

    def public(self):
        # TW common_hp_bar.cal_hp:1221 uses Python 2 division before scaling.
        # Keep the denominator floating point on the wire, not in combat state.
        return dict(attr=dict(HP=self.attrs['HP'], HP_MAX=float(self.attrs['HP_MAX'])),
                    combat=dict(in_battle=bool(self.target), max_aggro_entity_id=self.target,
                                max_aggro_entity_name=self.target_name if self.target else ''),
                    buffs_data=buffs.fields(self.effects, self.point.innate))

    def publish(self, actor):
        with actor.properties.edit() as state:
            state.update(self.public())

    def notice(self, player, actor, now):
        """Watch loaded placements and restrict private waves to their owner."""
        row = self.point.template
        if (not self.point.watch or not self.point.attack or self.retired or self.resolving
                or self.died is not None or self.returning or self.hate or self.target
                or row.get('aggro_type') != 0 or row.get('sight_range_use_fan')
                or actor.guid not in player.view.members or not self._eligible(player)):
            return
        if self.point.task_id:
            if not player.view.scene_loaded or not any(
                    key[0] == self.point.task_id and mob is actor
                    for key, mob in player.view.private_monsters.items()):
                return
        sight = row.get('sight_range')
        height = row.get('aggro_height_check')
        pos = player.actor.body.position
        if (sight and sight > 0 and distance(self.position, pos) <= sight
                and (height is None or abs(pos[1] - self.position[1]) <= height)):
            self.last_step = now
            self.hate[player.actor.guid] = 0

    def provoke(self, actor, skill, amount, now, world):
        if not self._eligible(world.players.get(actor.guid)):
            self.select_target(world, now)
            return
        if not self.hate and not self.target:
            self.last_step = now
        hate = amount * skill.get('skill_hate_para', 1) + skill.get('skill_hate', 0)
        self.hate[actor.guid] = self.hate.get(actor.guid, 0) + hate
        self.select_target(world, now)

    def select_target(self, world, now):
        for guid in list(self.hate):
            if not self._eligible(world.players.get(guid)):
                del self.hate[guid]
        leader = None
        if self.taunt_by is not None:
            taunter = world.players.get(self.taunt_by)
            live = [fx for fx in self.effects.values()
                    if fx.row.get('target_change') and
                    (not fx.duration or now < fx.start + fx.duration)]
            if (now < self.taunt_until and self._eligible(taunter)
                    and any(fx.row['target_change'] == 1 for fx in live)):
                # Only 31725 declares priority. An explicit maximum-hate order
                # can mask the timed redirect without changing either score.
                order = max(live, key=lambda fx: ('target_change_priority' in fx.row,
                                                  fx.row.get('target_change_priority'), fx.start))
                if order.row['target_change'] == 1:
                    leader = taunter
            else:
                self.taunt_by, self.taunt_until = None, 0.0
        if leader is None and self.hate:
            guid = max(self.hate, key=lambda key: (
                self.hate[key], world.players[key].actor.entity.wire_id == self.target))
            leader = world.players[guid]
        if leader is not None:
            self.target = leader.actor.entity.wire_id
            self.target_name = getattr(leader.actor.body, 'nickname', '')
            self.returning = False
        elif self.target:
            self.target, self.target_name, self.returning = b'', '', True
        return leader

    def _move(self, world, destination, elapsed):
        span = math.dist(destination, self.position)
        if not span:
            return True
        speed = self.point.template.get('run_move_speed')
        if not speed or elapsed <= 0:
            return False
        x, _, z = self.position
        self.yaw = math.atan2(destination[0] - x, destination[2] - z)
        scale = speed * elapsed / span
        if scale < 1:
            destination = tuple(v + (t - v) * scale for v, t in zip(self.position, destination))
        # DungeonFlow.start publishes raw space IDs. The watcher may
        # already have left when a private monster walks home.
        raw = self.private_space or self.point.world_space
        if raw and len(raw) != 12:
            raw = world.app.codec.parse(raw)
        if airwalls.blocked_segment(world, self.point.scene, raw, self.position, destination):
            return False
        if self.point.task_id and self.point.watch:
            self.moved = True
        self.position = destination
        return scale >= 1

    def _finish_motion(self, actor):
        # Reconcile the Android physics position once, before the next ServerSkill.
        if self.moved:
            actor.sync(sync_event('ChangePos'), dict(pos=list(self.position), yaw=float(self.yaw)))
            self.moved = False

    def _eligible(self, player):
        if (not player or player.pending or player.combat.dead or not self.point.in_space(player)
                or player.actor.body.spaceno != self.point.scene
                or buffs.has(player.combat.effects, 'invisible_self')):
            return False
        if self.private_space is not None:
            raw = player.space_id
            if not raw or player.session.app.codec.wire(raw) != self.private_space:
                return False
        pos = player.actor.body.position
        row = self.point.template
        # 172 rows, among them weather monsters 72001/72002, have no release_range.
        # Inference: only the reservation leash applies to them.
        release = row.get('release_range')
        if self.point.task_id and 'reservation_range' not in row:
            # TW tasks.special_monsters_no includes templates with no public
            # reservation. Use the same authored leash as dungeon_point.
            # With no range evidence a hit still counts, but cannot start pursuit.
            leash = release or row.get('sight_range')
            if leash is None:
                return False
        else:
            leash = row['reservation_range']
        return (distance(self.point.location.position, pos) <= leash
                and (release is None or distance(self.position, pos) <= release))

    def advance(self, world, viewer, actor, now):
        """At most the selected player's locked watcher can land an attack."""
        if self.retired or self.resolving or self.died is not None:
            return False
        effects = buffs.active(self.effects, now, self.point.scene, battle=bool(self.target))
        changed = effects != self.effects
        self.effects = effects
        before = self.target
        leader = self.select_target(world, now)
        if before != self.target or changed:
            self.publish(actor)
        elapsed = max(now - self.last_step, 0)
        self.last_step = now
        if self.returning:
            # The encounter tick releases restraints under the affected
            # players' locks. Do not erase their link while returning home.
            if self.boss_state is not None and self.boss_state.mechanics:
                return False
            if self._move(world, self.point.location.position, elapsed):
                self.returning = False
                self.yaw = self.point.location.yaw
                self._finish_motion(actor)
                self.attrs['HP'] = self.attrs['HP_MAX']
                self.effects.clear()
                if self.boss_state is not None:
                    self.boss_state.reset()
                self.publish(actor)
            return False
        if not self.target or not self.point.attack or leader is None:
            return False
        if self.boss_state is not None:
            animation = self.boss_state.animation
            if animation is not None and now < animation.until:
                # A telegraphed attack keeps the announced facing. A moving
                # target can leave the box or fan before the actual hit cue.
                return False
        _, point, radius, _ = self.point.attack
        destination = leader.actor.body.position
        if not within(self.position, destination, radius, point['height']):
            if not buffs.has(self.effects, 'fb_move'):
                # The attack still tests the actual player XYZ. A ground
                # pursuit cannot inherit an airborne target's Y. EW7
                # W7706–7954: even after landing the monster's own attack
                # cylinder stopped pursuit several metres above the deck.
                air = getattr(leader, 'air', None)
                flight = xianyu_roof.navigation(leader) if air else None
                if air and (air.active or not air.on_land or flight and flight.armed
                            or leader.travel and leader.travel.guide_landing):
                    x, y, z = self.position
                    dx, dz = destination[0] - x, destination[2] - z
                    span = math.hypot(dx, dz)
                    if not span:
                        return False
                    step = min(1., (self.point.template.get('run_move_speed') or 0) * elapsed / span)
                    flat = x + dx*step, y, z + dz*step
                    support = ground_motion.shared().query(self.point.scene, self.position, flat)
                    if not support.path:
                        return False
                    destination = flat[0], support.height, flat[2]
                self._move(world, destination, elapsed)
            return False
        if distance(self.position, destination):
            self.yaw = math.atan2(destination[0] - self.position[0], destination[2] - self.position[2])
        self._finish_motion(actor)
        return (leader is viewer and actor.guid in viewer.view.members
                and now >= self.next_attack and not buffs.has(self.effects, 'fb_skill')
                and not buffs.has(leader.combat.effects, 'pt_attack'))


def instances_visible(pool, player, space_id, owners=None):
    """Scope actors before the AOI filter. Never create a corpse on a new socket."""
    pid, scene = player.session.entity.wire_id, player.actor.body.spaceno
    for actor in pool:
        body = actor.body
        if (body.retired or body.point.scene != scene
                or owners and owners.get(actor.guid, pid) != pid
                or body.died is not None and actor.guid not in player.view.members):
            continue
        actor.instance_wide = True
        body.private_space = space_id
        yield actor


def expire_corpses(pool, now):
    """Drop only the AOI incarnation. Encounter state still owns its death and reward."""
    for actor in pool:
        body = actor.body
        if (body.died is not None and not body.resolving and not body.retired
                and now >= body.died + body.point.corpse_time):
            body.retired = True


def public_candidates(pool, scene, viewer):
    """Corpses finish only on sockets subscribed to the living incarnation."""
    result = {mob.guid: mob for (number, _), mob in pool.items()
              if number == scene and not mob.body.retired
              and (viewer is None or mob.body.point.in_space(viewer))
              and (mob.body.died is None or viewer is not None and mob.guid in viewer.view.members)}
    if viewer is not None:
        # A slow observer can miss the whole corpse interval between flushes.
        # Visibility sends queued Die only for retained members. Deliver it
        # before retiring this ID and exposing a replacement on that socket.
        for member in viewer.view.members.values():
            mob = member.actor
            if (mob.entity.kind != 'Monster' or not mob.body.retired or mob.body.died is None
                    or member.sync_cursor == mob.stream.cursor):
                continue
            point = mob.body.point
            if point.world_space is None or point.scene != scene or not point.in_space(viewer):
                continue
            if current := pool.get(point.key):
                result.pop(current.guid, None)
            result[mob.guid] = mob
    return result


def refresh(world, now):
    """Advance public timers even when the last viewer has changed maps."""
    for key, actor in list(world.monsters.items()):
        body = actor.body
        if body.resolving:
            continue
        point = body.point
        if body.died is None:
            # Combat.tick advances only its own map. Finish the leash and
            # reset HP when everybody has left a fight by changing maps.
            if (point.world_space is not None and (body.hate or body.returning)
                    and not any(p.actor.body.spaceno == point.scene and not p.pending
                                and point.in_space(p) for p in world.players.values())):
                body.advance(world, None, actor, now)
            continue
        if now < body.died + point.corpse_time:
            continue
        body.retired = True
        if not point.refresh:
            del world.monsters[key]
        elif now >= body.died + max(point.corpse_time, point.refresh):
            world.monsters[key] = point.create(world.app)
