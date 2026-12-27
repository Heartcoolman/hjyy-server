"""TW 每日一卦 RPCs (divine_service.py, imp_fuyuan.py). server-only draft.

rpc_catalog_full.json: C2S fuyuan_divine(npc_no, d_type), fuyuan_divine_accept();
S2C rpc_fuyuan_divine(Int, List), rpc_fuyuan_divine_accept(Int, List).
"""
import time

from hjyy.entities.avatar_members.registry import Method
from hjyy.services import day_play, fuyuan
from hjyy.sync.xingdang import FUYUAN


async def _call(session, name, reply, operate):
    async with day_play.owner(session, FUYUAN, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, time.time()
        result = []

        def apply(data):
            code, number = operate(data, player, now)
            result[:] = [number]
            return code

        def prepare(data):
            day_play.refresh(data, tw, now)
            fuyuan.refresh(data, tw, now)

        await day_play.transact(
            session, player, name, prepare, apply,
            lambda code, data: [(reply, code, [result[0]] if code == fuyuan.OK else [])])


async def draw(session, name, args):
    if len(args) != 2 or not all(type(v) is int for v in args) or args[1] not in range(4):
        day_play.gap(session, name, 'invalid_argument')
        return
    npc_no, kind = args
    world = session.app.world

    def operate(data, player, now):
        body = player.actor.body
        if not fuyuan.near(world.tw, npc_no, body.spaceno, body.position):
            return fuyuan.NO_TELLER, None
        return fuyuan.draw(data, world.tw, npc_no, kind, now)

    await _call(session, name, 'rpc_fuyuan_divine', operate)


async def accept(session, name, args):
    if args:
        day_play.gap(session, name, 'invalid_argument')
        return
    world = session.app.world
    await _call(session, name, 'rpc_fuyuan_divine_accept',
                lambda data, player, now: fuyuan.accept(data, world, now))


ROUTES = {
    'fuyuan_divine': Method(draw, (2,), 'catalog'),
    'fuyuan_divine_accept': Method(accept, (0,), 'catalog'),
}
