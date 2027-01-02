"""Player movement pose acceptance, cutscene state and delivery serialization."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum, auto
import math
import time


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
    _last_pose: tuple | None = None
    transfer_source: tuple | None = None
    relocation_source: tuple | None = None
    relocation_anchor: tuple | None = None
    relocation_sent_at: float = 0.0
    relocation_until: float = 0.0

    @classmethod
    def start(cls, limits, now, anchor=None):
        travel = cls(limits, now, remaining=limits.burst)
        travel._last_pose = tuple(anchor) if anchor is not None else None
        return travel

    def _clear_relocation_window(self):
        self.relocation_source = None
        self.relocation_anchor = None
        self.relocation_sent_at = 0.0
        self.relocation_until = 0.0

    def relocate(self, now, *, source=None, anchor=None, settle=False,
                 await_confirmation=True, sent_at=None):
        """Record an active same-map teleport and its short handoff window.

        await_confirmation=False (passenger follow) keeps original move semantics.
        """
        self._last_pose = tuple(anchor) if anchor is not None else (
            tuple(source) if source is not None else self._last_pose)
        self.interrupt('relocation')
        self.updated = now
        self.remaining = self.limits.burst
        self.landing = None
        self.tutorial_recovery = None
        self._skill = None
        self._clear_relocation_window()
        if await_confirmation:
            self.relocation_sent_at = now if sent_at is None else sent_at
            if source is not None and anchor is not None and math.dist(source, anchor) > 0.05:
                self.relocation_source = tuple(source)
                self.relocation_anchor = tuple(anchor)
                self.relocation_until = self.relocation_sent_at + DELIVERY_TIMEOUT

    def stale_relocation(self, player, xyz, now):
        """True for a late source-coordinate echo inside the same-map handoff window."""
        if self.relocation_source is None or self.relocation_anchor is None \
                or not self.relocation_sent_at:
            return False
        if (now > self.relocation_until or getattr(player, 'pending', False)
                or math.dist(player.actor.body.position, self.relocation_anchor) > ARRIVAL_RADIUS):
            self._clear_relocation_window()
            return False
        anchor, source = self.relocation_anchor, self.relocation_source
        dist_anchor = math.dist(xyz, anchor)
        dist_source = math.dist(xyz, source)
        radius = min(2.0, max(ARRIVAL_RADIUS, math.dist(anchor, source) / 4))
        # Stale echo close to source (and closer to source than to anchor).
        if dist_source <= radius and dist_source < dist_anchor:
            return True
        # Explicit arrival at anchor only when nearer to anchor than to source.
        if dist_anchor <= ARRIVAL_RADIUS * 2 and dist_anchor < dist_source:
            self._clear_relocation_window()
            return False
        # Any non-source fresh coordinate releases the handoff immediately.
        self._clear_relocation_window()
        return False

    def interrupt(self, reason):
        self.sequence += 1
        self.local_moving = False
        self._skill = None

    def check(self, old, xyz, yaw, speed=0, now=None, **kwargs):
        self.limits.destination(xyz, yaw)
        self._last_pose = tuple(xyz)
        if now is not None:
            self.updated = now
            self.remaining = self.limits.burst
        return xyz

    def local_move(self, player, start, args, now):
        self.local_moving = bool(start)
        if not start and getattr(player, 'air', None) is not None:
            player.air.nav_airborne = False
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
