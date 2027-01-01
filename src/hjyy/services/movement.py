"""Per-map movement ownership, server clocks and single-use motion receipts."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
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
NORMAL_INTERVAL = 3 * POSE_INTERVAL  # SyncMainPlayer outside accelerated skill reports
# SERVER_DRAFT_POLICY: ground clearance and grade, independent of teleport
# arrival precision. EW6 P17333–46 settles 0.805 m within 0.1 m XZ, then
# climbs 3.9 m over 5 m. Check both the chord and the retained anchor.
GROUND_CLEARANCE = .9
GROUND_GRADE = .6
MAX_GROUND_DROP = 50.
WATER_WALK_HEIGHT = 1.5  # Physics._change_walk_water_height:1363
CORRECTION_RETRY = 1.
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
            player.travel.finish_motion('movie', stopped, stopped + NORMAL_INTERVAL + POSE_INTERVAL,
                                        self.origin, owner=self, points=tuple(points))
        player.air.playback = None


@dataclass(slots=True)
class _ActionEnd:
    """One scoped finish. Echoes can only be discarded, never spent as motion."""
    source: str
    scope: tuple
    generation: int
    origin: tuple
    at: float
    until: float
    owner: object
    reason: str = 'stop'
    point: tuple | None = None
    points: tuple = ()
    local: object | None = None
    last_at: float | None = None
    graph: str | None = None
    consumed: bool = False

    def current(self, travel, player, now):
        return (not self.consumed and self.scope == travel._scope
                and self.generation == travel.sequence and not player.pending
                and self.at <= now <= self.until and not player.air.active
                and (self.source == 'roll' or self.origin == player.actor.body.position))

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
    Travel accounts for the horizontal path independently.
    """
    return abs(new[1] - old[1]) <= min(limit, math.dist(old[::2], new[::2]))


def _wall_state(player):
    """Instance events own their gates. Never union defaults back into a live flow."""
    scene = player.actor.body.spaceno
    scope_key = scene, getattr(player, 'space_id', None)
    switches = airwalls.ledger(player.session.app.world)
    return switches.resolve(scene, scope_key), switches.is_default(scene, scope_key)


def _active_walls(player):
    return _wall_state(player)[0]


def blocked_segment(player, old, new, *, flight=None):
    walls, is_default = _wall_state(player)
    hits = [wall for wall in walls if crosses_wall(wall, old, new)]
    if not hits:
        return False
    # NavigationFlight.can_stop already checked graph, route, samples and
    # elapsed time. Some official edges cross default scene boundaries.
    # Only an exact directed pair can do so, never a dungeon or arena gate.
    from .xianyu_roof import edges
    scene = player.actor.body.spaceno
    if is_default:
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


def _round_trip(number, model, duration, root):
    from . import ground_motion

    if not root or not root['return_at'] or not root['destination']:
        return
    tracks = ground_motion.skill_tracks()['rows']
    key = f'{number}_{model}'
    track = tracks.get(key + '_0') or tracks.get(key)
    if track and math.isclose(track['duration'], duration, abs_tol=1e-5):
        legs = track['segments']
        back = next((s for s in legs if s['phase'] == 'return'
                     and math.isclose(s['start'], root['return_at'])), None)
        out = next((s for s in reversed(legs) if s['phase'] == 'outbound'
                    and s['end'] <= root['return_at']), None)
        if out and back:
            return track, out, back


@cache
def _support_delta():
    from . import ground_motion
    try:
        return ground_motion.index()['controller']['SupportedDelta']
    except (OSError, ValueError, KeyError):
        return 0.


@cache
def _prime_motion():
    from . import airborne, cutscene_motion, dungeon_cues, ground_motion
    airwalls._index()
    dungeon_cues.records()
    _roots()
    airborne._jump_models()
    ground_motion.jump_models()
    ground_motion.skill_tracks()
    _support_delta()
    cutscene_motion.index()


@dataclass(slots=True)
class _Recovery:
    reason: str
    deadline: float
    sent: bool = False


@dataclass(slots=True)
class _LocalMove:
    scope: tuple
    started: float
    until: float
    consecutive: bool = False


@dataclass(frozen=True, slots=True)
class _Descent:
    """Unspent vertical jitter and time spent descending without support."""
    remaining: float
    age: float

    def step(self, limits, elapsed, distance, drop):
        from .xianyu_roof import GRAVITY
        # Physics.init_gravity:259. Server draft: one map burst shared
        # across the entire fall, plus the integral of v + g*t. Never
        # bank idle time or mint another burst by toggling contact.
        speed = limits.max_speed
        age = self.age if drop > distance else 0.
        earned = elapsed * (speed + GRAVITY * (age + elapsed / 2))
        available = self.remaining + earned
        if drop > available:
            raise MoveError('distance_limit', vertical_available=round(available, 4))
        remaining = min(limits.burst, available - drop)
        # Slow early samples still establish fall time. Bound its carry
        # by actual descent, so a long pause cannot preload acceleration.
        if drop > distance:
            age = min(age + elapsed, math.sqrt(age**2 + 2 * drop / GRAVITY))
        return _Descent(remaining, age) if age or remaining < limits.burst else None


@dataclass(slots=True)
class _WaterCrossing:
    # Physics._change_walk_water_height:1363 offsets the walk plane by
    # 1.5 m. Match both transitions to the same checked height (P18629–45).
    level: float
    entered: float
    left: float | None = None

    def matches(self, sample, xyz, rise):
        return (self.left is not None and 0 <= sample - self.left <= NORMAL_INTERVAL + POSE_INTERVAL
                and xyz[1] == self.level
                and abs(rise - WATER_WALK_HEIGHT) <= _support_delta())


@dataclass(slots=True)
class _Action:
    """One server-approved Cast, including any delayed local movement."""
    cast: object
    tid: int
    number: int
    model: int
    variant: int
    owner: object
    scope: tuple
    generation: int
    school: int
    body_type: int
    start: float
    origin: tuple
    duration: float
    until: float
    distance: float
    heading: float | None
    kind: str
    paid: bool
    rise: float = 0.
    buffered: float = 0.
    used: float = 0.
    ended_at: float | None = None
    frozen: float | None = None
    # StateSkill:161–208, SkillHelper:382–397. An unsampled root may
    # survive a directed ordinary combo, never a second displacement.
    last: object | None = None
    deadline: float = 0.
    local: _LocalMove | None = None
    left_ground: bool = False
    landed: bool = False
    stop: tuple | None = None
    handoff: bool = False
    adjusted: float | None = None
    back_heading: float | None = None
    approach_yaw: float | None = None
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
    terminal_root: bool = False
    local_track: tuple = ()
    held_pose: tuple | None = None
    reverse_setup: bool = False
    approach: tuple | None = None

    @property
    def scene(self):
        return self.scope[1]

    @property
    def ended(self):
        return self.ended_at is not None

    def valid(self, player, now):
        body = player.actor.body
        return (self.owner is player.actor and self.scope == player.travel._scope
                and self.generation == player.travel.sequence and self.cast.tid == self.tid
                and self.cast.epoch == player.view.epoch and self.start <= now <= self.until
                and (body.school, body.body_type) == (self.school, self.body_type)
                and self.model == _model(player.session.app.world.tw, body) and self.matches(player))

    def contact(self, cast, on_land):
        if cast is self.cast:
            if not on_land:
                self.left_ground = True
            self.landed = self.left_ground and on_land

    def follows(self, player, model, now, *, terminal=False):
        body = player.actor.body
        return (self.cast.epoch == player.view.epoch and self.model == model
                and body.position == self.origin and body.spaceno == self.scene
                and self.start <= now <= self.until and (terminal or self.stop is None)
                and (now <= self.deadline or terminal and self.stop and not self.handoff)
                and not self.last.target and not self.cast.target and self.selected == player.combat.target)

    def chain(self, player, model, now, cast, clip, jitter):
        # skill_panel.default_skill and skill.combo describe the entire normal
        # attack chain. A new root or a targeted attack cannot extend it.
        if not self.follows(player, model, now) or cast.tid <= self.last.tid:
            return False
        if self.last is not self.cast and cast.row['id'] != (
                self.last.row.get('combo') or self.last.main):
            return False
        self.last, self.ended_at = cast, None
        # A combo admitted before cooldown can finish its current clip
        # after it (EW9 pure P2151–2206). No new link beyond deadline.
        self.until = now + clip['duration'] + jitter
        if not self.local or self.local is not player.travel._local:
            self.until = min(self.until, self.deadline)
        return True

    def covers_stride(self, player, xyz, now, jitter):
        from . import p11_battlefield as pvp
        world = player.session.app.world
        last = self.last
        flight = player.air.scripted or getattr(player, 'roof', None)
        if (last is self.cast or player.combat.cast or player.pending or player.air.active
                or not player.air.on_land or flight and flight.armed
                or player.combat.dead or player.combat.forbid_move or pvp.forbid_move(world, player)
                or self.ended_at is None or not 0 <= now - self.ended_at <= jitter
                or player.combat.last_ended != (last.epoch, last.main, last.row['id'], last.tid)
                or not self.follows(player, _model(world.tw, player.actor.body), now, terminal=True)):
            return False
        if self.stop:
            at, point = self.stop
            if (self.handoff and player.travel._local is not None
                    or not self.ended_at <= at <= now or math.dist(point, xyz) > 1e-4):
                return False
        elif not self.landed:
            return False
        dx, _, dz = (b - a for a, b in zip(self.origin, xyz))
        sx, sz = math.sin(self.cast.yaw), math.cos(self.cast.yaw)
        along = dx * sx + dz * sz
        # No selected entity: never use a chase radius or reported target.
        # Bound the terminal sample by the original animation and its signed
        # stop-short offset. All terrain goes through the same vertical guard.
        short = self.distance + self.cast.row.get('skill_dest_pos_fix', 0.)
        # A STOP followed immediately by another matched START/STOP
        # witnesses a clipped stride, not a second movement grant.
        minimum = player.travel.limits.burst if self.handoff else max(0., short - ARRIVAL_RADIUS)
        return (minimum < along and math.hypot(dx, dz) <= self.distance + 1e-4
                and abs(dx * sz - dz * sx) <= ARRIVAL_RADIUS
                and math.hypot(dx, dz) <= world.tw.get('move_speed', 1)['run'] * (now - self.start))

    def matches(self, player):
        if not self.locked:
            return True
        # _settle_strikes clears the selection and the view later removes
        # the corpse. Neither changes the identity of this accepted cast.
        dead = (getattr(self.locked.body, 'died', None) is not None
                or getattr(self.locked.body, 'attrs', {}).get('HP', 1) <= 0)
        if (self.cast.target != self.locked.entity.wire_id
                or getattr(self.locked.body, 'spaceno', self.scene) != self.scene
                or player.combat.target not in (self.selected, self.cast.target)
                and not (dead and not player.combat.target)):
            return False
        if self.subscribed:
            member = player.view.members.get(self.locked.guid)
            return member.actor is self.locked if member else dead
        return True

    def deviation(self, xyz):
        if self.target_position:
            return math.dist(self.target_position[::2], xyz[::2])

    def phase(self, now):
        if self.ended:
            return 'frozen'
        if self.outbound:
            return 'return' if now >= self.return_window[0] else 'hold'
        if self.outward_window and now < self.outward_window[0]:
            return 'lead'
        return 'outbound' if self.used else 'start'

    def ordinary_prefix(self, player, old, xyz, yaw, now, rate):
        """Classify a delayed approach before locking the translation axis.

        StateSkill.enter and SyncMainPlayer flush independently. Only the
        first tick can carry a step earned *before* this cast. A locked dash
        with an authored destination cannot change its starting distance.
        """
        travel = player.travel
        if (self.used or self.ended or self.approach or self.adjusted is not None
                or self.origin != old or travel._last_pose != old or travel.relocation
                or not player.air.on_land or not 0 <= now - self.start <= POSE_INTERVAL):
            return False
        dx, dz = xyz[0]-old[0], xyz[2]-old[2]
        if self.kind == 'roll':
            # A backwards ground step is not a forward translation key.
            return self.heading is None and dx*math.sin(yaw) + dz*math.cos(yaw) < 0
        if self.back_heading is None or math.hypot(dx, dz) > rate * POSE_INTERVAL:
            return False
        # A short step aligned to the old facing while turning into a new
        # backstep. A collinear animation sample still spends its own cap.
        bearing = math.atan2(dx, dz)
        return (abs(math.remainder(bearing-self.back_heading, math.tau)) <= ARRIVAL_TURN
                and abs(math.remainder(bearing-yaw-math.pi, math.tau)) > ARRIVAL_TURN)

    def start_at(self, point):
        # Called only after both movement guards and ordinary history pass.
        self.approach, self.origin = self.origin, point
        self.buffered = 0.

    def local_sample(self, player, xyz, now):
        """Match a private out-and-back pose, never grant a targetless dash."""
        if (not self.local or self.local is not player.travel._local
                or player.combat.cast is not self.cast or not self.valid(player, now)):
            return False
        if self.approach_yaw is not None:
            return self._local_contact(player, xyz, now)
        if not self.local_track or self.cast.target or player.combat.target != self.selected:
            return False
        begin, end, keys = self.local_track
        age = now - self.start
        # The cast and poses are queued independently. The first sample
        # may already be one key into the clip a tick before its start.
        jitter = 2 * POSE_INTERVAL
        if age > end + jitter:
            self.local_track = ()
            return False
        if age < begin - jitter:
            return False
        # The lead-in ends in a hold. Anchor to the last checked pose there,
        # not to the reported destination or the pre-cast approach.
        origin = player.actor.body.position
        if self.held_pose and (origin != self.held_pose or math.dist(origin, xyz) < 1e-4):
            self.local_track = ()
            return False
        dx, dy, dz = (b-a for a, b in zip(origin, xyz))
        sx, sz = math.sin(self.heading), math.cos(self.heading)
        along = dx*sx + dz*sz
        if (abs(dy) > ARRIVAL_RADIUS or abs(dx*sz - dz*sx) > ARRIVAL_RADIUS
                or not 0 < along <= self.distance + 1e-4 or blocked_segment(player, origin, xyz)):
            return False
        for (t, _, _, a), (u, _, _, b) in pairwise(keys):
            lo, hi = max(t, age-jitter), min(u, age+jitter)
            if lo <= hi and u > t:
                left, right = (a + (b-a)*(v-t)/(u-t) for v in (lo, hi))
                if min(left, right)-1e-4 <= along <= max(left, right)+1e-4:
                    self.held_pose = origin
                    return True
        return False

    def _local_contact(self, player, xyz, now):
        # StateSkill.enter and SkillHelper.check_dest_pos may use different
        # facings. P13211 et al. follow the checked pre-cast ray to float32
        # precision, within the target capsule but outside the dash axis.
        # The clip returns to zero. Never publish or bank a private offset,
        # including on a kill interrupt (P13925).
        if (self.ended or player.actor.body.position != self.origin
                or not self.outward_window[0] <= now <= self.outward_window[1]):
            return False
        if self.held_pose:
            return self.held_pose == xyz
        x, z = xyz[0]-self.origin[0], xyz[2]-self.origin[2]
        sx, sz = math.sin(self.approach_yaw), math.cos(self.approach_yaw)
        minimum = max(player.travel.limits.burst, self.distance)
        if (self.used or self.deviation(xyz) > self.radius
                or abs(xyz[1]-self.target_position[1]) > _support_delta()
                or not minimum < math.hypot(x, z) <= self.cast.row['attack_distance_horizontal']
                or abs(x*math.cos(self.heading)-z*math.sin(self.heading)) <= ARRIVAL_RADIUS
                or x*sx + z*sz <= 0 or abs(x*sz - z*sx) > 1e-4
                or blocked_segment(player, self.origin, xyz)):
            return False
        self.held_pose, self.used = xyz, self.distance
        return True

    def returning(self, old, xyz, now):
        # EW4 P9371–9408, P9730–9778: the delayed distance and height
        # invert the checked outbound step. Confine this inference to a
        # single reverse segment of a still-live, target-bound animation.
        if (not self.outbound
                or not self.return_window[0] <= now <= self.return_window[1]):
            return False
        start, end = self.outbound
        return math.dist(old, end) <= ARRIVAL_RADIUS and math.dist(xyz, start) <= ARRIVAL_RADIUS

    def allowance(self, now, limits, *, freezing=False):
        if self.frozen is not None:
            return self.frozen
        # TW MOTION_DATA reaches the endpoint far before event 105.
        # SERVER_DRAFT_POLICY: admit one coalesced sender interval
        # only with a preceding sampled pose in this scene.
        window = self.window(limits)
        burst = min(limits.burst, self.distance / 2)
        age = now - self.start
        # P6525–29. MOTION_DATA accelerates before the next pose tick.
        # Allow at most one leading tick, never bank it at an early END.
        if self.kind == 'roll' and not freezing:
            if age <= 0:
                return burst
            age += min(age, POSE_INTERVAL)
        return min(self.distance, burst + self.distance * (age + self.buffered) / window)

    def window(self, limits):
        # The longest measured dodge translation in MOTION_DATA is 266 ms.
        # A larger map burst must not slow the initial roll.
        duration = min(self.duration, .266) if self.kind == 'roll' else self.duration
        return min(duration, limits.burst / limits.max_speed)

    def covers(self, old, xyz, yaw, now, elapsed, limits, available):
        if not self.paid or self.outbound or self.used >= self.distance:
            return False
        dx, dz = xyz[0]-old[0], xyz[2]-old[2]
        length = math.hypot(dx, dz)
        if not length:
            return False
        roll = self.kind == 'roll'
        cap = self.allowance(now, limits)
        if roll:
            # A short setup step may precede the first full stride (P10212).
            # An extended sample may never turn an established heading.
            if self.heading is not None:
                sx, sz = math.sin(self.heading), math.cos(self.heading)
                side = ARRIVAL_RADIUS + self.radius
                if self.reverse_setup and xyz[1] < old[1] and not self.landed:
                    side += _support_delta()
                # P9084–88: two accelerated sends can coalesce on a
                # clipped stride. Permit at most one more capsule in the
                # original corridor, never another turn or extra length.
                lateral = abs(dx*sz - dz*sx)
                if (lateral > side and not self.ended and self.used >= limits.burst
                        and elapsed >= 1.5 * POSE_INTERVAL and now - self.start <= self.window(limits)
                        and abs(math.remainder(yaw-self.heading, math.tau)) <= ARRIVAL_TURN
                        and dx*sx + dz*sz >= lateral
                        and abs((xyz[0]-self.origin[0])*sz - (xyz[2]-self.origin[2])*sx) <= side + self.radius):
                    side += self.radius
                if (dx*sx + dz*sz <= 0 or lateral > side
                        or math.cos(yaw - self.heading) <= 0):
                    return False
            # A stationary report is not a translation keyframe.
            span = elapsed if self.used else now - self.start + self.buffered
            return (self.used + length <= cap + 1e-4
                    and length <= limits.burst + self.distance * span / self.window(limits) + 1e-4)
        sx, sz = math.sin(self.heading), math.cos(self.heading)
        x, z = xyz[0]-self.origin[0], xyz[2]-self.origin[2]
        along = dx*sx + dz*sz
        if along <= 0:
            return False
        extra = 0.
        if self.outward_window:
            if not self.outward_window[0] <= now <= self.outward_window[1]:
                if not self.lead or not self.start <= now <= self.lead[0]:
                    return False
                cap = min(cap, self.lead[1] + available)
            elif cap == self.distance:
                # SkillHelper.check_dest_pos:459–495. A moving target can
                # still be displayed at its last verified spawn. Any error
                # against the locked point must fit ordinary credit.
                if (self.placement and not self.used and not self.ended
                        and math.dist(self.placement[::2], xyz[::2]) <= 1e-4
                        and abs(xyz[1]-self.placement[1]) <= GROUND_CLEARANCE
                        and self.deviation(xyz) <= available):
                    return True
                # A locked target also anchors the far end. A long dash
                # across a slope may finish high above its origin, but cannot
                # spend its length twice to climb above the target as well.
                if abs(xyz[1]-self.target_position[1]) > GROUND_CLEARANCE + GROUND_GRADE * self.deviation(xyz):
                    return False
                extra = max(0., self.used + length - cap)
                if extra > 1e-4 and (self.offset or extra > self.radius or self.deviation(xyz) > self.radius):
                    return False
        return (0 < x*sx + z*sz <= cap + extra + 1e-4
                and self.used + length <= cap + extra + 1e-4
                and abs(x*sz - z*sx) <= ARRIVAL_RADIUS
                and extra <= available + 1e-4)

    def debit(self, old, xyz, yaw, *, extended=False, previous_yaw=None, setup=False):
        if old[::2] == xyz[::2]:
            return
        dx, dz = xyz[0] - old[0], xyz[2] - old[2]
        if self.heading is None or (self.kind == 'roll' and self.used < ARRIVAL_RADIUS
                                    and math.hypot(dx, dz) >= ARRIVAL_RADIUS and not extended
                                    and dx * math.sin(self.heading) + dz * math.cos(self.heading) > 0):
            self.heading = math.atan2(dx, dz)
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
        if self.kind == 'roll':
            # P8278/8574/9222: the last backward pose is flushed on
            # SkillBegin. Charge it, but do not aim the roll backwards.
            if setup and dx*math.sin(yaw) + dz*math.cos(yaw) < 0:
                self.reverse_setup = self.left_ground = True
                self.heading = yaw
            self.buffered = 0.
            self.used = min(self.distance, self.used + math.hypot(dx, dz))
        elif dx * math.sin(self.heading) + dz * math.cos(self.heading) > 0:
            self.used += math.hypot(dx, dz)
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
    """One authority for horizontal credit, paid actions and correction recovery."""
    limits: Limits
    updated: float
    remaining: float
    correct_after: float = 0.0
    loading_hint_seen: bool = False
    _action: _Action | None = None
    _previous: _Action | None = None
    _recovery: _Recovery | None = None
    _ground_anchor: tuple | None = None
    _descent: _Descent | None = None
    _water: _WaterCrossing | None = None
    _floor_snap: tuple | None = None
    _history: deque = field(default_factory=deque)
    _excess: float = 0.
    _seen_cast: object | None = None
    _last_pose: tuple | None = None
    _approach: tuple | None = None
    _actor: object | None = None
    relocation: _Relocation | None = None
    _relocation_tail: _Relocation | None = None
    tutorial_recovery: tuple | None = None
    previous_ground: tuple | None = None
    _tail: _ActionEnd | None = None
    tail_match: str | None = None
    landing: Landing | None = None
    sequence: int = 0
    received_at: float | None = None  # diagnostic only, never replenishes credit
    _scope: tuple | None = None
    _local: _LocalMove | None = None
    queue_reason: str | None = None
    horizontal_used: float = 0.
    vertical_used: float = 0.
    guide_stop: tuple | None = None
    guide_landing: object | None = None

    @property
    def roll(self):
        return self._action if self._action and self._action.kind == 'roll' else None

    @property
    def skill(self):
        return self._action if self._action and self._action.kind == 'skill' else None

    @property
    def queued(self):
        return self._action if self._action and self._action.kind == 'stride' else None

    def finish_motion(self, source, at, until, origin, *, owner, **details):
        self._tail = _ActionEnd(source, self._scope, self.sequence, origin, at, until,
                                owner, **details)

    def _ending(self, source):
        if self._tail and self._tail.source == source and not self._tail.consumed:
            return self._tail

    @property
    def _roll_return(self):
        if tail := self._ending('roll'):
            return tail.owner

    @property
    def air_skill(self):
        return self._ending('air_skill')

    @property
    def movie_stop(self):
        if tail := self._ending('movie'):
            return tail.scope[0], tail.at

    @movie_stop.setter
    def movie_stop(self, stop):
        # Legacy callers with only the epoch and STOP time have no archived
        # branch. They may only match the speedless post-rejection path.
        epoch, at = stop
        self._tail = _ActionEnd('movie', (epoch,), self.sequence, (), at,
                                at + NORMAL_INTERVAL, None)

    def tail_diagnostic(self, now, xyz=None):
        tail = self._tail
        if not tail:
            return {}
        fields = dict(tail_source=tail.source, tail_reason=tail.reason, tail_epoch=tail.scope[0],
                      tail_generation=tail.generation, tail_origin=tail.origin,
                      tail_position=tail.point, tail_consumed=tail.consumed,
                      tail_age_ms=round((now-tail.at)*1000, 3),
                      tail_window_ms=round((tail.until-tail.at)*1000, 3))
        if tail.point and xyz:
            fields['tail_error'] = round(math.dist(xyz, tail.point), 6)
        return fields

    def drop_queue(self, reason):
        if self.queued:
            self.queue_reason = reason
            self._action = None

    @property
    def has_motion(self):
        return any((self._action, self._previous, self._tail and not self._tail.consumed,
                    self._local, self.guide_landing, self.landing))

    def interrupt(self, reason):
        """Revoke motion grants without rearming the current Combat.Cast."""
        self.sequence += 1
        self.drop_queue(reason)
        self._tail = None
        self._action = self._previous = self.landing = None
        self._floor_snap = None
        self._water = None
        if reason != 'navigation':
            self._local = self._recovery = None
        self.horizontal_used = self.vertical_used = 0.
        if reason in ('scene_or_actor', 'relocation', 'jump', 'logout'):
            self._ground_anchor = None
            self._descent = None
            self._history.clear()
            self._excess = 0.
        # transform_locked cancels airborne state before relocating. The
        # last checked heading, like _last_pose, is evidence, never credit.
        if reason != 'cancelled':
            self._approach = None
        self.guide_stop = self.guide_landing = None

    def bind(self, player):
        scope = player.view.epoch, player.actor.body.spaceno, getattr(player, 'space_id', None)
        if self._scope is not None and (self._scope != scope or self._actor is not player.actor):
            self.interrupt('scene_or_actor')
            self._last_pose = None
            self.relocation = self._relocation_tail = None
        self._scope, self._actor = scope, player.actor

    def in_local_move(self, now):
        return self._local is not None and self._local.started <= now < self._local.until

    def record_rejection(self, player, reason, xyz, now):
        self.bind(player)
        pending = self._recovery
        if pending and (not pending.sent or now < pending.deadline):
            return 'suppress'
        if self.in_local_move(now):
            self._recovery = _Recovery(reason, self._local.until)
            return 'defer'
        if now < self.correct_after:
            self._recovery = _Recovery(reason, self.correct_after)
            return 'suppress'
        self._recovery = _Recovery(reason, now + CORRECTION_RETRY, sent=True)
        return 'correct'

    def mark_correction_sent(self, now):
        if self._recovery:
            self._recovery.sent = True
            self._recovery.deadline = now + CORRECTION_RETRY
        self.correct_after = max(self.correct_after, now + .25)

    def take_pending_correction(self, player, now):
        self.bind(player)
        pending = self._recovery
        if not pending or pending.sent or now < self.correct_after or self.in_local_move(now):
            return None
        pending.sent = True
        pending.deadline = now + CORRECTION_RETRY
        return pending.reason

    def local_move(self, player, start, args, now):
        """StateSkill.enter/leave, SyncMainPlayer:42–67. STOP never commits a pose."""
        from .tables import position
        from .xianyu_roof import scope

        self.bind(player)
        current = scope(player)
        previous = self._ending('local')
        if previous:
            self._tail = None
        if start:
            if (self._local and self._local.scope == current
                    and (self.in_local_move(now) or self._recovery)):
                # Only STOP closes a local pair. In particular a repeated
                # START cannot postpone a waiting correction.
                if self.queued and self.queued.handoff:
                    self.drop_queue('duplicate_local_start')
                return
            if self.air_skill:
                self._tail = None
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
                consecutive = bool(previous and previous.owner.scope == current
                                   and previous.current(self, player, now))
                self._local = _LocalMove(current, now, now + DELIVERY_TIMEOUT, consecutive)
            return
        local, self._local = self._local, None
        point, change = args
        # SyncMainPlayer.stop_local_move:51 sends physics.position even
        # for a local transition which did not issue a movement action.
        if (local and local.scope == current and 0 <= now - local.started <= POSE_INTERVAL
                and type(change) in (bool, int) and change == 1
                and type(point) is list and position(tuple(point))
                and not player.combat.cast and not self._action and not self.relocation
                and not player.air.active and player.air.on_land and not self._recovery
                and self._last_pose == player.actor.body.position):
            self.finish_motion('local', now, now + POSE_INTERVAL, self._last_pose,
                               owner=local, point=tuple(point))
        if (local and current == local.scope and self._recovery and type(point) is list
                and position(tuple(point)) and math.dist(point, player.actor.body.position) <= ARRIVAL_RADIUS):
            self._recovery = None
        if self.guide_landing and not self.guide_landing.stopped(player, args, now):
            self.guide_landing = None
        if skill := self.air_skill:
            if (local and local is skill.local and current == local.scope
                    and skill.current(self, player, now)
                    and skill.reason == 'pending' and skill.owner is player.combat.cast
                    and type(change) in (bool, int) and change == 1
                    and type(point) is list and position(tuple(point))):
                # Two independent senders: fast physics until one tick after
                # STOP, then the regular sender. Neither can extend this cap.
                until = min(skill.until, now + POSE_INTERVAL) + NORMAL_INTERVAL + POSE_INTERVAL
                self.finish_motion('air_skill', now, until, skill.origin, local=local,
                                   owner=skill.owner, point=tuple(point))
            else:
                self._tail = None
        queue = self.queued
        if not queue:
            return
        point, change = args
        if (not local or local is not queue.local or not current or local.scope != current
                or type(change) not in (bool, int) or change != 1
                or type(point) is not list or not position(tuple(point))
                or queue.last is queue.cast or player.combat.cast or queue.ended_at is None
                or not queue.ended_at <= now <= queue.until):
            self.drop_queue('invalid_local_stop')
            return
        if queue.stop:
            at, previous = queue.stop
            if (not queue.handoff or not 0 <= now-at <= POSE_INTERVAL
                    or math.dist(previous, point) > 1e-4):
                self.drop_queue('invalid_local_stop')
                return
        queue.stop = now, tuple(point)

    def discard_late_packet(self, player, info, xyz, now):
        """Discard only identified residuals, without touching rate or recovery."""
        self.bind(player)
        if not info.HasField('pos'):
            return None
        if tail := self._ending('jump_timeout'):
            # A rollback in deep water can echo the restored XZ with the
            # last checked water level. Never install that mixed pose.
            if (tail.current(self, player, now) and tail.owner is player.air
                    and not info.HasField('speed') and info.HasField('sextra')
                    and info.HasField('stamp') and info.dir.HasField('yaw')
                    and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                    and xyz == tail.point):
                return 'jump_timeout_tail'
            tail.consumed = True
        if stop := self._ending('local'):
            # Only the first speedless echo can witness a consecutive local
            # transition. Retain its coordinates for the next rejection log.
            from .xianyu_roof import scope
            live = stop.current(self, player, now)
            stop.consumed = True
            if (live and stop.owner.consecutive and stop.owner.scope == scope(player)
                    and not info.speed and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                    and not player.combat.cast and player.air.on_land
                    and math.dist(xyz, stop.point) < 1e-4
                    and math.dist(xyz[::2], stop.origin[::2]) > self.limits.max_speed * DELIVERY_TIMEOUT
                    and not blocked_segment(player, stop.origin, xyz)):
                return 'local_stop'
        if (self.air_skill and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                and not info.speed and self.discard_air_skill_tail(player, xyz, now)):
            return 'air_skill_tail'
        if (self._action and (self._action.local_track or self._action.approach_yaw is not None)
                and not info.speed
                and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                and self._action.local_sample(player, xyz, now)):
            return 'local_skill_pose'
        if self.movie_stop and self.discard_movie_tail(player, info, now, known_only=True):
            return 'movie_tail'
        if self.stale_relocation(player, xyz, now):
            return 'relocation'
        return None

    def discard_air_skill_tail(self, player, xyz, now):
        """Match the STOP endpoint during fast flush or one delayed regular send."""
        from .xianyu_roof import GRAVITY, scope
        self.bind(player)
        tail = self.air_skill
        if not tail or tail.point is None:
            return False
        cast = tail.owner
        regular = now > tail.at + POSE_INTERVAL
        live = cast is player.combat.cast
        if regular and tail.reason == 'expired':
            live = (not player.combat.cast and player.combat.last_ended ==
                    (cast.epoch, cast.main, cast.row['id'], cast.tid))
        previous = tail.last_at
        timely = (previous is None and not regular or previous is not None
                  and 0 < now - previous <= NORMAL_INTERVAL + POSE_INTERVAL)
        # EW9 pure P8727 has identical float32 XZ but a 16 mm drop.
        # Allow settling only on the final regular echo after a fast
        # match, bounded by two physics ticks and SupportedDelta.
        settled = (regular and previous is not None and xyz[::2] == tail.point[::2]
                   and 0 < tail.point[1] - xyz[1] <= min(_support_delta(), GRAVITY * (2*POSE_INTERVAL)**2 / 2))
        valid = (live and timely and tail.current(self, player, now)
                 and scope(player) == tail.local.scope and not player.air.on_land
                 and (settled or math.dist(tail.point, xyz) < 1e-4)
                 and math.dist(tail.origin[::2], xyz[::2]) <= self.limits.burst
                 and self.limits.burst < xyz[1]-tail.origin[1] <= self.limits.max_speed * DELIVERY_TIMEOUT)
        tail.consumed = regular or not valid
        if valid:
            tail.last_at = now
        return bool(valid)

    def record_landing(self, player, height, now):
        body = player.actor.body
        if (self._actor is player.actor and self._last_pose == body.position
                and not self.relocation and not player.combat.cast):
            self.landing = Landing(player.view.epoch, body.spaceno, height, now)

    def discard_movie_tail(self, player, info, now, *, known_only=False):
        # CutsceneManager.clean_up:620. Match the archived actor branch before
        # movement, or a bounded unidentified pose only after budget failure.
        self.bind(player)
        tail = self._ending('movie')
        if not tail:
            return False
        if not tail.owner and tail.scope == (player.view.epoch,):
            tail.scope, tail.origin = self._scope, player.actor.body.position
        self.tail_match = None
        if not (tail.current(self, player, now) and not player.air.scripted
                and all(info.pos.HasField(k) for k in ('x', 'y', 'z'))
                and info.dir.HasField('yaw') and info.HasField('stamp')
                and info.HasField('sextra') and not info.HasField('speed')
                and not info.HasField('guid') and not info.HasField('eid')):
            tail.consumed = True
            return False
        point = info.pos.x, info.pos.y, info.pos.z
        if tail.owner and (tail.owner.body_type != player.actor.body.body_type
                           or math.dist(point, tail.origin) <= ARRIVAL_RADIUS):
            tail.consumed = True
            return False
        graph = tail.match(point)
        if now > tail.at + NORMAL_INTERVAL:
            # EW9 P13128: the first regular flush can trail one fast
            # tick. Only discard a nearby, same-floor *failed* sample.
            if (not tail.owner or tail.last_at is not None
                    or abs(point[1]-tail.origin[1]) > _support_delta()
                    or math.dist(point, tail.origin) > self.limits.burst + self.limits.max_speed * NORMAL_INTERVAL):
                tail.consumed = True
                return False
            if known_only:
                return False
            tail.consumed = True
        if known_only and not graph:
            return False
        if not graph and math.dist(point, tail.origin) > self.limits.max_speed * DELIVERY_TIMEOUT:
            tail.consumed = True
            return False
        if tail.last_at is not None:
            tail.consumed = True
            if graph and tail.graph in (None, graph) and now >= tail.last_at:
                self.tail_match = graph
                return True
            self.tail_match = 'identical_sample'
            return now - tail.last_at >= POSE_INTERVAL and tail.point == point
        self.tail_match = graph or 'speedless_sample'
        tail.last_at, tail.point, tail.graph = now, point, graph
        return True

    def begin_skill(self, tw, player, now, *, target=None, received_at=None):
        """Call once after Combat.begin accepts a cast, with its locked target."""
        from . import skill_panel
        from .dungeon_cues import timeline

        body, cast = player.actor.body, player.combat.cast
        if not cast or cast is self._seen_cast:
            return
        self.bind(player)
        start = now if received_at is None else min(received_at, now)
        self._seen_cast = cast
        prior, local, guided = self.queued, self._local, self.guide_stop
        descent = self.guide_landing
        previous = self._action or self._previous
        first_handoff = previous is self._action
        self._action = self._previous = self.landing = None
        self._floor_snap = None
        self.guide_landing = self.guide_stop = None
        self._tail = None
        self.horizontal_used = self.vertical_used = 0.
        row = cast.row
        flight = player.air.scripted or getattr(player, 'roof', None)
        # A START alone also precedes ordinary combat. Only an armed
        # navigation owns motion, as in Airborne.mode (P2289–2331).
        if (player.pending or player.air.active or player.combat.forbid_move or player.combat.dead
                or player.air.playback or flight and flight.armed
                or cast.epoch != player.view.epoch or row.get('school') != body.school):
            return
        model = _model(tw, body)
        number = row.get('skill_id') or row['id']
        # SyncSkillBeginInfo.g_random_noratk uses the default variant for
        # player casts. timeline resolves (number, model, variant), then the pair.
        variant = 0
        clip = model and timeline(number, model, variant, motion=True)
        if not clip:
            return
        if (guided and local and local.scope == guided[0].path.scope and guided[0].last == body.position
                and guided[1] <= local.started <= start <= guided[1] + POSE_INTERVAL
                and not player.air.on_land and row.get('is_fly_skill') and row.get('combo')
                and tw.rows['school_to_jump_skill'].get(body.school, {}).get('skill_id') == number):
            from .story_navigation import GuideLanding
            self.guide_landing = GuideLanding(guided[0], cast, start)
            self.finish_motion('air_skill', start, start + clip['duration'] + POSE_INTERVAL,
                               body.position, owner=cast, local=local, reason='pending')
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
        duration = clip['duration']
        if duration <= 0:
            return
        panel = skill_panel.native(tw, body.school, cast.main) if not roll else None
        ordinary = (panel and panel['skill_slot'] in ('attack', 'attack_new')
                    and not root and not row.get('attack_move_control'))
        # A delayed first pose can trail END and the next ordinary attack.
        # Only an authored, non-returning locked root can carry a destination.
        unsampled = (previous and first_handoff and previous.ended and not previous.used
                     and previous.frozen is not None and ordinary
                     and player.combat.last_ended == (previous.cast.epoch, previous.cast.main,
                                                      previous.cast.row['id'], previous.tid))
        if (previous and not prior and previous.paid and not previous.outbound
                and (previous.adjusted is None or unsampled and previous.terminal_root)
                and previous.tid < cast.tid
                and previous.valid(player, start) and not self.relocation
                and (previous.used > 0 or previous.kind == 'roll' and previous.ended or unsampled)
                and (ordinary or roll or distance or row.get('attack_move_control'))):
            if not previous.ended:
                self._freeze_action(previous, start)
            if previous.used < previous.frozen:
                self._previous = previous

        def issue(kind, length, direction):
            return _Action(cast, cast.tid, number, model, variant, player.actor, self._scope,
                           self.sequence, body.school, body.body_type, start, body.position,
                           duration, start + duration + jitter, length, direction, kind, not roll)

        if (not roll and not self.relocation
                and self._last_pose == body.position and self._actor is player.actor
                and player.air.on_land and row.get('chase') == 1 and not clip['trans']
                and now <= start + clip['duration'] + jitter):
            if (not cast.target and root and root['cue_match'] and root['destination'] and not root['return_at']
                    and row.get('attack_move_control') == 1 and row.get('skill_dest_pos') == 0
                    and row.get('cd') and abs(root['end'][0]) <= ARRIVAL_RADIUS
                    and self.limits.burst < root['end'][1] <= row.get('attack_distance_horizontal', 0)):
                deadline = start + row['cd']
                stride = issue('stride', root['end'][1], cast.yaw)
                stride.deadline, stride.until = deadline, min(deadline, stride.until)
                stride.last, stride.selected = cast, player.combat.target
                # The timeout limits correction deferral only. A long chain
                # still needs its original START, matching STOP and cast deadline.
                stride.local = local if local and local.started <= start else None
                self._action = stride
            elif (not cast.target and ordinary and prior and prior.valid(player, start)
                  and prior.chain(player, model, start, cast, clip, jitter)):
                self._action = prior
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
        trip = _round_trip(number, model, duration, root)
        if (not cast.target and not distance and trip
                and row.get('attack_move_control') == 1 and row.get('skill_dest_pos') == 0
                and self.in_local_move(start) and not self.relocation
                and player.air.on_land and self._last_pose == body.position
                and abs(root['peak'][0]) < 1e-4 and math.hypot(*root['end']) < 1e-4):
            # A returning clip with no target has no authoritative endpoint.
            # Match only its authored animation; the ordinary lead-in and
            # actual return to the held position still pass through check().
            track, out, back = trip
            if out['start'] > 0:
                motion = issue('local', root['peak'][1], cast.yaw)
                motion.paid = False
                motion.selected, motion.local = player.combat.target, local
                motion.local_track = (out['start'], back['end'],
                                      track['keys'][out['first']:back['last']+1])
                self._action = motion
        if distance <= 0:
            return
        motion = issue('roll' if roll else 'skill', distance, heading)
        motion.adjusted = adjusted
        if row.get('is_fly_skill'):
            motion.rise = max((offset[1] for _, _, offset in clip['trans']), default=0.)
        if roll:
            # Physics._create_char_ctrl:349. A clipped roll can slide by
            # one capsule radius (P8754, P9059). Charge the full path.
            box = tw.get('model', model).get('cap_box')
            motion.radius = box[0] if box else 0.
            motion.until = start + min(duration, 2 * jitter)
            # P7539, P9109. SyncMainPlayer can resume after SkillBegin,
            # with the first paid pose already at the end of MOTION_DATA.
            # Bound the gap by the last verified sample. Never carry it
            # across a relocation, earlier action grant, or an unsampled login.
            if (self._last_pose == body.position and self._ground_anchor is not None
                    and not self.relocation and not self._previous):
                motion.buffered = min(motion.window(self.limits), max(0., start - self.updated))
        if cast.target:
            if (not target or target.entity.wire_id != cast.target
                    or getattr(target.body, 'died', None) is not None
                    or getattr(target.body, 'attrs', {}).get('HP', 1) <= 0):
                return
            motion.terminal_root = bool(root and root['destination'] and root['cue_match']
                                        and not root['return_at'] and root['end'][1] > 0)
            motion.locked, motion.selected = target, player.combat.target
            motion.target_position = tuple(target.body.position)
            motion.subscribed = target.guid in player.view.members
        if (not roll and adjusted is None and z < 0 and not x and row.get('chase') == 1
                and (not cast.target or target and target.entity.wire_id == cast.target)):
            motion.back_heading = body.yaw + math.pi
        if adjusted is not None and trip:
            from .battle_range import collision_radius
            track, out, back = trip
            legs = track['segments']
            motion.radius = collision_radius(tw, target)
            if (motion.subscribed and self._last_pose == body.position and not self.relocation
                    and self.in_local_move(start) and player.air.on_land):
                motion.approach_yaw = body.yaw
                motion.local = self._local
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
        self._action = motion

    def begin_roll(self, tw, player, now):
        self.begin_skill(tw, player, now)

    def _freeze_action(self, motion, now):
        # No accrual after SkillEnd. A final buffered pose may still use
        # the amount already earned by the last valid frame of this cast.
        # A pre-cast gap can explain only the first live sample. An early
        # end without that sample cannot bank the gap for a later pose.
        motion.buffered = 0.
        motion.frozen = motion.allowance(now, self.limits, freezing=True)
        motion.ended_at = now
        jitter = self.limits.burst / self.limits.max_speed
        motion.until = min(motion.until, now + jitter)

    def end_skill(self, cast, now=None, *, expired=False):
        now = time.monotonic() if now is None else now
        if (tail := self.air_skill) and tail.owner is cast:
            if expired and tail.last_at is not None:
                tail.reason = 'expired'
            else:
                self._tail = None
        motion = self._action
        if not motion or motion.ended:
            return
        if self.queued:
            if motion.last is cast:
                motion.ended_at = now
        elif motion.cast is cast:
            if (motion.kind == 'roll' and motion.paid and motion.reverse_setup and motion.landed
                    and motion.start <= now <= motion.start + motion.duration):
                until = motion.start + motion.duration + self.limits.burst / self.limits.max_speed
                self.finish_motion('roll', now, until, motion.origin, owner=motion,
                                   reason='landed', point=motion.origin)
            can_return = motion.outbound and motion.return_window[0] <= now <= motion.return_window[1]
            if (not motion.paid or motion.used >= motion.distance and not can_return
                    or not motion.start <= now <= motion.until):
                self._action = None
            else:
                self._freeze_action(motion, now)

    def _active_skill(self, player, now):
        if not self._action and not self._previous:
            return None
        from . import battle_effects, p11_battlefield as pvp
        if (player.pending or player.air.active or player.air.playback or player.combat.dead
                or player.combat.forbid_move or battle_effects.has(player.combat.effects, 'control')
                or pvp.forbid_move(player.session.app.world, player)):
            self._action = self._previous = None
            return None
        if self._previous and not self._previous.valid(player, now):
            self._previous = None
        motion = self._action
        if not motion:
            return None
        if not motion.valid(player, now):
            self._action = None
            return None
        if self.queued:
            return None
        issued = motion.cast
        if player.combat.cast is not issued and not (
                not player.combat.cast and motion.ended
                and player.combat.last_ended == (issued.epoch, issued.main, issued.row['id'], motion.tid)):
            self._action = None
            return None
        return motion if motion.paid else None

    def unpaid_roll(self, player, now):
        """JumpService.skill_cost_handler carries no ID. Bind before debiting JP."""
        from . import battle_effects
        self.bind(player)
        self._active_skill(player, now)
        motion = self.roll
        if (motion and not motion.paid and not motion.ended and player.combat.cast is motion.cast
                and motion.cast.row.get('mode') == 'roll'
                and not battle_effects.has(player.combat.effects, 'fb_roll')
                and player.session.app.world.tw.get('jump_cost', f'{motion.school}_roll_1')['id']
                == motion.cast.row['id']):
            return motion

    @classmethod
    def start(cls, limits, now):
        _prime_motion()
        return cls(limits, now, limits.burst)

    def relocate(self, now, *, source=None, anchor=None, settle=False, await_confirmation=True):
        # transform_locked updates the same body *before* calling relocate.
        # Retain the preceding accepted value separately from that reference.
        source = self._last_pose if source is None else source
        if anchor is None and self._actor is not None:
            anchor = self._actor.body.position
        self.relocation = self._relocation_tail = None
        self.previous_ground = None
        self.landing = None
        if await_confirmation and source and anchor and math.dist(source, anchor) > 2 * ARRIVAL_RADIUS:
            approach = (self._approach if source == self._last_pose
                        and 0 <= now-self.updated <= POSE_INTERVAL else None)
            self.relocation = _Relocation(source, anchor, now + DELIVERY_TIMEOUT, approach)
        self._last_pose = anchor
        # Leave room for Android to settle on terrain. A full burst here
        # would let a delayed pre-transfer sample undo a short relocation.
        self.updated, self.remaining = now, min(self.limits.burst, 0.5)
        self.correct_after = 0.0
        self.interrupt('relocation')
        # The matching STOP can acknowledge delivery immediately, before
        # physics snaps to the surface. A flight rollback never arms this.
        if settle and self.relocation:
            self._floor_snap = now, anchor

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
        self.bind(player)
        self._water = None
        if mounted:
            self._action = self._previous = None
        # Neither a mode change nor mounting in place establishes a new
        # ground height or refills the horizontal balance.

    def water_changed(self, player, code, now):
        """Only paired, shallow-water notifications can witness an exit."""
        self.bind(player)
        crossing, self._water = self._water, None
        if (self.relocation or self._last_pose != player.actor.body.position
                or player.pending or player.air.active or player.air.scripted or self._action):
            return
        if code == 0:
            self._water = _WaterCrossing(self._last_pose[1], now)
        elif (code == 1 and crossing and crossing.left is None
              and 0 < now - crossing.entered <= DELIVERY_TIMEOUT
              and abs(crossing.level - self._last_pose[1] - WATER_WALK_HEIGHT) <= _support_delta()):
            crossing.left = now
            self._water = crossing

    def _capacity(self, rate, riding):
        return max(self.limits.burst, .5 * rate) if riding else self.limits.burst

    def reconcile_rate(self, player, now, *, old_rate=None):
        """Settle the published rate before installing a different one."""
        from .p10_scene import root
        self.bind(player)
        riding = root(player, 'mount').get('is_riding')
        if old_rate is None:
            old_rate = root(player, 'move_data').get('speed') or self.limits.max_speed
        elapsed = max(0., now - self.updated)
        earned = elapsed * old_rate
        self.remaining = min(self._capacity(old_rate, riding), self.remaining + earned)
        self.updated = max(self.updated, now)
        self._excess -= earned

    def _restore_floor(self, player, old, xyz, sample, distance, dy):
        """Only Y. Neither receipt pays XZ or bypasses a wall."""
        if self._water and self._water.matches(sample, xyz, dy):
            return True
        snap, self._floor_snap = self._floor_snap, None
        if snap and old == snap[1] and 0 <= sample - snap[0] <= NORMAL_INTERVAL:
            # Server policy for the first post-transform floor contact.
            return 0 < dy <= 2.5 and distance <= ARRIVAL_RADIUS
        roll = self._roll_return
        if not roll:
            return False
        # P8593/9241: physics restores the exact pre-roll platform
        # after a clipped, paid descent. Never promote a reported STOP.
        if not self._tail.current(self, player, sample):
            self._tail = None
            return False
        if (GROUND_CLEARANCE < dy <= self.limits.burst and distance > ARRIVAL_RADIUS
                and math.dist(roll.origin[::2], xyz[::2]) < 1e-4
                and abs(roll.origin[1]-xyz[1]) <= _support_delta()
                and player.combat.last_ended == (roll.cast.epoch, roll.cast.main,
                                                 roll.cast.row['id'], roll.tid)):
            self._tail = None
            return True
        return False

    def _check_history(self, sample, rate, length, earned):
        # SERVER_DRAFT_POLICY. Check all moving intervals in the last two
        # seconds, allowing a quarter-second of sender jitter. Store the
        # integral of (travel - earned), so speed changes are never retroactive.
        # The first sample of a burst is covered by the bucket; zero-length
        # reports never establish a fresh baseline. At most one per pose tick.
        excess = self._excess + length - earned
        history = self._history
        while history and history[0][0] < sample - 2.:
            history.popleft()
        if length:
            for at, base in history:
                if sample - at < .5:
                    break
                if excess - base > .25 * rate + 1e-3:
                    raise MoveError('distance_limit', window=round(sample-at, 4),
                                    excess=round(excess-base, 4))
            if not history:
                excess = 0.
            if not history or sample - history[-1][0] >= POSE_INTERVAL:
                history.append((sample, excess))
            elif len(history) >= 2 and history[-1][0] - history[-2][0] >= 2 * NORMAL_INTERVAL:
                # P10702–07: a stalled sender delivered four steps at
                # once. Compare whole batches, not a window starting
                # midway through one. Keep the first arrival time and
                # never erase excess beyond the preceding gap's credit.
                history[-1] = history[-1][0], min(excess, history[-2][1])
        self._excess = excess

    def _segments(self, player, motion, old, xyz, yaw, sample, elapsed, available, prefix):
        """Plan without mutation. The entire packet must pass before debit."""
        prior = self._previous
        # Compare all three owners before splitting. A grounded reverse
        # step inside the first tick is evidence against a new roll even
        # while a frozen animation is present. A full matching old segment
        # still has priority over spending ordinary movement.
        current = (motion and not prefix
                   and motion.covers(old, xyz, yaw, sample, elapsed, self.limits, available))
        if prior:
            remaining = prior.frozen - prior.used
            dx, dz = xyz[0] - old[0], xyz[2] - old[2]
            length = math.hypot(dx, dz)
            if length and remaining > 0:
                ratio = min(1., remaining / length)
                mid = tuple(a + ratio*(b-a) for a, b in zip(old, xyz))
                if prior.covers(old, mid, yaw, sample, elapsed, self.limits, available):
                    if ratio == 1.:
                        return ((prior, old, xyz),)
                    if not prefix and motion and motion.covers(mid, xyz, yaw, sample, elapsed, self.limits, available):
                        return ((prior, old, mid), (motion, mid, xyz))
                if (motion and motion.kind == 'roll' and motion.heading is None
                        and prior.back_heading is not None and prior.used > 0):
                    # A turn between two buffered poses is unambiguous only
                    # at the signed endpoint, followed by the new roll yaw.
                    x = old[0] + remaining * math.sin(prior.heading)
                    z = old[2] + remaining * math.cos(prior.heading)
                    rx, rz = xyz[0] - x, xyz[2] - z
                    path = remaining + math.hypot(rx, rz)
                    mid = x, old[1] + (xyz[1]-old[1]) * remaining / path, z
                    if (rx*math.sin(yaw) + rz*math.cos(yaw) > 0
                            and abs(rx*math.cos(yaw) - rz*math.sin(yaw)) <= ARRIVAL_RADIUS
                            and prior.covers(old, mid, yaw, sample, elapsed, self.limits, available)
                            and motion.covers(mid, xyz, yaw, sample, elapsed, self.limits, available)):
                        self.limits.destination(mid, yaw)
                        if blocked_segment(player, old, mid) or blocked_segment(player, mid, xyz):
                            raise MoveError('active_airwall')
                        return ((prior, old, mid), (motion, mid, xyz))
        if current:
            return ((motion, old, xyz),)
        return ()

    def check(self, old, xyz, yaw, speed, now, *, arrival_yaw=None, speed_limit=None,
              vertical_return=0.0, player=None, has_position=True, received_at=None, takeoff=False):
        sample = now if received_at is None else min(received_at, now)
        self.limits.destination(xyz, yaw)
        if player:
            self.bind(player)
            if player.combat.dead or player.combat.forbid_move or player.pending:
                self.interrupt('inactive')
            if self.queued and sample > self.queued.until:
                self.drop_queue('expired')
        if player and arrival_yaw is None and old != xyz:
            xyz = _wall_contact(player, old, xyz)
        maximum = max(self.limits.max_speed, speed_limit or 0)
        riding = flying = False
        air = player.air if player else None
        airborne = bool(air and air.active)
        guide = air.scripted if air else None
        guided = bool(guide and guide.guide and guide.motion and guide.last == xyz)
        if player and arrival_yaw is None and not airborne:
            from .mounts import motion_limit
            from .p10_scene import root
            mount = root(player, 'mount')
            riding = mount.get('is_riding', False)
            flying = riding and mount.get('is_flying')
            limit = motion_limit(player, sample, xyz, mount=mount)
            if limit is not None and (riding or not guided):
                maximum = limit
        # Float32 on the wire. Reported speed never mints distance.
        if speed is None:
            speed = 0.
        if not 0 <= speed <= maximum and not math.isclose(speed, maximum, rel_tol=1e-7):
            raise MoveError('speed_range')
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        distance = math.hypot(dx, dz)
        elapsed = max(sample - self.updated, 0.)
        burst = self._capacity(maximum, riding)
        if airborne:
            burst = self.limits.burst * maximum / self.limits.max_speed
        available = min(burst, self.remaining + elapsed * maximum)
        if arrival_yaw is not None:
            if distance > ARRIVAL_RADIUS or abs(dy) > self.limits.burst:
                raise MoveError('arrival_position')
            if abs(math.remainder(yaw - arrival_yaw, math.tau)) > ARRIVAL_TURN:
                raise MoveError('arrival_direction')
        motion = self._active_skill(player, sample) if player else None
        if airborne and sample >= air.deadline:
            raise MoveError('distance_limit', expired=True)
        axes = air.axis_credit(player, sample, maximum, burst) if airborne else None
        if axes:
            air.check_arc(xyz, sample, maximum, burst)
        guided = guided and distance <= available and not riding
        if (self.guide_landing and player and has_position and not riding and arrival_yaw is None
                and self.guide_landing.covers(player, xyz, sample, available)):
            guided = True
        reverse = motion and motion.returning(old, xyz, sample)
        segments = ()
        prefix = False
        stride = False
        if player and has_position and not riding and arrival_yaw is None and distance:
            if self.queued and not self.relocation and distance > available:
                stride = self.queued.covers_stride(player, xyz, sample, self.limits.burst / self.limits.max_speed)
                if not stride:
                    self.queue_reason = 'terminal_mismatch' if self.queued.stop else 'missing_evidence'
                    if self.queued.stop:
                        self.drop_queue('terminal_mismatch')
            elif not reverse:
                approach = motion and motion.ordinary_prefix(player, old, xyz, yaw, sample, maximum)
                segments = self._segments(player, motion, old, xyz, yaw, sample, elapsed, available, approach)
                if approach and not segments:
                    # A pre-cast residual must fit ordinary credit at cast time.
                    earned = max(0., motion.start - self.updated) * maximum
                    credit = min(burst, self.remaining + earned)
                    if distance > credit:
                        raise MoveError('distance_limit', available=round(credit, 4),
                                        distance=round(distance, 4), stage='approach')
                    prefix = True
        authorized = bool(stride or segments or reverse)
        # Independent Y guard. Fixed-XZ steps share an anchor until the
        # player has travelled half a ground burst away from it. Small
        # offsets, contact changes and new casts cannot walk this anchor up.
        anchor = self._ground_anchor or old
        run = math.dist(anchor[::2], xyz[::2])
        height = GROUND_CLEARANCE + GROUND_GRADE * run
        vertical = (-dy > MAX_GROUND_DROP or dy > 0 and (
            xyz[1]-anchor[1] > height or dy > GROUND_CLEARANCE + GROUND_GRADE * distance))
        restored = bool((self._floor_snap or self._roll_return or self._water) and has_position
                        and air and air.on_land and not airborne and not riding
                        and distance <= available and not authorized
                        and arrival_yaw is None and not takeoff and not player.combat.cast
                        and self._restore_floor(player, old, xyz, sample, distance, dy))
        if restored:
            vertical = False
        if takeoff:
            # NavigationFlight.starts_at has matched the authored directed
            # edge. The private first pose can rise within one map burst.
            vertical = abs(dy) > self.limits.burst
        elif airborne:
            # Retain the paid stage and bounded descent checks separately
            # from the ordinary horizontal balance.
            vertical = abs(dy) > available
        elif flying or guided or arrival_yaw is not None:
            vertical = False
        elif vertical and not riding and distance <= available:
            # A checked, off-ground skill may rise only within the signed
            # Y translation of its own skill_cues clip. It grants no XZ.
            if (motion and motion.rise > 0 and not air.on_land and not motion.ended
                    and 0 < xyz[1] - motion.origin[1] <= motion.rise + ARRIVAL_RADIUS):
                vertical = False
            elif (air and dy < 0 and (air.checked_fall(player, xyz, sample)
                    or self.guide_landing and self.guide_landing.falling(player, xyz, sample))):
                guided = True
                vertical = False
        if vertical or distance > available and not authorized:
            returning = (airborne and distance == 0 and dy < 0
                         and -dy <= available + min(vertical_return, self.limits.burst))
            covered = air and (axes and air.within_stage(xyz, axes, sample, burst)
                               or air.covers_motion(player, xyz, sample, available))
            if not (returning or covered or guided):
                detail = dict(available=round(available, 4), distance=round(distance, 4),
                              horizontal_available=round(available, 4),
                              vertical_available=round(height, 4))
                if riding:
                    detail['riding'] = True
                if airborne:
                    detail['vertical_return'] = round(vertical_return, 4)
                if axes:
                    detail.update(horizontal_available=round(axes[0], 4),
                                  vertical_available=round(axes[1], 4))
                raise MoveError('distance_limit', **detail)
        descent = self._descent
        if has_position:
            if airborne or flying or guided or takeoff or arrival_yaw is not None:
                descent = None
            elif descent or dy < 0:
                descent = (descent or _Descent(self.limits.burst, 0.)).step(
                    self.limits, elapsed, distance, max(0., -dy))
        if not airborne and arrival_yaw is None:
            self._check_history(max(self.updated, sample), maximum,
                                0. if authorized or guided else distance, elapsed * maximum)
        self._descent = descent
        if axes:
            air.debit_stage(axes, distance, dy, sample, self)
        if prefix:
            motion.start_at(xyz)
        elif reverse:
            self._action = None
        elif segments:
            for action, first, last in segments:
                if (action is self._previous and motion and motion.kind == 'roll'
                        and not motion.used and motion.origin == first):
                    motion.start_at(last)
                terminal = action is self._previous and not action.used and action.kind == 'skill'
                action.debit(first, last, yaw, extended=distance > available,
                             previous_yaw=player.actor.body.yaw,
                             setup=(action is self.roll and not action.used and not air.on_land
                                    and not action.ended and self._last_pose == action.origin
                                    and first == action.origin and 0 < sample-action.start <= POSE_INTERVAL))
                if terminal or action.ended and action.used + 1e-4 >= action.frozen:
                    if action is self._previous:
                        self._previous = None
                    else:
                        self._action = None
        elif motion and has_position and distance:
            # Small ordinary steps also count against an active translation.
            motion.debit(old, xyz, yaw, previous_yaw=player.actor.body.yaw)
        if distance and (not segments or segments[-1][0] is motion):
            self._previous = None
        if has_position and not takeoff:
            # P6860–6987: the shoreline already rose 1.55 m over 1.28 m.
            # A checked uphill stride can establish a new slope, never a
            # stationary adjustment, mount change or sub-metre shuffle.
            climbed = (dy > 0 and run >= 2 * ARRIVAL_RADIUS and distance >= ARRIVAL_RADIUS / 2
                       and xyz[1] - anchor[1] > GROUND_CLEARANCE)
            if (restored or airborne or flying or guided or arrival_yaw is not None or xyz[1] < anchor[1] or climbed
                    or run >= self.limits.burst / 2
                    or vertical):
                self._ground_anchor = xyz
            elif self._ground_anchor is None:
                self._ground_anchor = old
        if player and has_position:
            self._floor_snap = None
            if self._water and (self._water.left is not None or motion or riding or guided
                                or sample - self._water.entered > DELIVERY_TIMEOUT):
                self._water = None
            if self.guide_landing and (air.on_land or not self.guide_landing.current(player, sample)):
                self.guide_landing = None
            self._approach = None
            if (distance > ARRIVAL_RADIUS and arrival_yaw is None and not airborne
                    and not authorized and not motion and not self.relocation and distance <= available):
                sx, sz = math.sin(yaw), math.cos(yaw)
                if dx*sx + dz*sz > 0 and abs(dx*sz - dz*sx) <= ARRIVAL_RADIUS:
                    self._approach = sx, sz, maximum
                else:
                    self._approach = dx/distance, dz/distance, maximum
            self.drop_queue('position_consumed')
            if arrival_yaw is not None or motion or authorized or self.relocation:
                self.landing = None
            if old != xyz and not airborne and arrival_yaw is None:
                self.previous_ground = old, player.actor.body.yaw
            self._last_pose, self._actor = xyz, player.actor
            self.relocation = self._relocation_tail = None
            if self.tutorial_recovery and math.dist(self.tutorial_recovery[1], xyz) > ARRIVAL_RADIUS:
                self.tutorial_recovery = None
        if has_position:
            self._recovery = None
        if not self._roll_return and (not self.air_skill or has_position):
            self._tail = None
        if not prefix:
            self.horizontal_used += distance
            self.vertical_used += abs(dy)
        self.updated, self.remaining = max(sample, self.updated), max(0., available - distance)
        return xyz

    def should_correct(self, now):
        if now < self.correct_after:
            return False
        self.mark_correction_sent(now)
        return True
