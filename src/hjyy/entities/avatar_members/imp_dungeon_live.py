"""Dungeon, team and scene C2S seen in live play (TW 63.1.1.79).

This realm has no sect or juejing dungeon rotation, first-pass records, team
additions, couples, map trace targets or running parades. Replies describe
that empty state. Client evidence:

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
from .registry import Method
from . import imp_p9_jianghu

EMPTY = {
    'rpc_instance_get_juejing_inst_no': ('rpc_instance_get_juejing_inst_no_back', lambda: ([],)),
    'rpc_instance_get_zongshi_inst_no': ('rpc_instance_get_zongshi_inst_no_back', lambda: ([],)),
    'rpc_get_all_shoutong_info': ('rpc_get_all_shoutong_info_back', lambda: ({}, 0)),
    'rpc_get_cs_team_task_info': ('rpc_get_cs_team_task_info_back', lambda: ({}, 0)),
    'rpc_team_add_is_team_has_add': ('rpc_team_add_is_team_has_add_back', lambda: (0, {})),
    'mingjian_xunyou_get_vehicle_positions': ('rpc_mingjian_xunyou_do_event', lambda: (
        dict(event='e_mingjian_xunyou_get_vehicle_pos', e_c=0, data=[]),)),
    'rpc_xy_parade_get_vehicle_positions': ('rpc_xy_parade_client', lambda: (
        'xy_parade_get_vehicle_positions_back', dict(args=[[]], kwargs={}))),
}


async def empty(session, name, args):
    reply, values = EMPTY[name]
    await session.reply(reply, *values())


async def map_positions(session, name, args):
    scene, numbers = args
    if (type(scene) is int and type(numbers) is list and len(numbers) <= 16
            and all(type(n) is int for n in numbers)):
        await session.reply('rpc_interactcom_get_spaceid_pos_multi_back', 0,
                            dict(data={n: {} for n in numbers}))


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
ROUTES.update({
    'report_enter_action_end': Method(enter_action_end, (3,), 'catalog'),
    'rpc_interactcom_get_spaceid_pos_multi': Method(map_positions, (2,), 'catalog'),
    'jieyuan_fake_decouple_get_team_info': Method(silent, (0,), 'catalog'),
    'rpc_bigjianghu_enter_range': Method(imp_p9_jianghu.handle, (2,), 'catalog'),
})
