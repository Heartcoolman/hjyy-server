"""Equipment repair and decompose routes. server-only draft.

C2S: EquipStudioService.repair:78 sends equip_repair(eid, repair_type, repair_all);
StuffService sends rpc_decompose_stuff(ID, num, idx) and
rpc_decompose_multi_stuffs(IDs[, counts]).
S2C: imp_equips.rpc_equip_studio(event, err, d) calls rpc_<event>;
imp_stuffs.rpc_stuff_operation_back(action, err, extra);
imp_equip_attr.rpc_clear_equip_by_decompose_back(err, {'stuffs': {no: count}}).
"""
from contextlib import asynccontextmanager
import random
from uuid import uuid4

from hjyy.services import bag_decompose, equip_repair
from . import imp_p10_shenbing
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


@asynccontextmanager
async def _locked(session):
    """Yield (player, detached STORE state) under the character lock, or None."""
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        yield None
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            yield None
            return
        yield player, player.actor.properties.snapshot(View.STORE)


async def _commit(world, player, operation, change):
    # The STORE draft lacks derived fields, so replay the change on the live
    # transaction state. The lock keeps both inputs equal.
    def apply(state):
        change(state)
        return operation

    return await world.change_locked(player, uuid4().hex, apply)


async def repair(session, name, args):
    world = session.app.world
    async with _locked(session) as held:
        if held is None:
            return
        player, draft = held
        eid, repair_type, repair_all = args
        seed = random.getrandbits(64)

        def change(state):
            return equip_repair.repair(state, world.tw, eid, repair_type, repair_all,
                                       rng=random.Random(seed))

        err, data = change(draft)
        receipt = None
        if err == equip_repair.OK:
            receipt = await _commit(world, player, b'equip_repair', change)
        async with movement_delivery(session):
            # repair_handler._on_repair_back reads the synced durability first.
            if receipt is not None:
                await world.flush_owner(player)
            await session.reply('rpc_equip_studio', 'repair', err, data)
        if receipt is not None:
            await session.app.db.delivered(receipt)


async def decompose(session, name, args):
    if await imp_p10_shenbing.try_shared(session, name, args):
        return
    world = session.app.world
    async with _locked(session) as held:
        if held is None:
            return
        player, draft = held
        if name == 'rpc_decompose_stuff':
            action = bag_decompose.SINGLE
            result = bag_decompose.decompose_one(world, draft, args[0], args[1])
        else:
            action = bag_decompose.MULTI
            result = bag_decompose.decompose_many(world, draft, *args)
        if result.gap:
            session.app.gaps.record('decompose', str(result.item_no), result.gap, session=session)
        receipt = None
        if result.err == bag_decompose.OK:
            receipt = await _commit(world, player, name.encode('ascii'), result.commit)
        extra = {}
        if action == bag_decompose.SINGLE and result.item_no is not None:
            extra['No'] = result.item_no
        elif action == bag_decompose.MULTI and result.err == bag_decompose.OK:
            # TW bag_batch_type:499,554,627 (also :911). Only a source No
            # in _stuff_nos releases _is_operating. One callback per batch.
            extra['stuff_no'] = result.item_no
        async with movement_delivery(session):
            if receipt is not None:
                await world.flush_owner(player)
            await session.reply('rpc_stuff_operation_back', action, result.err, extra)
            # imp_notice:15, text_msg[152216] takes one string. 105082
            # alone only says that the equipment cannot be dismantled.
            if result.gap == 'socketed_equipment':
                await session.reply('rpc_notice_pop', 152216, ['請先取下裝備上的寶石或銘綴，再進行分解。'])
            elif result.gap == 'equipment_refund_unverified':
                await session.reply('rpc_notice_pop', 152216, ['此裝備的培養材料暫無法返還，已取消分解。'])
            if result.returned:
                await session.reply('rpc_clear_equip_by_decompose_back',
                                    bag_decompose.OK, {'stuffs': result.returned})
        if receipt is not None:
            await session.app.db.delivered(receipt)


ROUTES = {
    'equip_repair': Method(repair, (3,), 'catalog'),
    'rpc_decompose_stuff': Method(decompose, (3,), 'catalog'),
    'rpc_decompose_multi_stuffs': Method(decompose, (1, 2), 'catalog'),
}
