"""AI bot-leader hosting C2S routes for dungeons (TW 63.1.1.79).

Client evidence (hexm/client/service/bot):
- bot_inst_service.start_instance_bot/stop_instance_bot call_server
  `bot_leader_start()` / `bot_leader_stop()` with no arguments.
- imp_bot.bot_leader_enter(state_name: Str) -> bot_inst.inst_statem.change_to.
- imp_bot.bot_leader_operation(state_name: Str, func_name: Str, args: Dict)
  changes state if needed and calls `getattr(state, func_name)(**args)`.
- inst_states/state_navigate:37–102 and state_kill_monster:28–118 use a
  zero cid for actions without a callback. Position and combat progress
  remain server observations, including during delayed transitions.
- inst_states/state_stop:9–18 switches the bot indicator off.
"""
from hjyy.services import dungeon_guidance
from hjyy.services.movement import MoveError, movement_delivery
from hjyy.sync.schema import View
from .registry import Method

_NETWORK = (ConnectionError, OSError, TimeoutError, MoveError, ValueError)
_STATE_KEY = '_hjyy_bot_leader_active'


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
    async with lock:
        return await func()


async def _send_stop_locked(session):
    return await _reply_locked(session, 'bot_leader_enter', 'stop')


_COMBAT = {'kill_monsters', 'yesu_kill_monsters'}


def _is_satisfied(world, player):
    """BotInstService:35–42,49–68 checks the actual scene and the current leader.

    Members who are not following use the local quest arrow. Followers
    resume via bot_fellow_leave_from_pause, without a leader subscription.
    """
    team = world.teams.by_member.get(player.session.entity.wire_id)
    if team and team.leader != player.session.entity.wire_id:
        return False
    scene = world.tw.rows['scene_info'].get(player.actor.body.spaceno)
    if scene is None:
        return False
    mode = scene.get('guaji_mode', 1)
    if mode == 2:
        level = player.actor.properties.snapshot_root('base', View.OWNER)['level']
        return level >= scene.get('guaji_kaiqi_level', 0)
    return mode in (1, 3)


async def _stop_combat_locked(session, state):
    if state in _COMBAT:
        await _reply_locked(session, 'bot_leader_operation', state, 'stop_kill_monsters', {'cid': 0})


async def update_locked(world, inst, player, entry, *, restart=False):
    """Issue one transition under the viewer lock. Do not replay pending UI clicks."""
    session = player.session
    if (inst.destroyed or not inst.flow or inst.flow.ended or inst.flow.ready_for_clear()
            or world.dungeons.instance_for_player(player) is not inst
            or not _is_satisfied(world, player)):
        await stop_for_player_locked(world, player)
        return
    if player.pending or player.combat.dead or inst.wipe_in_progress:
        entry.pop('order', None)
        return
    old = entry.get('state')
    if old == 'pause':
        pause = getattr(world.dungeons, 'pauses', {}).get(session.entity.wire_id)
        if not restart and pause and pause[0] is inst and pause[4] is entry:
            return
        entry.pop('order', None)
    cmd = dungeon_guidance.order(world, inst, player)
    scene = player.actor.body.spaceno
    if cmd is None:
        # E.g. the stage is waiting for its cutscene or another player's
        # room. Keep the subscription for the first actionable successor.
        if old in _COMBAT:
            await _stop_combat_locked(session, old)
        if old != 'navigate' or restart:
            await _reply_locked(session, 'bot_leader_enter', 'navigate')
        entry.update(state='navigate', order=None, last_target=None)
        return
    key = (player.view.epoch, inst.flow.quest, cmd.key)
    if entry.get('order') == key and (not restart or cmd.method == 'try_trigger_trap'):
        return
    if old != cmd.state:
        await _stop_combat_locked(session, old)
    sent = True
    if old != cmd.state or restart:
        sent = await _reply_locked(session, 'bot_leader_enter', cmd.state)
    if sent and await _reply_locked(session, 'bot_leader_operation', cmd.state, cmd.method, cmd.args):
        entry.update(state=cmd.state, order=key, last_target=cmd.position, spaceno=scene)
    else:
        on_player_offline(world, player)


async def start(session, name, args):
    world = _world(session)
    player = _player_for(session, world)
    if player is None:
        return

    async def run():
        if _player_for(session, world) is not player:
            return
        manager = _manager(world)
        pid = session.entity.wire_id
        inst = manager.instance_for_player(player) if manager is not None else None
        active = _active(world, create=True)
        if not inst or not inst.flow or inst.destroyed or not _is_satisfied(world, player):
            if pid in active:
                await stop_for_player_locked(world, player)
            else:
                await _send_stop_locked(session)
            return
        if player.pending or player.combat.dead:
            return
        entry = active.get(pid)
        if not entry or entry['space_id'] != inst.space_id:
            entry = active[pid] = {'space_id': inst.space_id, 'spaceno': inst.spaceno, 'state': None}
        getattr(manager, 'pauses', {}).pop(pid, None)
        await update_locked(world, inst, player, entry, restart=True)

    await _with_lock(player, run)


async def stop(session, name, args):
    world = _world(session)
    player = _player_for(session, world)
    if player is None:
        return

    async def run():
        if _player_for(session, world) is not player:
            return
        if session.entity.wire_id in _active(world):
            await stop_for_player_locked(world, player)
        else:
            await _send_stop_locked(session)

    await _with_lock(player, run)


async def refresh(manager, inst):
    """Re-evaluate arrivals as well as quest changes, once per active character."""
    world = manager.world
    active = _active(world)
    for pid, entry in list(active.items()):
        if entry.get('space_id') != inst.space_id:
            continue
        player = manager._online_player(inst, pid)
        if player is None or player.session.state != 'IN_GAME':
            continue

        async def run():
            if active.get(pid) is entry and manager._online_player(inst, pid) is player:
                await update_locked(world, inst, player, entry)

        try:
            await _with_lock(player, run)
        except _NETWORK:
            on_player_offline(world, player)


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
    entry = active.pop(pid, None)
    if entry is not None:
        getattr(_manager(world), 'pauses', {}).pop(pid, None)
        await _stop_combat_locked(player.session, entry.get('state'))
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
