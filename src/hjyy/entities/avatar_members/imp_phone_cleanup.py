"""TW action cleanup. The client sends unequip and umbrella close independently."""
from uuid import uuid4

from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method

_LIFE = {'rpc_life_equip_unequip': 'life_equip_no',
         'rpc_life_equip_close_umbrella': 'life_equip_open_umbrella'}
_STAND = 'rpc_interactcom_stand_up'
_CLEAR = 'damage_stat_clear_self'


async def cleanup(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        props = player.actor.properties
        root = ('anqi_data' if name in _LIFE else
                'interactcom' if name == _STAND else 'damage_stat_data')
        current = props.snapshot_root(root, View.OWNER) if props.has_root(root) else {}
        if name in _LIFE:
            # AnqiService:131–133. Do not remove anything from an equipment bag.
            cleared = {_LIFE[name]: 0}
        elif name == _STAND:
            cleared = {'chair_info': {}}
        else:
            # DamageStat.clear_stat_detail_data and PeriodStat.reset.
            cleared = {'initiate_skill_data': {}, 'bear_data': {}}
            if current.get('xps'):
                cleared['xps'] = dict.fromkeys(current['xps'], 0)

        def reset(state):
            state.setdefault(root, {}).update(cleared)
            return name.encode('ascii')

        receipt = None
        # Absent TW fields already have these defaults. Do not create a
        # checkpoint just because the phone requests cleanup on login.
        if any(current.get(k, value) != value for k, value in cleared.items()):
            receipt = await world.change_locked(player, uuid4().hex, reset)
        if name == _CLEAR and hasattr(world, 'p11_team'):
            world.p11_team.clear_self(player)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            if name == _STAND:
                await session.reply('rpc_interactcom_stand_up_back', 0)
            elif name == _CLEAR:
                # DamageStatService:696–701 rereads both owner maps on this event.
                await session.reply('damage_stat_do_event',
                                    {'event': 'EVENT_SYNC_PLAYER_CLEAN_STAT', 'data': {}})
        if receipt:
            await world.app.db.delivered(receipt)
        session.log('protocol', event='avatar_cleanup', rpc_name=name, changed=bool(receipt))


ROUTES = {name: Method(cleanup, (0,), 'catalog') for name in (*_LIFE, _STAND, _CLEAR)}
