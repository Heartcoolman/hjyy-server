"""Validate TW movement notices and preserve the older simulator experiment."""
from collections import deque
import math
import time


JUMP = 'rpc_jump_state_change'
GROUND = 'jump_change_land_state'
ROLL_COST = 'rpc_server_jump_cost_by_roll'
NOTICES = frozenset((JUMP, GROUND, ROLL_COST))

# Single standing jump, verified in two independent local captures.
TAKEOFF, FALL, LAND, IDLE = 305, 1073, 2081, 0
LOCAL_ACTION_EVENT = 900002
ROLL_DURATION = 0.5  # A simulator timing fixture, not a client constant.


class Activity:
    """One contiguous event sequence per body. A late viewer sees only current state."""
    def __init__(self):
        self.seq = 0
        self.kind = None
        self.deadline = None
        self._recent = deque(maxlen=16)

    def _emit(self, phase):
        self.seq += 1
        self._recent.append(dict(action=self.kind, phase=phase, seq=self.seq))

    def start(self, kind, now):
        if self.kind is not None or kind not in ('jump', 'roll'):
            raise ValueError('invalid_action_start')
        self.kind = kind
        self.deadline = now + ROLL_DURATION if kind == 'roll' else None
        self._emit('start')

    def falling(self):
        if self.kind == 'jump' and self._recent[-1]['phase'] == 'start':
            self._emit('fall')

    def finish(self, *, cancelled=False):
        if self.kind is not None:
            self._emit('cancel' if cancelled else 'end')
            self.kind = self.deadline = None

    def tick(self, now):
        if self.deadline is not None and now >= self.deadline:
            self.finish()

    def since(self, cursor):
        if cursor == self.seq:
            return ()
        if cursor is None:
            return (self._recent[-1],) if self.kind else ()
        if self._recent and cursor < self._recent[0]['seq'] - 1:
            # Resynchronise a paused viewer without replaying expired actions.
            return (dict(action=self.kind or 'idle', phase='snapshot', seq=self.seq),)
        return tuple(item for item in self._recent if item['seq'] > cursor)


async def simulate(world, player, operation):
    """Developer console only. No relay of arbitrary player actions."""
    async with player.lock:
        if (not player.session.is_simulator or not player.travel or player.pending
                or player.session.state != 'IN_GAME'
                or world.players.get(player.actor.guid) is not player):
            raise ValueError('action_unavailable')
        now = time.monotonic()
        activity = player.actor.activity
        if operation == 'roll' and not player.air.active:
            activity.start('roll', now)
        elif operation == 'cancel' and activity.kind is not None:
            if not await player.air.recover(player, now, 'local_cancel'):
                activity.finish(cancelled=True)
        else:
            raise ValueError('invalid_action')
        return dict(command=operation, seq=activity.seq)


def settled(player):
    player.actor.activity.finish()
    body = player.actor.body
    player.session.log('protocol', event='jump_settled', scene=body.spaceno,
                       position=body.position, yaw=body.yaw, epoch=player.view.epoch)


def parse_notice(name, args):
    if name == ROLL_COST:
        return {}
    state = args[0]
    if type(state) is not int or not -1 <= state <= 65535:
        raise ValueError('action_state')
    fields = dict(code=state)
    if name == JUMP:
        _, landing, height = args
        if (type(landing) is not list or len(landing) not in (0, 3)
                or any(type(v) not in (int, float) or not math.isfinite(v)
                       for v in (*landing, height))):
            raise ValueError('action_position')
        fields['components'] = len(landing)
    return fields


async def notice(session, name, args):
    received_at = getattr(session, 'frame_received_at', None)
    if received_at is None:
        received_at = time.monotonic()
    world = session.app.world
    if not world or not session.app.config.travel_checks:
        return
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return
    try:
        fields = parse_notice(name, args)
    except ValueError as exc:
        session.log('protocol', event='action_rejected', reason=str(exc), rpc_name=name)
        return
    async with player.lock:
        if (player.pending or session.state != 'IN_GAME'
                or world.players.get(session.entity.guid) is not player):
            return
        session.log('protocol', event='action_notice', rpc_name=name,
                    scene=player.actor.body.spaceno, epoch=player.view.epoch, **fields)
        if session.app.config.catalog_items:
            from .qinggong import handle_locked
            return await handle_locked(world, player, name, args, received_at=received_at)
        if name == ROLL_COST:
            session.app.gaps.record('action', name, 'cost_not_applied', session=session)
        if name == GROUND and fields['code'] in (0, 1):
            if player.air.contact(player, bool(fields['code']), received_at):
                settled(player)
        if name != JUMP:
            return
        now = received_at
        activity = player.actor.activity
        if fields['code'] == TAKEOFF and player.air.begin(player, now):
            activity.finish(cancelled=True)
            activity.start('jump', now)
        elif fields['code'] == FALL:
            activity.falling()
        elif fields['code'] == LAND and player.air.land(player, now):
            settled(player)
        elif fields['code'] not in (TAKEOFF, FALL, LAND, IDLE):
            session.app.counters['unmapped_jump_states'] += 1
            session.app.gaps.record('action', name, 'unmapped_state', session=session)
