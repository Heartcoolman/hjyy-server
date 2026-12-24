"""Guild meditation 帮派打坐 (play_index[588]). server-only draft.

Evidence (63.1.1.79):
* play_index[588]: require_open_time (19, 15) every day, require_duration
  0.16667 h (10 minutes), open_level 10.
* guild_sit_config[588]: map_id 10001, special_seat_manager (1..5), day_use_times
  1, practice_gap 30, reward_gap_time 30. scene_info[10001] is 帮派驻地 with
  space_no 10001.
* guild_sit_position: 300 seats keyed 1..300, 24 of them with manager_seat 1.
* guild_practice_handler: get_pos() -> get_pos_back(pos, e_c); the client walks
  to guild_sit_position[pos] and calls on() when guild_sit.sit[0] is set;
  on_back(pos, e_c) plays the pose only when sit[1] is truthy, so the property
  is flushed first. off() has no reply. end_notify() ends the pose.
  guild_practice_active_open treats both ends of the window as open.
* get_pos also follows the opening cutscene, so the interaction radius is not
  required.

Inferences: titles in special_seat_manager take manager seats first and nobody
else gets one; the lowest free seat is assigned; text_msg 162422 (seat taken),
162423 (dead), 162424 (already sitting) and 162425 (bad position) are matched by
their wording.

Gaps: reward timing and amounts (receive_reward is never sent), day_use_times,
dunwu and pass-ball games. guild_sit stays owner-only until tw_permissions makes
it observer visible. Main control must call expire() periodically, and the guild
space itself has to be enterable.
"""
import time
from datetime import datetime
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

from hjyy.services import guild as core
from hjyy.services.movement import movement_delivery
from hjyy.storage import guild as store
from hjyy.sync import guild as sync
from hjyy.sync.schema import View

SIT_INDEX = 588
TW = ZoneInfo('Asia/Taipei')

PLAY_NOT_OPEN = 109097
SEAT_TAKEN = 162422
DEAD = 162423
ALREADY_SITTING = 162424
BAD_POSITION = 162425


class Hall:
    """Per-world runtime state. guild_sit itself is not persisted."""

    def __init__(self):
        self.clock = time.time
        self.seats = {}  # raw pid -> (window start, gid)


_HALLS = WeakKeyDictionary()


def hall(world):
    state = _HALLS.get(world)
    if state is None:
        state = _HALLS[world] = Hall()
    return state


def window(tw, now):
    """(start, end) of the activity running at ``now``, else None."""
    play = tw.get('play_index', SIT_INDEX)
    day = datetime.fromtimestamp(now, TW)
    if day.isoweekday() not in play['require_open_date']:
        return None
    hour, minute = play['require_open_time'][day.isoweekday() - 1]
    start = int(day.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp())
    end = start + round(play['require_duration'] * 3600)
    return (start, end) if start <= now <= end else None


def free_seat(tw, title, taken):
    """Lowest free seat this title may use, or None when all are taken."""
    special = title in tw.get('guild_sit_config', SIT_INDEX)['special_seat_manager']
    manager, ordinary = [], []
    for number, row in sorted(tw.rows['guild_sit_position'].items()):
        (manager if row.get('manager_seat') else ordinary).append(number)
    for number in manager + ordinary if special else ordinary:
        if number not in taken:
            return number
    return None


def sit_of(player):
    document = player.actor.properties
    if not document.has_root(sync.ROOT):
        return []
    root = document.snapshot_root(sync.ROOT, View.OWNER)
    return root.get('guild_sit', {}).get('sit', [])


def dead(player):
    document = player.actor.properties
    return document.has_root('attr') and document.snapshot_root('attr', View.OWNER).get('HP') == 0


async def _place(world, player, sit):
    """Write guild_sit under the caller's player lock."""
    def mutate(state):
        state[sync.ROOT]['guild_sit'] = {'sit': list(sit)}

    await core.sync_locked(world, player, mutate=mutate, values={})


async def _answer(world, player, method, pos, code):
    async with player.lock:
        if not core.present(world, player):
            return
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            await player.session.reply(method, pos, code)


async def _gate(world, player, session, name):
    """Shared checks. Returns (code, window, (gid, title))."""
    if not core.ready(player):
        core.gap(session, name, 'schema_not_integrated')
        return core.PARA, None, None
    member = await world.app.db.chat(store.membership, session.char.id)
    current = window(world.tw, hall(world).clock())
    if current is None:
        return PLAY_NOT_OPEN, None, None
    if member is None:
        return core.NO_GUILD_DATA, None, None
    if core.base_of(player)['level'] < world.tw.get('play_index', SIT_INDEX)['open_level']:
        return PLAY_NOT_OPEN, None, None
    if (player.actor.body.spaceno != world.tw.get('guild_sit_config', SIT_INDEX)['map_id']
            or getattr(player, 'space_id', member[0]) != member[0]):
        return BAD_POSITION, None, None
    if dead(player):
        return DEAD, None, None
    return core.OK, current, (member[0], member[1])


def _held(world, player, start, gid):
    """This character's seat in this guild and window, or []."""
    if hall(world).seats.get(player.session.char.id) != (start, gid):
        return []
    return sit_of(player)


async def get_pos(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    method, seat = name + '_back', 0
    async with core.guild_lock(world):
        async with player.lock:
            if core.actor(session)[1] is not player:
                return
            code, current, member = await _gate(world, player, session, name)
            if code == core.OK:
                (start, _), (gid, title) = current, member
                held = _held(world, player, start, gid)
                if held and held[1]:
                    code = ALREADY_SITTING
                elif held:
                    seat = held[0]
                else:
                    members = await world.app.db.chat(store.member_ids, gid)
                    players = core.online(world)
                    taken = {other[0] for pid in members if pid in players
                             and (other := _held(world, players[pid], start, gid))}
                    number = free_seat(world.tw, title, taken)
                    if number is None:
                        code = SEAT_TAKEN
                    elif window(world.tw, hall(world).clock()) != current:
                        code = PLAY_NOT_OPEN
                    else:
                        seat = number
                        await _place(world, player, (seat, 0))
                        hall(world).seats[session.char.id] = (start, gid)
        await _answer(world, player, method, seat, code)


async def on(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    method, seat = name + '_back', 0
    async with core.guild_lock(world):
        async with player.lock:
            if core.actor(session)[1] is not player:
                return
            code, current, member = await _gate(world, player, session, name)
            if code == core.OK:
                held = _held(world, player, current[0], member[0])
                if not held:
                    code = BAD_POSITION
                elif held[1]:
                    code = ALREADY_SITTING
                else:
                    seat = held[0]
                    await _place(world, player, (seat, 1))
        await _answer(world, player, method, seat, code)


async def off(session, name, args):
    world, player = core.actor(session)
    if player is None:
        return
    async with core.guild_lock(world):
        if not core.ready(player):
            core.gap(session, name, 'schema_not_integrated')
            return
        async with player.lock:
            if not core.present(world, player):
                return
            hall(world).seats.pop(session.char.id, None)
            if sit_of(player):
                await _place(world, player, ())
                async with movement_delivery(player.session):
                    await world.flush_owner(player)


async def expire(world):
    """Main control's periodic hook: end seats whose window has closed."""
    state = hall(world)
    if not state.seats:
        return
    async with core.guild_lock(world):
        current = window(world.tw, state.clock())
        players = core.online(world)
        scene = world.tw.get('guild_sit_config', SIT_INDEX)['map_id']
        for pid, (start, _) in list(state.seats.items()):
            player = players.get(pid)
            if player is None:
                state.seats.pop(pid, None)
                continue
            async with player.lock:
                sit = sit_of(player)
                if not core.present(world, player) or not sit:
                    state.seats.pop(pid, None)
                    continue
                if (current and current[0] == start and player.actor.body.spaceno == scene
                        and not player.pending and not dead(player)):
                    continue
                await _place(world, player, ())
                state.seats.pop(pid, None)
                async with movement_delivery(player.session):
                    await world.flush_owner(player)
                    if sit[1]:
                        await player.session.reply('rpc_guild_sit_end_notify')
