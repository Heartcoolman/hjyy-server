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
- spaces.s5.npc[25] (npc_no 406007, 万劫山庄入口) is at (1042.1324, -169.5,
  920.6876) on the cliff top; spaces.s5.transportation_npc[7] (山庄车夫) is at
  (1033.59, -169.5, 908.5554), 14.8 m away with the same height, while
  scene_info[5].entrance is at (821.1187, -209.3936, 1237.8088) below the cliff.
  The other south-of-river coaches are at y ~= -209 as well.

Server policy, not archive rules:
- Travel between open-world maps that both have coach rows keeps the old rule: a
  position within radius + SLACK of an active destination coach is used as given
  (facing the coach), anything else lands on scene_info.entrance.
- A position within NEAR_ENTRANCE_RADIUS (25 m) horizontally and MAX_DY (6 m) in
  height of an active coach but outside radius + SLACK lands on that coach's
  standable point instead of falling back to the map entrance. This covers the
  client naming 清崖 (s5.npc[25]) when it walks to 万劫山庄.
- Same-map coach travel (spaceno == origin) is allowed only when the map has
  active coaches and cntl_info['position'] names an active coach different from
  the player's current location; without a position it stays refused.
- The server does not require the character to be standing at the origin coach,
  and no fee, cooldown or teammate follow is modelled.
"""
import math

from hjyy.sync.schema import View

from .dungeon import ERR_ENTER_SPACE_OF_INVALID_SPACENO, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT
from .movement import MoveError, movement_delivery

OPEN_WORLD = 0
# state_navigating.py:1996 reads npc_info.get('radius', 1.5).
RADIUS = 1.5
SLACK = 3.0
# Client-named entrance NPCs (e.g. s5.npc[25]) sit next to a coach on the same
# height level; the entrance itself may be on another level of the map.
NEAR_ENTRANCE_RADIUS = 25.0
MAX_DY = 6.0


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


def _valid_position(position):
    return (isinstance(position, (list, tuple)) and len(position) == 3
            and all(type(v) in (int, float) and math.isfinite(v) for v in position))


def coach_stand_point(row):
    """(xyz, yaw) next to a coach: its position moved radius along orientation."""
    cx, cy, cz = map(float, row['position'])
    radius = float(row.get('radius', RADIUS))
    heading = float(row.get('orientation') or 0.0)
    x = cx + math.sin(heading) * radius
    z = cz + math.cos(heading) * radius
    return (x, cy, z), math.atan2(cx - x, cz - z)


def nearest_coach_for_point(tw, spaceno, position, *, max_radius=NEAR_ENTRANCE_RADIUS,
                            max_dy=MAX_DY):
    """Nearest active coach within max_radius horizontally and max_dy in height."""
    if not _valid_position(position):
        return None
    x, y, z = map(float, position)
    near = []
    for row in coaches(tw, spaceno):
        cx, cy, cz = map(float, row['position'])
        gap = math.hypot(x - cx, z - cz)
        if gap <= max_radius and abs(y - cy) <= max_dy:
            near.append((gap, row))
    if not near:
        return None
    return min(near, key=lambda pair: pair[0])[1]


def _coach_target(tw, spaceno, position):
    """(row, xyz, yaw) named by a client point, or None when no coach is that close."""
    x, y, z = map(float, position)
    near = []
    for row in coaches(tw, spaceno):
        cx, _, cz = row['position']
        gap = math.hypot(x - cx, z - cz)
        if gap <= row.get('radius', RADIUS) + SLACK:
            near.append((gap, row))
    if near:
        row = min(near, key=lambda pair: pair[0])[1]
        # Keep the client's point (it stands on the terrain); face the coach.
        cx, _, cz = row['position']
        return row, (x, y, z), math.atan2(cx - x, cz - z)
    row = nearest_coach_for_point(tw, spaceno, position)
    if row is None:
        return None
    xyz, yaw = coach_stand_point(row)
    return row, xyz, yaw


def landing(tw, spaceno, position):
    """(xyz, yaw) near the coach the client named, or None when none is that close."""
    if position is None:
        entry = tw.get('scene_info', spaceno)
        return tuple(map(float, entry['entrance'])), float(entry.get('orientation') or 0.0)
    if not _valid_position(position):
        return None
    target = _coach_target(tw, spaceno, position)
    if target is None:
        # navigate_to_space may name the walk target instead of a coach; land at
        # the map entrance and let the client keep walking from there.
        return landing(tw, spaceno, None)
    _, xyz, yaw = target
    return xyz, yaw


def same_map_landing(tw, origin, player_position, position):
    """(xyz, yaw) for a same-map coach trip, or None when it is not one."""
    if not _valid_position(position) or not _valid_position(player_position):
        return None
    target = _coach_target(tw, origin, position)
    if target is None:
        return None
    row, xyz, yaw = target
    px, _, pz = map(float, player_position)
    cx, _, cz = map(float, row['position'])
    radius = float(row.get('radius', RADIUS))
    # Standing next to the target coach (or on the target point) is not a trip.
    if (math.hypot(px - cx, pz - cz) <= radius + SLACK
            or math.hypot(px - xyz[0], pz - xyz[2]) <= radius + SLACK):
        return None
    return xyz, yaw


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
                or spaceid not in ('', b'', None) or not coaches(tw, origin)
                or world.visits.is_dungeon(origin)):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        level = player.actor.properties.snapshot_root('base', View.OWNER).get('level', 0)
        if level < (tw.get('scene_info', spaceno).get('level_min') or 0):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
            return
        position = _position(cntl_info)
        if spaceno == origin:
            target = same_map_landing(tw, origin, tuple(body.position), position)
        else:
            target = landing(tw, spaceno, position)
        if target is None:
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        try:
            await world.visits.story_transfer(player, spaceno, *target, 'coach')
        except MoveError:
            session.log('protocol', event='coach_transfer_failed', dest=spaceno)
