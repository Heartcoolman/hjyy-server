"""Lightweight player airborne state; never rejects poses or restores ground positions."""
from dataclasses import dataclass, replace
import time
from typing import TYPE_CHECKING, NamedTuple

from .movement import DELIVERY_TIMEOUT, MOVIE_TIMEOUT, Motion, Playback

if TYPE_CHECKING:
    from .chapter import StoryMovie

FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08
MOVIE_START_TIMEOUT = 2 * DELIVERY_TIMEOUT
# Short settlement window after contact for a late explicit Y sample.
PENDING_DROP_WINDOW = 1.0


class GroundPose(NamedTuple):
    position: tuple[float, float, float]
    yaw: float
    spaceno: int
    space_id: bytes | None


def save_position(player):
    """Safe (position, yaw) for periodic/disconnect persistence; never mutates body."""
    body = player.actor.body
    session = getattr(player, 'session', None)
    char = getattr(session, 'char', None) or body
    # Guest scene never overwrites the home scene's saved coordinates.
    if getattr(body, 'spaceno', None) != getattr(char, 'spaceno', None):
        return tuple(char.position), char.yaw
    air = player.air
    snap = getattr(air, 'last_ground_pose', None)
    airborne = air.active or getattr(air, 'nav_airborne', False) or not air.on_land
    if airborne and snap is not None and snap.spaceno == char.spaceno:
        space_id = getattr(player, 'space_id', None)
        if snap.space_id is None or space_id is None or snap.space_id == space_id:
            return tuple(snap.position), snap.yaw
    return tuple(body.position), body.yaw


@dataclass(slots=True)
class Airborne:
    jump_state: int = 0
    on_land: bool = True
    active: bool = False
    deadline: float = 0.0
    glide_until: float = 0.0
    speed_limit: float | None = None
    playback: Playback | None = None
    last_ground_pose: GroundPose | None = None
    nav_airborne: bool = False
    _peak: float | None = None
    _guard_until: float = 0.0
    _pending_movie: tuple | None = None
    _pending_drop_peak: float | None = None
    _pending_drop_base: float | None = None
    _drop_deadline: float = 0.0
    _unlanded_since: float | None = None
    _ended_jump: int = 0

    def mode(self, player, now):
        if self.playback and self.playback.live(player, now):
            return Motion.CUTSCENE
        if self.active:
            return Motion.FREE_JUMP
        return Motion.GROUND

    def arm_pending_movie(self, player, movie, now) -> None:
        if self._pending_movie and self._pending_movie[0] is movie:
            return
        player.story_movie = movie
        self._pending_movie = movie, now + MOVIE_START_TIMEOUT

    def can_start_movie(self, movie, now):
        pending = self._pending_movie
        return (movie.client_id is None and not self.playback and
                (not pending or pending[0] is movie and
                 pending[1] - MOVIE_START_TIMEOUT <= now < pending[1]))

    def expire_pending_movie(self, player, now):
        if self._pending_movie:
            movie, deadline = self._pending_movie
            if player.story_movie is not movie or movie.client_id is not None:
                self._pending_movie = None
            elif now >= deadline:
                self._pending_movie = player.story_movie = None
                return movie
        return None

    def expire_playback(self, player, now):
        movie = self.playback
        if movie and not movie.live(player, now):
            movie.close(player)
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
        body = player.actor.body
        sequence = player.travel.sequence if player.travel else 0
        self.playback = Playback(number, callback, player.view.epoch, now + MOVIE_TIMEOUT, flow,
                                 sequence, body.position, body.body_type)
        self._reset_air()
        player.actor.stop_run(now, landing=True)

    def _reset_air(self):
        self.active = False
        self.jump_state = 0
        self.on_land = True
        self.deadline = 0.0
        self.glide_until = 0.0
        self.speed_limit = None
        self._peak = None
        self.last_ground_pose = None
        self.nav_airborne = False
        self._unlanded_since = None
        self._clear_drop_window()

    def _clear_drop_window(self):
        self._pending_drop_peak = None
        self._pending_drop_base = None
        self._drop_deadline = 0.0

    def _remember_end(self):
        if self.jump_state:
            self._ended_jump = self.jump_state

    def consume_ended_jump(self):
        code, self._ended_jump = self._ended_jump, 0
        return code

    async def _settle_qinggong(self, player, now):
        actor = getattr(player, 'actor', None)
        props = getattr(actor, 'properties', None)
        session = getattr(player, 'session', None)
        app = getattr(session, 'app', None)
        world = getattr(app, 'world', None)
        if (world is not None and props is not None and hasattr(props, 'snapshot_root')
                and (not hasattr(props, 'has_root') or props.has_root('jump') and props.has_root('attr'))
                and getattr(player, 'combat', None) is not None):
            from . import qinggong
            lock = getattr(player, 'lock', None)
            guid = getattr(getattr(player, 'actor', None), 'guid', None)
            live_ok = (lock is not None and lock.locked()
                       and getattr(session, 'state', 'IN_GAME') == 'IN_GAME'
                       and getattr(world, 'players', {}).get(guid, player) is player)
            await qinggong.tick_locked(world, player, now, interrupted=True,
                                       reset_water=False, realtime=live_ok)

    def _finish(self, player, now):
        if not self.active and self.jump_state == 0 and self.on_land:
            return False
        body = player.actor.body
        y = float(body.position[1])
        peak = self._peak if self._peak is not None else y
        base = min(peak, y)
        drop = max(0.0, peak - base)
        self._reset_air()
        self._ended_jump = 0
        # Keep a short window so an explicit Y sample after contact still settles.
        self._pending_drop_peak = peak
        self._pending_drop_base = base
        self._drop_deadline = now + PENDING_DROP_WINDOW
        if player.travel is not None:
            if drop > 0:
                player.travel.record_landing(player, drop, now)
            else:
                player.travel.landing = None
        return True

    def begin(self, player, now, **kwargs):
        body = player.actor.body
        first = not self.active
        if first:
            self._peak = body.position[1]
            # Immutable pre-takeoff ground pose; multi-jumps keep the first snapshot.
            self.last_ground_pose = GroundPose(
                (float(body.position[0]), float(body.position[1]), float(body.position[2])),
                body.yaw, body.spaceno, getattr(player, 'space_id', None))
            self._unlanded_since = None
            if player.travel is not None:
                player.travel.landing = None
        self._clear_drop_window()
        self._ended_jump = 0
        self.active = True
        self.on_land = False
        self.deadline = now + FLIGHT_TIMEOUT
        return first

    def ground_pose(self, player):
        """Independent Character copy from the ground snapshot, never body itself."""
        body = player.actor.body
        snap = self.last_ground_pose
        if snap is not None and (self.active or self.nav_airborne or not self.on_land):
            space_id = getattr(player, 'space_id', None)
            if snap.space_id is None or space_id is None or snap.space_id == space_id:
                return replace(body, position=tuple(snap.position),
                               yaw=snap.yaw, spaceno=snap.spaceno)
        return replace(body, position=tuple(body.position))

    def contact(self, player, flag, now=None, **kwargs):
        if not flag:
            self.on_land = False
            if now is not None:
                self._unlanded_since = now
            return False
        self.nav_airborne = False
        return self.land(player, time.monotonic() if now is None else now)

    def land(self, player, now=None, **kwargs):
        self.nav_airborne = False
        return self._finish(player, time.monotonic() if now is None else now)

    def cancel(self, player, now, *, relocating=False, **kwargs):
        interrupted = self.active or bool(self.jump_state) or not self.on_land
        self._remember_end()
        self._reset_air()
        if player.travel is not None and not relocating:
            player.travel.interrupt('air_cancel')
        return interrupted

    async def recover(self, player, now, reason):
        was_active = self.active or bool(self.jump_state) or not self.on_land
        self._remember_end()
        self._reset_air()
        if player.travel is not None:
            player.travel.interrupt(reason)
        activity = getattr(getattr(player, 'actor', None), 'activity', None)
        if activity is not None:
            activity.finish(cancelled=True)
        if was_active:
            await self._settle_qinggong(player, now)
        return was_active

    def confirm_drop(self):
        return False

    def observe(self, player, now):
        if self.active:
            y = player.actor.body.position[1]
            if self._peak is None or y > self._peak:
                self._peak = y
            return False
        if self._drop_deadline:
            if now > self._drop_deadline or (getattr(player, 'combat', None)
                                             and getattr(player.combat, 'cast', None) is not None):
                self._clear_drop_window()
            else:
                y = float(player.actor.body.position[1])
                peak = max(self._pending_drop_peak if self._pending_drop_peak is not None else y, y)
                base = min(self._pending_drop_base if self._pending_drop_base is not None else y, y)
                drop = max(0.0, peak - base)
                self._clear_drop_window()
                if player.travel is not None:
                    if drop > 0:
                        player.travel.record_landing(player, drop, now)
                    else:
                        player.travel.landing = None
        return False

    async def tick(self, player, now):
        self.expire_playback(player, now)
        self.expire_pending_movie(player, now)
        if self._drop_deadline and now > self._drop_deadline:
            self._clear_drop_window()
        if self.active and now >= self.deadline and now >= self.glide_until:
            # Pure airborne state timeout: never alter XYZ or send correction.
            self._remember_end()
            self._reset_air()
            activity = getattr(getattr(player, 'actor', None), 'activity', None)
            if activity is not None:
                activity.finish(cancelled=True)
            await self._settle_qinggong(player, now)
            return True
        if (not self.active and not self.on_land and self.jump_state == 0
                and self._unlanded_since is not None
                and now - self._unlanded_since >= FLIGHT_TIMEOUT):
            self.on_land = True
            self._unlanded_since = None
            self.nav_airborne = False
            await self._settle_qinggong(player, now)
            return True
        return False
