"""Lightweight player airborne state; never rejects poses or restores ground positions."""
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .movement import DELIVERY_TIMEOUT, MOVIE_TIMEOUT, Motion, Playback

if TYPE_CHECKING:
    from .chapter import StoryMovie

FLIGHT_TIMEOUT = 4.0
RECOVERY_GRACE = 1.0
STABLE_HEIGHT = 0.08
MOVIE_START_TIMEOUT = 2 * DELIVERY_TIMEOUT


@dataclass(slots=True)
class Airborne:
    jump_state: int = 0
    on_land: bool = True
    active: bool = False
    deadline: float = 0.0
    glide_until: float = 0.0
    speed_limit: float | None = None
    playback: Playback | None = None
    _peak: float | None = None
    _guard_until: float = 0.0
    _pending_movie: tuple | None = None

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

    def _finish(self, player, now):
        body = player.actor.body
        drop = max(0.0, self._peak - body.position[1]) if self._peak is not None else 0.0
        changed = self.active or self.jump_state != 0 or not self.on_land
        self._reset_air()
        if drop > 0 and player.travel is not None:
            player.travel.record_landing(player, drop, now)
        return changed

    def begin(self, player, now, **kwargs):
        body = player.actor.body
        if not self.active:
            self._peak = body.position[1]
        self.active = True
        self.on_land = False
        self.deadline = now + FLIGHT_TIMEOUT

    def ground_pose(self, player):
        return player.actor.body

    def contact(self, player, flag, now):
        self.on_land = bool(flag)
        if flag:
            return self._finish(player, now)
        return False

    def land(self, player, now, **kwargs):
        return self._finish(player, now)

    def cancel(self, player, now, *, relocating=False, **kwargs):
        was_active = self.active
        self._reset_air()
        if player.travel is not None:
            player.travel.interrupt('air_cancel')
        return was_active

    async def recover(self, player, now, reason):
        was_active = self.active or bool(self.jump_state)
        self._reset_air()
        return was_active

    def confirm_drop(self):
        return False

    def observe(self, player, now):
        if self.active:
            y = player.actor.body.position[1]
            if self._peak is None or y > self._peak:
                self._peak = y
        return False

    async def tick(self, player, now):
        self.expire_playback(player, now)
        self.expire_pending_movie(player, now)
        return False
