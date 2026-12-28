"""Protect each map's last ground pose while its owner is in the air.

Callers hold the player's lock. Movement validation and broadcasting still
operate on the same Actor. Only its transient body moves during a jump.
"""
from dataclasses import dataclass, replace
import math

from hjyy.storage.models import Character
from . import xianyu_roof
from .movement import ARRIVAL_RADIUS, MoveError, movement_delivery, slope_step


FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08


def _near_ground(origin, pos, cap=1.0):
    # Local test terrain only. Allow a little slope, but never infer a new
    # platform from a jump callback or accept two samples near the apex.
    horizontal = math.hypot(pos[0] - origin[0], pos[2] - origin[2])
    return abs(pos[1] - origin[1]) <= min(cap, 0.15 + 0.25 * horizontal)


@dataclass(slots=True)
class _FastThird:
    """TW model 1003, wudang_jumpcrash03.anim and wudang_fly_fast.graph."""
    start: float
    origin: tuple
    yaw: float
    ended: float | None = None
    last_pose: tuple | None = None
    last_update: float = 0.
    credit: float = 0.
    descending: bool = False

    def covers(self, travel, old, xyz, now, available):
        # Use the ordinary burst duration only along this animation's +Z axis.
        updated, remaining = travel.updated, travel.remaining
        if self.ended is not None:
            # Packets buffered during cast processing share one frozen budget.
            if self.descending or xyz[1] < old[1] or now - self.ended > 0.686829:
                return False
            sx, sz = math.sin(self.yaw), math.cos(self.yaw)
            if (xyz[0] - old[0]) * sx + (xyz[2] - old[2]) * sz <= 0:
                return False
            now, old = self.ended, self.last_pose
            updated, remaining = self.last_update, self.credit
            available = min(travel.limits.burst, remaining + max(0, now - updated) * travel.limits.max_speed)
        if not 0 <= now - self.start <= 2.467 or not 0 <= xyz[1] - self.origin[1] <= 10.185002:
            return False
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        sx, sz = math.sin(self.yaw), math.cos(self.yaw)
        peak = 50.545479
        # A render pause may merge several packets. Do not bank spare
        # credit past the burst window, or borrow time from before takeoff.
        elapsed = max(0, now - max(self.start, updated))
        window = travel.limits.burst / travel.limits.max_speed
        budget = peak * elapsed + min(remaining, peak * max(0, window - elapsed))
        return (dx * sx + dz * sz > 0 and math.hypot(dx, dz) <= budget
                and math.hypot(dx * sz - dz * sx, dy) <= available
                and math.dist(self.origin[::2], xyz[::2]) <= 57.552002)


@dataclass(slots=True)
class _StandingArc:
    """Local transport allowance for a previously observed vertical return."""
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
    _last_y: float | None = None
    _stable: bool = False
    _guard_until: float = 0.0
    _standing_arc: _StandingArc | None = None
    _drop_return: bool = False
    _fast_third: _FastThird | None = None
    _second: tuple | None = None
    _land_cue: bool = False
    _off_ground: bool = False
    _peak: float = 0.0
    _routes: tuple[xianyu_roof.Route, ...] = ()
    _crossed: xianyu_roof.Route | None = None
    _touched_down: bool = False
    _contact_pos: tuple | None = None
    _confirmed: bool = False
    _run_start: float | None = None
    _run_fall: bool = False
    scripted: xianyu_roof.ScriptedJump | None = None
    descent: xianyu_roof.LandingDescent | None = None

    @property
    def active(self):
        return self._ground is not None

    def can_relaunch(self, player, now):
        # The new START can precede the second stable height by one packet.
        # Never promote that single sample; keep the original rollback anchor.
        if not (self.active and self._land_cue and self._off_ground and self.on_land
                and self._lifted and now < self.deadline and player.actor.body is self._flight):
            return False
        if self._last_y is not None and _near_ground(self._ground.position, self._flight.position):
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
        # A fresh RUN keeps the same rollback pose and timeout.
        if self._run_start is None:
            self._run_start = now
        if not falling:
            self._ended = self._land_cue = self._stable = False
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
        else:
            self._ground = player.actor.body
            self._flight = replace(self._ground)
            player.actor.body = self._flight
        self.scripted = self.descent = None
        self._routes = xianyu_roof.routes(player)
        self._crossed = None
        self._touched_down = self._confirmed = False
        self._contact_pos = None
        self._fast_third = self._standing_arc = None
        self._drop_return = self._land_cue = self._off_ground = False
        self._run_start, self._run_fall = None, False
        self._peak = self._flight.position[1]
        self.deadline = now + FLIGHT_TIMEOUT
        self._ended = self._lifted = self._stable = False
        self._last_y = None
        return True

    def start_standing_return(self, now):
        pos = self._flight.position
        self._standing_arc = _StandingArc(pos, pos[1], pos[1], now)

    def set_fast_jump(self, now, *, second, active):
        self._second = (now, self._flight.position[1]) if second else None
        self._fast_third = (_FastThird(now, self._flight.position, self._flight.yaw)
                            if active else None)

    def covers_motion(self, player, xyz, now, available):
        if self._run_start is not None:
            return self._covers_run(player, xyz, now, available)
        if self.descent and not self.active and not self.on_land:
            return self.descent.covers(player, xyz, now)
        if (not self.active or not self._lifted or player.pending or now >= self.deadline
                or player.actor.body is not self._flight or self._flight.school != 4):
            return False
        old, ground = self._flight.position, self._ground.position
        if self._second and not self._ended and not self.on_land:
            # Model 1003 jumpcrash02: max +Y change 2.25m / 33ms.
            start, y = self._second
            dt = max(0, now - max(start, player.travel.updated))
            if (0.266 <= now - start <= 0.633 and 0 < xyz[1] - old[1] <= dt * 2.25 / .033
                    and xyz[1] - y <= 10.81 and math.dist(old[::2], xyz[::2]) <= available):
                return True
        cast = getattr(player.combat, 'cast', None)
        plunging = (self._ended and self._fast_third and not self.on_land
                    and cast and cast.epoch == player.view.epoch
                    and cast.main == 4101 and cast.row['id'] == 4101)
        if (self._fast_third and not self.on_land and (not self._ended or plunging)
                and self._fast_third.covers(player.travel, old, xyz, now, available)):
            return True
        # Do not spend descent distance on horizontal travel. A delayed
        # confirmation may include the entire remaining height in one packet.
        if xyz[1] >= old[1] or math.dist(old[::2], xyz[::2]) > min(available, ARRIVAL_RADIUS):
            return False
        if self._drop_return and self.on_land:
            return _near_ground(ground, xyz) or self._lower_step(xyz)
        return bool(plunging and xyz[1] >= ground[1])

    def confirm_drop(self):
        # Only a validated landing combo within this flight may arm the return.
        self._drop_return = self.active and self._lifted and self._ended

    def check(self, player, xyz, now):
        """Reject stale heights and bound any return to the saved ground."""
        if not self.active and not player.pending and now < self._guard_until:
            old = player.actor.body.position
            # After an observed LAND the next step may already be uphill.
            # Keep the strict stale-height guard for rollback and vertical
            # jumps. A slope still spends its full 3-D Travel distance.
            step = (self._confirmed and self.on_land
                    and slope_step(old, xyz, xianyu_roof.START_NAV_DIST))
            if not step and not _near_ground(old, xyz):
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

    def land(self, player, now, *, stationary=False, land_cue=False):
        """An end event may precede or follow the final movement samples."""
        if not self.active:
            return False
        if stationary and not self._lifted and self._flight.position == self._ground.position:
            # A complete action with no displacement never promotes a new pose.
            self._restore(player, now)
            return True
        if self._fast_third and not self._ended:
            third = self._fast_third
            third.ended, third.last_pose = now, self._flight.position
            third.last_update, third.credit = player.travel.updated, player.travel.remaining
        self._ended = True
        self._land_cue |= land_cue
        return self._settle(player, now)

    def contact(self, player, on_land, now):
        # SyncMainPlayer.change_on_land is independent of _report_state.
        # Re-evaluate existing height evidence if contact arrived last.
        self.on_land = on_land
        if self.descent and not self.descent.contact(player, on_land, now):
            self.descent = None
        if not on_land:
            self._contact_pos = None
            self._touched_down = False
        return self.active and on_land and self._settle(player, now)

    def _lower_step(self, pos):
        # The confirmed Wudang drop can end on a short downward step
        # within arrival tolerance. Keep the same bound on every map.
        ground = self._ground.position
        return (self._drop_return and self._off_ground and self.on_land
                and self._flight.school == 4
                and pos[1] < ground[1] and math.dist(ground, pos) <= ARRIVAL_RADIUS)

    def _at_ground(self, player):
        ground, pos = self._ground.position, self._flight.position
        if _near_ground(ground, pos) or self._lower_step(pos):
            return True
        if not (self._land_cue and self._off_ground and self.on_land):
            return False
        if self._run_fall and pos[1] < ground[1] - STABLE_HEIGHT:
            # RUN can descend without an upward jump. _settle still requires
            # two accepted stable heights and an unexpired landing signal.
            return True
        # A sloping roof can rise again above the contact height before
        # two stationary samples arrive (R6 protocol:16726–16736).
        if ((self._touched_down or self._peak - pos[1] > STABLE_HEIGHT)
                and any(path.near(pos) and path.valid(player) for path in self._routes)):
            return True
        # Away from a known landing, bound terrain changes by both the
        # horizontal slope and the actual descent. No scene whitelist.
        step = abs(pos[1] - ground[1])
        return (step <= self._peak - pos[1]
                and _near_ground(ground, pos, player.travel.limits.burst))

    def observe(self, player, now):
        """Count only accepted movement packets with an explicit height."""
        if not self.active or player.actor.body is not self._flight:
            return False
        pos = self._flight.position
        if self._ended and self._fast_third and pos[1] < self._peak:
            self._fast_third.descending = True
        self._peak = max(self._peak, pos[1])
        self._off_ground |= not self.on_land
        if self._run_start is not None and pos[1] < self._ground.position[1] - STABLE_HEIGHT:
            self._lifted = True
        if not self.on_land:
            for path in self._routes:
                if (math.dist(pos[::2], path.dest[::2])
                        <= xianyu_roof.START_NAV_DIST + xianyu_roof.END_NAV_DIST):
                    self._crossed = path
                    break
        elif self._land_cue and self._off_ground and self._peak - pos[1] > STABLE_HEIGHT:
            self._touched_down = True
        if self._standing_arc:
            if pos[::2] == self._standing_arc.start[::2]:
                self._standing_arc.record(pos[1], now)
            else:
                self._standing_arc = None
        self._stable = self._last_y is not None and abs(pos[1] - self._last_y) <= STABLE_HEIGHT
        self._last_y = pos[1]
        if self._touched_down and self.on_land:
            # R6: 44.991 and 45.277 are consecutive accepted ground poses
            # climbing the same roof. Waiting for stationary heights delays
            # the interaction until 45.980, past the start of the cast.
            prev, self._contact_pos = self._contact_pos, pos
            if (prev and pos[1] > prev[1] and slope_step(prev, pos, xianyu_roof.END_NAV_DIST)
                    and any(path.near(prev) and path.near(pos) and path.valid(player)
                            and math.dist(pos, path.dest) < math.dist(prev, path.dest)
                            for path in self._routes)):
                self._stable = True
        if not self._at_ground(player):
            self._lifted = self._lifted or pos[1] > self._ground.position[1]
            return False
        self._drop_return = self._lower_step(pos)
        return self._settle(player, now)

    def _settle(self, player, now):
        if not (self._ended and self._lifted and self._stable and now < self.deadline
                and player.actor.body is self._flight
                and self._at_ground(player)):
            return False
        # Never copy the land_pos supplied by the action event. This pose
        # passed the ordinary ownership, scene, speed and distance checks.
        self._ground.position = self._flight.position
        self._ground.yaw = self._flight.yaw
        self._confirmed = self._land_cue and self._off_ground and self.on_land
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
        self._second = self._fast_third = None
        self._drop_return = False
        self.deadline = 0.0
        self.on_land = True
        self.speed_limit = None
        self._guard_until = now + RECOVERY_GRACE

    def cancel(self, player, now):
        """Restore the original body before applying a successful teleport."""
        self.scripted = self.descent = None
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
        if self.descent and now > self.descent.ready + RECOVERY_GRACE + FLIGHT_TIMEOUT:
            self.descent = None
        if self.active and now >= self.deadline:
            return await self.recover(player, now, 'jump_timeout')
        return False
