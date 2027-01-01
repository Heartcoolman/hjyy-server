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
from typing import TYPE_CHECKING

from hjyy.config import ROOT
from hjyy.storage.models import Character
from . import xianyu_roof
from .movement import (ARRIVAL_RADIUS, DELIVERY_TIMEOUT, MOVIE_TIMEOUT, NORMAL_INTERVAL,
                       Motion, MoveError, Playback, _model, movement_delivery, slope_step)
from .tables import BUILD, TableError, _freeze, unique

if TYPE_CHECKING:
    from .chapter import StoryMovie


FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08
# task_play_fetch_animation -> CutsceneManager.start:159. EW9 pure
# P126–209 took 4.72 s. Allow one delivery and one loading window.
MOVIE_START_TIMEOUT = 2 * DELIVERY_TIMEOUT


@dataclass(frozen=True, slots=True)
class _Arc:
    """Vertical envelope of one paid model clip, in seconds and metres."""
    duration: float
    rise: float
    up_speed: float

    def length(self, age):
        return min(self.rise, max(0., age) * self.up_speed)


@cache
def _arc(model, stage):
    from .ground_motion import jump_models

    # StateJump._change_state:167 and __input_walk_handler:302. Changing
    # from stand to run does not buy a new stage. Bind both clips once.
    clips = jump_models()[str(model)]['stages'][str(stage)]
    duration = rise = speed = 0.
    for kind in ('fly_stand', 'fly_run'):
        clip = clips[kind]
        keys, scale, rate = clip['keys'], clip['scale'][1], clip['speed']
        duration = max(duration, clip['duration'] / rate)
        rise = max(rise, (max(k[2] for k in keys) - keys[0][2]) * scale)
        speed = max(speed, max((b[2]-a[2]) * scale * rate * 1000 / (b[0]-a[0])
                               for a, b in zip(keys, keys[1:]) if b[0] > a[0]))
    return _Arc(duration, rise, speed)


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
    """Independent XZ balance, model rise and downward travel since paid START."""
    start: float
    height: float
    speed: float
    horizontal: float
    vertical: float
    updated: float
    peak: float
    arc: _Arc | None = None
    falling: bool = False
    sustained: bool = False
    descent_y: float | None = None
    spent_xz: float = 0.
    spent_y: float = 0.
    supported_since: float | None = None

    def credit(self, now, rate, burst):
        dt = max(0., now - self.updated)
        age = now - self.start
        # Integrate gravity only over newly elapsed server time. Buffered
        # descent may span the entire platform gap, never another XZ step.
        down = dt * (self.speed + xianyu_roof.GRAVITY * (age - dt / 2))
        horizontal = self.horizontal + dt * min(rate, self.speed)
        # A paused sender may batch a second window. Ordinary packets carry
        # at most one window forward, regardless of how much Y they spent.
        capacity = 2*burst if dt * rate > burst else max(burst, self.horizontal)
        return min(capacity, horizontal), self.vertical + down

    def ceiling(self, now, burst):
        arc = self.arc
        if not arc:
            return self.height + STABLE_HEIGHT
        return self.height + min(arc.rise + ARRIVAL_RADIUS,
                                 arc.length(now - self.start) + burst)


def _same_floor(origin, pos):
    # Local tolerance for returning to the same floor and rejecting stale poses.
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

    def covers(self, travel, old, xyz, now, available, tail=0.):
        # StateJump._set_speed:274. Only the fast forward clip can exceed
        # the normal XZ balance. A drop freezes its unspent distance once.
        step = self.forward(old, xyz)
        if step <= 0 or self.advanced + step > self.track['forward']:
            return False
        updated, remaining = travel.updated, travel.remaining
        if self.ended is not None:
            if self.descending or xyz[1] < old[1] or not 0 <= now - self.ended <= tail:
                return False
            now, old = self.ended, self.last_pose
            updated, remaining = self.last_update, self.credit
            available = min(travel.limits.burst, remaining + max(0., now-updated)*travel.limits.max_speed)
        dt = max(0., now - max(self.start, updated))
        window = travel.limits.burst / travel.limits.max_speed
        peak = self.track['forward_speed']
        dx, dz = xyz[0] - old[0], xyz[2] - old[2]
        return (0 <= now - self.start <= self.track['duration']
                and xyz[1] - self.origin[1] <= self.track['rise'] + ARRIVAL_RADIUS
                and math.hypot(dx, dz) <= peak * dt + min(remaining, peak * max(0., window-dt))
                and abs(dx * math.cos(self.yaw) - dz * math.sin(self.yaw)) <= available)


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
    _run_contact: tuple | None = None
    scripted: xianyu_roof.ScriptedJump | None = None
    descent: xianyu_roof.LandingDescent | None = None
    qfly_landing: xianyu_roof.QflyLanding | None = None
    playback: Playback | None = None
    _pending_movie: tuple[StoryMovie, float] | None = None
    _level_since: tuple | None = None

    def mode(self, player, now):
        """Resolve mutually exclusive motion ownership before actions and poses.

        SyncMainPlayer.start_local_move is also sent before a manual jump.
        A nearby waypoint alone must not reserve the next START or mount.
        """
        if self.playback and self.playback.live(player, now):
            return Motion.CUTSCENE
        if self.active:
            return Motion.FREE_JUMP
        flight = xianyu_roof.navigation(player)
        if flight and flight.armed and flight.valid(player, max(now, flight.started)):
            return Motion.NAVIGATION
        return Motion.GROUND

    def arm_pending_movie(self, player, movie: StoryMovie, now: float) -> None:
        if self._pending_movie and self._pending_movie[0] is movie:
            return
        player.story_movie = movie
        self._pending_movie = movie, now + MOVIE_START_TIMEOUT

    def can_start_movie(self, movie, now):
        pending = self._pending_movie
        return (movie.client_id is None and not self.playback and
                (not pending or pending[0] is movie and
                 pending[1] - MOVIE_START_TIMEOUT <= now < pending[1]))

    def expire_pending_movie(self, player, now: float) -> StoryMovie | None:
        if self._pending_movie:
            movie, deadline = self._pending_movie
            if player.story_movie is not movie or movie.client_id is not None:
                self._pending_movie = None
            elif now >= deadline:
                self._pending_movie = player.story_movie = None
                return movie
        return None

    def expire_playback(self, player, now) -> StoryMovie | None:
        movie = self.playback
        if movie and not movie.live(player, now):
            movie.close(player)
            # An expired task movie must not keep the coach/transfer lock.
            task = getattr(player, 'story_movie', None)
            if (movie.flow is None and task and task.epoch == movie.epoch
                    and task.number == movie.number and task.client_id == movie.callback):
                player.story_movie = None
                return task
        return None

    def stop_playback(self, player, number, callback, now, *, flow=None):
        self.expire_playback(player, now)
        movie = self.playback
        if (not movie or movie.flow is not flow or movie.number != number
                or movie.callback != callback or now < movie.deadline - MOVIE_TIMEOUT):
            return False
        movie.close(player, stopped=now)
        return True

    def play(self, player, number, callback, now, *, flow=None):
        if flow is None:
            self._pending_movie = None
        player.travel.bind(player)
        player.travel.interrupt('movie')
        body = player.actor.body
        self.playback = Playback(number, callback, player.view.epoch, now + MOVIE_TIMEOUT, flow,
                                 player.travel.sequence, body.position, body.body_type)
        # P12007–16: a cutscene interrupts the trip at the preceding
        # endpoint. Keep its receipt, never a live flight or descent.
        self._leave_navigation(player, keep_landing=True)
        self._free_fall = False
        player.actor.stop_run(now, landing=True)

    def _leave_navigation(self, player, *, keep_landing=False):
        if flight := xianyu_roof.navigation(player):
            flight.cancel(player)
        if not keep_landing:
            self.qfly_landing = None
        self.descent = self._level_since = None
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
        if not self._touched_down:
            return False
        if self._restarted and not self._routes:
            return False
        # A paid first stage may overtake the second stable contact pose.
        # Keep the rollback body, and allow no further unsettled launch.
        if (not self._routes and self._stage and self._run_contact
                and self._at_ground(player, now)
                and self._flight.position[1] < self._peak - STABLE_HEIGHT):
            return True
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

    def can_resume_run(self, player, now):
        # P7939–7989: the landing platform is above the original takeoff.
        # A LAND cue and level travel after contact can precede the first
        # measurable drop. Do not promote that platform to a rollback pose.
        return self.running_down(player, now) or (
            self.active and self._stage is not None and self._ended and self._land_cue
            and self._off_ground and self.on_land and self._stable and self._lifted
            and self._run_contact is not None and player.actor.body is self._flight
            and self._stage.start <= now < self.deadline and not player.pending
            and math.dist(self._run_contact[::2], self._flight.position[::2]) > ARRIVAL_RADIUS)

    def run_phase(self, now, *, falling):
        # TW StateJump.enter:96, __cue_jump_fall:504, __cue_jump_land:520.
        # Android 2040 P3997–4096 crosses several eaves in one descent.
        # An uninterrupted fall keeps its rollback pose and timeout.
        if self._run_start is None:
            self._run_start = now
        if not falling:
            if self._stage:
                # RUN is free. Keep the existing balances, ceiling and deadline.
                self._stage.falling = True
                self._stage.descent_y = self._flight.position[1]
            self._run_contact = None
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
        horizontal = math.dist(old[::2], xyz[::2])
        return (horizontal <= max(available, min(rate * dt, 2 * burst))
                and math.dist(self._ground.position[::2], xyz[::2]) <= burst + rate * age
                and old[1] - xyz[1] <= ARRIVAL_RADIUS + dt * (rate + gravity * (age + burst / rate))
                and self._ground.position[1] - xyz[1] <= burst + rate * age + gravity * age**2 / 2)

    def begin(self, player, now, *, relaunch=False):
        if not player.travel or player.pending or (self.active and not relaunch):
            return False
        if self.active:
            if not self.can_relaunch(player, now):
                return False
            self._restarted = True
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
        self._fast = None
        self._stage = None
        self._early_land = None
        self._drop_return = self._land_cue = False
        self._off_ground = not self.on_land
        self._run_start, self._run_fall = None, False
        self._run_contact = None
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
        # Legacy StateJump caller. A standing return uses its paid stage;
        # no extra distance is issued by this notification.
        return self._stage is not None and self._stage.start == now

    @property
    def phase(self):
        if self._land_cue:
            return 'landing'
        if self._stage and self._stage.falling:
            return 'fall'
        if self._stage and self._stage.descent_y is not None:
            return 'pending_fall'
        return 'flight'

    def paid_stage(self, travel, now, speed, arc=None, *, sustained=False):
        # Only qinggong._change may open a stage after its charge succeeds.
        if not self.active or now >= self.deadline or self._ended:
            return
        horizontal = travel.remaining
        if previous := self._stage:
            # The next START can share a timestamp with its first pose.
            # Settle only elapsed time at the previous rate before switching.
            rate = min(previous.speed, self.speed_limit or travel.limits.max_speed)
            capacity = travel.limits.burst * rate / travel.limits.max_speed
            horizontal = min(capacity, previous.horizontal + rate * max(0., now - previous.updated))
        height = self._flight.position[1]
        self._stage = _JumpStage(now, height, speed, horizontal, travel.limits.burst,
                                 now, height, arc, sustained=sustained)
        travel.sequence += 1
        travel.horizontal_used = travel.vertical_used = 0.

    def falling(self, travel):
        if self._stage:
            self._stage.falling = True
            self._stage.descent_y = self._flight.position[1]

    def axis_credit(self, player, now, rate, burst):
        if (self._stage and self.active and player.actor.body is self._flight
                and not player.pending and self._stage.start <= now < self.deadline
                and (not self._ended or self._land_cue)):
            return self._stage.credit(now, rate, burst)

    def check_arc(self, xyz, now, rate, burst):
        """Even a sequence of short steps must respect the stage's total rise."""
        stage = self._stage
        if not stage:
            return
        old = self._flight.position
        horizontal, down = stage.credit(now, rate, burst)
        limit = stage.ceiling(now, burst)
        if (stage.descent_y is not None or self.glide_until or not stage.arc
                or now - stage.start > stage.arc.duration + burst / rate):
            limit = min(limit, (old[1] if stage.descent_y is None else stage.descent_y)
                        + STABLE_HEIGHT)
        # Phase four switches to sustained flight (jump_cost.fast_4).
        # No new clip or stationary rise. Bound the observed upslope by
        # actual XZ and the original stage height, before FALL or glide.
        if stage.sustained and not stage.falling and not self.glide_until and stage.descent_y is None:
            limit = max(limit, min(stage.height + burst, old[1] + math.dist(old[::2], xyz[::2])))
        # After descent and both cues, checked motion may climb the landing slope.
        if self._touched_down and self.on_land:
            limit = max(limit, min(stage.peak, old[1] + xianyu_roof.END_NAV_DIST))
            if slope_step(old, xyz, xianyu_roof.START_NAV_DIST):
                limit = max(limit, xyz[1])
        if (xyz[1] > limit or old[1] - xyz[1] > down
                or math.dist(old[::2], xyz[::2]) > horizontal and not self._fast):
            raise MoveError('distance_limit', horizontal_available=round(horizontal, 4),
                            vertical_available=round(max(0., limit-old[1]), 4))

    def within_stage(self, xyz, credit, now, burst):
        old = self._flight.position
        return (self._off_ground and math.dist(old[::2], xyz[::2]) <= min(burst, credit[0])
                and old[1] - xyz[1] <= credit[1])

    def debit_stage(self, credit, horizontal, dy, now, travel):
        stage = self._stage
        stage.updated = max(stage.updated, now)
        stage.horizontal = max(0., credit[0] - horizontal)
        stage.vertical = min(travel.limits.burst, max(0., credit[1] + min(dy, 0.)))
        stage.spent_xz += horizontal
        stage.spent_y += abs(dy)
        height = self._flight.position[1] + dy
        if self._previous is None and self.on_land and not self._off_ground:
            # START may precede the final uphill ground pose. Only the first
            # checked step can adjust takeoff, within the arrival tolerance.
            stage.height += max(0., min(dy, horizontal, ARRIVAL_RADIUS))
        stage.peak = max(stage.peak, height)
        if stage.descent_y is not None:
            stage.descent_y = min(stage.descent_y, height)
        elif stage.peak > stage.height + STABLE_HEIGHT and stage.peak - height >= ARRIVAL_RADIUS:
            stage.descent_y = height

    def set_fast_jump(self, now, stage, track):
        if track and self._stage:
            self._stage.arc = _Arc(track['duration'], track['rise'], track['up_speed'])
        self._fast = (_FastJump(track, now, self._flight.position, self._flight.yaw)
                      if track and stage == 3 else None)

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

    def checked_fall(self, player, xyz, now):
        # P20691–20711. Two descending samples after confirmed LAND,
        # bounded by gravity and the original recovery window.
        if not self._confirmed or self.on_land or now >= self._guard_until:
            return False
        old, prior = player.actor.body.position, player.travel.previous_ground
        age = now - (self._guard_until - RECOVERY_GRACE)
        dt = now - player.travel.updated
        return (prior and prior[0][1] > old[1] + STABLE_HEIGHT and 0 < dt <= age
                and 0 < old[1]-xyz[1] <= xianyu_roof.GRAVITY * dt * (age - dt/2))

    def check(self, player, xyz, now):
        """Reject stale heights and bound any return to the saved ground."""
        if self.active and player.actor.body is self._flight:
            # A bare FALL notification has no paid rise. RUN and an ended
            # clip also retain a fixed ceiling across repeated small poses.
            if self._stage is None and (self.jump_state or self._ended):
                rise = player.travel.limits.burst if self._run_start is not None else STABLE_HEIGHT
                if xyz[1] > self._takeoff[1] + rise:
                    raise MoveError('distance_limit', vertical_available=rise)
            if self._stage and self._ended and not self._land_cue:
                if xyz[1] > self._stage.ceiling(now, player.travel.limits.burst):
                    raise MoveError('distance_limit')
        if not self.active and not player.pending and now < self._guard_until:
            old = player.actor.body.position
            # After an observed LAND the next step may already be uphill.
            # Keep the strict stale-height guard for rollback and vertical
            # jumps. A slope still spends its horizontal distance.
            # Q2963–2969: contact toggles during continuous downhill steps.
            # A late airborne packet cannot gain any height in that interval.
            step = (self._confirmed and (self.on_land or xyz[1] < old[1])
                    and slope_step(old, xyz, xianyu_roof.START_NAV_DIST))
            if not step and not self.checked_fall(player, xyz, now) and not _same_floor(old, xyz):
                raise MoveError('stale_airborne_position')
        return 0.0

    def land(self, player, now, *, stationary=False, land_cue=False, first_stage=False):
        """An end event may precede or follow the final movement samples."""
        if not self.active or now >= self.deadline:
            return False
        if (stationary and not self._off_ground and not self._lifted
                and self._flight.position == self._ground.position):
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
        if queue := getattr(player.travel, 'queued', None):
            queue.contact(player.combat.cast, on_land)
        if roll := getattr(player.travel, 'roll', None):
            roll.contact(player.combat.cast, on_land)
        self._level_since = None
        if self.descent and not self.descent.contact(player, on_land, now):
            self.descent = None
        if not on_land:
            if self._stage:
                self._stage.supported_since = None
            self._off_ground |= self.active
            self._run_contact = None
            self._contact_pos = None
            self._touched_down = self._contact_step = False
        elif self.active:
            if self._run_contact is None:
                self._run_contact = self._flight.position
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
        if (not self.on_land or not self._off_ground
                or not self._touched_down and self._peak - pos[1] <= STABLE_HEIGHT):
            return False
        if _same_floor(ground, pos) or self._lower_step(pos):
            return True
        if not self._touched_down:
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
        if self._stage and self.on_land and self._stage.supported_since is None:
            self._stage.supported_since = now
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
        self._stable = prev is not None and abs(pos[1] - prev[1]) <= STABLE_HEIGHT
        # StateJump.__cue_jump_land and SyncMainPlayer.change_on_land
        # are independent. A platform can intersect the arc at its apex
        # (P7449–7507). Require checked, level travel after both cues.
        if (self._stage and self._land_cue and self.on_land and self._stable and prev
                and self._run_contact and self._off_ground and self._lifted
                and abs(pos[1] - self._run_contact[1]) <= STABLE_HEIGHT
                and math.dist(self._run_contact[::2], prev[::2]) > ARRIVAL_RADIUS
                and math.dist(self._run_contact[::2], pos[::2]) > ARRIVAL_RADIUS):
            self._touched_down = True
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
        if (not self._ended or now >= self.deadline or player.pending or self.playback
                or player.actor.body is not self._flight):
            return False
        stage = self._stage
        # StateJump.__cue_jump_land can end a paid clip without a measurable
        # takeoff. Require consecutive checked contact, including after any
        # loss of support. Restore the original body: tiny offsets must never
        # accumulate into height, a new rollback point or more travel credit.
        if (stage and self._land_cue and self.on_land and not self._lifted and self._stable
                and not self._restarted and self._run_start is None
                and stage.start == self._takeoff[0] and stage.supported_since is not None
                and stage.supported_since < stage.updated <= now
                and stage.spent_xz <= ARRIVAL_RADIUS and stage.spent_y <= STABLE_HEIGHT
                and self._flight.position == player.travel._last_pose
                and math.dist(self._ground.position, self._flight.position) <= STABLE_HEIGHT):
            player.travel._last_pose = player.travel._ground_anchor = self._ground.position
            self._restore(player, now)
            return True
        supported = self._downhill_steps >= 2 and self._touched_down and self.on_land
        if not (self._lifted and (self._stable or supported)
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
        if self._confirmed and self._free_fall and height > STABLE_HEIGHT:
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
        self._stage = None
        self._fast = None
        self._drop_return = False
        self.deadline = 0.0
        self.on_land = True
        self.speed_limit = None
        self._guard_until = now + RECOVERY_GRACE

    def cancel(self, player, now, *, relocating=False):
        """Restore the original body before applying a successful teleport."""
        if self.playback:
            self.playback.close(player)
        self._leave_navigation(player)
        if player.travel and not relocating:
            player.travel.interrupt('cancelled')
        if not self.active or player.actor.body is not self._flight:
            return False
        self._restore(player, now)
        if not relocating:
            player.actor.activity.finish(cancelled=True)
            player.actor.stop_run(now, landing=True)
            player.travel.relocate(now)
        return True

    async def recover(self, player, now, reason):
        from .p10_scene import root

        echo = None
        if (reason == 'jump_timeout' and self.active and self._stable and self._land_cue
                and self._off_ground and self._ended and self._flight is player.actor.body
                and self._flight.position == player.travel._last_pose
                and root(player, 'jump').get('InDeepWater')):
            x, y, z = self._ground.position
            if 0 < y - self._flight.position[1] <= player.travel.limits.burst:
                echo = x, self._flight.position[1], z
        if not self.cancel(player, now):
            return False
        body = player.actor.body
        if echo:
            player.travel.finish_motion(reason, now, now + NORMAL_INTERVAL, body.position,
                                        owner=self, point=echo, reason='water')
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
        flight = xianyu_roof.navigation(player)
        if flight and not flight.valid(player, max(now, flight.started)):
            flight.cancel(player)
        if player.travel and player.travel.relocation:
            await player.travel.remind_relocation(player, now)
        self.expire_playback(player, now)
        if self.descent and now > self.descent.ready + RECOVERY_GRACE + FLIGHT_TIMEOUT:
            self.descent = None
        if self.active and now >= self.deadline:
            return await self.recover(player, now, 'jump_timeout')
        return False
