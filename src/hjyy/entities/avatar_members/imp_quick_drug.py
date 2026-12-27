"""TW quick-drug selection and choose-reward box opening."""
from uuid import uuid4

from hjyy.services import consumables, item_settings as settings, stacks
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from .registry import Method

_DEFAULTS = (False, 0.5, -1, -1, -1, -1)
_GROUPS = (
    ('rpc_set_drug_blood', 'drug_blood'),
    ('rpc_set_drug_magic', 'drug_magic'),
)


def _quick_drug_update(tw, drug_list, level, held, current):
    if type(drug_list) is not list or len(drug_list) not in (2, 3):
        return None
    # avatar/player_setting.get_quick_drug:68 has just HP and MP.
    # The optional trailing zero is padding, never a third item.
    if any(type(no) is not int for no in drug_list) or (len(drug_list) == 3 and drug_list[2] != 0):
        return None
    result = dict(current)
    for position, (name, _) in enumerate(_GROUPS):
        fields = settings.FIELDS[name]
        no = drug_list[position]
        if no != -1:
            if (no <= 0 or not settings._eligible(tw, settings.CALLS[name], no, level)
                    or (no not in held and no not in {current.get(k) for k in fields[2:]})):
                return None
        if not all(key in result for key in fields):
            for key, default in zip(fields, _DEFAULTS):
                result.setdefault(key, default)
        result[fields[2]] = no
        if no != -1:
            for key in fields[3:]:
                if result.get(key) == no:
                    result[key] = -1
    return result


async def set_quick_drug(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                or getattr(player, 'pending', False)):
            return
        props = player.actor.properties
        try:
            current = props.snapshot_root(settings.DATA, View.OWNER)
        except KeyError:
            current = {}
        if not isinstance(current, dict):
            current = {}
        try:
            bag = props.snapshot_root(NORMAL_BAG, View.OWNER)
        except KeyError:
            bag = {}
        held = {row['No'] for _, row in item_entries(bag)}
        body = getattr(player.actor, 'body', None)
        level = getattr(body, 'level', None)
        if type(level) is not int:
            level = props.snapshot_root('base', View.OWNER)['level']
        result = _quick_drug_update(world.tw, args[0], level, held, current)
        if result is None:
            async with movement_delivery(session):
                await session.reply('rpc_set_quick_drug_back', 0, stacks.BAD_ITEM)
            return
        receipt = None
        if result != current:
            def save(draft):
                draft[settings.DATA] = result
                return b'set_quick_drug'

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt is not None:
                await world.flush_owner(player)
            await session.reply('rpc_set_quick_drug_back', 0, 0)
        if receipt is not None:
            await world.app.db.delivered(receipt)


async def use_choose_reward(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                or getattr(player, 'pending', False)):
            return
        await consumables.use_choose_locked(world, player, args[0], args[1], args[2])


ROUTES = {
    'rpc_set_quick_drug': Method(set_quick_drug, (1,), 'catalog'),
    'rpc_use_stuff_multi_by_choose_reward': Method(use_choose_reward, (3,), 'catalog'),
}
