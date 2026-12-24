"""Protect each map's last ground pose while its owner is in the air.

Callers hold the player's lock. Movement validation and broadcasting still
operate on the same Actor. Only its transient body moves during a jump.
"""
from dataclasses import dataclass, replace
import math

from hjyy.storage.models import Character
from .movement import MoveError, movement_delivery


FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08


def _near_ground(origin, pos):
    # Local test terrain only. Allow a little slope, but never infer a new
    # platform from a jump callback or accept two samples near the apex.
    horizontal = math.hypot(pos[0] - origin[0], pos[2] - origin[2])
    return abs(pos[1] - origin[1]) <= min(1.0, 0.15 + 0.25 * horizontal)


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

    @property
    def active(self):
        return self._ground is not None

    def begin(self, player, now):
        if self.active or not player.travel or player.pending:
            return False
        self._ground = player.actor.body
        self._flight = replace(self._ground)
        player.actor.body = self._flight
        self.deadline = now + FLIGHT_TIMEOUT
        self._ended = self._lifted = self._stable = False
        self._last_y = None
        return True

    def start_standing_return(self, now):
        pos = self._flight.position
        self._standing_arc = _StandingArc(pos, pos[1], pos[1], now)

    def confirm_drop(self):
        # Only a validated landing combo within this flight may arm the return.
        self._drop_return = self.active and self._lifted and self._ended

    def check(self, player, xyz, now):
        """Reject stale heights and bound any return to the saved ground."""
        if (not self.active and not player.pending and now < self._guard_until
                and not _near_ground(player.actor.body.position, xyz)):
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

    def land(self, player, now, *, stationary=False):
        """An end event may precede or follow the final movement samples."""
        if not self.active:
            return False
        if stationary and not self._lifted and self._flight.position == self._ground.position:
            # A complete action with no displacement never promotes a new pose.
            self._restore(player, now)
            return True
        self._ended = True
        return self._settle(player, now)

    def observe(self, player, now):
        """Count only accepted movement packets with an explicit height."""
        if not self.active or player.actor.body is not self._flight:
            return False
        pos = self._flight.position
        ground = self._ground.position
        if self._standing_arc:
            if pos[::2] == self._standing_arc.start[::2]:
                self._standing_arc.record(pos[1], now)
            else:
                self._standing_arc = None
        if not _near_ground(ground, pos):
            self._lifted = self._lifted or pos[1] > ground[1]
            self._last_y = None
            self._stable = False
            return False
        self._drop_return = False
        self._stable = self._last_y is not None and abs(pos[1] - self._last_y) <= STABLE_HEIGHT
        self._last_y = pos[1]
        return self._settle(player, now)

    def _settle(self, player, now):
        if not (self._ended and self._lifted and self._stable and now < self.deadline
                and player.actor.body is self._flight
                and _near_ground(self._ground.position, self._flight.position)):
            return False
        # Never copy the land_pos supplied by the action event. This pose
        # passed the ordinary ownership, scene, speed and distance checks.
        self._ground.position = self._flight.position
        self._ground.yaw = self._flight.yaw
        self._restore(player, now)
        return True

    def _restore(self, player, now):
        self._ground.level = self._flight.level
        player.actor.body = self._ground
        self._ground = self._flight = None
        self._standing_arc = None
        self._drop_return = False
        self.deadline = 0.0
        self.on_land = True
        self.speed_limit = None
        self._guard_until = now + RECOVERY_GRACE

    def cancel(self, player, now):
        """Restore the original body before applying a successful teleport."""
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
        if self.active and now >= self.deadline:
            return await self.recover(player, now, 'jump_timeout')
        return False
