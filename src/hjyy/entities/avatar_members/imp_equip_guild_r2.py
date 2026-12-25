"""Round-two TW playtest routes: guild stub pull, equipment rebuild and 传世. server-only draft.

C2S / S2C from the 63.1.1.79 client:
- GuildService._guild_pull_data: rpc_guild_pull_stub_data(pull_pinfo=, reason=, bank_type_list=);
  GuildCashTree._seek_nodes sends only pull_pinfo and reason. imp_guild.py:49 receives
  rpc_guild_pull_stub_data_back(e_c, back_rpc, info), merges __cc_guild__ and forwards to
  GuildService.<back_rpc>(e_c, info), which reads info['__para__'].
- EquipStudioService.equip_rebuild/equip_rebuild_confirm; imp_equips.py:20
  rpc_equip_studio(event, err, data) calls rpc_<event>.
- EquipAttrService.equip_chuanshi: rpc_cs_equip(equip_id); imp_equip_attr.py:158
  rpc_cs_equip_back(action, e_c, e_id).
"""
import random
from uuid import uuid4

from hjyy.services import equip_growth, equip_rebuild, guild
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method

PULL = 'rpc_guild_pull_stub_data'
PULL_KEYS = ('pull_pinfo', 'reason', 'bank_type_list')


async def pull_stub_data(session, name, args):
    """Always answer: without a reply the client asks again on every trigger."""
    world, player = guild.actor(session)
    if player is None:
        return
    back = name + '_back'
    # Values arrive in PULL_KEYS order. The cash tree omits the last one.
    para = dict(zip(PULL_KEYS, args))
    async with guild.guild_lock(world):
        if guild.actor(session)[1] is not player:
            return
        if not guild.ready(player):
            guild.gap(session, name, 'schema_not_integrated')
            return await guild.refuse(world, player, back, guild.PARA,
                                      {'__para__': para, '__cc_guild__': {}})
        pid = session.char.id
        if await world.app.db.chat(guild.store.membership, pid) is None:
            await guild.refresh(world, player)
            return await guild.refuse(world, player, back, guild.NO_GUILD_DATA,
                                      {'__para__': para, '__cc_guild__': {}})
        data = await guild.viewer_data(world, pid)
        await guild.send(world, player, back, guild.OK, dict(data, __para__=para))


async def operate_equip(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        draft = player.actor.properties.snapshot(View.STORE)
        # school is not persisted in the STORE view. Eligibility checks need it.
        draft['base']['school'] = session.char.school
        if name == 'equip_rebuild':
            err = equip_rebuild.preview(draft, world.tw, *args,
                                        rng=random.Random(random.getrandbits(64)))
        elif name == 'equip_rebuild_confirm':
            err = equip_rebuild.confirm(draft, world.tw, *args)
        else:
            err = equip_rebuild.chuanshi(draft, world.tw, *args)
        receipt = None
        if not err:
            def save(state):
                # draft already holds the result. Copy bags, gold and spent stacks only.
                equip_growth._commit(state, draft)
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            # Both client panels re-read the item, so sync properties first.
            if receipt:
                await world.flush_owner(player)
            if name == 'rpc_cs_equip':
                action = equip_growth.FAILED if err else equip_growth.SUCCEED
                await session.reply('rpc_cs_equip_back', action, err, args[0])
            else:
                await session.reply('rpc_equip_studio', name.removeprefix('equip_'), err, {})
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {
    PULL: Method(pull_stub_data, (0,), 'catalog', PULL_KEYS,
                 alternatives=((0, PULL_KEYS[:2]),)),
    'equip_rebuild': Method(operate_equip, (2,), 'catalog'),
    'equip_rebuild_confirm': Method(operate_equip, (1,), 'catalog'),
    'rpc_cs_equip': Method(operate_equip, (1,), 'catalog'),
}
