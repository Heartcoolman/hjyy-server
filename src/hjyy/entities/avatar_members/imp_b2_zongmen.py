"""TW imp_zongmen:99-331. Owner-only e_c, event, info. server-only draft."""
import time

from hjyy.services import b2_zongmen as sect, zongmen
from .registry import Method

_PREFIX = 'rpc_zongmen_'


async def request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return
    action = name.removeprefix(_PREFIX)
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.session is not session
                or player.pending or session.state != 'IN_GAME'):
            return
        now = int(time.time())
        try:
            await zongmen.settle_locked(world, player, now)
            receipt, result = await zongmen.commit(
                world, player, lambda s: sect.apply(s, world.tw, action, args, now))
        except zongmen.Refused as exc:
            session.app.gaps.record('zongmen', name, exc.reason, session=session)
            if action == 'finish_attr_transform':
                return await session.reply('rpc_notice_pop', exc.code, [])
            return await session.reply(name + '_back', exc.code, '', {})
        await zongmen.publish(world, player, receipt, result)
        if action != 'finish_attr_transform':
            await session.reply(name + '_back', 0, '', zongmen.player_info(world, player))


ROUTES = {_PREFIX + name: Method(request, (entry[0],), requires='catalog')
          for name, entry in sect.ACTIONS.items()}
