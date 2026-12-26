"""TW 行当 RPCs (identity_service.py, imp_identity.py). server-only draft.

rpc_catalog_full.json: C2S new_identity_confirm_identity(identity, switch_type),
identity_get_all_count(); S2C new_identity_do_event(Dict), identity_do_event(Dict).
"""
import time

from hjyy.entities.avatar_members.registry import Method
from hjyy.services import day_play, new_identity
from hjyy.services.movement import movement_delivery
from hjyy.storage import new_identity as store
from hjyy.sync.xingdang import IDENTITY


async def confirm(session, name, args):
    if len(args) != 2 or not all(type(v) is int for v in args):
        day_play.gap(session, name, 'invalid_argument')
        return
    identity, kind = args
    async with day_play.owner(session, IDENTITY, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, time.time()
        await day_play.transact(
            session, player, name, lambda data: None,
            lambda data: new_identity.confirm(data, tw, identity, kind, now),
            lambda code, data: [('new_identity_do_event',
                                 dict(error=code, event=new_identity.E_CONFIRM, data={}))])


async def all_count(session, name, args):
    if args:
        day_play.gap(session, name, 'invalid_argument')
        return
    async with day_play.owner(session, IDENTITY, name) as player:
        if player is None:
            return
        app = session.app
        found = await app.db.chat(store.counts, app.config.server_id)
        info = {n: found.get(n, 0) for n in new_identity.IDENTITIES}
        async with movement_delivery(session):
            await session.reply('identity_do_event', dict(
                event=new_identity.E_COUNT, errcode=new_identity.COUNT_OK, data=dict(count_info=info)))


ROUTES = {
    'new_identity_confirm_identity': Method(confirm, (2,), 'catalog'),
    'identity_get_all_count': Method(all_count, (0,), 'catalog'),
}
