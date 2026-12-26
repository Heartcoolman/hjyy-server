"""StuffService.equip_stuff:1388 and EquipService.take_off_equip:815 send one ID."""
from uuid import uuid4

from hjyy.services import equipment
from hjyy.services.chapter import instance_key
from hjyy.services.movement import movement_delivery
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from . import imp_p10_shenbing
from .registry import Method


async def equip(session, name, args):
    if await imp_p10_shenbing.try_shared(session, name, args):
        return
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        state = player.actor.properties.snapshot(View.STORE)
        state['base']['school'] = session.char.school
        removing = name == 'rpc_take_off_equip'
        try:
            equipment.move(state, world.tw, instance_key(args[0]), remove=removing)
        except FieldError as exc:
            session.app.gaps.record('equipment', name, exc.reason, session=session)
            return

        def save(data):
            for root in (equipment.BAG, equipment.WORN):
                data[root] = state[root]
            return b'equipment'

        receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            await world.flush_owner(player)
            # imp_equips:24, imp_stuffs:14, StuffService.rpc_callback:219.
            # stuff_consts.ACTION_EQUIP_STUFF=3, common/errcode.ERR_OK=0.
            if removing:
                await session.reply('rpc_equip_take_off', 0)
            else:
                await session.reply('rpc_stuff_operation_back', 3, 0, {})
        await session.app.db.delivered(receipt)


ROUTES = {name: Method(equip, (1,), 'catalog') for name in ('rpc_equip_stuff', 'rpc_take_off_equip')}
