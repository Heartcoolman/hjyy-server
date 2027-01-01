"""Owner-bound TW dungeon and prologue movie acknowledgements."""
import time

from hjyy.protocol.entity_id import validate_client_id
from hjyy.services import chapter, chapter_rules as rules, qinggong
from hjyy.sync.schema import View
from .registry import Method


# cutscene_manager.py:2 CUTSCENE_GUIDER_END_POS. clean_up:598 sets position
# and yaw between start_local_move and stop_local_move only for scene15242.
END_POS, END_YAW = (130., -24., 181.), 2.6
START, STOP = 'rpc_start_cutscene', 'rpc_stop_cutscene'


def _eligible(world, player, movie):
    props, body = player.actor.properties, player.actor.body
    if (player.pending or player.combat.dead or props.snapshot_root('attr', View.OWNER)['HP'] <= 0
            or body.spaceno != rules.SHIP or movie.epoch != player.view.epoch
            or not world.app.config.auto_chapter or not player.travel):
        return False
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    item = tasks.get(movie.tid, {})
    done = props.snapshot_root(chapter.FINISHED, View.OWNER)
    if movie.number == rules.END:
        # The client may hand in 15250 before starting its fetch movie.
        return (done.get(rules.END) or
                item.get('No') == rules.END and item.get('state') == chapter.DOING)
    return (not player.air.active and not player.combat.forbid_move
            and item.get('No') == chapter.GLIDER and item.get('state') == chapter.DOING
            and not item.get(rules.DESTINATION) and done.get(15257)
            and rules.in_range(world.tw, world.tw.get('tasks', 15257), rules.DESTINATION,
                               body.spaceno, body.position))


async def prologue(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    number, client_id, *rest = args
    if (type(number) is not int or
            (name == START and (type(rest[0]) is not int or rest[0] < 0))):
        return
    now = getattr(session, 'frame_received_at', None)
    if now is None:
        now = time.monotonic()
    manager = getattr(world, 'dungeons', None)
    instance = manager.instance_for_player(player) if manager else None
    if instance and instance.flow:
        # CutsceneManager.start:158-159 and clean_up:619-620 echo the
        # instance callback unchanged. A receipt is not a kill or a trigger.
        async with player.lock:
            if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                    or manager.instance_for_player(player) is not instance or player.pending
                    or session.entity.wire_id not in instance.members_in_space or not player.travel):
                return
            air = player.air
            air.expire_playback(player, now)
            if name == START:
                if air.playback or player.combat.dead or not instance.flow.movie_notice(
                        player, number, client_id, start=True):
                    return
                if air.active:
                    await qinggong.cancel_flight_locked(world, player)
                air.play(player, number, client_id, now, flow=instance.flow)
            elif all(type(v) in (int, bool) and v in (0, 1) for v in rest):
                air.stop_playback(player, number, client_id, now, flow=instance.flow)
        return
    if number not in (chapter.GLIDER_SCENE, rules.END):
        return
    # CutsceneManager.init_cutscene_data:299 uses IdManager.genid for task scenes.
    try:
        validate_client_id(client_id)
    except ValueError:
        session.app.gaps.record('task', name, 'invalid_cutscene_id', session=session)
        return
    async with player.lock:
        movie = player.story_movie
        if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                or not movie or movie.number != number):
            return
        if not _eligible(world, player, movie):
            session.app.gaps.record('task', name, 'invalid_cutscene_context', session=session)
            return
        if name == START:
            # Leave a missed deadline for the locked chapter watchdog. A
            # late callback must not consume the task's exit recheck.
            if player.air.can_start_movie(movie, now):
                if player.air.active:
                    await qinggong.cancel_flight_locked(world, player)
                movie.client_id = client_id
                player.air.play(player, number, client_id, now)
            return
        skip, save = rest
        if (movie.client_id != client_id or type(skip) not in (int, bool) or skip not in (0, 1)
                or type(save) not in (int, bool) or save != 1
                or player.air.playback and now >= player.air.playback.deadline
                or not player.air.stop_playback(player, number, client_id, now)):
            session.app.gaps.record('task', name, 'unmatched_cutscene_end', session=session)
            return
        if not skip:
            player.watched_movies.add(number)
        player.story_movie = None
        if movie.number == rules.END:
            await world.visits.leave_ship(player)
            return
        # Consume once. finish_task_position still requires actual movement to
        # tasks[15259].target_position, which differs from this landing point.
        await world.transform_locked(player, END_POS, END_YAW, source='chapter_glider')


# CutsceneManager.start:159 and clean_up:620 send named arguments.
ROUTES = {
    START: Method(prologue, (0,), 'catalog', ('cutscene_no', 'cutscene_id', 'skill_id_interrupted')),
    STOP: Method(prologue, (0,), 'catalog', ('cutscene_no', 'cutscene_id', 'skip', 'save')),
}
