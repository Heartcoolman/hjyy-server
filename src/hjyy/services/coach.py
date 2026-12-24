"""Open-world coach travel through apply_enter_space (TW 63.1.1.79). server-only draft.

Client evidence:
- state_navigating.py:1996 _navigate_change_space_by_transport walks to the nearest
  row of spaces.s{current}.transportation_npc, then main_player.py:972
  enter_space_and_navigate calls apply_enter_space(next_spaceno, spaceid,
  cntl_info). cntl_info['position'] is the destination coach row's position moved
  by its radius along its orientation; there is no spaceid on this path.
- imp_space.py:142 rpc_enter_space_back(spaceno, e_c, extra) reports a failure.
  Success has no reply: the client follows the map change and keeps navigating.
- spaces.s{n}.transportation_npc fields: position, radius, orientation,
  is_actived, is_loaded. scene_info.space_type 0 is an open-world map.

Server policy, not archive rules: only travel between open-world maps that both
have coach rows; a position within radius + SLACK of an active destination coach
is used as given, anything else (or none) lands on scene_info.entrance.
The server does not require the character to be standing at the origin coach, and
no fee, cooldown or teammate follow is modelled.
"""
import math

from hjyy.sync.schema import View

from .dungeon import ERR_ENTER_SPACE_OF_INVALID_SPACENO, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT
from .movement import MoveError, movement_delivery

OPEN_WORLD = 0
# state_navigating.py:1996 reads npc_info.get('radius', 1.5).
RADIUS = 1.5
SLACK = 3.0


def coaches(tw, spaceno):
    """Active coach rows of an open-world map, or () when it has none."""
    info = tw.rows.get('scene_info', {}).get(spaceno)
    if not info or info.get('space_type') != OPEN_WORLD:
        return ()
    rows = tw.rows.get(f'spaces.s{spaceno}.transportation_npc') or {}
    return tuple(r for r in rows.values()
                 if r.get('is_actived') == 1 and r.get('is_loaded') == 1)


def supported(tw, spaceno):
    return type(spaceno) is int and bool(coaches(tw, spaceno))


def landing(tw, spaceno, position):
    """(xyz, yaw) near the coach the client named, or None when none is that close."""
    if position is None:
        entry = tw.get('scene_info', spaceno)
        return tuple(map(float, entry['entrance'])), float(entry.get('orientation') or 0.0)
    if (not isinstance(position, (list, tuple)) or len(position) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in position)):
        return None
    x, y, z = map(float, position)
    near = []
    for row in coaches(tw, spaceno):
        cx, _, cz = row['position']
        gap = math.hypot(x - cx, z - cz)
        if gap <= row.get('radius', RADIUS) + SLACK:
            near.append((gap, row))
    if not near:
        # navigate_to_space may name the walk target instead of a coach; land at
        # the map entrance and let the client keep walking from there.
        return landing(tw, spaceno, None)
    row = min(near, key=lambda pair: pair[0])[1]
    # Keep the client's point (it stands on the terrain); face the coach.
    cx, _, cz = row['position']
    return (x, y, z), math.atan2(cx - x, cz - z)


def _position(cntl_info):
    if not isinstance(cntl_info, dict):
        return None
    for key, value in cntl_info.items():
        if key in ('position', b'position'):
            return value
    return None


async def _fail(session, spaceno, code):
    async with movement_delivery(session):
        await session.reply('rpc_enter_space_back', int(spaceno), int(code), {})


async def enter(world, session, spaceno, spaceid, cntl_info):
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return
    async with player.lock:
        if world.players.get(session.entity.guid) is not player or player.pending:
            return
        tw, body = world.tw, player.actor.body
        origin = body.spaceno
        if (player.combat.dead or not player.travel or player.story_movie is not None
                or spaceid not in ('', b'', None) or spaceno == origin or not coaches(tw, origin)
                or world.visits.is_dungeon(origin)):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        level = player.actor.properties.snapshot_root('base', View.OWNER).get('level', 0)
        if level < (tw.get('scene_info', spaceno).get('level_min') or 0):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
            return
        target = landing(tw, spaceno, _position(cntl_info))
        if target is None:
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        try:
            await world.visits.story_transfer(player, spaceno, *target, 'coach')
        except MoveError:
            session.log('protocol', event='coach_transfer_failed', dest=spaceno)
