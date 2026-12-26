"""TW 63.1.1.79 equipment depth, server-only draft.

client/net/entities/avatar_members/imp_equip_attr.py:56/130/134/194/206/217/
249/274-369/397 defines these callbacks. Mingzhui compares err_code to
equip_attr_consts.SUCCEED, not ERR_OK. view_preview_float.py:488/500 sends
zero arguments and observes dress_views without a *_back RPC.
"""
import time
from uuid import uuid4

from hjyy.services import equip_upgrade as upgrade, p8_achieve_book, p9_equip_deep as deep
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


def response(name, args, err):
    action = upgrade.FAILED if err else upgrade.SUCCEED
    back = name + '_back'
    if name.startswith('rpc_mingzhui_view_'):
        return None
    if 'mingzhui' in name:
        return back, err or upgrade.SUCCEED
    if name.startswith('rpc_purify_'):
        raw_id = args[0] if args and type(args[0]) in (str, bytes) else b''
        return back, action, err, raw_id
    if name == 'rpc_refine_enhance_equip':
        return back, action, err
    if name == 'rpc_fumo_slot_equip':
        # SERVER_DRAFT_POLICY: no season bonus below the Lv160 opening.
        return back, action, err, 0
    if name == 'rpc_equip_attr_teji_exchange':
        return back, {'r': int(not err), 'err': err}
    if name == 'rpc_equip_attr_teji_take_off':
        back = 'rpc_equip_attr_take_off_back'
    return back, {'err': err}


async def operate(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if (session.state != 'IN_GAME' or player.session is not session
                or world.players.get(guid) is not player or player.pending):
            return
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        # other_avatar/fair_lunjian.FairLunjianProp:13 is transient ALL_CLIENTS.
        fair = props.snapshot_root('fair_lunjian', View.OWNER) if props.has_root('fair_lunjian') else {}
        previous = draft.get('equip_views', {}).get('dress_views', {})
        before = set(previous) if name.startswith('rpc_mingzhui_view_') else None
        err = deep.apply(draft, world.tw, name, args, in_battle=player.combat.in_battle,
                         in_fair_lunjian=fair.get('is_in_fair_lunjian', False))
        receipt = None
        if err in (deep.OK, deep.REFINE_FAILED) and (before is None or before != set(previous)):
            def save(state):
                deep.publish(state, draft, world.tw)
                if name == 'rpc_equip_mingzhui_unlock_slot':
                    p8_achieve_book.finish_achievement(state, world.tw, 1050101, time.time())
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            result = response(name, args, err)
            if result:
                await session.reply(*result)
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(operate, (arity,), 'catalog') for name, arity in deep.ARITIES.items()}
