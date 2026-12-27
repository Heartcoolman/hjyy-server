"""TW 63.1.1.79 festival bag requests. server-only draft.

FestivalService.hongbao_request_send:569–572 sends the config ID, quantity,
message, password and extra. imp_hongbao:16 -> bag_server_rpc_back:435 reads
event/errcode/data. festival_bag_send_popup:623 only clears on success.
"""
from hjyy.services import day_play, p12_festival_rules as rules
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.gifts import RED
from hjyy.sync.schema import View
from .registry import Method


async def send_bag(session, name, args):
    async with day_play.owner(session, RED, name) as player:
        if player is None:
            return
        world = session.app.world
        engine = world.festivals
        now = engine.now()
        modes = {mode for active in engine._active(now) if active.phase == 'running'
                 for mode in active.slot.modes}
        props = player.actor.properties
        state = {key: props.snapshot_root(key, View.OWNER)
                 for key in (RED, 'guild', NORMAL_BAG) if props.has_root(key)}
        code = rules.hongbao_send_error(world.tw, state, args, modes, now)
        # festival_bag_consts.E_SEND_BAG. No chat broadcast, text echo,
        # balance changes, recipient claims or synthetic reward.
        await session.reply('hongbao_do_event', dict(event=1, errcode=code, data={}))


ROUTES = {'hongbao_request_send': Method(send_bag, (5,), 'catalog')}
