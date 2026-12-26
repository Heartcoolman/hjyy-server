"""TW 63.1.1.79. See service modules for client sites and event schemas.

Existing rpc_bigjianghu_enter_{range,space}, npc_find_all_collections and
adventure_confirm_trig owners delegate here outside the player lock.
server-only draft. No phase-specific exemptions from the RPC registry.
"""
from hjyy.services import p9_jianghu as service, p9_jianghu_adventure as adventure
from .registry import Method

C2S = {
    'rpc_npc_give_stuff': 3,
    'rpc_npc_give_stuff_to_No': 3,
    'rpc_npc_give_prefer_stuff': 3,
    'rpc_npc_collect': 1,
    'rpc_npc_open_collect_ui': 0,
    'npc_collections_find': 2,
    'npc_mail_send': 1,
    'rpc_add_npc_favor_mail': 1,
    'rpc_del_npc_favor_mail': 2,
    'rpc_bigjianghu_chat_with_npc': 1,
    'rpc_bigjianghu_play_expression': 1,
    'rpc_bigjianghu_button_click': 2,
    'rpc_bigjianghu_enter_region_in_space': 2,
    'rpc_bigjianghu_leave_region_in_space': 2,
    'rpc_bigjianghu_leave_space': 1,
    'adventure_finish': 1,
}


async def handle(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid) if world else None
    if not player or player.session is not session:
        return
    async with player.lock:
        if (session.state != 'IN_GAME' or world.players.get(guid) is not player
                or player.session is not session or player.pending):
            return
        try:
            if name == 'adventure_confirm_trig':
                reason = await adventure.confirm_locked(world, player, *args)
            elif name == 'adventure_finish':
                reason = await adventure.finish_locked(world, player, *args)
            else:
                return await service.request_locked(world, player, name, args)
            if reason:
                session.app.gaps.record('adventure', name, reason, session=session)
        except service.REFUSALS as exc:
            await service.failure(session, name, exc)


ROUTES = {name: Method(handle, (arity,), 'catalog') for name, arity in C2S.items()}
