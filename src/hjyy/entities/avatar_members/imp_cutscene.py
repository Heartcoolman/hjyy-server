"""One owner-bound TW tutorial glider. Other cinematics do not move the player."""
from hjyy.protocol.entity_id import validate_client_id
from hjyy.services import chapter, chapter_rules as rules
from hjyy.sync.schema import View
from .registry import Method


# cutscene_manager.py:2 CUTSCENE_GUIDER_END_POS. clean_up:598 sets position
# and yaw between start_local_move and stop_local_move only for scene15242.
END_POS, END_YAW = (130., -24., 181.), 2.6
START, STOP = 'rpc_start_cutscene', 'rpc_stop_cutscene'


def _eligible(world, player, tid, epoch):
    props, body = player.actor.properties, player.actor.body
    if (player.pending or player.air.active or player.combat.forbid_move
            or body.spaceno != rules.SHIP or epoch != player.view.epoch
            or not world.app.config.auto_chapter or not player.travel):
        return False
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    item = tasks.get(tid, {})
    return (item.get('No') == chapter.GLIDER and item.get('state') == chapter.DOING
            and not item.get(rules.DESTINATION)
            and props.snapshot_root(chapter.FINISHED, View.OWNER).get(15257)
            and props.snapshot_root('attr', View.OWNER)['HP'] > 0
            and rules.in_range(world.tw, world.tw.get('tasks', 15257), rules.DESTINATION,
                               body.spaceno, body.position))


async def glider(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    number, client_id, *rest = args
    if type(number) is not int or number != chapter.GLIDER_SCENE:
        return
    # CutsceneManager.init_cutscene_data:299 uses IdManager.genid for task scenes.
    try:
        validate_client_id(client_id)
    except ValueError:
        session.app.gaps.record('task', name, 'invalid_cutscene_id', session=session)
        return
    async with player.lock:
        if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                or not player.glider):
            return
        tid, epoch, started = player.glider
        if not _eligible(world, player, tid, epoch):
            session.app.gaps.record('task', name, 'invalid_glider_context', session=session)
            return
        if name == START:
            if started is None and type(rest[0]) is int and rest[0] >= 0:
                player.glider = tid, epoch, client_id
            return
        skip, save = rest
        if (started != client_id or type(skip) not in (int, bool) or skip not in (0, 1)
                or type(save) not in (int, bool) or save != 1):
            session.app.gaps.record('task', name, 'unmatched_cutscene_end', session=session)
            return
        # Consume once. finish_task_position still requires actual movement to
        # tasks[15259].target_position, which differs from this landing point.
        player.glider = None
        await world.transform_locked(player, END_POS, END_YAW, source='chapter_glider')


# CutsceneManager.start:159 and clean_up:620 send named arguments.
ROUTES = {
    START: Method(glider, (0,), 'catalog', ('cutscene_no', 'cutscene_id', 'skill_id_interrupted')),
    STOP: Method(glider, (0,), 'catalog', ('cutscene_no', 'cutscene_id', 'skip', 'save')),
}
