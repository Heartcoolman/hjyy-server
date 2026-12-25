"""AI bot-leader hosting C2S routes for dungeons (TW 63.1.1.79).

Client evidence (hexm/client/service/bot):
- bot_inst_service.start_instance_bot/stop_instance_bot call_server
  `bot_leader_start()` / `bot_leader_stop()` with no arguments.
- imp_bot.bot_leader_enter(state_name: Str) -> bot_inst.inst_statem.change_to.
- imp_bot.bot_leader_operation(state_name: Str, func_name: Str, args: Dict)
  changes state if needed and calls `getattr(state, func_name)(**args)`.
- inst_states/state_navigate.StateNavigate.start_navigate(self, pos, radius, cid)
  calls G.service.main_player.navigate_to(pos, ..., radius); cid=0 skips the
  `bot_leader_client_callback` RPC (we do not register that C2S callback).
- inst_states/state_stop enters/exits GUI_BOT_INST_CHANGE is_on False/True;
  stopping therefore sends bot_leader_enter('stop') as the receipt.

SERVER_DRAFT_POLICY: the server only drives client-side navigation guidance
using the current quest navipoint (2040/2041) or active trap/monster fallback
(2050 has no quest navipoint rows). Outside a flow instance or when offline /
solo, the route degrades to `bot_leader_enter('stop')`; it never locks the
client UI and never sends an unregistered RPC.
"""
from hjyy.services.movement import MoveError, movement_delivery
from .registry import Method

_NETWORK = (ConnectionError, OSError, TimeoutError, MoveError, ValueError)
_STATE_KEY = '_hjyy_bot_leader_active'
_NAV_RADIUS = 2.0


def _world(session):
    app = getattr(session, 'app', None)
    return getattr(app, 'world', None) if app is not None else None


def _active(world, *, create=False):
    active = getattr(world, _STATE_KEY, None)
    if active is None and create:
        active = {}
        setattr(world, _STATE_KEY, active)
    return active if isinstance(active, dict) else {}


def _player_for(session, world):
    if world is None or session is None or getattr(session, 'state', None) != 'IN_GAME':
        return None
    entity = getattr(session, 'entity', None)
    guid = getattr(entity, 'guid', None)
    pid = getattr(entity, 'wire_id', None)
    players = getattr(world, 'players', None) or {}
    player = players.get(guid) if guid is not None else None
    if player is None and pid is not None:
        for candidate in players.values():
            if getattr(getattr(getattr(candidate, 'session', None), 'entity', None),
                       'wire_id', None) == pid:
                player = candidate
                break
    if player is None or getattr(player, 'session', None) is not session:
        return None
    if getattr(session, 'state', None) != 'IN_GAME':
        return None
    return player


def _manager(world):
    return getattr(world, 'dungeons', None) if world is not None else None


async def _reply_locked(session, name, *args):
    """Send an S2C receipt. Caller holds player.lock (or lock is not needed)."""
    conn = getattr(session, 'conn', None)
    if conn is None:
        return False
    try:
        async with movement_delivery(session):
            await session.reply(name, *args)
        return True
    except _NETWORK:
        return False


async def _with_lock(player, func):
    lock = getattr(player, 'lock', None)
    if lock is None:
        return await func()
    if lock.locked():
        return await func()
    async with lock:
        return await func()


async def _send_navigate_locked(session, target, *, enter_state=False, cid=0):
    sent = True
    if enter_state:
        sent = await _reply_locked(session, 'bot_leader_enter', 'navigate') and sent
    pos = [float(target[0]), float(target[1]), float(target[2])]
    sent = await _reply_locked(
        session, 'bot_leader_operation', 'navigate', 'start_navigate',
        {'pos': pos, 'radius': float(_NAV_RADIUS), 'cid': int(cid)}) and sent
    return sent


async def _send_stop_locked(session):
    return await _reply_locked(session, 'bot_leader_enter', 'stop')


async def start(session, name, args):
    world = _world(session)
    player = _player_for(session, world)
    if player is None or world is None:
        # Offline/dead session: safe no-op without raising or sending.
        return
    manager = _manager(world)
    pid = session.entity.wire_id
    active = _active(world, create=True)

    async def run():
        inst = manager.instance_for_player(player) if manager is not None else None
        flow = getattr(inst, 'flow', None) if inst is not None and not getattr(inst, 'destroyed', False) else None
        if flow is None:
            active.pop(pid, None)
            await _send_stop_locked(session)
            return
        target = flow.guidance_target(world, inst, player)
        if target is None:
            active.pop(pid, None)
            await _send_stop_locked(session)
            return
        entry = {
            'space_id': inst.space_id,
            'spaceno': inst.spaceno,
            'last_target': tuple(float(v) for v in target),
            'state': 'navigate',
        }
        active[pid] = entry
        sent = await _send_navigate_locked(session, target, enter_state=True)
        if not sent:
            active.pop(pid, None)

    await _with_lock(player, run)


async def stop(session, name, args):
    world = _world(session)
    entity = getattr(session, 'entity', None)
    pid = getattr(entity, 'wire_id', None)
    player = _player_for(session, world)
    if player is None:
        if world is not None and pid is not None:
            active = getattr(world, _STATE_KEY, None)
            if isinstance(active, dict):
                active.pop(pid, None)
        return
    active = _active(world, create=True)
    active.pop(pid, None)

    async def run():
        await _send_stop_locked(session)

    await _with_lock(player, run)


async def refresh(manager, inst):
    """Push a new navigate target to active bot leaders after flow changes."""
    world = getattr(manager, 'world', None)
    if world is None:
        return
    active = _active(world)
    if not active:
        return
    flow = getattr(inst, 'flow', None)
    space_id = getattr(inst, 'space_id', None)
    for pid, entry in list(active.items()):
        if entry.get('space_id') != space_id:
            continue
        player = manager._online_player(inst, pid) if manager is not None else None
        if player is None or getattr(player.session, 'state', None) != 'IN_GAME':
            continue
        target = None
        if flow is not None and not getattr(inst, 'destroyed', False):
            target = flow.guidance_target(world, inst, player)
        if target is None:
            active.pop(pid, None)

            async def run_stop(p=player, s=player.session):
                await _send_stop_locked(s)

            try:
                await _with_lock(player, run_stop)
            except _NETWORK:
                pass
            continue
        key = tuple(float(v) for v in target)
        if key == entry.get('last_target'):
            continue

        async def run_nav(p=player, s=player.session, old=entry.get('state'), pos=list(key)):
            sent = await _send_navigate_locked(
                s, pos, enter_state=(old != 'navigate'))
            return sent

        try:
            sent = await _with_lock(player, run_nav)
        except _NETWORK:
            sent = False
        if sent:
            entry['last_target'] = key
            entry['state'] = 'navigate'


async def stop_for_instance(world, inst, *, reason='dungeon_exit'):
    active = _active(world)
    space_id = getattr(inst, 'space_id', None)
    manager = _manager(world)
    for pid, entry in list(active.items()):
        if entry.get('space_id') != space_id:
            continue
        active.pop(pid, None)
        player = manager._online_player(inst, pid) if manager is not None else None
        if player is None or getattr(player.session, 'state', None) != 'IN_GAME':
            continue

        async def run_stop(p=player, s=player.session):
            await _send_stop_locked(s)

        try:
            await _with_lock(player, run_stop)
        except _NETWORK:
            pass


async def stop_for_player_locked(world, player):
    """Caller holds player.lock."""
    active = _active(world)
    pid = getattr(getattr(getattr(player, 'session', None), 'entity', None),
                  'wire_id', None)
    if pid is None:
        return
    if active.pop(pid, None) is not None:
        await _send_stop_locked(player.session)


def on_player_offline(world, player):
    active = _active(world)
    pid = getattr(getattr(getattr(player, 'session', None), 'entity', None), 'wire_id', None)
    if pid is not None:
        active.pop(pid, None)


ROUTES = {
    'bot_leader_start': Method(start, (0,), 'catalog'),
    'bot_leader_stop': Method(stop, (0,), 'catalog'),
}
