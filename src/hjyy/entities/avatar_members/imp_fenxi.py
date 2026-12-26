"""万里长歌分线 + 同图车夫寻路传送 C2S routes (TW 63.1.1.79). server-only draft.

Client evidence:
- net/entities/avatar_members/imp_tasks.py:427 declares the S2C
  rpc_fenxi_back(Dict). service/fenxi_task/fenxi_task_service.py::_task_event_back
  reads 'event' and 'errcode'; FENXI_FINISH_CHAPTER reads 'finished_chapter' /
  'finished_npc'; FENXI_CAN_UNLOCK_STORY reads 'unlock_task';
  FENXI_CAN_UNLOCK_NPC reads 'unlock_npc'. gui/controller/fenxi_main_task/
  fenxi_select_role_main_panel.py::_fenxi_event_back reads 'target_story' and
  'unlock_task' on FENXI_UNLOCK_STORY.
- rpc_fenxi_unlock_story_line(npc_id) (panel RoleItem._req_unlock:213) and
  rpc_fenxi_change_story_line(npc_id) (panel _continue_play:620 and
  fenxi_task_service.py:158) carry one positional argument.
- navigate_set_to_pos: state_zhuiji.py:94/100 sends call_server(
  'navigate_set_to_pos', pos=pos_u) with the keyword 'pos'; main_player.py:233
  sends navigate_set_to_pos(list(position)) positionally. RpcCatalog samples
  only those two shapes, and Registry(catalog=...) requires declared signatures
  to be a subset of the sampled ones, so the route declares (1,) plus the
  (0, ('pos',)) keyword alternative instead of an arity tuple of (0, 1, 2, 3).
  The handler still parses 0..3 arguments (see parse_position).

SERVER_DRAFT_POLICY:
- unlock/change line use the client constants, the tw-typed-p7-fenxi tables and
  the fenxi_main_line owner property. See services/fenxi.py.
- navigate_set_to_pos is a client-reported teleport request and has no S2C
  acknowledgement. The server never teleports to an arbitrary point: it only
  performs an open-world same-map move when the requested point names an active
  coach different from the player's current location (services/coach.py
  same_map_landing). All other requests are ignored.
"""
import copy
import math
from uuid import uuid4

from hjyy.services import chapter, coach, fenxi, tasks
from hjyy.services.movement import MoveError, movement_delivery
from hjyy.sync.p7_fenxi import ROOT
from hjyy.sync.schema import View
from .registry import Method

BACK = 'rpc_fenxi_back'
UNLOCK = 'rpc_fenxi_unlock_story_line'
CHANGE = 'rpc_fenxi_change_story_line'
NAVIGATE = 'navigate_set_to_pos'
_STORY = {UNLOCK: fenxi.unlock_story_line, CHANGE: fenxi.change_story_line}


def _player(world, session):
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return None
    return player


async def story(session, name, args):
    """rpc_fenxi_unlock_story_line / rpc_fenxi_change_story_line."""
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = _player(world, session)
    if player is None:
        return
    npc_id = args[0] if args else None
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.pending
                or session.state != 'IN_GAME'):
            return
        props, tw = player.actor.properties, world.tw
        keys = ('base', ROOT, chapter.FINISHED, chapter.TASKS)
        before = {key: props.snapshot_root(key, View.STORE) for key in keys if props.has_root(key)}
        trial = copy.deepcopy(before)
        preview = tasks.role_request(trial, tw, npc_id, unlock=name == UNLOCK)
        changed = trial != before
        if preview['errcode'] != fenxi.ERR_OK or not changed:
            async with movement_delivery(session):
                await session.reply(BACK, preview)
            return
        payload = {}

        def mutate(state):
            payload.update(tasks.role_request(state, tw, npc_id, unlock=name == UNLOCK))
            return name.encode('ascii')

        receipt = await world.change_locked(player, f'fenxi:{name}:{uuid4().hex}', mutate)
        added = [(tid, item['No']) for tid, item in chapter.instances(trial.get(chapter.TASKS, {}))
                 if tid not in before.get(chapter.TASKS, {})]
        if added:
            from hjyy.services import story_monsters
            story_monsters.reconcile(world, player)
        async with movement_delivery(session):
            # The event may make the client read fenxi_main_line immediately.
            await world.flush_owner(player)
            for tid, number in added:
                await chapter._announce(player, tw, tid, number, chapter.INSERT)
            await session.reply(BACK, dict(payload))
        await world.app.db.delivered(receipt)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _is_point(value):
    return (isinstance(value, (list, tuple)) and len(value) == 3
            and all(_number(v) for v in value))


def _point(value):
    return tuple(float(v) for v in value) if _is_point(value) else None


def parse_position(args):
    """(position, spaceno) from 0..3 navigate_set_to_pos values, or (None, None).

    The client passes one [x, y, z] sequence, positionally or as pos=. Wider
    shapes (spaceno before the point, a trailing yaw, a dict payload) are
    accepted for other callers; the scene, when present, must match the
    player's current map.
    """
    values = list(args)
    if not values:
        return None, None
    position, scene = None, None
    if len(values) == 1:
        value = values[0]
        if isinstance(value, dict):
            for key in ('pos', 'position', 'xyz', 'point', 'target'):
                if key in value:
                    scene = value.get('spaceno', value.get('space_no'))
                    position = _point(value[key])
                    break
        else:
            position = _point(value)
    elif len(values) == 2:
        if _is_point(values[0]):
            position = _point(values[0])
        elif type(values[0]) is int:
            scene, position = values[0], _point(values[1])
        else:
            return None, None
    elif len(values) == 3:
        if type(values[0]) is int and _is_point(values[1]):
            scene, position = values[0], _point(values[1])
        elif all(_number(v) for v in values):
            position = tuple(float(v) for v in values)
        else:
            return None, None
    if position is None:
        return None, None
    return position, scene if type(scene) is int else None


async def navigate(session, name, args):
    """navigate_set_to_pos: same-map coach landing only, never an arbitrary point."""
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = _player(world, session)
    if player is None:
        return
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.pending
                or session.state != 'IN_GAME'):
            return
        tw, body = world.tw, player.actor.body
        origin = body.spaceno
        position, spaceno = parse_position(args)
        if position is None or (spaceno is not None and spaceno != origin):
            session.log('protocol', event='navigate_set_to_pos_refused', reason='position')
            return
        if (player.combat.dead or not player.travel or player.story_movie is not None
                or not coach.supported(tw, origin) or world.visits.is_dungeon(origin)):
            session.log('protocol', event='navigate_set_to_pos_refused', reason='state')
            return
        target = coach.same_map_landing(tw, origin, tuple(body.position), position)
        if target is None:
            session.log('protocol', event='navigate_set_to_pos_refused', reason='not_coach')
            return
        try:
            await world.visits.story_transfer(player, origin, *target, 'navigate_coach')
        except MoveError:
            session.log('protocol', event='navigate_set_to_pos_failed', dest=origin)


ROUTES = {
    UNLOCK: Method(story, (1,), 'catalog'),
    CHANGE: Method(story, (1,), 'catalog'),
    NAVIGATE: Method(navigate, (1,), 'catalog', alternatives=((0, ('pos',)),)),
}
