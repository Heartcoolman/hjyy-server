"""GuiderService:43–57 sends section and step numbers, never an owner ID."""
import time
from uuid import uuid4

from hjyy.services import guides
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


def _trace(session, tw, name, args, result):
    """Only log identifiers that belong to the reviewed mobile guide tables."""
    if not args or type(args[0]) is not int:
        return
    row = tw.rows['guider_section'].get(args[0])
    if not row or row.get('id') != args[0]:
        return
    fields = {'section': row['id']}
    if row.get('pre_finished_guide'):
        fields['prerequisite'] = row['pre_finished_guide']
    if name == guides.STEP and len(args) == 3:
        step, start = args[1:]
        bounds = row.get('period_range', ())
        if (type(step) is int and len(bounds) == 2 and bounds[0] <= step <= bounds[1]
                and tw.rows['guider_task'].get(step, {}).get('id') == step):
            fields['step'] = step
        if type(start) is int and start in (0, 1):
            fields['phase'] = 'begin' if start else 'end'
    session.log('protocol', event='guide_transition', rpc_name=name, result=result, **fields)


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
                                   name, args, time.time(), dead=dead,
                                   auto_chapter=world.app.config.auto_chapter)
        except guides.GuideError as exc:
            session.app.gaps.record('guide', name, str(exc), session=session)
            _trace(session, world.tw, name, args, str(exc))
            return
        if changed:
            def save(draft):
                draft['guides'] = state['guides']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        player.guide_progress = cursor
        _trace(session, world.tw, name, args, 'saved' if changed else 'no_write')
        if changed:
            async with movement_delivery(session):
                await world.flush_owner(player)
                if name == guides.FINISH:
                    await session.reply('guide_finish_back', args[0])
            await session.app.db.delivered(receipt)


async def finish_all_guide(session, name, args):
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
                 for k in ('base', 'guides')
                 if props.has_root(k)}
        cursor = player.guide_progress.for_epoch(player.view.epoch)
        changed = guides.finish_all(state, world.tw, cursor, time.time())
        receipt = None
        if changed:
            def save(draft):
                draft['guides'] = state['guides']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        player.guide_progress = cursor
        session.log('protocol', event='guide_transition', rpc_name=name,
                    result='saved' if changed else 'no_write')
        if changed:
            async with movement_delivery(session):
                await world.flush_owner(player)
            await session.app.db.delivered(receipt)


ROUTES = {
    guides.START: Method(guide, (1,), 'catalog'),
    guides.STEP: Method(guide, (3,), 'catalog'),
    guides.FINISH: Method(guide, (1,), 'catalog'),
    guides.FINISH_ALL: Method(finish_all_guide, (0,), 'catalog'),
}
