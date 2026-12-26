"""TW 63.1.1.79. The four login routes are bound to Account at character selection."""
from hjyy.services import b4_scenes_team_login as svc, trade
from hjyy.services.p13_frozen_fallback import CLOSED
from hjyy.services.tables import positive
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.schema import View
from .registry import Method


async def handle(session, name, args):
    async with trade.actor(session) as player:
        if player is None:
            return
        world = session.app.world
        pid = session.entity.wire_id
        if name in svc.EVENTS:
            result = svc.conduct(world, player, name, args)
            if result['errcode'] == svc.OK:
                await svc.project_locked(world, player)
            return await session.reply('conduct_do_event', result)
        if name == 'rpc_check_cutscene_in_team':
            return await session.reply(name + '_back', svc.watched(world, pid, args[0]))
        if name == 'call_other_team_members':
            # SyncMainPlayer:84-85. The only callers (movie_service:741-766)
            # change director effects. Gathering uses conduct_team('gather').
            target, positional, fields = args
            if (target == b'client_sync' and positional == [] and type(fields) is dict
                    and set(fields) == {'event', 'data'} and type(fields['event']) is int
                    and fields['event'] == sync_event('MovieEffect')):
                session.log('world', event='frozen_feature_rejected', rpc_name=name,
                            category_name='movie')
                return await session.reply('rpc_notice_pop', CLOSED, [])
            session.log('protocol', event='team_sync_rejected', rpc_name=name)
            return
        props = player.actor.properties
        if name == 'match_waiting_quit':
            waiting = props.snapshot_root('match', View.OWNER).get('match_waiting_scene')
            scene = player.actor.body.spaceno
            if scene in world.tw.rows['waiting_match_param']:
                # scene_info[12102].out_space_no is the configured world exit.
                dest = world.tw.get('scene_info', scene)['out_space_no']
                landing = world.scenes.entrance(dest)
                await world.visits.story_transfer(player, dest, landing['entrance'],
                                                  landing['yaw'] or 0., 'match_waiting_quit')
            if waiting:
                await world.p11_team.commit(player, lambda data: svc.quit_waiting(data, world.tw))
            return
        task, = args
        if not positive(task) or task not in world.tw.rows['team_task']:
            return
        like = name == 'rpc_add_team_like_tag'
        if like != (task in props.snapshot_root('team_tag', View.OWNER)['like_list']):
            await world.p11_team.commit(player, lambda data: svc.set_like(data, task, like))


ROUTES = {
    **{name: Method(svc.account, (arity,), 'catalog') for name, arity in svc.ACCOUNT.items()},
    **{name: Method(handle, (arity,), 'catalog') for name, arity in {
        'conduct_clean_all_targets': 0, 'conduct_clean_target': 1, 'conduct_target': 2,
        'conduct_team': 1, 'match_waiting_quit': 0, 'rpc_add_team_like_tag': 1,
        'rpc_delete_team_like_tag': 1,
    }.items()},
    'rpc_check_cutscene_in_team': Method(handle, (0,), 'catalog', ('cutscene_no',)),
    'call_other_team_members': Method(handle, (0,), 'catalog', ('rpc_name', 'args', 'kwargs')),
}
