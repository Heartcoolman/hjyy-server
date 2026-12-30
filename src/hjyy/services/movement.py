"""Per-map movement ownership, server clocks and single-use motion receipts."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum, auto
from functools import cache
from hashlib import sha256
from itertools import pairwise
import json
import math
import struct
import time

from hjyy.config import ROOT
from . import airwalls
from .airwalls import crosses_wall


ARRIVAL_RADIUS = 0.5
ARRIVAL_TURN = 0.05  # Radians, measured modulo one full turn.
DELIVERY_TIMEOUT = 5.0
POSE_INTERVAL = .04  # SkillHelper._try_chang_send_interval:399
MOTION_FILE = ROOT / 'data/tw_skill_motion.json'
MOTION_DIGEST = '38c8e32365b93705fdd94de2df77cd29d29a81eb22877ebe20a74615cb0fdbf2'
# CutsceneManager.init_events:322–332 reads data/cutscene/scene*.events.
# The locked runtime tables carry anim_id, not the timelines. Measured upper
# bound of End for all issued dungeon and chapter films, checked against TW
# in test_ew2b_hotfix_mobility. P16956–17426 took 26.916 s for a 22.1 s
# timeline. Reserve one delivery window each for loading and callback delay.
MAX_MOVIE_END = 82.1
MOVIE_TIMEOUT = MAX_MOVIE_END + 2 * DELIVERY_TIMEOUT


class Motion(Enum):
    """One owner of position input at a time. Riding uses the ground budget."""
    GROUND = auto()
    FREE_JUMP = auto()
    NAVIGATION = auto()
    CUTSCENE = auto()


@dataclass(frozen=True, slots=True)
class Playback:
    """CutsceneManager.start:158, clean_up:620. Never trust an animation pose."""
    number: int
    callback: bytes
    epoch: int
    deadline: float
    flow: object | None = None
    generation: int = 0
    origin: tuple = ()
    body_type: int | None = None

    def live(self, player, now):
        if player.pending or player.view.epoch != self.epoch or now >= self.deadline:
            return False
        if self.flow is None:
            movie = player.story_movie
            return (movie is not None and movie.number == self.number
                    and movie.client_id == self.callback)
        inst = player.session.app.world.dungeons.instance_for_player(player)
        pid = player.session.entity.wire_id
        return (inst is not None and inst.flow is self.flow and pid in inst.members_in_space
                and self.flow.playing.get(pid) == self.callback)

    def close(self, player, *, stopped=None):
        if player.air.playback is not self:
            return
        # Consume the issued callback even on timeout. A repeated START cannot
        # create another window or postpone the original deadline.
        if self.flow is not None:
            self.flow.movie_notice(player, self.number, self.callback, start=False)
        if (stopped is not None and stopped < self.deadline and self.epoch == player.view.epoch
                and self.generation == player.travel.sequence and self.origin == player.actor.body.position):
            from .cutscene_motion import branches
            points = []
            for event, actor in branches(self.number, self.body_type):
                for frame in (actor, *actor['motion']):
                    if point := frame.get('position'):
                        points.append((event['graph'], point))
            player.travel.movie_stop = self.epoch, stopped
            player.travel.movie_tail = _MovieTail(self.generation, self.body_type, self.origin,
                                                  tuple(points))
        player.air.playback = None


@dataclass(frozen=True, slots=True)
class _MovieTail:
    generation: int
    body_type: int
    origin: tuple
    points: tuple

    def match(self, point):
        # TimelineImp.setEntityPose:449–453. XZ comes from the timeline,
        # physics can settle Y within Physics.SupportedDelta on the same floor.
        for graph, position in self.points:
            if (math.dist(point[::2], position[::2]) <= 1e-4
                    and abs(point[1] - position[1]) <= _support_delta()):
                return graph


@asynccontextmanager
async def movement_delivery(session, *, reversible=False):
    """Bound writes under a character lock. Do not wait for teardown in the lock."""
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT):
            yield
    except (TimeoutError, asyncio.CancelledError):
        # The other end may have received a prefix. Never replay this stream.
        session.conn.abort()
        raise
    except OSError:
        # A single teleport may be refused before enqueue. No pose has been
        # published yet. Actual socket write errors already close the transport.
        if not reversible:
            session.conn.abort()
        raise


class MoveError(ValueError):
    """A short reason suitable for diagnostics. Never include a raw packet."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.detail = detail


def slope_step(old, new, limit):
    """A bounded step with at least as much horizontal as vertical travel.

    This is a local filter on consecutive poses, not extra travel credit.
    The normal 3-D speed budget applies to the whole step.
    """
    return abs(new[1] - old[1]) <= min(limit, math.dist(old[::2], new[::2]))


def _active_walls(player):
    """Instance events own their gates. Never union defaults back into a live flow."""
    from . import lunjian_battle

    scene = player.actor.body.spaceno
    world = player.session.app.world
    manager = getattr(world, 'dungeons', None)
    inst = manager.instance_for_player(player) if manager and getattr(player, 'space_id', None) else None
    flow = inst.flow if inst else None
    if flow and getattr(flow, 'scene', None) == scene and flow.dynamic_airwalls:
        return (flow.dynamic_airwalls[n] for n in flow.active_walls | flow.boss_walls
                if n in flow.dynamic_airwalls)
    walls = airwalls.initial(scene)
    battle = lunjian_battle.battle_for(world, player) if walls else None
    if (battle and battle.arena == scene and getattr(player, 'space_id', None)
            and battle.space_id == world.app.codec.wire(player.space_id)):
        if not battle.started:
            # Pre-match gates belong to the live arena too. An exact map
            # navigation edge must never treat these as default boundaries.
            return iter(walls)
        removed = lunjian_battle._barriers(world.tw, scene)
        return (wall for wall in walls if wall['serial_id'] not in removed)
    return walls


def blocked_segment(player, old, new, *, flight=None):
    walls = _active_walls(player)
    hits = [wall for wall in walls if crosses_wall(wall, old, new)]
    if not hits:
        return False
    # NavigationFlight.can_stop already checked graph, route, samples and
    # elapsed time. Some official edges cross default scene boundaries.
    # Only an exact directed pair can do so, never a dungeon or arena gate.
    from .xianyu_roof import edges
    scene = player.actor.body.spaceno
    if walls is airwalls.initial(scene):
        if flight is not None:
            # Some exact directed pairs fly over a boundary whose base is
            # above the straight chord. Check the actual authored curve,
            # never a boundary touched only by the client's lateral jitter.
            old, new = flight.path.origin, flight.path.dest
            for wall in hits:
                if crosses_wall(wall, old, new):
                    continue
                if not flight.motion or not any(crosses_wall(wall, a, b)
                        for (_, a), (_, b) in pairwise(flight.motion.keys)):
                    return True
        for edge in edges(player.session.app.world.tw, scene):
            if new == edge.dest and old in (edge.start, struct.unpack('3f', struct.pack('3f', *edge.start))):
                return False
    return True


def _wall_contact(player, old, xyz):
    # An interactive trap can be exactly at barrier_position. PositionInfo
    # rounds its coordinates to float32, sometimes just beyond the plane.
    # Keep the server pose strictly on the approach side so a second step
    # cannot use that rounding to walk through a still-closed barrier.
    for wall in _active_walls(player):
        if not crosses_wall(wall, old, xyz):
            continue
        x, _, z = wall['barrier_position']
        if (wall.get('thickness') or wall.get('pitch')
                or xyz[::2] != struct.unpack('ff', struct.pack('ff', x, z))):
            raise MoveError('active_airwall')
        xyz = (math.nextafter(x, old[0]), xyz[1], math.nextafter(z, old[2]))
        if crosses_wall(wall, old, xyz):
            raise MoveError('active_airwall')
    return xyz


@dataclass(frozen=True, slots=True)
class Limits:
    minimum: tuple[float, float, float]
    maximum: tuple[float, float, float]
    max_speed: float
    burst: float

    @classmethod
    def from_row(cls, row):
        return cls(row['minimum'], row['maximum'], row['max_speed'], row['burst'])

    def destination(self, xyz, yaw):
        if (len(xyz) != 3 or any(type(v) not in (int, float) or not math.isfinite(v)
                                for v in (*xyz, yaw))):
            raise MoveError('invalid_coordinates')
        if any(not lo <= v <= hi for lo, v, hi in zip(self.minimum, xyz, self.maximum)):
            raise MoveError('outside_test_area')
        if abs(yaw) > math.tau:
            raise MoveError('invalid_yaw')


def _model(tw, body):
    school = tw.rows['school_show'].get(body.school)
    if school and body.body_type in school['bodytype']:
        return school['model_id_2'][school['bodytype'].index(body.body_type)]


def _translation(clip):
    # Absolute model-local offsets, not increments. A return to the origin
    # does not grant a second outward dash.
    return max((xyz for _, _, xyz in clip['trans']),
               key=lambda xyz: math.hypot(xyz[0], xyz[2]), default=(0., 0., 0.))


@cache
def _roots():
    from .tables import BUILD, TableError, _freeze, unique

    if MOTION_FILE.resolve() != MOTION_FILE:
        raise TableError('skill_motion', reason='redirected_source')
    raw = MOTION_FILE.read_bytes()
    if sha256(raw).hexdigest() != MOTION_DIGEST:
        raise TableError('skill_motion', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD or len(doc['rows']) != doc['counts']['bound']:
        raise TableError('skill_motion', reason='invalid_projection')
    return _freeze(doc['rows'])


def _root(number, model, clip):
    if clip['trans']:
        return None
    rows = _roots()
    root = rows.get(f'{number}_{model}_0') or rows.get(f'{number}_{model}')
    if root and math.isclose(root['duration'], clip['duration'], abs_tol=1e-5):
        return root


@cache
def _support_delta():
    from . import ground_motion
    try:
        return ground_motion.index()['controller']['SupportedDelta']
    except (OSError, ValueError, KeyError):
        return 0.


@cache
def _ground_limits(scene):
    from . import ground_motion
    data = ground_motion.index()
    ctrl = data['controller']
    return data['steps'].get(str(scene), ctrl['StepOffset']), ctrl['MaxSlope']


@cache
def _resources():
    """Prime immutable projections at Travel creation, outside pose/cast handlers."""
    from . import airborne, cutscene_motion, dungeon_cues, ground_motion

    airwalls._index()
    dungeon_cues.records()
    _roots()
    _support_delta()
    airborne._jump_models()
    ground_motion.jump_models()
    ground_motion.skill_tracks()
    cutscene_motion.index()
    return ground_motion.GroundMotion()


@dataclass(slots=True)
class _LocalMove:
    scope: tuple
    started: float
    until: float


@dataclass(slots=True)
class _AirSkill:
    scope: tuple
    cast: object
    origin: tuple
    until: float
    stop: tuple | None = None
    discarded: float | None = None


@dataclass(slots=True)
class _QueuedRoot:
    """One unsampled stride through a continuous local attack sequence.

    StateSkill:161–167,206–208, SkillHelper:382–397. Pure P4347–4481:
    an animation, airborne contact pair, then ordinary attacks and no pose
    until SkillEnd. Subsequent attacks cannot increase the signed distance.
    """
    cast: object
    origin: tuple
    scene: int
    model: int
    started: float
    until: float
    distance: float
    last: object
    deadline: float
    local: _LocalMove | None
    selected: bytes
    left_ground: bool = False
    landed: bool = False
    ended: float | None = None
    stop: tuple | None = None
    handoff: bool = False

    def contact(self, cast, on_land):
        if cast is self.cast:
            if not on_land:
                self.left_ground = True
            self.landed = self.left_ground and on_land

    def follows(self, player, model, now, *, terminal=False):
        body = player.actor.body
        return (self.cast.epoch == player.view.epoch and self.model == model
                and body.position == self.origin and body.spaceno == self.scene
                and self.started <= now <= self.until <= self.deadline and (terminal or self.stop is None)
                and not self.last.target and not self.cast.target and self.selected == player.combat.target)

    def chain(self, player, model, now, cast, clip, jitter):
        # skill_panel.default_skill and skill.combo describe the entire normal
        # attack chain. A new root or a targeted attack cannot extend it.
        if not self.follows(player, model, now) or cast.tid <= self.last.tid:
            return False
        if self.last is not self.cast and cast.row['id'] != (
                self.last.row.get('combo') or self.last.main):
            return False
        self.last, self.ended = cast, None
        self.until = min(self.deadline, now + clip['duration'] + jitter)
        return True

    def covers(self, player, xyz, now, received_at, available, jitter):
        from . import p11_battlefield as pvp
        world = player.session.app.world
        last = self.last
        if (last is self.cast or player.combat.cast or player.pending or player.air.active
                or not player.air.on_land or player.air.scripted or getattr(player, 'roof', None)
                or player.combat.dead or player.combat.forbid_move or pvp.forbid_move(world, player)
                or self.ended is None or not 0 <= now - self.ended <= jitter
                or player.combat.last_ended != (last.epoch, last.main, last.row['id'], last.tid)
                or not self.follows(player, _model(world.tw, player.actor.body), now, terminal=True)):
            return False
        if self.stop:
            at, point = self.stop
            if (self.handoff and player.travel._local is not None
                    or not self.ended <= at <= received_at or math.dist(point, xyz) > 1e-4):
                return False
        elif not self.landed:
            return False
        dx, dy, dz = (b - a for a, b in zip(self.origin, xyz))
        sx, sz = math.sin(self.cast.yaw), math.cos(self.cast.yaw)
        along = dx * sx + dz * sz
        # No selected entity: never use a chase radius or reported target.
        # Bound the terminal sample by the original animation and its signed
        # stop-short offset, with terrain paid out of ordinary ground credit.
        short = self.distance + self.cast.row.get('skill_dest_pos_fix', 0.)
        # A STOP followed immediately by another matched START/STOP
        # witnesses a clipped stride, not a second movement grant.
        minimum = player.travel.limits.burst if self.handoff else max(0., short - ARRIVAL_RADIUS)
        return (minimum < along <= self.distance
                and abs(dx * sz - dz * sx) <= ARRIVAL_RADIUS
                and slope_step(self.origin, xyz, available)
                and math.dist(self.origin, xyz) <= world.tw.get('move_speed', 1)['run'] * (received_at - self.started))


@dataclass(slots=True)
class _SkillMotion:
    """One bounded displacement in the frame of an accepted Combat.Cast."""
    cast: object
    scene: int
    school: int
    body_type: int
    start: float
    origin: tuple
    duration: float
    distance: float
    heading: float | None
    paid: bool
    used: float = 0.
    ended: bool = False
    adjusted: float | None = None
    back_heading: float | None = None
    return_window: tuple | None = None
    outbound: tuple | None = None
    outward_window: tuple | None = None
    lead: tuple | None = None
    locked: object | None = None
    selected: bytes = b''
    target_position: tuple | None = None
    placement: tuple | None = None
    radius: float = 0.
    offset: float = 0.
    subscribed: bool = False

    def matches(self, player):
        if not self.locked:
            return True
        if (self.cast.target != self.locked.entity.wire_id
                or player.combat.target != self.selected and player.combat.target != self.cast.target):
            return False
        if self.subscribed:
            member = player.view.members.get(self.locked.guid)
            if not member or member.actor is not self.locked:
                return False
        return True

    def deviation(self, xyz):
        if self.target_position:
            return math.dist(self.target_position[::2], xyz[::2])

    def returning(self, old, xyz, now):
        # EW4 P9371–9408, P9730–9778: the delayed distance and height
        # invert the checked outbound step. Confine this inference to a
        # single reverse segment of a still-live, target-bound animation.
        if (not self.outbound or self.ended
                or not self.return_window[0] <= now <= self.return_window[1]):
            return False
        start, end = self.outbound
        return math.dist(old, end) <= ARRIVAL_RADIUS and math.dist(xyz, start) <= ARRIVAL_RADIUS

    def covers(self, old, xyz, yaw, now, elapsed, limits, available):
        if (self.heading is None or not self.paid or self.outbound
                or self.adjusted is not None and (self.ended or self.used >= self.distance)):
            return False
        roll = self.cast.row.get('mode') == 'roll'
        if roll and math.cos(yaw - self.heading) <= 0:
            return False
        sx, sz = math.sin(self.heading), math.cos(self.heading)
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        along = dx * sx + dz * sz
        x, y, z = (b - a for a, b in zip(self.origin, xyz))
        # A single burst interval bounds coalesced keyframes. The HD end
        # marker can be much later than the last moving frame (dodge).
        window = min(self.duration, limits.burst / limits.max_speed)
        rate = self.distance / window
        cap = min(self.distance, limits.burst + rate * (now - self.start))
        if self.outward_window and not self.outward_window[0] <= now <= self.outward_window[1]:
            # Before the main leg only the small opening translation and
            # existing ordinary balance can be spent. Both count toward used.
            if not self.lead or not self.start <= now <= self.lead[0]:
                return False
            cap = min(cap, self.lead[1] + available)
        # SkillHelper._check_enable_pose_sender:382 can suppress the middle
        # of an animation. A small initial sample need not be the start of
        # translation (P4164–4174). A signed negative-Z clip also has an
        # intrinsic direction with no selection. Both need an ordinary
        # first step; neither can spend the start offset a second time.
        coalesced = (not roll and self.adjusted is None and self.used > 0
                     and (self.cast.target or self.back_heading is not None)
                     and self.cast.row.get('chase') == 1)
        # A signed backstep may follow a slope (P11129–35). Vertical
        # travel still costs ordinary packet credit; it buys no distance.
        side = x * sz - z * sx
        slope = (self.back_heading is not None and coalesced and abs(side) <= ARRIVAL_RADIUS
                 and slope_step(self.origin, xyz, limits.burst) and slope_step(old, xyz, available))
        extra = 0.
        if self.outward_window and cap == self.distance:
            # SkillHelper.check_dest_pos:459–495. Both pre-steps and a
            # coalesced endpoint count from the immutable cast origin.
            # P21318, W4194–4201: the client still faced the locked mob's
            # authored pose while its live position was already approaching.
            # Only that exact XZ is eligible and the lag costs normal credit.
            if (self.placement and not self.used and not self.ended
                    and math.dist(self.placement[::2], xyz[::2]) <= 1e-4
                    and abs(xyz[1]-self.placement[1]) <= _support_delta()
                    and math.dist(self.target_position, xyz) <= available):
                return along > 0 and slope_step(old, xyz, available)
            extra = max(0., self.used + along - cap)
            if extra > 1e-4 and (self.offset or extra > self.radius or self.deviation(xyz) > self.radius):
                return False
            slope = (abs(side) <= ARRIVAL_RADIUS and slope_step(old, xyz, available)
                     and abs(xyz[1] - self.target_position[1]) <= ARRIVAL_RADIUS
                     and slope_step(self.origin, xyz, limits.burst))
        return (0 < along and (coalesced or along <= limits.burst + rate * elapsed)
                and 0 < x * sx + z * sz <= cap + extra + 1e-4
                and self.used + along <= cap + extra + 1e-4
                and (slope or math.hypot(side, y) <= ARRIVAL_RADIUS)
                and math.hypot(dx * sz - dz * sx, dy, extra) <= available)

    def debit(self, old, xyz, yaw, *, extended=False, previous_yaw=None):
        if old[::2] == xyz[::2]:
            return
        # Only an ordinarily accepted roll step may establish its new facing.
        if self.heading is None:
            self.heading = yaw
        dx, dz = xyz[0] - old[0], xyz[2] - old[2]
        # SkillHelper._get_skill_yaw:94–115 may keep physics yaw even
        # when a monster turns. A first ordinary, collinear backstep can
        # select the pre-cast server facing, never the new packet's yaw.
        if self.back_heading is not None and not self.used and not extended:
            # P14416/18 turn in place after SkillBegin. Only the already
            # checked yaw can explain the first paid backward sample.
            bearing = math.atan2(dx, dz)
            if (previous_yaw is not None
                    and abs(math.remainder(previous_yaw - yaw, math.tau)) <= ARRIVAL_TURN
                    and abs(math.remainder(bearing - previous_yaw - math.pi, math.tau)) <= ARRIVAL_TURN
                    and (self.cast.target or math.cos(self.heading - previous_yaw - math.pi) > 0)):
                self.heading = previous_yaw + math.pi
            elif (abs(math.remainder(bearing - self.back_heading, math.tau)) <= ARRIVAL_TURN
                  and math.cos(self.heading - self.back_heading) > 0):
                self.heading = self.back_heading
        self.used += max(0., dx * math.sin(self.heading) + dz * math.cos(self.heading))
        if self.adjusted is not None and self.used + 1e-4 >= self.adjusted:
            # Either endpoint spends the same dash. A second packet cannot
            # claim the offset again after stopping short of the target.
            if extended:
                self.offset = max(0., self.used - self.distance)
            self.used = self.distance
            if extended and self.return_window and self.outbound is None:
                self.outbound = old, xyz


@dataclass(frozen=True, slots=True)
class Landing:
    """A single checked free-flight landing, scoped to this map incarnation."""
    epoch: int
    scene: int
    height: float
    at: float


@dataclass(slots=True)
class _Relocation:
    source: tuple
    anchor: tuple
    deadline: float
    approach: tuple | None = None
    residual: tuple | None = None

    def in_transit(self, xyz, now):
        # A trap can fire between two ordinary running samples. Android
        # continues on the incoming heading until on_transform_updated.
        # This envelope only discards input. It never credits a position.
        if not self.approach or math.dist(xyz, self.anchor) <= ARRIVAL_RADIUS:
            return False
        ux, uz, rate = self.approach
        age = min(now, self.deadline) - (self.deadline - DELIVERY_TIMEOUT)
        dx, dy, dz = (b-a for a, b in zip(self.source, xyz))
        return (age >= 0 and 0 < dx*ux + dz*uz <= rate*age + ARRIVAL_RADIUS
                and math.hypot(dx*uz - dz*ux, dy) <= ARRIVAL_RADIUS)


@dataclass(slots=True)
class Travel:
    """Limit cumulative 3-D distance even when speed is zero or absent."""
    limits: Limits
    updated: float
    remaining: float
    correct_after: float = 0.0
    loading_hint_seen: bool = False
    roll: _SkillMotion | None = None
    skill: _SkillMotion | None = None
    queued: _QueuedRoot | None = None
    _seen_cast: object | None = None
    _last_pose: tuple | None = None
    _approach: tuple | None = None
    _actor: object | None = None
    relocation: _Relocation | None = None
    _relocation_tail: _Relocation | None = None
    tutorial_recovery: tuple | None = None
    previous_ground: tuple | None = None
    banquet_dash: tuple | None = None
    deck_end: tuple | None = None
    movie_stop: tuple[int, float] | None = None
    _movie_sample: tuple | None = None
    movie_tail: _MovieTail | None = None
    tail_match: str | None = None
    landing: Landing | None = None
    sequence: int = 0
    received_at: float | None = None  # diagnostic only, never replenishes credit
    _scope: tuple | None = None
    _local: _LocalMove | None = None
    queue_reason: str | None = None
    horizontal_used: float = 0.
    vertical_used: float = 0.
    shore: tuple | None = None
    mount_origin: tuple | None = None
    unverified_floor: tuple | None = None
    guide_stop: tuple | None = None
    air_skill: _AirSkill | None = None
    guide_landing: object | None = None

    def clear_tail(self):
        self.movie_stop = self.movie_tail = self._movie_sample = None

    def drop_queue(self, reason):
        if self.queued:
            self.queue_reason = reason
        self.queued = None
        self._local = None

    @property
    def has_motion(self):
        return any((self.queued, self.skill, self.roll, self.movie_stop, self._local,
                    self.banquet_dash, self.deck_end, self.landing))

    def interrupt(self, reason):
        """Revoke motion grants without rearming the current Combat.Cast."""
        self.sequence += 1
        self.drop_queue(reason)
        self.clear_tail()
        self.roll = self.skill = self.banquet_dash = self.deck_end = self.landing = None
        self.horizontal_used = self.vertical_used = 0.
        self.shore = self.unverified_floor = self.mount_origin = None
        # transform_locked cancels airborne state before relocating. The
        # last checked heading, like _last_pose, is evidence, never credit.
        if reason != 'cancelled':
            self._approach = None
        self.guide_stop = self.air_skill = self.guide_landing = None

    def bind(self, player):
        scope = player.view.epoch, player.actor.body.spaceno, getattr(player, 'space_id', None)
        if self._scope is not None and (self._scope != scope or self._actor is not player.actor):
            self.interrupt('scene_or_actor')
            self._last_pose = None
            self.relocation = self._relocation_tail = None
        self._scope, self._actor = scope, player.actor

    def warm_ground(self, player):
        body = player.actor.body
        x, y, z = body.position
        ahead = (x + self.limits.burst*math.sin(body.yaw), y,
                 z + self.limits.burst*math.cos(body.yaw))
        _resources().query(body.spaceno, body.position, ahead)

    def local_move(self, player, start, args, now):
        """StateSkill.enter/leave, SyncMainPlayer:42–67. STOP never commits a pose."""
        from .tables import position
        from .xianyu_roof import scope

        self.bind(player)
        current = scope(player)
        if start:
            self.air_skill = None
            if self.guide_landing and (not self.guide_landing.stop or not current
                    or args[0] != player.session.app.codec.wire(current[1])):
                self.guide_landing = None
            queue = self.queued
            if (queue and queue.stop and not queue.handoff and current and queue.local
                    and current == queue.local.scope and args[0] == player.session.app.codec.wire(current[1])
                    and not player.combat.cast and 0 <= now - queue.stop[0] <= POSE_INTERVAL
                    and now <= queue.until):
                # SyncMainPlayer:42–67. The terminal pose can sit behind one
                # whole local-mode change on the same physics tick (P1324–28).
                # Keep both deadlines and the first STOP's exact endpoint.
                queue.handoff = True
                self._local = queue.local
                return
            self.drop_queue('new_local_move')
            if current and args[0] == player.session.app.codec.wire(current[1]):
                self._local = _LocalMove(current, now, now + DELIVERY_TIMEOUT)
            return
        local, self._local = self._local, None
        if self.guide_landing and not self.guide_landing.stopped(player, args, now):
            self.guide_landing = None
        if self.air_skill:
            skill = self.air_skill
            point, change = args
            if (current == skill.scope and now <= skill.until and not skill.stop
                    and type(change) in (bool, int) and change == 1
                    and type(point) is list and position(tuple(point))):
                skill.stop = now, tuple(point)
            else:
                self.air_skill = None
        queue = self.queued
        if not queue:
            return
        point, change = args
        if (not local or local is not queue.local or not current or local.scope != current
                or type(change) not in (bool, int) or change != 1
                or type(point) is not list or not position(tuple(point))
                or queue.last is queue.cast or player.combat.cast or queue.ended is None
                or not queue.ended <= now <= queue.until):
            self.drop_queue('invalid_local_stop')
            return
        if queue.stop:
            at, previous = queue.stop
            if (not queue.handoff or not 0 <= now-at <= POSE_INTERVAL
                    or math.dist(previous, point) > 1e-4):
                self.drop_queue('invalid_local_stop')
                return
        queue.stop = now, tuple(point)

    def discard_air_skill_tail(self, player, xyz, now):
        """A failed aerial combo can flush the same unsimulated pose twice.

        P3272–3294: never install the reported STOP or award displacement.
        Require both local pairs and the identical, still active first cast.
        """
        from .xianyu_roof import scope
        skill, self.air_skill = self.air_skill, None
        if not skill or not skill.stop:
            return False
        stopped, point = skill.stop
        valid = (skill.scope == scope(player) and skill.cast is player.combat.cast
                 and not player.air.active and not player.air.on_land
                 and skill.origin == player.actor.body.position and now <= skill.until
                 and 0 <= now-stopped <= POSE_INTERVAL and math.dist(point, xyz) < 1e-4
                 and math.dist(skill.origin[::2], xyz[::2]) <= self.limits.burst
                 and xyz[1] > skill.origin[1] + self.limits.burst)
        # EW7 P7052–54: physics and the pose sender both flush the same
        # STOP within one tick. Never refresh the tick or publish its height.
        if valid and skill.discarded is None:
            skill.discarded = now
            self.air_skill = skill
            return True
        return valid and skill.discarded is not None and now > skill.discarded

    def record_landing(self, player, height, now):
        body = player.actor.body
        if (self._actor is player.actor and self._last_pose == body.position
                and not self.relocation and not player.combat.cast):
            self.landing = Landing(player.view.epoch, body.spaceno, height, now)

    def discard_movie_tail(self, player, info, now, *, known_only=False):
        # clean_up:620 sends STOP before the queued UI callback (:629).
        # P17428 is a full, speedless Android pose 32 ms later. Discard at
        # most one repeated copy of that same sample in the next sender
        # interval (SkillHelper:399, EW4 P16860–64). Never install either.
        stop, previous, tail = self.movie_stop, self._movie_sample, self.movie_tail
        if not stop:
            return False
        self.bind(player)
        self.clear_tail()
        self.tail_match = None
        if not (stop and stop[0] == player.view.epoch and not player.pending
                and not player.air.active and not player.air.scripted
                and 0 <= now - stop[1] <= 0.12
                and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                and info.dir.HasField('yaw') and info.HasField('stamp')
                and info.HasField('sextra') and not info.HasField('speed')
                and not info.HasField('guid') and not info.HasField('eid')):
            return False
        point = info.pos.x, info.pos.y, info.pos.z
        if tail and (tail.generation != self.sequence
                     or tail.body_type != player.actor.body.body_type
                     or tail.origin != player.actor.body.position
                     or math.dist(point, tail.origin) <= ARRIVAL_RADIUS):
            return False
        graph = tail.match(point) if tail else None
        if known_only and not graph:
            self.movie_stop, self._movie_sample, self.movie_tail = stop, previous, tail
            return False
        if previous and previous[0] == stop:
            # A short second frame must be another point on the same
            # archived actor branch. Unknown samples keep the EW4 rule.
            if graph and previous[3] in (None, graph) and now >= previous[1]:
                self.tail_match = graph
                return True
            self.tail_match = 'identical_sample'
            return now - previous[1] >= POSE_INTERVAL and previous[2] == point
        self.tail_match = graph or 'speedless_sample'
        self.movie_stop, self.movie_tail = stop, tail
        self._movie_sample = stop, now, point, graph
        return True

    def begin_skill(self, tw, player, now, *, target=None, received_at=None):
        """Call once after Combat.begin accepts a cast, with its locked target."""
        from . import ground_motion, skill_panel
        from .dungeon_cues import timeline

        body, cast = player.actor.body, player.combat.cast
        if not cast or cast is self._seen_cast:
            return
        self.bind(player)
        start = now if received_at is None else min(received_at, now)
        self._seen_cast = cast
        prior, local, guided = self.queued, self._local, self.guide_stop
        descent = self.guide_landing
        self.interrupt('new_cast')
        row = cast.row
        flight = player.air.scripted or getattr(player, 'roof', None)
        if (player.pending or player.air.active or player.combat.forbid_move or player.combat.dead
                or player.air.playback or flight and flight.armed
                or cast.epoch != player.view.epoch or row.get('school') != body.school):
            return
        model = _model(tw, body)
        number = row.get('skill_id') or row['id']
        clip = model and timeline(number, model, motion=True)
        if not clip:
            return
        if (guided and local and local.scope == guided[0].path.scope and guided[0].last == body.position
                and guided[1] <= local.started <= start <= guided[1] + POSE_INTERVAL
                and not player.air.on_land and row.get('is_fly_skill') and row.get('combo')
                and tw.rows['school_to_jump_skill'].get(body.school, {}).get('skill_id') == number):
            from .story_navigation import GuideLanding
            self.guide_landing = GuideLanding(guided[0], cast, start)
            self.air_skill = _AirSkill(local.scope, cast, body.position,
                                       start + clip['duration'] + POSE_INTERVAL)
        elif descent and descent.follows(player, cast, start):
            descent.cast = cast
            self.guide_landing = descent
        roll = row.get('mode') == 'roll'
        if roll and tw.get('jump_cost', f'{body.school}_roll_1')['id'] != row['id']:
            return
        x, _, z = _translation(clip)
        distance = math.hypot(x, z)
        heading = None if roll else cast.yaw + math.atan2(x, z)
        # SkillHelper.check_dest_pos:459–495, combat_consts:97 and
        # skill_consts:129. Target-locked skills can have no root motion.
        # Never turn spell radius or claimed cursor position into a dash.
        adjusted = None
        root = _root(number, model, clip)
        jitter = self.limits.burst / self.limits.max_speed
        if (not roll and not self.relocation and not flight
                and self._last_pose == body.position and self._actor is player.actor
                and player.air.on_land and row.get('chase') == 1 and not clip['trans']
                and now <= start + clip['duration'] + jitter):
            panel = skill_panel.native(tw, body.school, cast.main)
            ordinary = (not root and not row.get('attack_move_control') and panel
                        and panel['skill_slot'] in ('attack', 'attack_new'))
            if local and local.started <= start <= local.until and (ordinary or root):
                self._local = local
                local.until = start + clip['duration'] + jitter
            if (not cast.target and root and root['cue_match'] and root['destination'] and not root['return_at']
                    and row.get('attack_move_control') == 1 and row.get('skill_dest_pos') == 0
                    and row.get('cd') and abs(root['end'][0]) <= ARRIVAL_RADIUS
                    and self.limits.burst < root['end'][1] <= row.get('attack_distance_horizontal', 0)):
                deadline = start + row['cd']
                self.queued = _QueuedRoot(cast, body.position, body.spaceno, model, start,
                                          min(deadline, start + clip['duration'] + jitter),
                                          root['end'][1], cast, deadline, self._local, player.combat.target)
            elif (not cast.target and ordinary and prior and now <= prior.until
                  and prior.chain(player, model, start, cast, clip, jitter)):
                self.queued = prior
            if self.queued:
                self.queue_reason = None
        if (not roll and row.get('attack_move_control') == 1
                and row.get('skill_dest_pos') == 0 and cast.target):
            if target is None or target.entity.wire_id != cast.target:
                return
            dx, _, dz = (b - a for a, b in zip(body.position, target.body.position))
            reach = math.hypot(dx, dz)
            heading = math.atan2(dx, dz)
            # check_dest_pos builds G_MOTION_DEST_POS with the signed fix.
            # P3968,4793,5467 measured the full XZ distance to the locked
            # monster (within float32 rounding). Bound a merged pose by the
            # farther endpoint, never by chase range. CHASE_WALK alone only
            # calls navigate_follow before casting (SkillChase:186,245).
            limit = row.get('attack_distance_horizontal', 0)
            adjusted = min(limit, max(0., reach + row.get('skill_dest_pos_fix', 0.)))
            distance = min(limit, max(reach, adjusted))
        if distance <= 0:
            return
        motion = _SkillMotion(cast, body.spaceno, body.school, body.body_type, start,
                              body.position, clip['duration'], distance, heading, not roll,
                              adjusted=adjusted)
        if adjusted is not None:
            motion.locked, motion.selected = target, player.combat.target
            motion.target_position = tuple(target.body.position)
            motion.subscribed = target.guid in player.view.members
        if (not roll and adjusted is None and z < 0 and not x and row.get('chase') == 1
                and (not cast.target or target and target.entity.wire_id == cast.target)):
            motion.back_heading = body.yaw + math.pi
        if adjusted is not None and root and root['return_at'] and root['destination']:
            from .battle_range import collision_radius
            tracks = ground_motion.skill_tracks()['rows']
            key = f'{number}_{model}'
            track = tracks.get(key + '_0') or tracks.get(key)
            if track and math.isclose(track['duration'], clip['duration'], abs_tol=1e-5):
                legs = track['segments']
                back = next((seg for seg in legs if seg['phase'] == 'return'
                             and math.isclose(seg['start'], root['return_at'])), None)
                out = next((seg for seg in reversed(legs) if seg['phase'] == 'outbound'
                            and seg['end'] <= root['return_at']), None)
                if out and back:
                    motion.radius = collision_radius(tw, target)
                    point = getattr(target.body, 'point', None)
                    location = getattr(point, 'location', None)
                    if (location and motion.subscribed and target.entity.kind == 'Monster'
                            and point.scene == body.spaceno and point.number == target.template
                            and point.serial == target.placement
                            and location.position != motion.target_position):
                        dx, dy, dz = (b-a for a, b in zip(body.position, location.position))
                        if (math.hypot(dx, dz) <= limit + motion.radius
                                and abs(dy) <= ARRIVAL_RADIUS
                                and abs(math.remainder(math.atan2(dx, dz)-body.yaw, math.tau)) <= ARRIVAL_TURN):
                            motion.placement = location.position
                    if legs[0]['phase'] == 'outbound' and legs[0]['end'] < out['start']:
                        motion.lead = (start + legs[0]['end'] + POSE_INTERVAL,
                                       legs[0]['bounds'][2][1])
                    motion.outward_window = (start + out['start'] - POSE_INTERVAL,
                                             start + out['end'] + jitter)
                    motion.return_window = (start + back['start'] - POSE_INTERVAL,
                                            start + back['end'] + jitter)
        if roll:
            self.roll = motion
        else:
            self.skill = motion
            if not cast.target and row.get('attack_move_control') == 1:
                self.banquet_dash = cast.epoch, cast.tid, motion.origin, cast.yaw, model

    def begin_roll(self, tw, player, now):
        self.begin_skill(tw, player, now)

    def end_skill(self, cast):
        if self.queued and self.queued.last is cast:
            self.queued.ended = time.monotonic()
        if self.roll and self.roll.cast is cast:
            self.roll = None
        if self.skill and self.skill.cast is cast:
            self.skill.ended = True

    def _active_skill(self, player, now):
        cast = getattr(player.combat, 'cast', None)
        # Only Combat.begin can create a grant. A late pose must never
        # recreate an unobserved cast after a transfer or interruption.
        motion = self.roll or self.skill
        if not motion:
            return None
        from . import p11_battlefield as pvp
        body, issued = player.actor.body, motion.cast
        if cast is not issued:
            if (cast or motion is self.roll or not motion.used
                    or player.combat.last_ended != (issued.epoch, issued.main, issued.row['id'], issued.tid)):
                self.skill = self.roll = None
                return None
            motion.ended = True
        jitter = self.limits.burst / self.limits.max_speed
        window = (min(motion.duration, 2 * jitter) if motion is self.roll
                  else motion.duration + jitter)
        if (issued.epoch != player.view.epoch or player.pending or player.air.active
                or not motion.matches(player) or player.combat.dead
                or player.combat.forbid_move or pvp.forbid_move(player.session.app.world, player)
                or (body.school, body.body_type, body.spaceno) != (motion.school, motion.body_type, motion.scene)
                or not 0 <= now - motion.start <= window):
            self.skill = self.roll = None
            return None
        return motion if motion.paid else None

    @classmethod
    def start(cls, limits, now):
        _resources()
        return cls(limits, now, limits.burst)

    def relocate(self, now, *, source=None, anchor=None):
        # transform_locked updates the same body *before* calling relocate.
        # Retain the preceding accepted value separately from that reference.
        source = self._last_pose if source is None else source
        if anchor is None and self._actor is not None:
            anchor = self._actor.body.position
        self.relocation = self._relocation_tail = None
        self.previous_ground = None
        self.landing = None
        if source and anchor and math.dist(source, anchor) > 2 * ARRIVAL_RADIUS:
            approach = (self._approach if source == self._last_pose
                        and 0 <= now-self.updated <= POSE_INTERVAL else None)
            self.relocation = _Relocation(source, anchor, now + DELIVERY_TIMEOUT, approach)
        self._last_pose = anchor
        # Leave room for Android to settle on terrain. A full burst here
        # would let a delayed pre-transfer sample undo a short relocation.
        self.updated, self.remaining = now, min(self.limits.burst, 0.5)
        self.correct_after = 0.0
        self.interrupt('relocation')

    def stale_relocation(self, player, xyz, now):
        if not self.relocation and not self._relocation_tail:
            return False
        self.bind(player)
        pending = self.relocation or self._relocation_tail
        if not pending:
            return False
        if player.pending or player.actor.body.position != pending.anchor:
            self.relocation = self._relocation_tail = None
            return False
        # Only discard a source residual or its bounded continuation.
        # Unrelated poses still go through wall, speed and distance checks.
        radius = min(self.limits.burst, math.dist(pending.anchor, pending.source) / 2)
        if self._relocation_tail and pending.residual:
            return xyz == pending.residual
        if math.dist(xyz, pending.source) < radius or pending.in_transit(xyz, now):
            pending.residual = xyz
            return True
        return False

    async def remind_relocation(self, player, now):
        pending = self.relocation
        if not pending or now < pending.deadline:
            return
        body = player.actor.body
        if player.pending or body.position != pending.anchor:
            self.relocation = None
            return
        # End pending mode even if the client never acknowledges. After
        # one reminder only a frozen residual can repeat.
        # It provides no travel credit and cannot block an actual arrival.
        self._relocation_tail, self.relocation = pending, None
        session = player.session
        async with movement_delivery(session):
            await session.reply('on_transform_updated', list(pending.anchor), body.yaw)
        session.app.counters['position_corrections'] += 1
        session.log('protocol', event='position_correction', reason='relocation_timeout',
                    scene=body.spaceno)

    def mount_changed(self, player, mounted):
        """Bind one rim adjustment to the mount pose. Water also has its own footprint."""
        from .p10_scene import root
        self.bind(player)
        self.shore = None
        self.mount_origin = player.actor.body.position if mounted else None
        water = root(player, 'jump')
        if mounted and water.get('InWater') and not water.get('InDeepWater'):
            self.shore = self.unverified_floor or player.actor.body.position

    def _mount_path(self, player, old, xyz, available):
        """Physics.__force_move_on_land:773, _swim:1288, _supported_changed:1375."""
        from .p10_scene import root

        horizontal = math.dist(old[::2], xyz[::2])
        rise = xyz[1] - old[1]
        scene = player.actor.body.spaceno
        water = root(player, 'jump')
        engine = _resources()
        # A water flag is not evidence of a floor. A ground trace can
        # already be valid while the independent contact RPC is in flight.
        support = None
        rim = False
        if not water.get('InDeepWater') and horizontal <= available:
            support = engine.query(scene, old, xyz, steps=True)
            if (0 < horizontal < ARRIVAL_RADIUS and rise > 0 and support.status == 'unsupported'
                    and not engine.query(scene, old, old).path):
                tw = player.session.app.world.tw
                model = tw.rows['model'].get(_model(tw, player.actor.body), {})
                radius, *_ = model.get('cap_box') or (0.,)
                if horizontal <= radius:
                    support = engine.query(scene, old, xyz, radius=radius,
                                           mounting=self.mount_origin == old)
                    rim = True
            if support.status == 'blocked':
                raise MoveError('active_airwall', riding=True)
        if horizontal and support and support.path:
            # Follow the actual sheets as well as the straight packet chord.
            walls = tuple(_active_walls(player))
            prev = old
            for lo, hi, span in support.path:
                for t in (lo, hi):
                    point = (old[0] + t*(xyz[0]-old[0]), span.height(t),
                             old[2] + t*(xyz[2]-old[2]))
                    if prev != point and any(crosses_wall(w, prev, point) for w in walls):
                        raise MoveError('active_airwall', support_y=support.height)
                    prev = point
            return (math.dist(old, xyz) if rim else horizontal), support.height
        step, grade = _ground_limits(scene)
        # Physics:399–410 changes the capsule on water contact. Constrain
        # the entire transition to the original footprint, even if the water
        # RPC changes between two poses. Pay full distance, never a Y grant.
        if horizontal and self.shore and not water.get('InDeepWater'):
            tw = player.session.app.world.tw
            model = tw.rows['model'].get(_model(tw, player.actor.body), {})
            radius, *_ = model.get('water_cap_box') or (0.,)
            if (math.dist(self.shore[::2], xyz[::2]) <= radius
                    and abs(xyz[1]-self.shore[1]) <= step + _support_delta() + horizontal*grade
                    and abs(rise) <= radius + _support_delta()
                    and not (rise > _support_delta() and support and support.status == 'unsupported'
                             and engine.query(scene, xyz, xyz).path)):
                return math.dist(old, xyz), None
        # A verified floor cannot be abandoned to pick an upper layer.
        # Cold/missing data never grants horizontal-only debit. In particular
        # repeated sub-arrival lifts at a fixed XZ must not accumulate.
        if (rise > 0 and not slope_step(old, xyz, self.limits.burst)
                or rise > max(step, grade*horizontal) + _support_delta()
                or rise > 0 and self.unverified_floor and horizontal < ARRIVAL_RADIUS
                and xyz[1] - self.unverified_floor[1] > _support_delta()
                or rise and support and support.status == 'unsupported'
                and engine.query(scene, old, old).path):
            raise MoveError('ground_mount_lift', riding=True, horizontal_available=available,
                            vertical_available=min(horizontal, available),
                            support_y=engine.query(scene, old, old).height)
        return math.dist(old, xyz), None

    def check(self, old, xyz, yaw, speed, now, *, arrival_yaw=None, speed_limit=None,
              vertical_return=0.0, player=None, has_position=True, received_at=None):
        sample = now if received_at is None else min(received_at, now)
        self.limits.destination(xyz, yaw)
        if player:
            self.bind(player)
            if player.combat.dead or player.combat.forbid_move or player.pending:
                self.interrupt('inactive')
            if self.queued and now > self.queued.until:
                self.drop_queue('expired')
        if player and arrival_yaw is None and old != xyz:
            xyz = _wall_contact(player, old, xyz)
        maximum = max(self.limits.max_speed, speed_limit or 0)
        riding = False
        if player is not None and arrival_yaw is None and not player.air.active:
            from .mounts import motion_limit
            from .p10_scene import root
            mount = root(player, 'mount')
            riding = mount.get('is_riding', False)
            limit = motion_limit(player, now, xyz, mount=mount)
            if limit is not None:
                # The map ceiling covers transitions such as water dashes
                # and slides. A mount always has its own stricter envelope.
                maximum = limit if riding else max(maximum, limit)
                # PositionInfo carries float32. Tolerate only rounding of
                # the reported rate, never grant extra distance.
                if speed > maximum and math.isclose(speed, maximum, rel_tol=1e-7):
                    speed = maximum
        if not 0 <= speed <= maximum:
            raise MoveError('speed_range')
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        distance = math.dist(old, xyz)
        elapsed = max(sample - self.updated, 0.0)
        burst = self.limits.burst * maximum / self.limits.max_speed
        if riding and not mount.get('is_flying'):
            # EW6 P3620–32: two 200–250 ms reports can coalesce. Capacity
            # absorbs jitter only; the refill rate stays at motion_limit.
            burst = max(self.limits.burst, 2 * .25 * maximum)
        available = min(burst, self.remaining + elapsed * maximum)
        support_y = None
        if riding and not mount.get('is_flying') and distance:
            distance, support_y = self._mount_path(player, old, xyz, available)
        if arrival_yaw is not None:
            # Android can load the correct ground coordinates and still
            # report the facing from the previous scene in its first sample.
            # Terrain settling may move y further than the horizontal arrival
            # tolerance; keep both inside this packet's movement allowance.
            if math.hypot(dx, dz) > ARRIVAL_RADIUS or abs(dy) > available:
                raise MoveError('arrival_position')
            if abs(math.remainder(yaw - arrival_yaw, math.tau)) > ARRIVAL_TURN:
                raise MoveError('arrival_direction')
        motion = self._active_skill(player, now) if player is not None else None
        if player and player.air.active and now >= player.air.deadline:
            raise MoveError('distance_limit', expired=True)
        axes = (player.air.axis_credit(player, sample, maximum, burst)
                if player and player.air.active else None)
        if axes:
            player.air.check_arc(xyz, sample, maximum, burst)
        # A standing jump may use at most one more burst strictly downwards.
        # Always debit the full distance, leaving no credit for ground motion.
        deck_return = False
        reverse = (motion and motion.returning(old, xyz, sample)
                   and now <= motion.return_window[1])
        if distance > available:
            guide = getattr(player.air, 'scripted', None) if player else None
            guided = (guide and guide.guide and guide.motion and guide.last == xyz
                      and math.hypot(dx, dz) <= available and not riding)
            if (self.guide_landing and player and has_position and not riding and arrival_yaw is None
                    and self.guide_landing.covers(player, xyz, sample, available)):
                guided = True
            returning = (old[::2] == xyz[::2] and xyz[1] < old[1]
                         and distance <= available + min(vertical_return, self.limits.burst))
            moving = (reverse or motion and (not motion.outward_window or now <= motion.outward_window[1])
                      and motion.covers(old, xyz, yaw, sample, elapsed, self.limits, available))
            if (self.queued and player and has_position and not riding and not self.relocation
                    and distance <= maximum * elapsed):
                moving = self.queued.covers(player, xyz, now, sample, available, burst / maximum)
                if not moving:
                    self.queue_reason = 'terminal_mismatch' if self.queued.stop else 'missing_evidence'
                    if self.queued.stop:
                        self.drop_queue('terminal_mismatch')
            airborne = player and (axes and player.air.within_stage(xyz, axes, sample, burst)
                                   or player.air.covers_motion(player, xyz, sample, available))
            if player and self.banquet_dash and distance <= maximum * elapsed:
                from .story_navigation import deck_catchup
                deck_return = deck_catchup(player, xyz, elapsed)
            if arrival_yaw is not None or not (returning or moving or airborne or deck_return or guided):
                detail = dict(available=round(available, 4), distance=round(distance, 4),
                              horizontal_available=round(available, 4), vertical_available=round(available, 4),
                              support_y=support_y)
                if riding:
                    detail['riding'] = True
                if player and player.air.active:
                    detail['vertical_return'] = round(vertical_return, 4)
                if axes:
                    detail.update(horizontal_available=round(axes[0], 4),
                                  vertical_available=round(axes[1], 4))
                raise MoveError('distance_limit', **detail)
        if axes:
            player.air.debit_stage(axes, math.hypot(dx, dz), dy, sample, self)
        if motion:
            motion.debit(old, xyz, yaw, extended=distance > available,
                         previous_yaw=player.actor.body.yaw)
            if reverse or motion.ended and has_position:
                self.skill = None
        if self.banquet_dash and has_position and player and not player.combat.cast:
            self.banquet_dash = None
        if player and has_position:
            if self.guide_landing and (player.air.on_land or not self.guide_landing.current(player, now)):
                self.guide_landing = None
            self._approach = None
            if old != xyz:
                self.mount_origin = None
            length = math.hypot(dx, dz)
            if (length > ARRIVAL_RADIUS and arrival_yaw is None and not player.air.active
                    and not motion and not self.relocation and distance <= available):
                # A turn inside a physics interval leaves a chord between
                # reports. P12775–79 continues along the checked exit yaw,
                # 0.361 m off the previous point. This only discards input.
                sx, sz = math.sin(yaw), math.cos(yaw)
                if dx*sx + dz*sz > 0 and abs(dx*sz - dz*sx) <= ARRIVAL_RADIUS:
                    self._approach = sx, sz, maximum
                else:
                    self._approach = dx/length, dz/length, maximum
            if not riding or support_y is not None or math.hypot(dx, dz) >= ARRIVAL_RADIUS:
                self.unverified_floor = None
            elif old != xyz and self.unverified_floor is None:
                self.unverified_floor = old
            if self.shore and (not riding or math.dist(self.shore[::2], xyz[::2]) > ARRIVAL_RADIUS):
                self.shore = None
            # StateSkill.enter/leave brackets the whole combo. A pose
            # consumes the stride, not the local mode (P2652–3226).
            local = self._local
            self.drop_queue('position_consumed')
            if local and player.combat.cast and now <= local.until:
                self._local = local
            if arrival_yaw is not None or motion or deck_return or self.relocation:
                self.landing = None
            if old != xyz and not player.air.active and arrival_yaw is None:
                self.previous_ground = old, player.actor.body.yaw
            self._last_pose, self._actor = xyz, player.actor
            self.relocation = self._relocation_tail = None
            if self.tutorial_recovery and math.dist(self.tutorial_recovery[1], xyz) > ARRIVAL_RADIUS:
                self.tutorial_recovery = None
        self.clear_tail()
        self.horizontal_used += math.hypot(dx, dz)
        self.vertical_used += abs(dy)
        self.updated, self.remaining = max(sample, self.updated), max(0.0, available - distance)
        return xyz

    def should_correct(self, now):
        if now < self.correct_after:
            return False
        self.correct_after = now + 0.25
        return True
