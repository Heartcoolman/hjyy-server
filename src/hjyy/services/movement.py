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


@dataclass(slots=True)
class Travel:
    """Limit cumulative 3-D distance even when speed is zero or absent."""
    limits: Limits
    updated: float
    remaining: float
    correct_after: float = 0.0
    loading_hint_seen: bool = False

    @classmethod
    def start(cls, limits, now):
        return cls(limits, now, limits.burst)

    def relocate(self, now):
        # Leave room for Android to settle on terrain. A full burst here
        # would let a delayed pre-transfer sample undo a short relocation.
        self.updated, self.remaining = now, min(self.limits.burst, 0.5)
        self.correct_after = 0.0

    def check(self, old, xyz, yaw, speed, now, *, arrival_yaw=None, speed_limit=None,
              vertical_return=0.0):
        self.limits.destination(xyz, yaw)
        maximum = max(self.limits.max_speed, speed_limit or 0)
        if not 0 <= speed <= maximum:
            raise MoveError('speed_range')
        distance = math.dist(old, xyz)
        if arrival_yaw is not None:
            # Android can load the correct ground coordinates and still
            # report the facing from the previous scene in its first sample.
            if distance > ARRIVAL_RADIUS:
                raise MoveError('arrival_position')
            if abs(math.remainder(yaw - arrival_yaw, math.tau)) > ARRIVAL_TURN:
                raise MoveError('arrival_direction')
        elapsed = max(now - self.updated, 0.0)
        burst = self.limits.burst * maximum / self.limits.max_speed
        available = min(burst, self.remaining + elapsed * maximum)
        # A standing jump may use at most one more burst strictly downwards.
        # Always debit the full distance, leaving no credit for ground motion.
        if distance > available and not (
                arrival_yaw is None and old[::2] == xyz[::2] and xyz[1] < old[1]
                and distance <= available + min(vertical_return, self.limits.burst)):
            raise MoveError('distance_limit')
        self.updated, self.remaining = max(now, self.updated), max(0.0, available - distance)

    def should_correct(self, now):
        if now < self.correct_after:
            return False
        self.correct_after = now + 0.25
        return True
