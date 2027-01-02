"""Player movement pose acceptance, cutscene state and delivery serialization."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum, auto
import math


ARRIVAL_RADIUS = 0.5
ARRIVAL_TURN = 0.05
DELIVERY_TIMEOUT = 5.0
POSE_INTERVAL = .04
NORMAL_INTERVAL = 3 * POSE_INTERVAL
MAX_MOVIE_END = 82.1
MOVIE_TIMEOUT = MAX_MOVIE_END + 2 * DELIVERY_TIMEOUT


class Motion(Enum):
    """Position input mode; ground and riding poses are accepted directly."""
    GROUND = auto()
    FREE_JUMP = auto()
    NAVIGATION = auto()
    CUTSCENE = auto()


class MoveError(ValueError):
    """A short reason suitable for diagnostics. Never include a raw packet."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.detail = detail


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


@dataclass(frozen=True, slots=True)
class Playback:
    """CutsceneManager start/clean_up receipt without motion grants."""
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
        if self.flow is not None:
            self.flow.movie_notice(player, self.number, self.callback, start=False)
        player.air.playback = None


@dataclass(frozen=True, slots=True)
class Landing:
    epoch: int
    scene: int
    height: float
    at: float


def _model(tw, body):
    school = tw.rows['school_show'].get(body.school)
    if school and body.body_type in school['bodytype']:
        return school['model_id_2'][school['bodytype'].index(body.body_type)]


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


@dataclass(slots=True)
class _Skill:
    cast: object
    paid: bool = False


@dataclass(slots=True)
class Travel:
    """Minimal per-player travel state; check() only enforces finite bounds."""
    limits: Limits
    updated: float
    remaining: float = 0.0
    sequence: int = 0
    loading_hint_seen: bool = False
    received_at: float | None = None
    landing: Landing | None = None
    tutorial_recovery: object | None = None
    local_moving: bool = False
    _skill: object | None = None

    @classmethod
    def start(cls, limits, now, anchor=None):
        return cls(limits, now, remaining=limits.burst)

    def relocate(self, now, *, source=None, anchor=None, settle=False, await_confirmation=True):
        self.updated = now
        self.remaining = self.limits.burst
        self.sequence += 1
        self.landing = None
        self._skill = None

    def interrupt(self, reason):
        self.sequence += 1
        self.local_moving = False
        self._skill = None

    def check(self, old, xyz, yaw, speed=0, now=None, **kwargs):
        self.limits.destination(xyz, yaw)
        if now is not None:
            self.updated = now
            self.remaining = self.limits.burst
        return xyz

    def local_move(self, player, start, args, now):
        self.local_moving = bool(start)
        self.updated = now

    def reconcile_rate(self, player, now, *, old_rate=None):
        self.updated = now

    def begin_skill(self, tw, player, now, **kwargs):
        cast = getattr(player.combat, 'cast', None)
        self._skill = _Skill(cast) if cast is not None else None

    def end_skill(self, cast, now=None, *, expired=False):
        if self._skill is not None and (cast is None or self._skill.cast is cast):
            self._skill = None

    def unpaid_roll(self, player, now):
        from . import battle_effects
        skill = self._skill
        cast = skill.cast if skill is not None else None
        if (skill is None or skill.paid or player.combat.cast is not cast or cast is None
                or cast.row.get('mode') != 'roll'
                or battle_effects.has(player.combat.effects, 'fb_roll')):
            return None
        body = player.actor.body
        row = player.session.app.world.tw.get('jump_cost', f'{body.school}_roll_1')
        return skill if cast.row.get('id') == row['id'] else None

    def record_landing(self, player, height, now):
        if height > 0 and math.isfinite(height):
            body = player.actor.body
            self.landing = Landing(player.view.epoch, body.spaceno, float(height), now)
