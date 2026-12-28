"""TW 63.1.1.79 panel requests. server-only draft, no writes or external calls."""
from hjyy.services import p13_panel_queries as panels, trade
from .registry import Method


async def handle(session, name, args):
    async with trade.actor(session) as player:
        if player is not None:
            response = panels.response(session.app.world, player, name, args)
            await session.reply(*response)
            # imp_lunjian:106–116 discards the failed recommendation silently.
            if name == 'rpc_competition_recommend' and response[1] == panels.NOT_OPEN:
                await session.reply('rpc_notice_pop', panels.NOT_OPEN, [])


# rpc_catalog_full C2S arities. The conditional argument in
# camera_setting/custom_setting_config:129 is reviewed in P12_INDIRECT.
ROUTES = {name: Method(handle, (count,), 'catalog') for name, count in {
    'client_get_server_time_for_activity': 0,
    'rpc_fetch_received_deal_info': 1,
    'get_tianji_equips': 0,
    'arena_get_result': 0,
    'rpc_mobile_binding_get_binding_status': 0,
    'rpc_get_self_skill_detail': 2,
    **dict.fromkeys(panels.ATTACHMENTS, 0),
    'rpc_shangzong_animation_play': 0,
    'rpc_jm_enhance_attr': 3,
    'rpc_jm_enhance_attr_confirm': 2,
    **{rpc: arity for rpc, (_, arity) in panels.FORMATION.items()},
    'rpc_confirm_cuifeng': 2,
    'rpc_equip_mold_enhance': 2,
    'rpc_equip_mold_lock': 2,
    'rpc_equip_mold_take_off': 1,
    'rpc_couple_jump_set_auto_forbid': 1,
    'rpc_cancel_zongshi_mutex_spaceno': 1,
    'rpc_set_zongshi_mutex_spaceno': 2,
    'rpc_competition_recommend': 1,
    'treasure_single_low_multi_use': 2,
}.items()}
