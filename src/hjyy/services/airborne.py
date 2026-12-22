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

    def check(self, player, xyz, now):
        """A late, in-range position must not undo a recent correction."""
        if (not self.active and not player.pending and now < self._guard_until
                and not _near_ground(player.actor.body.position, xyz)):
            raise MoveError('stale_airborne_position')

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
        if not _near_ground(ground, pos):
            self._lifted = self._lifted or pos[1] > ground[1]
            self._last_y = None
            self._stable = False
            return False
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
