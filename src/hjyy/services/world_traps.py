"""Scene trap geometry, instance interactive traps and start-loaded spawn points.

Client evidence (TW 63.1.1.79 bytecode):
- hexm/common/consts/trap_consts.py defines the values of a row's `type`.
- hexm/client/entity/trap/trap.py scales a trap to (radius, height, radius). No
  client trap code was found reading length/width, and no row of the 21 locked
  trap tables has them, so rectangles are not implemented.
- hexm/client/manager/entity_distance_detection/local_trap_manager.py handles
  type 5 (LOCAL) by itself; the server does not prompt for those.
- imp_instance.py:125/133 receive rpc_trigger_interactive_trap and
  rpc_leave_interactive_trap (trap_id, serial_no). simple_interact_ui.py:17 reads
  jiaohu_wenzi, pre_click_icon and pro_click_icon from the row, and :91 sends
  rpc_instance_press_interactive_trap(trap_id) before closing itself.

Server-only draft. Inclusive boundaries and |dy| <= height follow
chapter._inside and are pending Android. No server event arms a trap yet.
step_traps_locked drives prompts from a confirmed position, but the movement
owner does not call it yet. Nothing here grants a reward.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
import math
from uuid import uuid4

from .scene_catalog import SceneCatalog
from .tables import TableError, positive, position

LOG = logging.getLogger(__name__)

NORMAL, TRIGGER, NOTIFY, EVENT, MOVABLE, LOCAL, TELEPORT_TO_POINT = range(7)
_UI_FIELDS = ('jiaohu_wenzi', 'pre_click_icon', 'pro_click_icon')
_TEMPLATE_FIELDS = ('monsters_No', 'monsters', 'monsters_show')


def _rows(tw, scene, kind):
    """A scene without the table has no rows. A damaged table still raises."""
    if f'spaces.s{scene}.{kind}' not in tw.rows:
        return ()
    return getattr(SceneCatalog(tw), kind + 's')(scene)


def _size(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def inside(row, xyz):
    """XZ radius and Y height around the row position. Malformed input is outside."""
    if not position(xyz) or not isinstance(row, Mapping):
        return False
    center, radius, height = row.get('position'), row.get('radius'), row.get('height')
    if not (position(center) and _size(radius) and _size(height)):
        return False
    return (abs(xyz[1] - center[1]) <= height
            and math.hypot(xyz[0] - center[0], xyz[2] - center[2]) <= radius)


@dataclass(frozen=True, slots=True)
class TrapChange:
    inside: frozenset
    entered: frozenset
    left: frozenset


def evaluate_traps(tw, spaceno, xyz, active_traps=(), armed=()):
    """Trap serials containing xyz, and the difference from active_traps.

    A row exported with is_loaded == 0 counts only when listed in armed. Rows
    without the flag are kept. This is geometry only and fires no event.
    """
    now = frozenset(
        row['serial_id'] for row in _rows(tw, spaceno, 'trap')
        if (row.get('is_loaded') != 0 or row['serial_id'] in armed) and inside(row, xyz))
    before = frozenset(active_traps)
    return TrapChange(now, now - before, before - now)


def teleport_target(tw, spaceno, serial):
    """(scene, xyz) for a TELEPORT_TO_POINT row, else None.

    The row has chuansong_zuobiao and no target scene field. Reading it as a
    point of the same scene is an inference pending Android.
    """
    catalog = SceneCatalog(tw)
    try:
        catalog.entrance(spaceno)
        rows = _rows(tw, spaceno, 'trap')
    except TableError:
        return None
    for row in rows:
        if positive(serial) and row['serial_id'] == serial:
            target = row.get('chuansong_zuobiao')
            if row.get('type') != TELEPORT_TO_POINT or not position(target):
                return None
            return spaceno, tuple(float(v) for v in target)
    return None


def interactive_row(tw, spaceno, serial):
    """A TRIGGER row that the client's simple_interact_ui can show, else None."""
    if not positive(serial):
        return None
    row = tw.rows.get(f'spaces.s{spaceno}.trap', {}).get(serial)
    if (not row or row.get('type') != TRIGGER or row.get('serial_id') != serial
            or not all(type(row.get(k)) is str and row[k] for k in _UI_FIELDS)):
        return None
    return row


@dataclass(slots=True)
class TrapMemory:
    """Per-connection state. A scope is (scene, dungeon space or view epoch)."""
    prompts: dict = field(default_factory=dict)    # trap_id -> (scope, serial)
    triggered: set = field(default_factory=set)    # {(scope, serial)}
    scope: tuple | None = None                     # where `active` was seen
    active: frozenset = frozenset()                # serials the player stands in


def memory_for(session):
    memory = getattr(session, 'trap_memory', None)
    if memory is None:
        memory = session.trap_memory = TrapMemory()
    return memory


def _scope(world, player):
    dungeons = getattr(world, 'dungeons', None)
    instance = dungeons.instance_for_player(player) if dungeons else None
    spaceno = player.actor.body.spaceno
    return spaceno, instance.space_id if instance else player.view.epoch


def _ready(player):
    return (player.session.state == 'IN_GAME' and not player.pending
            and not player.combat.dead)


async def enter_interactive(world, player, serial):
    """Prompt one trap that the caller knows is armed. Caller holds player.lock.

    Returns the new trap_id, or None if the player is not standing in the trap,
    already has its prompt, or has already pressed it in this scope.
    """
    if not _ready(player):
        return None
    scope = _scope(world, player)
    row = interactive_row(world.tw, scope[0], serial)
    if row is None or not inside(row, player.actor.body.position):
        return None
    memory = memory_for(player.session)
    key = scope, serial
    if key in memory.triggered or key in memory.prompts.values():
        return None
    trap_id = uuid4().hex
    memory.prompts[trap_id] = key
    await player.session.reply('rpc_trigger_interactive_trap', trap_id, str(serial))
    return trap_id


async def leave_interactive(world, player, serial):
    """Withdraw this player's open prompt for serial. Caller holds player.lock."""
    memory = memory_for(player.session)
    scope = _scope(world, player)
    for trap_id, (prompt_scope, number) in list(memory.prompts.items()):
        if prompt_scope == scope and number == serial:
            del memory.prompts[trap_id]
            await player.session.reply('rpc_leave_interactive_trap', trap_id, str(serial))
            return True
    return False


async def press_interactive(world, player, trap_id):
    """Check rpc_instance_press_interactive_trap. Caller holds player.lock.

    Only a trap_id issued to this connection is known. Any press consumes it,
    matching the client UI closing itself. Returns the accepted serial or None.
    """
    if type(trap_id) is bytes:  # C2S Str values arrive as raw bytes
        trap_id = trap_id.decode('utf-8', 'replace')
    memory = memory_for(player.session)
    key = memory.prompts.pop(trap_id, None) if type(trap_id) is str else None
    if key is None:
        LOG.debug('Ignored interactive trap press without an open prompt')
        return None
    scope, serial = key
    if not _ready(player) or scope != _scope(world, player):
        LOG.debug('Ignored interactive trap %s press: player or scene changed', serial)
        return None
    row = interactive_row(world.tw, scope[0], serial)
    if row is None or not inside(row, player.actor.body.position):
        LOG.debug('Ignored interactive trap %s press: out of range', serial)
        return None
    memory.triggered.add(key)
    await player.session.reply('rpc_leave_interactive_trap', trap_id, str(serial))
    return serial


async def step_traps_locked(world, player, *, armed=()):
    """Fire the traps entered and left since the last confirmed position.

    Caller holds player.lock. TRIGGER rows that interactive_row accepts are
    prompted and withdrawn on the way out. TELEPORT_TO_POINT rows are not
    applied here: their (scene, xyz) targets are returned, once per entry, for
    the movement owner. A new scene, dungeon or view starts with nothing active.
    """
    if not _ready(player):
        return ()
    scope = _scope(world, player)
    memory = memory_for(player.session)
    if memory.scope != scope:
        memory.scope, memory.active = scope, frozenset()
        # The client dropped these panels with the old world.
        memory.prompts = {key: value for key, value in memory.prompts.items()
                          if value[0] == scope}
    change = evaluate_traps(world.tw, scope[0], player.actor.body.position,
                            active_traps=memory.active, armed=armed)
    memory.active = change.inside
    for serial in sorted(change.left):
        if await leave_interactive(world, player, serial):
            LOG.debug('Withdrew interactive trap %s: player left', serial)
    targets = []
    for serial in sorted(change.entered):
        if interactive_row(world.tw, scope[0], serial) is not None:
            await enter_interactive(world, player, serial)
        elif (target := teleport_target(world.tw, scope[0], serial)) is not None:
            targets.append(target)
    return tuple(targets)


def _templates(row):
    for name in _TEMPLATE_FIELDS:
        value = row.get(name)
        if type(value) is tuple and value and all(map(positive, value)):
            return value
    return ()


def load_world_reservations(tw, scene):
    """Start-loaded refresh points with a template list. Data only, nothing spawns.

    Rows with weather_id wait for weather and are skipped.
    """
    return tuple(row for row in _rows(tw, scene, 'reservation')
                 if row.get('is_loaded') == 1 and 'weather_id' not in row and _templates(row))


def load_world_monsters(tw, scene):
    """Start-loaded static monsters. The tables give no basis for exp, coins or drops."""
    return tuple(row for row in _rows(tw, scene, 'monster')
                 if row.get('is_loaded') == 1 and positive(row.get('monster_no')))
