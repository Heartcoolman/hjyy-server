"""Protect each map's last ground pose while its owner is in the air.

Callers hold the player's lock. Movement validation and broadcasting still
operate on the same Actor. Only its transient body moves during a jump.
"""
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cache
from hashlib import sha256
import json
import math

from hjyy.config import ROOT
from hjyy.storage.models import Character
from . import xianyu_roof
from .movement import (ARRIVAL_RADIUS, MOVIE_TIMEOUT, Motion, MoveError, Playback, _model,
                       movement_delivery, slope_step)
from .tables import BUILD, TableError, _freeze, unique


FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08


@dataclass(frozen=True, slots=True)
class _Arc:
    duration: float
    peak_at: float
    rise: float
    fall: float
    paths: tuple

    def length(self, age):
        """Maximum scaled Y path through the sampled root keys, not net height."""
        best = 0.
        for path in self.paths:
            t, length = path[0]
            for end, total in path[1:]:
                if age < end:
                    length += (total - length) * (age - t) / (end - t)
                    break
                t, length = end, total
            best = max(best, length)
        return best


@cache
def _arc(model, stage):
    from .ground_motion import jump_models

    # StateJump._change_state:167 and __input_walk_handler:302. Walking
    # can replace a standing clip without a second START or a new payment.
    row = jump_models()[str(model)]['stages'][str(stage)]
    paths, peaks, rises, durations, cues = [], [], [], [], []
    for kind in ('fly_stand', 'fly_run'):
        clip = row[kind]
        rate = clip['speed']
        frames = [(k[0]/1000/rate, k[2]*clip['scale'][1]) for k in clip['keys']]
        peak, y = max(frames, key=lambda pair: pair[1])
        peaks.append(peak)
        rises.append(y - frames[0][1])
        cues.append(clip['fall'])
        durations.append(clip['duration']/rate)
        path = [(0., 0.)]
        previous = frames[0][1]
        for t, height in frames[1:]:
            path.append((t, path[-1][1] + abs(height - previous)))
            previous = height
        paths.append(tuple(path))
    return _Arc(max(durations), min(peaks), max(rises), max(cues), tuple(paths))


def slow_track(tw, body, stage):
    from .ground_motion import jump_models
    model = _model(tw, body)
    cfg = jump_models().get(str(model))
    if (cfg and (cfg['school'], cfg['body']) == (body.school, body.body_type)
            and cfg['graph'] == tw.get('model', model).get('fly_graph')
            and str(stage) in cfg['stages']):
        return _arc(model, stage)


@dataclass(slots=True)
class _JumpStage:
    """StateJump._set_speed:274–288. Only a charged START opens this budget."""
    start: float
    height: float
    speed: float
    horizontal: float
    vertical: float
    falling: bool = False
    arc: _Arc | None = None
    initial: float = 0.
    spent_xz: float = 0.
    spent_y: float = 0.
    queued_until: float = 0.
    descending_steps: int = 0
    peak: float = 0.
    descent_y: float | None = None

    def pending(self, now, window):
        age = now - self.start
        return (self.arc and (self.descent_y is not None or self.descending_steps >= 2)
                and self.peak > self.height + STABLE_HEIGHT
                and self.arc.peak_at - window <= age <= self.arc.fall + window)

    def credit(self, travel, now, rate, burst):
        # XZ keeps the normal burst, even over a long pause. Y may include
        # queued frames (P8513–15), but shares a single bounded balance.
        dt = max(0., now - max(self.start, travel.updated))
        age = max(0., now - self.start)
        # Integrate g*t over this interval only. No time before the
        # charged stage, and no transfer of falling speed to the XZ axis.
        span = min(dt, age)
        down = xianyu_roof.GRAVITY * (age - span / 2) if self.falling else 0.
        xz = self.horizontal + dt * rate
        y = self.vertical + span * (self.speed + down)
        window = burst / rate
        # P4001–4017. A stalled sender can drain one backlog. The rolling
        # window still caps each pose, and every accepted frame (including
        # ordinary 3-D movement) consumes the same stage totals.
        if (self.arc and not self.falling and age <= self.arc.duration + window
                and (dt > window or now <= self.queued_until)):
            elapsed = min(age, self.arc.duration)
            xz = max(xz, self.initial + elapsed*rate - self.spent_xz)
            y = max(y, burst + self.arc.length(elapsed) - self.spent_y)
        return min(burst, xz), min(2 * burst, y)

    def ceiling(self, now, burst):
        # Server-only bound, not a reconstruction of the model's individual
        # keys. Gravity limits cumulative rise even when START never ends.
        gravity = xianyu_roof.GRAVITY
        t = min(now - self.start, self.speed / gravity)
        rise = t * (self.speed - gravity * t / 2)
        if self.arc:
            rise = min(rise, self.arc.rise, self.arc.length(now-self.start))
        return self.height + burst + rise


def _same_floor(origin, pos):
    # Legacy standing returns without a contact signal and stale packet
    # filtering only. A confirmed terrain change is evaluated separately.
    horizontal = math.hypot(pos[0] - origin[0], pos[2] - origin[2])
    return abs(pos[1] - origin[1]) <= min(ARRIVAL_RADIUS, 0.15 + 0.25 * horizontal)


JUMP_FILE = ROOT / 'data/tw_jump_motion.json'
JUMP_DIGEST = '805a77a7425868abce0d2ef244038a2878af8ebac25a49cfe4e5ceafbf37db9f'


@cache
def _jump_models():
    if JUMP_FILE.resolve() != JUMP_FILE:
        raise TableError('jump_motion', reason='redirected_source')
    raw = JUMP_FILE.read_bytes()
    if sha256(raw).hexdigest() != JUMP_DIGEST:
        raise TableError('jump_motion', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD or len(doc['models']) != 22:
        raise TableError('jump_motion', reason='invalid_projection')
    return _freeze(doc['models'])


def fast_track(tw, body, stage):
    """StateJump._change_state:149 and _set_speed:274. Bind before payment."""
    model = _model(tw, body)
    cfg = _jump_models().get(str(model))
    if not cfg or (cfg['school'], cfg['body']) != (body.school, body.body_type):
        return None
    track = cfg['stages'].get(str(stage))
    if (track and cfg['graph'] == tw.get('model', model)['fast_fly_graph']
            and track['skill'] == tw.get('jump_cost', f'{body.school}_fast_{stage}')['id']):
        return track


@dataclass(slots=True)
class _FastJump:
    """A paid animation. Extra XZ credit is confined to the third forward arc."""
    stage: int
    track: Mapping
    start: float
    origin: tuple
    yaw: float
    ended: float | None = None
    last_pose: tuple | None = None
    last_update: float = 0.
    credit: float = 0.
    descending: bool = False
    advanced: float = 0.

    def forward(self, old, xyz):
        return ((xyz[0] - old[0]) * math.sin(self.yaw)
                + (xyz[2] - old[2]) * math.cos(self.yaw))

    def covers(self, travel, old, xyz, now, available, tail):
        track = self.track
        if self.stage != 3:
            dt = max(0., now - max(self.start, travel.updated))
            return (self.ended is None and track['up_start'] <= now - self.start <= track['up_end']
                    and 0 < xyz[1] - old[1] <= dt * track['up_speed']
                    and xyz[1] - self.origin[1] <= track['rise']
                    and math.dist(old[::2], xyz[::2]) <= available)
        # Use the ordinary burst duration only along this animation's +Z axis.
        step = self.forward(old, xyz)
        if step <= 0 or self.advanced + step > track['forward']:
            return False
        updated, remaining = travel.updated, travel.remaining
        if self.ended is not None:
            # Packets buffered during cast processing share one frozen budget.
            if self.descending or xyz[1] < old[1] or not 0 <= now - self.ended <= tail:
                return False
            now, old = self.ended, self.last_pose
            updated, remaining = self.last_update, self.credit
            available = min(travel.limits.burst, remaining + max(0, now - updated) * travel.limits.max_speed)
        if not (0 <= now - self.start <= track['duration']
                and 0 <= xyz[1] - self.origin[1] <= track['height']):
            return False
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        sx, sz = math.sin(self.yaw), math.cos(self.yaw)
        peak = track['forward_speed']
        # A render pause may merge several packets. Do not bank spare
        # credit past the burst window, or borrow time from before takeoff.
        elapsed = max(0, now - max(self.start, updated))
        window = travel.limits.burst / travel.limits.max_speed
        budget = peak * elapsed + min(remaining, peak * max(0, window - elapsed))
        return (dx * sx + dz * sz > 0 and math.hypot(dx, dz) <= budget
                and math.hypot(dx * sz - dz * sx, dy) <= available
                and math.dist(self.origin[::2], xyz[::2]) <= track['forward'])


@dataclass(slots=True)
class _StandingArc:
    """Observed descent after a paid third jump, including steering."""
    start: tuple
    peak: float
    height: float
    updated: float
    descent_rate: float = 0.0

    def record(self, height, now):
        # Only accepted positions and server time contribute. Animation velocity
        # is sampled by StateJump._set_speed:274, not sent as a movement speed.
        elapsed = now - self.updated
        self.descent_rate = max(0.0, (self.height - height) / elapsed) if elapsed > 0 else 0.0
        if height > self.height:
            self.peak = height
        self.height, self.updated = height, now

    def allowance(self, travel, now):
        if self.peak <= self.start[1] or not self.descent_rate:
            return 0.0
        # Project the last accepted descent over the next packet interval.
        # Bound short-interval jitter by the confirmed rise and descent over
        # one transport burst window. Never use a client clock or land_pos.
        window = travel.limits.burst / travel.limits.max_speed
        confirmed = min(self.peak - self.start[1], self.peak - self.height)
        rate = min(self.descent_rate, confirmed / window)
        return min(travel.limits.burst, rate * max(0.0, now - travel.updated))


@dataclass(slots=True)
class Airborne:
    deadline: float = 0.0
    jump_state: int = 0
    on_land: bool = True
    speed_limit: float | None = None
    glide_until: float = 0.0
    _ground: Character | None = None
    _flight: Character | None = None
    _ended: bool = False
    _lifted: bool = False
    _previous: tuple | None = None
    _downhill_steps: int = 0
    _takeoff: tuple | None = None
    _flight_rate: float = 0.
    _stage: _JumpStage | None = None
    _stable: bool = False
    _guard_until: float = 0.0
    _standing_arc: _StandingArc | None = None
    _drop_return: bool = False
    _fast: _FastJump | None = None
    _land_cue: bool = False
    _early_land: float | None = None
    _restarted: bool = False
    _off_ground: bool = False
    _peak: float = 0.0
    _routes: tuple[xianyu_roof.Route, ...] = ()
    _crossed: xianyu_roof.Route | None = None
    _touched_down: bool = False
    _contact_pos: tuple | None = None
    _contact_step: bool = False
    _confirmed: bool = False
    _free_fall: bool = False
    _run_start: float | None = None
    _run_fall: bool = False
    scripted: xianyu_roof.ScriptedJump | None = None
    descent: xianyu_roof.LandingDescent | None = None
    qfly_landing: xianyu_roof.QflyLanding | None = None
    playback: Playback | None = None
    _level_since: tuple | None = None

    def mode(self, player, now):
        """Resolve mutually exclusive motion ownership before actions and poses.

        SyncMainPlayer.start_local_move is also sent before a manual jump.
        A nearby waypoint alone must not reserve the next START or mount.
        """
        if self.playback:
            if self.playback.live(player, now):
                return Motion.CUTSCENE
            self.playback.close(player)
        if self.active:
            return Motion.FREE_JUMP
        flight = self.scripted or getattr(player, 'roof', None)
        # An older action timestamp cannot expire a newer local flight.
        # Actual arm, sample and stop still require nonnegative elapsed time.
        if flight:
            if not flight.valid(player, max(now, flight.started)):
                flight.cancel(player)
            elif flight.armed:
                if player.travel and player.travel.has_motion:
                    player.travel.interrupt('navigation')
                return Motion.NAVIGATION
        return Motion.GROUND

    def play(self, player, number, callback, now, *, flow=None):
        player.travel.bind(player)
        player.travel.interrupt('movie')
        body = player.actor.body
        self.playback = Playback(number, callback, player.view.epoch, now + MOVIE_TIMEOUT, flow,
                                 player.travel.sequence, body.position, body.body_type)
        self._leave_navigation(player)
        self._free_fall = False
        player.actor.stop_run(now, landing=True)

    def _leave_navigation(self, player):
        if self.scripted:
            self.scripted.cancel(player)
        self.qfly_landing = self.descent = self._level_since = None
        if getattr(player, 'roof', None) or getattr(player, 'roof_retry', None):
            player.roof = player.roof_retry = None

    @property
    def active(self):
        return self._ground is not None

    def ground_pose(self, player):
        if not self.active:
            return player.actor.body
        if player.actor.body is self._flight:
            return self._ground

    def can_relaunch(self, player, now):
        # The new START can precede the second stable height by one packet.
        # Never promote that single sample; keep the original rollback anchor.
        if not (self.active and self._land_cue and self._off_ground
                and self._lifted and now < self.deadline and player.actor.body is self._flight):
            return False
        if not self.on_land:
            # StateJump:527–534 and jump_consts.next_state:226. P5960–66
            # and P6818–28 restart after LAND without a contact callback.
            # One paid restart within a single transport window, never a
            # succession of airborne LANDs funding another height reset.
            limits = player.travel.limits
            return (self._early_land is not None and not self._restarted
                    and 0 <= now - self._early_land <= limits.burst / limits.max_speed)
        if self._previous is not None and _same_floor(self._ground.position, self._flight.position):
            return True
        if not self._routes and self._contact_step and self._at_ground(player, now):
            # P21471–21484: a paid jump interrupts the walk up the next
            # platform. The previous anchor remains authoritative until LAND.
            return True
        # R5: a paid continuation can start while traversing a sloped
        # platform. Require a crossing and an onward edge at that platform.
        return bool(self._crossed and self._crossed.valid(player)
                    and self._peak - self._flight.position[1] > STABLE_HEIGHT
                    and self._crossed.near(self._flight.position, player.travel.limits.burst)
                    and any(path.edge.nav != self._crossed.edge.nav
                            and self._crossed.near(path.edge.start)
                            for path in xianyu_roof.routes(player)))

    def running_down(self, player, now):
        return (self._run_start is not None and self._run_fall and self.active
                and player.actor.body is self._flight and not player.pending
                and self._run_start <= now < self.deadline and self._off_ground
                and self._flight.position[1] < self._ground.position[1] - STABLE_HEIGHT)

    def run_phase(self, now, *, falling):
        # TW StateJump.enter:96, __cue_jump_fall:504, __cue_jump_land:520.
        # Android 2040 P3997–4096 crosses several eaves in one descent.
        # An uninterrupted fall keeps its rollback pose and timeout.
        if self._run_start is None:
            self._run_start = now
        if not falling:
            self._ended = self._land_cue = self._stable = False
            self._downhill_steps = 0
        self._run_fall = falling

    def _covers_run(self, player, xyz, now, available):
        # server-only draft. StateJump._set_speed:274 keeps animation XZ
        # and Y velocities separate. Physics.init_gravity:259 uses -10 Y.
        # Bound both the packet and the full descent, allowing one transport
        # window of timing jitter. No client timestamp or claimed land_pos.
        if not self.running_down(player, now):
            return False
        old = self._flight.position
        dt = now - player.travel.updated
        if dt <= 0 or xyz[1] >= old[1]:
            return False
        limits = player.travel.limits
        rate, burst = limits.max_speed, limits.burst
        age = now - self._run_start
        gravity = xianyu_roof.GRAVITY
        # P4191,4244,4325 span more than one burst. Only a steep descent
        # can carry a second window, still at the ordinary horizontal rate.
        # A token decrease in Y cannot authorize a long horizontal stride.
        horizontal = math.dist(old[::2], xyz[::2])
        if horizontal > available and (old[1] - xyz[1] <= horizontal
                                       or horizontal > min(rate * dt, 2 * burst)):
            return False
        return (math.dist(self._ground.position[::2], xyz[::2]) <= burst + rate * age
                and old[1] - xyz[1] <= ARRIVAL_RADIUS + dt * (rate + gravity * (age + burst / rate))
                and self._ground.position[1] - xyz[1] <= burst + rate * age + gravity * age**2 / 2)

    def begin(self, player, now, *, relaunch=False):
        if not player.travel or player.pending or (self.active and not relaunch):
            return False
        if self.active:
            if not self.can_relaunch(player, now):
                return False
            self._restarted |= not self.on_land
        else:
            self._restarted = False
            self._ground = player.actor.body
            self._flight = replace(self._ground)
            player.actor.body = self._flight
        self._leave_navigation(player)
        player.travel.interrupt('jump')
        self._routes = xianyu_roof.routes(player)
        self._crossed = None
        self._touched_down = self._contact_step = self._confirmed = False
        self._contact_pos = None
        self._fast = self._standing_arc = None
        self._stage = None
        self._early_land = None
        self._drop_return = self._land_cue = self._off_ground = False
        self._run_start, self._run_fall = None, False
        self._peak = self._flight.position[1]
        self._takeoff = now, self._peak
        self._free_fall = True
        self._flight_rate = player.travel.limits.max_speed
        self.deadline = now + FLIGHT_TIMEOUT
        self._ended = self._lifted = self._stable = False
        self._previous = None
        self._downhill_steps = 0
        return True

    def start_standing_return(self, now):
        pos = self._flight.position
        self._standing_arc = _StandingArc(pos, pos[1], pos[1], now)

    @property
    def phase(self):
        if self._land_cue:
            return 'landing'
        if self._stage and self._stage.falling:
            return 'fall'
        if self._stage and self._stage.descent_y is not None:
            return 'pending_fall'
        return 'flight'

    def paid_stage(self, travel, now, speed, arc=None):
        # JumpAttr.FLY_SPD from this school's jump_cost, never client height.
        horizontal = travel.remaining
        if self._stage:
            horizontal = min(horizontal, self._stage.horizontal)
        height = self._flight.position[1]
        self._stage = _JumpStage(now, height, speed, horizontal, travel.limits.burst,
                                 arc=arc, initial=horizontal, peak=height)
        travel.sequence += 1
        travel.horizontal_used = travel.vertical_used = 0.

    def falling(self, travel):
        if self._stage:
            self._stage.falling = True
            self._stage.queued_until = 0.
            self._stage.vertical = min(self._stage.vertical, travel.limits.burst)
            if self._stage.arc and self._stage.descent_y is None:
                self._stage.descent_y = self._flight.position[1]

    def axis_credit(self, player, now, rate, burst):
        if (self._stage and self.active and player.actor.body is self._flight
                and not player.pending and self._stage.start <= now < self.deadline
                and (not self._ended or self._land_cue)):
            return self._stage.credit(player.travel, now, rate, burst)

    def check_arc(self, xyz, now, rate, burst):
        """Small ordinary steps also spend the paid path. Do not let them
        bypass the cumulative ceiling, a confirmed fall or a stage change."""
        stage = self._stage
        if not stage or not stage.arc or self._ended:
            return
        old = self._flight.position
        age = now - stage.start
        window = burst / rate
        horizontal = stage.initial + rate * max(0., age) - stage.spent_xz
        limit = stage.ceiling(now, burst)
        if stage.descent_y is not None:
            limit = min(limit, stage.descent_y + STABLE_HEIGHT)
        rising = xyz[1] > old[1] + STABLE_HEIGHT
        if (math.dist(old[::2], xyz[::2]) > max(0., horizontal) + 1e-4
                or xyz[1] > limit
                or rising and (stage.falling or stage.pending(now, window)
                               or age > stage.arc.duration + window)):
            raise MoveError('distance_limit', horizontal_available=round(max(0., horizontal), 4),
                            vertical_available=round(max(0., limit-old[1]), 4))

    def within_stage(self, xyz, credit, now, burst):
        old = self._flight.position
        dy = xyz[1] - old[1]
        if not self._off_ground or dy > 0 and (self._stage.falling or self.glide_until
                                             or xyz[1] > self._stage.ceiling(now, burst)):
            return False
        descending = ((self._stage.falling or self._stage.pending(now, burst/self._flight_rate))
                      and self._lifted and dy < 0
                      and self._peak - old[1] > STABLE_HEIGHT)
        # Contact can precede the last pose and LAND (P6129–39). Neither
        # signal alone proves a floor; only _settle may publish this pose.
        if self.on_land and (dy >= 0 or not (self._land_cue or descending)):
            return False
        if dy < 0 and xyz[1] < self._ground.position[1] - STABLE_HEIGHT and not self._land_cue:
            # P6886–6902 crosses the takeoff height before contact. Require
            # real travel away from the takeoff and an established descent.
            # Keep a stationary jump tied to its original ground.
            age = now - self._takeoff[0]
            fall = self._flight_rate * age + xianyu_roof.GRAVITY * age**2 / 2
            if (not descending or self._takeoff[1] - xyz[1] > burst + fall
                    or math.dist(old[::2], self._ground.position[::2]) <= ARRIVAL_RADIUS):
                return False
        return math.dist(old[::2], xyz[::2]) <= credit[0] and abs(dy) <= credit[1]

    def debit_stage(self, credit, horizontal, dy, now, travel):
        stage = self._stage
        window = travel.limits.burst / travel.limits.max_speed
        if stage.arc and not stage.falling and now - max(stage.start, travel.updated) > window:
            stage.queued_until = now + window
        stage.spent_xz += horizontal
        stage.spent_y += abs(dy)
        stage.descending_steps = stage.descending_steps + 1 if dy < 0 else 0
        height = self._flight.position[1] + dy
        stage.peak = max(stage.peak, height)
        # A repeated pose or sub-tolerance jitter cannot restart ascent.
        if stage.descent_y is not None:
            stage.descent_y = min(stage.descent_y, height)
        elif stage.pending(now, window) and stage.peak - height > STABLE_HEIGHT:
            stage.descent_y = height
        stage.horizontal = max(0., credit[0] - horizontal)
        stage.vertical = max(0., credit[1] - abs(dy))

    def set_fast_jump(self, now, stage, track):
        self._fast = (_FastJump(stage, track, now, self._flight.position, self._flight.yaw)
                      if track else None)

    def _drop_clip(self, player):
        from .dungeon_cues import timeline
        cast = getattr(player.combat, 'cast', None)
        if not (self._ended and not self.on_land and cast and cast.epoch == player.view.epoch
                and cast.row.get('mode') == 'drop' and cast.row.get('school') == self._flight.school):
            return None
        tw = player.session.app.world.tw
        drop = tw.get('jump_cost', f'{self._flight.school}_drop_1')
        if cast.main == cast.row['id'] == drop['id']:
            return timeline(drop['id'], _model(tw, self._flight), motion=True)

    def covers_motion(self, player, xyz, now, available):
        if self._run_start is not None:
            return self._covers_run(player, xyz, now, available)
        if self.descent and not self.active and not self.on_land:
            return self.descent.covers(player, xyz, now)
        if (not self.active or not self._lifted or player.pending or now >= self.deadline
                or player.actor.body is not self._flight):
            return False
        old, ground = self._flight.position, self._ground.position
        # StateJump._set_speed:274–288 separates animation Y from XZ. A
        # standing jump can become a moving fall before the cue (P8661).
        # Spend regular credit on XZ first. The projected descent can only
        # cover the remaining Y back towards takeoff, never an ascent.
        arc = self._standing_arc
        if arc and self._off_ground and self._takeoff[1] - STABLE_HEIGHT <= xyz[1] < old[1]:
            extra = arc.allowance(player.travel, now)
            horizontal = math.dist(old[::2], xyz[::2])
            if extra > 0 and math.hypot(horizontal, max(0., old[1] - xyz[1] - extra)) <= available:
                return True
        drop = self._drop_clip(player)
        if (self._fast and not self.on_land and (not self._ended or drop)
                and self._fast.covers(player.travel, old, xyz, now, available,
                                      drop['duration'] if drop else 0.)):
            return True
        # Do not spend descent distance on horizontal travel. A delayed
        # confirmation may include the entire remaining height in one packet.
        if xyz[1] >= old[1] or math.dist(old[::2], xyz[::2]) > min(available, ARRIVAL_RADIUS):
            return False
        if self._drop_return and self.on_land:
            return _same_floor(ground, xyz) or self._lower_step(xyz)
        return bool(drop and xyz[1] >= ground[1])

    def confirm_drop(self):
        # Only a validated landing combo within this flight may arm the return.
        self._free_fall = False
        self._drop_return = self.active and self._lifted and self._ended

    def check(self, player, xyz, now):
        """Reject stale heights and bound any return to the saved ground."""
        if not self.active and not player.pending and now < self._guard_until:
            old = player.actor.body.position
            # After an observed LAND the next step may already be uphill.
            # Keep the strict stale-height guard for rollback and vertical
            # jumps. A slope still spends its full 3-D Travel distance.
            # Q2963–2969: contact toggles during continuous downhill steps.
            # A late airborne packet cannot gain any height in that interval.
            step = (self._confirmed and (self.on_land or xyz[1] < old[1])
                    and slope_step(old, xyz, xianyu_roof.START_NAV_DIST))
            # P20691–20711: a confirmed landing followed by loss of contact
            # and an accelerating descent. Gravity bounds the next drop.
            # Travel still charges its full 3-D distance; no rollback credit.
            falling = False
            if self._confirmed and not self.on_land and xyz[1] < old[1]:
                prior = player.travel.previous_ground
                age = now - (self._guard_until - RECOVERY_GRACE)
                dt = now - player.travel.updated
                falling = (prior and prior[0][1] > old[1] + STABLE_HEIGHT
                           and 0 < dt <= age
                           and old[1]-xyz[1] <= xianyu_roof.GRAVITY * dt * (age - dt/2))
            if not step and not falling and not _same_floor(old, xyz):
                raise MoveError('stale_airborne_position')
        if (self._drop_return and self.on_land and not player.pending and now < self.deadline
                and player.actor.body is self._flight and xyz[::2] == self._flight.position[::2]
                and abs(xyz[1] - self._ground.position[1]) <= STABLE_HEIGHT
                and xyz[1] < self._flight.position[1]):
            return player.travel.limits.burst
        arc = self._standing_arc
        if (arc and self._lifted and not player.pending and now < self.deadline
                and player.actor.body is self._flight and xyz[::2] == arc.start[::2]
                and self._ground.position[1] - STABLE_HEIGHT <= xyz[1] < arc.height):
            return arc.allowance(player.travel, now)
        return 0.0

    def land(self, player, now, *, stationary=False, land_cue=False, first_stage=False):
        """An end event may precede or follow the final movement samples."""
        if not self.active:
            return False
        if stationary and not self._lifted and self._flight.position == self._ground.position:
            # A complete action with no displacement never promotes a new pose.
            self._restore(player, now)
            return True
        if self._fast and not self._ended:
            fast = self._fast
            fast.ended, fast.last_pose = now, self._flight.position
            fast.last_update, fast.credit = player.travel.updated, player.travel.remaining
        self._ended = True
        self._land_cue |= land_cue
        if first_stage and land_cue and self._stage and not self._stage.falling and not self.on_land:
            self._early_land = now
        self._mark_contact()
        return self._settle(player, now)

    def contact(self, player, on_land, now):
        # SyncMainPlayer.change_on_land is independent of _report_state.
        # Re-evaluate existing height evidence if contact arrived last.
        if self.scripted and self.scripted.motion and self.scripted.anchor is not None:
            # Only the checked STOP commits a qfly. Contact alone cannot
            # release its movement ownership or feed a pending skill.
            return False
        self.on_land = on_land
        if player.travel and player.travel.guide_landing:
            landing = player.travel.guide_landing
            if not on_land or not landing.current(player, now):
                player.travel.guide_landing = None
            elif landing.contact is None:
                landing.contact = now
        if player.travel and player.travel.queued:
            player.travel.queued.contact(player.combat.cast, on_land)
        self._level_since = None
        if self.descent and not self.descent.contact(player, on_land, now):
            self.descent = None
        if not on_land:
            self._contact_pos = None
            self._touched_down = self._contact_step = False
        elif self.active:
            self._mark_contact()
        return self.active and on_land and self._settle(player, now)

    def _mark_contact(self):
        # P21276–21299: contact follows a short descent. The next accepted
        # samples walk uphill past the jump peak before the platform levels.
        if (self.on_land and self._off_ground and self._land_cue
                and self._peak - self._flight.position[1] > STABLE_HEIGHT):
            self._touched_down = True

    def _observe_ground(self, player, now):
        # P20587–20700: change_on_land(0) can outlive ordinary running for
        # 21 s. Only recover the ride gate after sustained, checked ground
        # motion. Never promote a flight or an animation this way.
        if (self.on_land or player.pending or self.jump_state or self.descent
                or player.travel and player.travel.guide_landing
                or self.mode(player, now) is not Motion.GROUND):
            self._level_since = None
            return
        pos = player.actor.body.position
        if not self._level_since or abs(pos[1] - self._level_since[1][1]) > STABLE_HEIGHT:
            self._level_since = now, pos
            return
        since, start = self._level_since
        if now - since >= RECOVERY_GRACE and math.dist(start[::2], pos[::2]) > ARRIVAL_RADIUS:
            self.on_land = True
            self._level_since = None

    def _lower_step(self, pos):
        # A confirmed drop can end on a short downward step
        # within arrival tolerance. Keep the same bound on every map.
        ground = self._ground.position
        return (self._drop_return and self._off_ground and self.on_land
                and pos[1] < ground[1] and math.dist(ground, pos) <= ARRIVAL_RADIUS)

    def _at_ground(self, player, now):
        ground, pos = self._ground.position, self._flight.position
        if _same_floor(ground, pos) or self._lower_step(pos):
            return True
        if not (self._land_cue and self._off_ground and self.on_land and self._touched_down):
            return False
        # Server-only envelope in addition to Travel's per-packet debit.
        # Gravity can only increase the downward allowance, never XZ or rise.
        start, height = self._takeoff
        age = now - start
        limits = player.travel.limits
        reach = self._flight_rate * (age + limits.burst / limits.max_speed)
        return (age >= 0 and -reach - xianyu_roof.GRAVITY * age**2 / 2
                <= pos[1] - height <= reach)

    def observe(self, player, now):
        """Count only accepted movement packets with an explicit height."""
        if not self.active:
            self._observe_ground(player, now)
            return False
        if player.actor.body is not self._flight:
            return False
        pos = self._flight.position
        prev, self._previous = self._previous, pos
        self._flight_rate = max(self._flight_rate, self.speed_limit or 0.)
        if self.glide_until or getattr(getattr(player, 'combat', None), 'cast', None):
            self._free_fall = False
        if self._fast:
            self._fast.advanced += max(0., self._fast.forward(prev or self._fast.origin, pos))
            if self._ended and pos[1] < self._peak:
                self._fast.descending = True
        self._peak = max(self._peak, pos[1])
        self._off_ground |= not self.on_land
        self._lifted |= abs(pos[1] - self._takeoff[1]) > STABLE_HEIGHT
        if not self.on_land:
            for path in self._routes:
                if path.over_endpoint(pos):
                    self._crossed = path
                    break
        elif self._land_cue:
            if (prev and pos[1] > prev[1] + STABLE_HEIGHT
                    and not slope_step(prev, pos, xianyu_roof.START_NAV_DIST)):
                self._touched_down = False
                self._contact_step = False
                self._contact_pos = None
            self._mark_contact()
        if self._standing_arc:
            self._standing_arc.record(pos[1], now)
        self._stable = prev is not None and abs(pos[1] - prev[1]) <= STABLE_HEIGHT
        # Q2959–2969, Q3006–3013: RUN contact may arrive after two
        # consecutive downhill steps. Require horizontal support for both.
        if (self._run_fall and self._land_cue and prev and pos[1] < prev[1]
                and slope_step(prev, pos, xianyu_roof.END_NAV_DIST)):
            self._downhill_steps += 1
        else:
            self._downhill_steps = 0
        if self._touched_down and self.on_land:
            # R6: 44.991 and 45.277 are consecutive accepted ground poses
            # climbing the same roof. Waiting for stationary heights delays
            # the interaction until 45.980, past the start of the cast.
            prev, self._contact_pos = self._contact_pos, pos
            self._contact_step = prev is not None and slope_step(prev, pos, xianyu_roof.END_NAV_DIST)
            if (self._contact_step and pos[1] > prev[1]
                    and any(path.near(prev) and path.near(pos) and path.valid(player)
                            and math.dist(pos, path.dest) < math.dist(prev, path.dest)
                            for path in self._routes)):
                self._stable = True
        if self._drop_return and self._at_ground(player, now):
            self._drop_return = self._lower_step(pos)
        return self._settle(player, now)

    def _settle(self, player, now):
        supported = self._downhill_steps >= 2 and self._touched_down and self.on_land
        if not (self._ended and self._lifted and (self._stable or supported) and now < self.deadline
                and player.actor.body is self._flight
                and self._at_ground(player, now)):
            return False
        # Never copy the land_pos supplied by the action event. This pose
        # passed the ordinary ownership, scene, speed and distance checks.
        self._ground.position = self._flight.position
        self._ground.yaw = self._flight.yaw
        self._confirmed = self._land_cue and self._off_ground and self.on_land
        # FallHurtHandler._fallhurt:72 uses the physics peak, suppressing
        # cutscenes. Only a checked LAND can publish it, never _restore.
        height = self._peak - self._flight.position[1]
        if (self._confirmed and self._free_fall and height > STABLE_HEIGHT
                and not player.pending and not self.playback):
            player.travel.record_landing(player, height, now)
        self._restore(player, now)
        return True

    def _restore(self, player, now):
        self._ground.level = self._flight.level
        player.actor.body = self._ground
        self._ground = self._flight = None
        self._run_start, self._run_fall = None, False
        self._routes = ()
        self._crossed = self._contact_pos = None
        self._standing_arc = None
        self._stage = None
        self._fast = None
        self._drop_return = False
        self.deadline = 0.0
        self.on_land = True
        self.speed_limit = None
        self._guard_until = now + RECOVERY_GRACE

    def cancel(self, player, now):
        """Restore the original body before applying a successful teleport."""
        if self.playback:
            self.playback.close(player)
        self._leave_navigation(player)
        if player.travel:
            player.travel.interrupt('cancelled')
        if not self.active or player.actor.body is not self._flight:
            return False
        self._restore(player, now)
        player.actor.activity.finish(cancelled=True)
        player.actor.stop_run(now, landing=True)
        player.travel.relocate(now)
        return True

    async def recover(self, player, now, reason):
        if not self.cancel(player, now):
            return False
        body = player.actor.body
        async with movement_delivery(player.session):
            await player.session.reply('on_transform_updated', list(body.position), body.yaw)
        player.session.log('protocol', event='jump_recovery', reason=reason,
                           scene=body.spaceno, position=body.position, yaw=body.yaw)
        return True

    async def tick(self, player, now):
        if player.travel and player.travel.guide_landing:
            descent = player.travel.guide_landing
            if now >= descent.started and not descent.current(player, now):
                player.travel.guide_landing = None
        if self.scripted and not self.scripted.valid(player, max(now, self.scripted.started)):
            self.scripted.cancel(player)
        if player.travel and player.travel.relocation:
            await player.travel.remind_relocation(player, now)
        if self.playback and not self.playback.live(player, now):
            self.playback.close(player)
        if self.descent and now > self.descent.ready + RECOVERY_GRACE + FLIGHT_TIMEOUT:
            self.descent = None
        if self.active and now >= self.deadline:
            return await self.recover(player, now, 'jump_timeout')
        return False
