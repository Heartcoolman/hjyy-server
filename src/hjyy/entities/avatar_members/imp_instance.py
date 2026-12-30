"""Team dungeon entry, vote, roll and reward-count C2S handlers (TW 63.1.1.79).

Client evidence:
- `hexm/client/net/entities/avatar_members/imp_space.py` / `imp_instance.py` C2S sites,
  verified arities from `RpcCatalog` (all positional, zero keyword arguments):
  apply_enter_space(spaceno, spaceid, cntl_info), rpc_fuben_vote_result(vote_id, result),
  apply_exit_from_team_dungeon(), apply_back_to_fuben_space(space_id),
  rpc_roll_vote_result(vote_id, vote_type), instance_team_get_teammate_boss_reward_num().
- TaskService.jump_out_from_dungeon:1647 exits and disbands membership, :1651
  temporarily leaves via apply_quit_space(). InstanceService:63 removes a
  saved quest by scene, :383 chooses the team's normal reward mode.
- apply_enter_space also carries coach travel between open-world maps (services/coach.py).
"""
from hjyy.services import chapter, coach, p8_renwuzhi, p11_treasure_guild_war as wars, story_engine, visits
from hjyy.services.dungeon import ERR_ENTER_SPACE_OF_INVALID_SPACENO
from hjyy.services.tables import positive

from .registry import Method


def _manager(session):
    world = getattr(session.app, 'world', None)
    return getattr(world, 'dungeons', None) if world is not None else None


# space_common.create_space_ctrl:1860–1901 and main_player.py:923–927,979–983.
# Keep line/follow preferences inert. No server instance, team or override data.
_FLAGS = frozenset(('call_from_client', 'not_has_map_change', 'from_follow',
                    'allow_follow_enter', 'follow_leader_change_space',
                    'random_enter_sepline', 'force_enter_sepline'))


def normalize_control(control, *, coach_trip=False, story_trip=False):
    """imp_space.apply_enter_space:328–332 adds two booleans before dispatch.

    PropValue.ivalue encodes both booleans as 0/1. They confer no authority.
    Only a coach route consumes the position hint, checked against its own table.
    """
    if type(control) is not dict:
        return None
    route = {}
    for key, value in control.items():
        if key in _FLAGS:
            if type(value) not in (bool, int) or value not in (0, 1):
                return None
        elif key == 'require_max_sepline_no':
            if not positive(value):
                return None
        elif key == 'direction':
            # xiangshan_fishing_service:285 supplies yaw. navigate_manager:292
            # may pass the player's direction vector instead. Never use either.
            if not (type(value) in (float, int) and -3.4e38 <= value <= 3.4e38
                    or coach.valid_position(value)):
                return None
        elif (coach_trip or story_trip) and key == 'position':
            if value is not None and not coach.valid_position(value):
                return None
            # NavigateManager:268–292 can send the current pose or the task
            # pose for a drama. Only the server's table may choose the landing.
            if coach_trip:
                route[key] = value
        else:
            return None
    return route


async def handle(session, name, args):
    manager = _manager(session)
    if manager is None:
        return
    world = session.app.world
    if name == 'apply_enter_space':
        scene, sid, control = args
        if type(scene) is not int:
            return
        drama = (story_engine.drama_scene(world.tw, scene)
                 and scene in story_engine.drama_rooms(world.tw))
        control = normalize_control(control, coach_trip=coach.supported(world.tw, scene), story_trip=drama)
        if control is None:
            await session.reply('rpc_enter_space_back', scene, ERR_ENTER_SPACE_OF_INVALID_SPACENO, {})
            return
        args = (scene, sid, control)
    if await p8_renwuzhi.travel(session, name, args):
        return
    if hasattr(world, 'p11_team') and await world.p11_team.dummy.intercept(session, name, args):
        return
    if hasattr(world, 'p11_pve') and await world.p11_pve.intercept(session, name, args):
        return
    if name == 'apply_enter_space':
        spaceno, spaceid, cntl_info = args
        solo = session.app.world.piaomiaolu
        if spaceno == wars.CAVE_SPACE:
            player = world.players.get(session.entity.guid)
            if player and player.session is session and not spaceid:
                async with player.lock:
                    if (world.players.get(session.entity.guid) is player and session.state == 'IN_GAME'
                            and not world.visits.is_dungeon(player.actor.body.spaceno)
                            and not visits.occupied(world, player)):
                        await wars.enter_cave_locked(world, player)
        elif spaceno == world.tw.get('guild_sit_config', 588)['map_id']:
            await _guild_enter(world, session, spaceno, spaceid)
        elif drama:
            player = world.players.get(session.entity.guid)
            if player and player.session is session:
                async with player.lock:
                    if (session.state != 'IN_GAME' or world.players.get(session.entity.guid) is not player
                            or player.pending):
                        return
                    if (spaceid not in ('', b'', None)
                            or not await chapter.enter_drama_locked(world, player, 'task_inst', scene=spaceno)):
                        await session.reply('rpc_enter_space_back', spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO, {})
        elif coach.supported(world.tw, spaceno):
            await coach.enter(world, session, spaceno, spaceid, cntl_info)
        elif solo.supported(spaceno):
            if spaceid:
                return
            await solo.enter_space(session, spaceno)
        else:
            await manager.apply_enter(session, spaceno, spaceid, cntl_info)
    elif name in ('apply_exit_space', 'apply_quit_space'):
        # common_leave_wanfa.confirm_leave_dungeon:209 calls without arguments.
        if not await world.piaomiaolu.exit_player(session):
            player = world.players.get(session.entity.guid)
            if player and player.session is session:
                if manager.instance_for_player(player) is not None:
                    await manager.exit_player(session)
                    return
                async with player.lock:
                    if (world.players.get(session.entity.guid) is player and not player.pending
                            and player.actor.body.spaceno in story_engine.drama_rooms(world.tw)
                            and await chapter.enter_drama_locked(world, player, 'task_exit',
                                                                 scene=player.actor.body.spaceno, exiting=True)):
                        return
                    if (world.players.get(session.entity.guid) is player and not player.pending
                            and player.actor.body.spaceno in (
                                wars.CAVE_SPACE, wars.FORCE_SPACE,
                                world.tw.get('guild_sit_config', 588)['map_id'],
                                world.tw.get('zongmen_scene_birth_conf', 1)['space_no'])):
                        await world.visits.change(player, world.visits.home, reason='private_exit')
    elif name == 'rpc_fuben_vote_result':
        vote_id, result = args
        await manager.fuben_vote(session, vote_id, result)
    elif name == 'apply_exit_from_team_dungeon':
        await manager.exit_player(session, leave_team=True)
    elif name == 'instance_rm_save_point':
        await manager.remove_save(session, args[0])
    elif name == 'rpc_instance_set_team_reward_mode':
        await manager.set_reward_mode(session, *args)
    elif name == 'apply_back_to_fuben_space':
        space_id, = args
        await manager.back_to_space(session, space_id)
    elif name == 'rpc_roll_vote_result':
        vote_id, vote_type = args
        await manager.roll_vote(session, vote_id, vote_type)
    elif name == 'instance_team_get_teammate_boss_reward_num':
        await manager.teammate_boss_reward_num(session)
    elif name == 'space_wanfa_yesu_get_house_status':
        await manager.yesu(session)
    elif name == 'space_wanfa_yesu_try_enter_house':
        await manager.yesu(session, choose=True, room=args[0])


async def _guild_enter(world, session, scene, space_id):
    # guild_activity_handler._navigate_to_guild_task_npc:1122 sends the guild id.
    from hjyy.services import guild
    from hjyy.storage import guild as store
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return
    async with guild.guild_lock(world), player.lock:
        member = await world.app.db.chat(store.membership, session.char.id)
        if (not member or world.app.codec.wire(member[0]) != space_id
                or not guild.present(world, player) or player.pending or player.combat.dead
                or not player.travel or scene in session.missing_maps
                or world.visits.is_dungeon(player.actor.body.spaceno)
                or player.actor.body.spaceno == scene):
            return
        entry = world.scenes.entrance(scene)
        await world.visits.story_transfer(player, scene, entry['entrance'], float(entry['yaw'] or 0.0),
                                          'guild_enter', space_id=space_id)


ROUTES = {
    'apply_exit_space': Method(handle, (0,), 'catalog'),
    'apply_quit_space': Method(handle, (0,), 'catalog'),
    'instance_rm_save_point': Method(handle, (1,), 'catalog'),
    'rpc_instance_set_team_reward_mode': Method(handle, (3,), 'catalog'),
    'apply_enter_space': Method(handle, (3,), 'catalog'),
    'rpc_fuben_vote_result': Method(handle, (2,), 'catalog'),
    'apply_exit_from_team_dungeon': Method(handle, (0,), 'catalog'),
    'apply_back_to_fuben_space': Method(handle, (1,), 'catalog'),
    'rpc_roll_vote_result': Method(handle, (2,), 'catalog'),
    'instance_team_get_teammate_boss_reward_num': Method(handle, (0,), 'catalog'),
    'space_wanfa_yesu_get_house_status': Method(handle, (0,), 'catalog'),
    'space_wanfa_yesu_try_enter_house': Method(handle, (1,), 'catalog'),
}
