"""TW 63.1.1.79 owner-only panel reads and terminal errors. server-only draft."""
import time

from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.sync.schema import View

from . import lunjian_battle, p11_battlefield, p11_fair_lunjian

NOT_OPEN = 109097  # errcode.ERR_PLAY_NOT_OPEN
MOLD_CLOSED = 181323  # stuff_consts.ERR_EQUIP_MOLD_NOT_OPEN

# formation_consts.E_OP_*; imp_formation:34–50 handles errors before
# reading success fields. Activate (5) belongs to the level gate; the
# benefit list (11) already has a read handler in imp_local_queries.
FORMATION = {
    'rpc_formation_level_up': (1, 1),
    'rpc_formation_enhance': (2, 1),
    'rpc_formation_refine': (3, 4),
    'rpc_formation_confirm_refine': (4, 3),
    'rpc_formation_switch_skill': (6, 2),
    'rpc_formation_equip': (7, 1),
    'rpc_formation_unequip': (8, 1),
    'rpc_formation_skill_level_up': (9, 1),
    'rpc_formation_skill_level_revert': (10, 1),
    'rpc_formation_get_benefit_event_reward': (12, 1),
    'rpc_formation_get_npc_pos_index': (13, 0),
    'rpc_formation_gouxuan_activate': (15, 1),
    'rpc_formation_gouxuan_level_up': (16, 1),
    'rpc_formation_gouxuan_enhance': (17, 1),
    'rpc_formation_gouxuan_zhixi_refresh': (18, 0),
    'rpc_formation_change_school_prop': (19, 1),
}

# imp_zongmen:621,656 and imp_shangzong:77. No shared upper-sect map
# or registered attachments in this realm. No update payload on failure.
ATTACHMENTS = ('rpc_wumen_get_init_attach', 'rpc_get_shangzong_num',
               'rpc_wumen_get_cleaning_attach')
MUTEX = ('rpc_cancel_zongshi_mutex_spaceno', 'rpc_set_zongshi_mutex_spaceno')


def tianji_equips(tw, player):
    """equip_dictionary_main:143–150,520–525,775 tests equips.id membership.

    No durable past-acquisition log is available. Only include equipment
    the owner still holds, once per template. No stack IDs or attributes.
    """
    props = player.actor.properties
    result = {}
    for root in (BAG, WORN):
        if props.has_root(root):
            for _, item in iter_items(props.snapshot_root(root, View.OWNER)):
                no = item['No']
                if tw.rows['equips'].get(no, {}).get('id') == no:
                    result[no] = 1
    return result


def arena_result(world, player):
    """arena_consts:6,11, ArenaService:212–225,377 and arena_current_battle:145.

    E_GET_RESULT accepts four real tournament seats per group. The local
    one-on-one and fair matches have two sides and no tournament bracket.
    Never pad them with byes, inferred scores or other players' matches.
    """
    room = p11_battlefield.battle_for(world, player)
    active = (room is not None and room.key in p11_fair_lunjian.MODES
              or lunjian_battle.battle_for(world, player) is not None)
    return dict(event=16, errcode=1 if active else 6, data={})


def response(world, player, name, args):
    if name == 'client_get_server_time_for_activity':
        # imp_growup_activity:9 dispatches (Str, Dict) to G.gui_dispatcher.
        # function_unlock_service:758–785 waits for festival_consts'
        # E_CLIENT_SYNC_SERVER_TIME with a nonzero Unix time in seconds.
        return 'do_green_hand_event', 'e_client_sync_server_time', dict(server_time=int(time.time()))
    if name == 'rpc_fetch_received_deal_info':
        from .p13_frozen_fallback import received_deal_failure
        return received_deal_failure()
    if name == 'get_tianji_equips':
        return 'rpc_get_tianji_equips_back', tianji_equips(world.tw, player)
    if name == 'arena_get_result':
        return 'arena_do_event', arena_result(world, player)
    if name == 'rpc_mobile_binding_get_binding_status':
        # mobile_binding_consts.QUERY_STATUS_EVENT / ERR_OK, bind_mobile_popup:
        # 179–183. No number or binding exists on this offline realm.
        return 'rpc_mobile_binding_event', dict(event=1, errcode=0, data=dict(status=False, mobile_num=''))
    if name == 'rpc_get_self_skill_detail':
        # skill_create_wuxue_float:58,62 -> skill_create_detail:259–266
        # renders the blank panel for {}. Creation is level-capped here.
        return name, {}
    if name in ATTACHMENTS:
        return name + '_back', NOT_OPEN, '', {}
    if name in ('rpc_shangzong_animation_play', 'rpc_couple_jump_set_auto_forbid'):
        # shangzong_map:275–276 and custom_setting_config:129 have no
        # dedicated S2C. The comeback animation at :338 is a separate RPC.
        return 'rpc_notice_pop', NOT_OPEN, []
    if name in ('rpc_jm_enhance_attr', 'rpc_jm_enhance_attr_confirm'):
        return name, 118592, {}  # imp_jingmai:41–47, ERR_JM_ENHANCE_CLOSE
    if name in FORMATION:
        event, _ = FORMATION[name]
        return 'rpc_formation_operation_back', event, 121669 if event == 9 else 121706, {}
    if name == 'rpc_confirm_cuifeng':
        # equip_cuifeng:513, imp_equip_attr:261, equip_cuifeng_entrance:
        # 157–163. Only equip_attr_consts.FAILD enters the error path.
        slot = args[1] if type(args[1]) is int and 0 <= args[1] < 2**31 else 0
        return 'rpc_confirm_cuifeng_back', 112027, 127104, slot
    if name == 'rpc_equip_mold_enhance':
        # muju_main:821,1038,1074. ACTION_ENAHNCE_STUFF without ID
        # returns before dereferencing old_data or animating a success.
        return 'rpc_stuff_operation_back', 23, MOLD_CLOSED, {}
    if name in ('rpc_equip_mold_lock', 'rpc_equip_mold_take_off'):
        # imp_muju:14–28 checks the error before using either selector.
        key = args[0] if type(args[0]) in (bytes, str) and len(args[0]) <= 128 else ''
        if name == 'rpc_equip_mold_lock':
            flag = args[1] if type(args[1]) is int and args[1] in (0, 1) else 0
            return 'rpc_on_equip_mold_lock', MOLD_CLOSED, key, flag
        return 'rpc_on_equip_mold_take_off', MOLD_CLOSED, key
    if name in MUTEX:
        # imp_instance:258–269, 104410 returns before notifying the button.
        return name + '_back', NOT_OPEN
    if name == 'rpc_competition_recommend':
        # imp_lunjian:106–116. No local knockout competition, no synthetic CD.
        return 'rpc_competition_recommend_back', NOT_OPEN, []
    if name == 'treasure_single_low_multi_use':
        # treasure_single:329,361–369 dispatches rpc_<event>. No single-map
        # settlement implementation to produce ten authoritative use_result rows.
        return 'treasure_single_event', 'treasure_single_multi_use', NOT_OPEN, {}
    raise ValueError('unregistered panel request')
