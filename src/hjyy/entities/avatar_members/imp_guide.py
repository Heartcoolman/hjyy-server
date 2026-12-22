"""GuiderService:43–57 sends section and step numbers, never an owner ID."""
import time
from uuid import uuid4

from hjyy.services import guides
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def guide(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        props = player.actor.properties
        state = {k: props.snapshot_root(k, View.OWNER)
                 for k in ('base', 'guides', 'tasks_data', 'tasks_finish_map', 'jump')
                 if props.has_root(k)}
        cursor = player.guide_progress.for_epoch(player.view.epoch)
        dead = (getattr(player.combat, 'dead', False)
                or props.snapshot_root('attr', View.OWNER)['HP'] <= 0)
        try:
            changed = guides.apply(state, world.tw, player.actor.body.spaceno, cursor,
                                   name, args, time.time(), dead=dead)
        except guides.GuideError as exc:
            session.app.gaps.record('guide', name, str(exc), session=session)
            return
        if changed:
            def save(draft):
                draft['guides'] = state['guides']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        player.guide_progress = cursor
        if changed:
            async with movement_delivery(session):
                await world.flush_owner(player)
                if name == guides.FINISH:
                    await session.reply('guide_finish_back', args[0])
            await session.app.db.delivered(receipt)


ROUTES = {
    guides.START: Method(guide, (1,), 'catalog'),
    guides.STEP: Method(guide, (3,), 'catalog'),
    guides.FINISH: Method(guide, (1,), 'catalog'),
}
