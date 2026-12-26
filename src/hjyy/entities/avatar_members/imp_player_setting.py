"""Only the four reviewed dynamic PlayerSettingService calls."""
from uuid import uuid4

from hjyy.services import item_settings as settings
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from .registry import Method


async def set_items(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        props = player.actor.properties
        current = (props.snapshot_root(settings.DATA, View.OWNER)
                   if props.has_root(settings.DATA) else {})
        held = {row['No'] for _, row in item_entries(props.snapshot_root(NORMAL_BAG, View.OWNER))}
        try:
            result = settings.updated(world.tw, name, args, player.actor.body.level, held, current)
        except settings.SettingError as exc:
            session.app.gaps.record('item_setting', name, str(exc), session=session)
            return
        if result == current:
            return

        def save(draft):
            draft[settings.DATA] = result
            return name.encode('ascii')

        receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            await world.flush_owner(player)
            # TW imp_player_setting.py:19,23 dispatch E_CHANGE_YAOPIN. DrugPanel
            # (drug_panel.py:509) rereads the synced slots and ignores action.
            # Use the same unused Int placeholder as rpc_set_quick_drug_back.
            if name in ('rpc_set_drug_blood', 'rpc_set_drug_magic'):
                await session.reply(name + '_back', 0, 0)
        await world.app.db.delivered(receipt)


ROUTES = {name: Method(set_items, (settings.SIGNATURE[0],), 'catalog') for name in settings.CALLS}
