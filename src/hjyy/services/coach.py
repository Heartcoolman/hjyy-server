"""Open-world coach travel through apply_enter_space (TW 63.1.1.79). server-only draft.

Client evidence:
- worldm.py:2489–2540 ranks active transports by formula.distance:231 (XYZ).
  state_navigating.py:1996 _navigate_change_space_by_transport walks to the nearest
  row of spaces.s{current}.transportation_npc, then main_player.py:972
  enter_space_and_navigate calls apply_enter_space(next_spaceno, spaceid,
  cntl_info). cntl_info['position'] is the destination coach row's position moved
  by its radius along its orientation. This route accepts public transfers
  only, with no requested private spaceid.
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
- A position within radius + SLACK horizontally and MAX_DY vertically of an
  active destination coach is used as given (facing the coach).
- Other cross-map hints choose a coach, never a free coordinate. No hint
  keeps the entrance. The 25 m walk-target rule is for legacy same-map calls.
- Local start/stop requires two distinct active coaches and a stationary
  departure. No fee, cooldown or teammate follow is modelled.
"""
import math

from hjyy.sync.schema import View

from .dungeon import ERR_ENTER_SPACE_OF_INVALID_SPACENO, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT
from .movement import ARRIVAL_RADIUS, MoveError, movement_delivery
from .tables import position as valid_xyz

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


def valid_position(position):
    return isinstance(position, (list, tuple)) and valid_xyz(tuple(position))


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
    if not valid_position(position):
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


def departure(tw, scene, anchor):
    """StateNavigating:1594,1605 checks the node radius before the progress bar.

    Allow the same last-sample jitter as a navigation flight at takeoff.
    """
    return min((row for row in coaches(tw, scene)
                if math.dist(anchor, row['position']) <= row.get('radius', RADIUS) + ARRIVAL_RADIUS),
               key=lambda row: math.dist(anchor, row['position']), default=None)


def _terrain_target(rows, position):
    """Preserve only a position in an active coach's landing envelope."""
    x, y, z = map(float, position)
    near = (row for row in rows if abs(y - row['position'][1]) <= MAX_DY
            and math.dist((x, z), row['position'][::2]) <= row.get('radius', RADIUS) + SLACK)
    row = min(near, key=lambda r: math.dist(position, r['position']), default=None)
    if row is not None:
        cx, _, cz = row['position']
        return row, (x, y, z), math.atan2(cx - x, cz - z)


def landing(tw, spaceno, position):
    """Only an absent cross-map hint requests the scene entrance."""
    if position is None:
        entry = tw.get('scene_info', spaceno)
        return tuple(map(float, entry['entrance'])), float(entry.get('orientation') or 0.0)
    if not valid_position(position):
        return None
    rows = coaches(tw, spaceno)
    if not rows:
        return None
    target = _terrain_target(rows, position)
    if target:
        return target[1:]
    return coach_stand_point(min(rows, key=lambda r: math.dist(position, r['position'])))


def same_map_landing(tw, origin, player_position, position, *, origin_coach=None):
    """(xyz, yaw) for a same-map coach trip, or None when it is not one."""
    if not valid_position(position) or not valid_position(player_position):
        return None
    target = _terrain_target(coaches(tw, origin), position)
    if target:
        row, xyz, yaw = target
        if row == origin_coach:
            return None
    else:
        # Only the older explicit travel requests can name a nearby walk
        # target. stop_local_move already reports the player's actual pose.
        if origin_coach is not None:
            return None
        row = nearest_coach_for_point(tw, origin, position)
        if row is None:
            return None
        xyz, yaw = coach_stand_point(row)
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


def available(world, player):
    """Recheck the live travel restrictions under the player lock."""
    from . import p10_scene, visits

    scene = player.actor.body.spaceno
    info = world.tw.rows['scene_info'].get(scene, {})
    if (player.pending or player.combat.dead or not player.travel or player.story_movie is not None
            or info.get('space_type') == 1 or info.get('is_dungeon') or world.visits.is_dungeon(scene)):
        return False
    if getattr(world, 'dungeons', None) is not None:
        if (player.pending_finish or player.air.playback or not player.air.on_land
                or world.dungeons.instance_for_player(player) is not None
                or not p10_scene.mobile(player) or p10_scene.engaged(player)
                or visits.occupied(world, player)):
            return False
    return True


async def enter(world, session, spaceno, spaceid, cntl_info):
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return
    async with player.lock:
        if world.players.get(session.entity.guid) is not player or player.pending:
            return
        tw, body = world.tw, player.actor.body
        origin = body.spaceno
        # MainPlayerService.navigate_to_space:840–845 also permits direct
        # departure from flagged interiors without a local transport NPC.
        info = tw.rows['scene_info'].get(origin, {})
        if (spaceid not in ('', b'', None) or not supported(tw, spaceno)
                or not available(world, player)
                or (info.get('space_type') != OPEN_WORLD and info.get('inner_direct_goto_others') != 1)):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        level = player.actor.properties.snapshot_root('base', View.OWNER).get('level', 0)
        if level < (tw.get('scene_info', spaceno).get('level_min') or 0):
            await _fail(session, spaceno, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
            return
        position = _position(cntl_info)
        # MainPlayerService:894–910 routes cross-terrain navigation through
        # map_no_to_world_space before requesting the actual story room. Only
        # collapse a non-public proxy for the tracked task. Ordinary public
        # coach trips, including trips within the same map, stay independent.
        if origin != spaceno and player.actor.properties.has_root('tasks_data'):
            from . import chapter, story_engine, visits
            if (spaceno not in visits.public_scenes(world.scenes)
                    and (route := chapter.active_drama(world, player))
                    and story_engine.drama_world(tw, route.scene) == spaceno):
                if not await chapter.enter_drama_locked(world, player, 'task_coach', route=route):
                    await _fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
                return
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
