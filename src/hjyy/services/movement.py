"""Local per-map limits. Neither a collision mesh nor a client time source."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import math


ARRIVAL_RADIUS = 0.5
ARRIVAL_TURN = 0.05  # Radians, measured modulo one full turn.
DELIVERY_TIMEOUT = 5.0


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


def slope_step(old, new, limit):
    """A bounded step with at least as much horizontal as vertical travel.

    This is a local filter on consecutive poses, not extra travel credit.
    The normal 3-D speed budget applies to the whole step.
    """
    return abs(new[1] - old[1]) <= min(limit, math.dist(old[::2], new[::2]))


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


# HD skill_cues (400, model) and the last moving MOTION_DATA key in
# wudang_dodge.anim. Distance, moving seconds, peak forward segment speed.
# See docs/tw_mobility.md. The rest of the 1.467 s animation is stationary.
_WUDANG = {(1, 1003): (10.0, .233, 64.49333826700847),
           (3, 1009): (8.34000015258789, .266, 58.43296918002042)}


@dataclass(slots=True)
class _Roll:
    cast: object
    scene: int
    body_type: int
    start: float
    distance: float
    duration: float
    peak: float
    paid: bool = False
    heading: float | None = None
    used: float = 0.0

    def covers(self, old, xyz, yaw, now, elapsed, burst, available):
        # The first ordinary position establishes the new dodge heading.
        # No client clock, claimed starting position or teleport on cast.
        if self.heading is None or math.cos(yaw - self.heading) <= 0:
            return False
        dx, dy, dz = (b - a for a, b in zip(old, xyz))
        cap = min(self.distance, burst + self.peak * (now - self.start))
        horizontal = math.hypot(dx, dz)
        if self.used + horizontal > cap or horizontal > burst + self.peak * elapsed:
            return False
        sx, sz = math.sin(self.heading), math.cos(self.heading)
        return dx * sx + dz * sz > 0 and math.hypot(dx * sz - dz * sx, dy) <= available


@dataclass(slots=True)
class Travel:
    """Limit cumulative 3-D distance even when speed is zero or absent."""
    limits: Limits
    updated: float
    remaining: float
    correct_after: float = 0.0
    loading_hint_seen: bool = False
    roll: _Roll | None = None
    banquet_dash: tuple | None = None
    deck_end: tuple | None = None

    def begin_roll(self, tw, player, now):
        self.roll = None
        body, cast = player.actor.body, player.combat.cast
        if body.school != 4 or cast.row['id'] != 400 or player.pending or player.air.active:
            return
        school = tw.get('school_show', 4)
        models = dict(zip(school['bodytype'], school['model_id_2'], strict=True))
        motion = _WUDANG.get((body.body_type, models.get(body.body_type)))
        if motion:
            self.roll = _Roll(cast, body.spaceno, body.body_type, now, *motion)

    def _active_roll(self, player, now):
        roll = self.roll
        if not roll:
            return None
        from . import p11_battlefield as pvp
        body = player.actor.body
        jitter = self.limits.burst / self.limits.max_speed
        if (player.combat.cast is not roll.cast or roll.cast.epoch != player.view.epoch
                or player.pending or player.air.active or player.combat.forbid_move
                or pvp.forbid_move(player.session.app.world, player)
                or body.school != 4 or body.body_type != roll.body_type or body.spaceno != roll.scene
                or not 0 <= now - roll.start <= min(1.467, roll.duration + jitter)):
            self.roll = None
            return None
        return roll if roll.paid else None

    @classmethod
    def start(cls, limits, now):
        return cls(limits, now, limits.burst)

    def relocate(self, now):
        # Leave room for Android to settle on terrain. A full burst here
        # would let a delayed pre-transfer sample undo a short relocation.
        self.updated, self.remaining = now, min(self.limits.burst, 0.5)
        self.correct_after = 0.0
        self.roll = None
        self.banquet_dash = self.deck_end = None

    def check(self, old, xyz, yaw, speed, now, *, arrival_yaw=None, speed_limit=None,
              vertical_return=0.0, player=None):
        self.limits.destination(xyz, yaw)
        maximum = max(self.limits.max_speed, speed_limit or 0)
        if player is not None and arrival_yaw is None and not player.air.active:
            from .mounts import motion_limit
            riding = motion_limit(player, now, xyz)
            if riding is not None:
                # Same verified rate as SPD_RIDE_FAST. The generic transport
                # ceiling also covers boats and swimming and masks slower rides.
                maximum = riding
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
        roll = self._active_roll(player, now) if player is not None else None
        # A standing jump may use at most one more burst strictly downwards.
        # Always debit the full distance, leaving no credit for ground motion.
        if distance > available:
            returning = (old[::2] == xyz[::2] and xyz[1] < old[1]
                         and distance <= available + min(vertical_return, self.limits.burst))
            rolling = roll and roll.covers(old, xyz, yaw, now, elapsed, burst, available)
            airborne = player and player.air.covers_motion(player, xyz, now, available)
            deck_return = False
            if player and self.banquet_dash and distance <= maximum * elapsed:
                from .story_navigation import deck_catchup
                deck_return = deck_catchup(player, xyz, elapsed)
            if arrival_yaw is not None or not (returning or rolling or airborne or deck_return):
                raise MoveError('distance_limit')
        if roll and old[::2] != xyz[::2]:
            if roll.heading is None:
                roll.heading = yaw
            roll.used += math.dist(old[::2], xyz[::2])
        self.updated, self.remaining = max(now, self.updated), max(0.0, available - distance)

    def should_correct(self, now):
        if now < self.correct_after:
            return False
        self.correct_after = now + 0.25
        return True
