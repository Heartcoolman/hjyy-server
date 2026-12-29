"""Local per-map limits. Neither a collision mesh nor a client time source."""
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
        # Consume the issued callback even on timeout. A repeated START cannot
        # create another window or postpone the original deadline.
        if self.flow is not None:
            self.flow.movie_notice(player, self.number, self.callback, start=False)
        if stopped is not None and stopped < self.deadline:
            player.travel.movie_stop = self.epoch, stopped
        player.air.playback = None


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
    left_ground: bool = False
    landed: bool = False
    ended: float | None = None

    def contact(self, cast, on_land):
        if cast is self.cast:
            if not on_land:
                self.left_ground = True
            self.landed = self.left_ground and on_land

    def follows(self, player, model, now):
        body = player.actor.body
        return (self.landed and self.cast.epoch == player.view.epoch and self.model == model
                and body.position == self.origin and body.spaceno == self.scene
                and self.started <= now <= self.until and now - self.started <= self.cast.row['cd'])

    def covers(self, player, xyz, now, available, jitter):
        from . import p11_battlefield as pvp
        world = player.session.app.world
        last = self.last
        if (last is self.cast or player.combat.cast or player.pending or player.air.active
                or not player.air.on_land or player.air.scripted or getattr(player, 'roof', None)
                or player.combat.forbid_move or pvp.forbid_move(world, player)
                or self.ended is None or not 0 <= now - self.ended <= jitter
                or player.combat.last_ended != (last.epoch, last.main, last.row['id'], last.tid)
                or not self.follows(player, _model(world.tw, player.actor.body), now)):
            return False
        dx, dy, dz = (b - a for a, b in zip(self.origin, xyz))
        sx, sz = math.sin(self.cast.yaw), math.cos(self.cast.yaw)
        along = dx * sx + dz * sz
        # No selected entity: never use a chase radius or reported target.
        # Bound the terminal sample by the original animation and its signed
        # stop-short offset, with terrain paid out of ordinary ground credit.
        short = self.distance + self.cast.row.get('skill_dest_pos_fix', 0.)
        return (max(0., short - ARRIVAL_RADIUS) < along <= self.distance
                and abs(dx * sz - dz * sx) <= ARRIVAL_RADIUS
                and slope_step(self.origin, xyz, available)
                and math.dist(self.origin, xyz) <= world.tw.get('move_speed', 1)['run'] * (now - self.started))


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
        if self.heading is None or not self.paid:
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
        # SkillHelper._check_enable_pose_sender:382 can suppress the middle
        # of an animation. A small initial sample need not be the start of
        # translation (P4164–4174). Only a signed clip on a locked walk-chase
        # cast may spend the unsent part of its existing cumulative budget.
        coalesced = (not roll and self.adjusted is None and self.used > 0 and self.cast.target
                     and self.cast.row.get('chase') == 1)
        # A signed backstep may follow a slope (P11129–35). Vertical
        # travel still costs ordinary packet credit; it buys no distance.
        side = x * sz - z * sx
        slope = (self.back_heading is not None and coalesced and abs(side) <= ARRIVAL_RADIUS
                 and slope_step(self.origin, xyz, limits.burst) and slope_step(old, xyz, available))
        return (0 < along and (coalesced or along <= limits.burst + rate * elapsed)
                and 0 < x * sx + z * sz <= cap + 1e-4
                and self.used + along <= cap + 1e-4
                and (slope or math.hypot(side, y) <= ARRIVAL_RADIUS)
                and math.hypot(dx * sz - dz * sx, dy) <= available)

    def debit(self, old, xyz, yaw, *, extended=False):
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
            delta = math.remainder(math.atan2(dx, dz) - self.back_heading, math.tau)
            if abs(delta) <= ARRIVAL_TURN and math.cos(self.heading - self.back_heading) > 0:
                self.heading = self.back_heading
        self.used += max(0., dx * math.sin(self.heading) + dz * math.cos(self.heading))
        if self.adjusted is not None and self.used + 1e-4 >= self.adjusted:
            # Either endpoint spends the same dash. A second packet cannot
            # claim the offset again after stopping short of the target.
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
    reminded: bool = False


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
    _actor: object | None = None
    relocation: _Relocation | None = None
    tutorial_recovery: tuple | None = None
    previous_ground: tuple | None = None
    banquet_dash: tuple | None = None
    deck_end: tuple | None = None
    movie_stop: tuple[int, float] | None = None
    _movie_sample: tuple | None = None
    landing: Landing | None = None

    def record_landing(self, player, height, now):
        body = player.actor.body
        if (self._actor is player.actor and self._last_pose == body.position
                and not self.relocation and not player.combat.cast):
            self.landing = Landing(player.view.epoch, body.spaceno, height, now)

    def discard_movie_tail(self, player, info, now):
        # clean_up:620 sends STOP before the queued UI callback (:629).
        # P17428 is a full, speedless Android pose 32 ms later. Discard at
        # most one repeated copy of that same sample in the next sender
        # interval (SkillHelper:399, EW4 P16860–64). Never install either.
        stop, previous = self.movie_stop, self._movie_sample
        self.movie_stop = self._movie_sample = None
        if not (stop and stop[0] == player.view.epoch and not player.pending
                and not player.air.active and not player.air.scripted
                and 0 <= now - stop[1] <= 0.12
                and info.pos.HasField('y') and info.HasField('dir') and info.HasField('stamp')
                and info.HasField('sextra') and not info.HasField('speed')
                and not info.HasField('guid') and not info.HasField('eid')):
            return False
        point = info.pos.x, info.pos.y, info.pos.z
        if previous and previous[0] == stop:
            return now - previous[1] >= POSE_INTERVAL and previous[2] == point
        self.movie_stop, self._movie_sample = stop, (stop, now, point)
        return True

    def begin_skill(self, tw, player, now, *, target=None):
        """Call once after Combat.begin accepts a cast, with its locked target."""
        from .dungeon_cues import timeline

        body, cast = player.actor.body, player.combat.cast
        if not cast or cast is self._seen_cast:
            return
        self._seen_cast = cast
        self.landing = None
        prior, self.queued = self.queued, None
        self.roll = self.skill = self.banquet_dash = None
        row = cast.row
        if (player.pending or player.air.active or player.combat.forbid_move
                or cast.epoch != player.view.epoch or row.get('school') != body.school):
            return
        model = _model(tw, body)
        number = row.get('skill_id') or row['id']
        clip = model and timeline(number, model, motion=True)
        if not clip:
            return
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
        if (not roll and not cast.target and not self.relocation and not player.air.scripted
                and self._last_pose == body.position and self._actor is player.actor
                and player.air.on_land and row.get('chase') == 1 and not clip['trans']):
            if (root and root['cue_match'] and root['destination'] and not root['return_at']
                    and row.get('attack_move_control') == 1 and row.get('skill_dest_pos') == 0
                    and row.get('cd') and abs(root['end'][0]) <= ARRIVAL_RADIUS
                    and self.limits.burst < root['end'][1] <= row.get('attack_distance_horizontal', 0)):
                self.queued = _QueuedRoot(cast, body.position, body.spaceno, model, now,
                                          now + clip['duration'] + jitter, root['end'][1], cast)
            elif (prior and not root and not row.get('attack_move_control')
                  and prior.follows(player, model, now)):
                prior.last, prior.until, prior.ended = cast, now + clip['duration'] + jitter, None
                self.queued = prior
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
        motion = _SkillMotion(cast, body.spaceno, body.school, body.body_type, now,
                              body.position, clip['duration'], distance, heading, not roll,
                              adjusted=adjusted)
        if not roll and cast.target and adjusted is None and z < 0 and not x:
            motion.back_heading = body.yaw + math.pi
        if adjusted is not None and root and root['return_at'] and root['destination']:
            motion.return_window = (now + root['return_at'] - POSE_INTERVAL,
                                    now + root['returned'] + jitter)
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
        if cast and cast is not self._seen_cast:
            # Compatibility for Combat.begin builds that only call begin_roll.
            # Bind to the original server cast time before the first pose.
            world = player.session.app.world
            target = None
            if cast.target and cast.row.get('attack_move_control') == 1:
                from .combat import visible
                target = visible(world, player, cast.target)
            age = max(0., time.time() - player.combat.pending_since)
            self.begin_skill(world.tw, player, now - age, target=target)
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
                or player.combat.forbid_move or pvp.forbid_move(player.session.app.world, player)
                or (body.school, body.body_type, body.spaceno) != (motion.school, motion.body_type, motion.scene)
                or not 0 <= now - motion.start <= window):
            self.skill = self.roll = None
            return None
        return motion if motion.paid else None

    @classmethod
    def start(cls, limits, now):
        return cls(limits, now, limits.burst)

    def relocate(self, now, *, source=None, anchor=None):
        # transform_locked updates the same body *before* calling relocate.
        # Retain the preceding accepted value separately from that reference.
        source = self._last_pose if source is None else source
        if anchor is None and self._actor is not None:
            anchor = self._actor.body.position
        self.relocation = None
        self.previous_ground = None
        self.landing = None
        if source and anchor and math.dist(source, anchor) > 2 * ARRIVAL_RADIUS:
            self.relocation = _Relocation(source, anchor, now + DELIVERY_TIMEOUT)
        self._last_pose = anchor
        # Leave room for Android to settle on terrain. A full burst here
        # would let a delayed pre-transfer sample undo a short relocation.
        self.updated, self.remaining = now, min(self.limits.burst, 0.5)
        self.correct_after = 0.0
        self.roll = self.skill = self.queued = None
        self.banquet_dash = self.deck_end = None
        self.movie_stop = self._movie_sample = None

    def stale_relocation(self, player, xyz, now):
        pending = self.relocation
        if not pending:
            return False
        if player.pending or player.actor.body.position != pending.anchor:
            self.relocation = None
            return False
        # Only an old-side residual is silent. A coordinate near neither
        # endpoint falls through to the normal wall, speed and distance tests.
        radius = min(self.limits.burst, math.dist(pending.anchor, pending.source) / 2)
        return math.dist(xyz, pending.source) < radius

    async def remind_relocation(self, player, now):
        pending = self.relocation
        if not pending or pending.reminded or now < pending.deadline:
            return
        body = player.actor.body
        if player.pending or body.position != pending.anchor:
            self.relocation = None
            return
        pending.reminded = True
        session = player.session
        async with movement_delivery(session):
            await session.reply('on_transform_updated', list(pending.anchor), body.yaw)
        session.app.counters['position_corrections'] += 1
        session.log('protocol', event='position_correction', reason='relocation_timeout',
                    scene=body.spaceno)

    def check(self, old, xyz, yaw, speed, now, *, arrival_yaw=None, speed_limit=None,
              vertical_return=0.0, player=None, has_position=True):
        self.limits.destination(xyz, yaw)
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
        elapsed = max(now - self.updated, 0.0)
        burst = self.limits.burst * maximum / self.limits.max_speed
        available = min(burst, self.remaining + elapsed * maximum)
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
        axes = (player.air.axis_credit(player, now, maximum, burst)
                if player and player.air.active else None)
        # A standing jump may use at most one more burst strictly downwards.
        # Always debit the full distance, leaving no credit for ground motion.
        deck_return = False
        reverse = motion and motion.returning(old, xyz, now)
        if distance > available:
            returning = (old[::2] == xyz[::2] and xyz[1] < old[1]
                         and distance <= available + min(vertical_return, self.limits.burst))
            moving = reverse or motion and motion.covers(old, xyz, yaw, now, elapsed, self.limits, available)
            if (self.queued and player and has_position and not riding and not self.relocation
                    and distance <= maximum * elapsed):
                moving = self.queued.covers(player, xyz, now, available, burst / maximum)
            airborne = player and (axes and player.air.within_stage(xyz, axes, now, burst)
                                   or player.air.covers_motion(player, xyz, now, available))
            if player and self.banquet_dash and distance <= maximum * elapsed:
                from .story_navigation import deck_catchup
                deck_return = deck_catchup(player, xyz, elapsed)
            if arrival_yaw is not None or not (returning or moving or airborne or deck_return):
                detail = dict(available=round(available, 4), distance=round(distance, 4))
                if riding:
                    detail['riding'] = True
                if player and player.air.active:
                    detail['vertical_return'] = round(vertical_return, 4)
                if axes:
                    detail.update(horizontal_available=round(axes[0], 4),
                                  vertical_available=round(axes[1], 4))
                raise MoveError('distance_limit', **detail)
        if axes:
            player.air.debit_stage(axes, math.hypot(dx, dz), abs(dy))
        if motion:
            motion.debit(old, xyz, yaw, extended=distance > available)
            if reverse or motion.ended and has_position:
                self.skill = None
        if self.banquet_dash and has_position and player and not player.combat.cast:
            self.banquet_dash = None
        if player and has_position:
            self.queued = None
            if arrival_yaw is not None or motion or deck_return or self.relocation:
                self.landing = None
            if old != xyz and not player.air.active and arrival_yaw is None:
                self.previous_ground = old, player.actor.body.yaw
            self._last_pose, self._actor = xyz, player.actor
            self.relocation = None
            if self.tutorial_recovery and math.dist(self.tutorial_recovery[1], xyz) > ARRIVAL_RADIUS:
                self.tutorial_recovery = None
        self.movie_stop = self._movie_sample = None
        self.updated, self.remaining = max(now, self.updated), max(0.0, available - distance)
        return xyz

    def should_correct(self, now):
        if now < self.correct_after:
            return False
        self.correct_after = now + 0.25
        return True
