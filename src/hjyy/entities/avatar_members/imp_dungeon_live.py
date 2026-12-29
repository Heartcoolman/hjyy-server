"""Dungeon, team and scene C2S seen in live play (TW 63.1.1.79).

Server-only draft. Client evidence:

- report_enter_action_end(entity_id, pos, yaw): Monster._enter_action_end:434,
  once per monster after its entrance skill. No S2C.
- InstanceGuideMain._request_instance_nos:494 -> on_(juejing_)instance_no_back
  stores a list. An empty list still unhides the tab, and mode_valid:636 then
  re-requests every 0.1 s while the player keeps that tab selected.
- imp_space rpc_get_all_shoutong_info_back / rpc_get_cs_team_task_info_back:
  (Dict first_pass_info, Int server_open_time). A false open time makes the
  client use its own link-server value.
- imp_team_add rpc_team_add_is_team_has_add_back(Int e_c, Dict result).
- AreaMap.query_multi_back reads data['data'][No] and requires every requested No.
- LunjianParadeService.handle_lunjian_parade_event and
  XyParadeService.xy_parade_get_vehicle_positions_back take a position list.
- jieyuan_fake_decouple_get_team_info has no S2C declaration; the client's
  table starts empty. TriggerEntityRange.trigger_function sends
  rpc_bigjianghu_enter_range(entity_id, range) without a callback.
"""
from hjyy.services import b3_scene_interact, dungeon, dungeon_interactions
from .registry import Method
from . import imp_p9_jianghu

GUIDE = {'rpc_instance_get_zongshi_inst_no': 2, 'rpc_instance_get_juejing_inst_no': 3}
EMPTY = {
    'rpc_get_all_shoutong_info': ('rpc_get_all_shoutong_info_back', lambda: ({}, 0)),
    'rpc_get_cs_team_task_info': ('rpc_get_cs_team_task_info_back', lambda: ({}, 0)),
    'rpc_team_add_is_team_has_add': ('rpc_team_add_is_team_has_add_back', lambda: (0, {})),
    'mingjian_xunyou_get_vehicle_positions': ('rpc_mingjian_xunyou_do_event', lambda: (
        dict(event='e_mingjian_xunyou_get_vehicle_pos', e_c=0, data=[]),)),
    'rpc_xy_parade_get_vehicle_positions': ('rpc_xy_parade_client', lambda: (
        'xy_parade_get_vehicle_positions_back', dict(args=[[]], kwargs={}))),
}


def guide_instances(tw, difficulty):
    # InstanceGuideMain._fetch_inst_data:756–772 intersects the server list
    # with instance_guide_detail[2_1/2_2/3_1/3_2]. All five local entries
    # lack show_time (:846). No weekly selection of these IDs is declared in
    # fuben_juejing_group/select or fuben_mutex_rewards. Keep locked previews
    # visible to low-level players; DungeonManager checks actual admission.
    formal = dungeon.formal_scenes(tw)
    rows = tw.rows['instance_guide']
    return sorted((n for n in formal if rows[n]['hard_level'] == difficulty),
                  key=lambda n: (rows[n]['sub_text'], rows[n]['show_queue'], n))


async def guide(session, name, args):
    await session.reply(name + '_back', guide_instances(session.app.world.tw, GUIDE[name]))


async def empty(session, name, args):
    reply, values = EMPTY[name]
    await session.reply(reply, *values())


async def map_positions(session, name, args):
    scene, numbers = args
    if type(scene) is not int or type(numbers) is not list or len(numbers) > 16:
        return
    # AreaMap:400–409,530–559,607–611 requests components keys (such
    # as "23_1"), including the default map_display_interact keys.
    world = session.app.world
    try:
        keys = [n.decode('ascii') if type(n) is bytes else n for n in numbers]
    except UnicodeDecodeError:
        return
    if not all(type(n) is int or type(n) is str and n in world.tw.rows['components'] for n in keys):
        return
    data = {n: {} for n in keys}
    player = world.players.get(session.entity.guid)
    if player and player.session is session:
        async with player.lock:
            inst = world.dungeons.instance_for_player(player) if world.dungeons else None
            if inst and inst.flow and not player.pending and player.actor.body.spaceno == scene:
                for actor in dungeon_interactions.candidates(world, inst, player):
                    point = inst.flow.point_actors[scene, actor.placement]
                    for key in (point.key, actor.template):
                        if key in data:
                            data[key].setdefault(inst.space_id, []).append(list(actor.body.position))
            elif not inst and not player.pending and scene in world.visits.instances:
                space = world.visits.instances[scene]
                for key, no, pos in b3_scene_interact.map_points(world, player, scene, data):
                    for requested in (key, no):
                        if requested in data:
                            data[requested].setdefault(space, []).append(list(pos))
    await session.reply('rpc_interactcom_get_spaceid_pos_multi_back', 0, dict(data=data))


async def enter_action_end(session, name, args):
    world = session.app.world
    if world is None or world.dungeons is None:
        return
    serial = world.dungeons.finish_enter_action(session, *args)
    if serial is not None:
        session.log('protocol', event='monster_entered', serial=serial)


async def silent(session, name, args):
    """Callback-free notices: nothing to store, relay or answer."""


ROUTES = {name: Method(empty, (0,), 'catalog') for name in EMPTY}
ROUTES.update({name: Method(guide, (0,), 'catalog') for name in GUIDE})
ROUTES.update({
    'report_enter_action_end': Method(enter_action_end, (3,), 'catalog'),
    'rpc_interactcom_get_spaceid_pos_multi': Method(map_positions, (2,), 'catalog'),
    # interact_handler:809–848,892 uses these for ordinary operation_index
    # objects as well. Only an active private dungeon can resolve them here.
    'rpc_interactcom_farm_initiative_operation': Method(dungeon_interactions.request, (3,), 'catalog'),
    'rpc_interactcom_farm_abandon_initiative_operation': Method(dungeon_interactions.request, (1,), 'catalog'),
    'jieyuan_fake_decouple_get_team_info': Method(silent, (0,), 'catalog'),
    'rpc_bigjianghu_enter_range': Method(imp_p9_jianghu.handle, (2,), 'catalog'),
})
