"""Guanshan C2S routes, TW 63.1.1.79. server-only draft.

guanshan_change_career_choose_weapon:74, skill_fuzhiye_equip_panel:130,
skill_fuzhiye_detail:249,273, jungong_donate_tips:267, character_property_info:963
and bag_new/equip_func:607 supply the arguments. imp_fuzhiye:13,34 consumes
a dictionary for unlock, enhance and donate. imp_fuzhiye:42,49,58 compares
the sole fetch argument directly with integer result codes. rpcdecorator:35
calls RpcMethodArgs.Dict.convert:216, which returns its input unchanged. The weapon
selector observes PlayerBase.second_school_type through the data dispatcher.
imp_equip_attr:408 consumes an integer, success is SUCCEED, not ERR_OK.
The shared rpc_change_school_by_stuff is registered once by P9-B.
"""

from hjyy.services import p9_guanshan as gs
from .registry import Method


async def _reply(session, name, code):
    if name in (gs.UNLOCK, gs.ENHANCE):
        event = 'e_second_school_unlock' if name == gs.UNLOCK else 'e_second_school_enhance'
        await session.reply('rpc_second_school_enhance_back', dict(event=event, errcode=code))
    elif name == gs.DONATE:
        await session.reply('rpc_second_school_jungong_donate', dict(errcode=code))
    elif name in (gs.SOLO, gs.JOIN, gs.QUIT):
        await session.reply(f'rpc_{name}_back', code)
    elif name == gs.SWAP:
        await session.reply('rpc_swap_guanshan_equip_back', code or gs.equip_upgrade.SUCCEED)
    elif code:
        # imp_notice:15 rpc_notice_pop(Int msg_no, List args). The weapon
        # selector has no dedicated callback. Only errors need a notification.
        await session.reply('rpc_notice_pop', code, [])


async def operate(session, name, args):
    await gs.transact(session, name, args, _reply)


ROUTES = {name: Method(operate, (arity,), 'catalog') for name, arity in gs.ARITY.items()}
