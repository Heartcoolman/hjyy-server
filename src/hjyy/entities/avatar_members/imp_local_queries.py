"""Owner-only TW reads in the offline realm. See docs/jinling_rpc.md.

The standalone realm has no regional competitions, land auctions, external
feeds or active world events. Empty collections describe that realm only.
"""
from .registry import Method
from hjyy.services import attribute_panel, p10_scene

NOT_OPEN = 109097  # common/errcode.ERR_PLAY_NOT_OPEN
# Each factory creates a private reply. No external services, rankings, rewards
# or auction lots are seeded. The two tournaments use the same TW constructor.
def _tournament():
    return dict(team_flag={}, team_results={}, team_details={}, rank_result=[], watch_info={})


READS = {
    'life_attr_fetch_attrs': ('life_attr_fetch_attrs_back', dict),
    'post_season_get_fair_lunjian_data': ('rpc_get_fair_lunjian_post_season_teams_back', _tournament),
    'post_season_get_lunjian_data': ('rpc_get_lunjian_post_season_teams_back', _tournament),
    'force_get_hof_data': ('rpc_force_get_hof_back', dict),
    'rank_get_shilizhan_season_data': ('rank_rpc_get_shilizhan_season_data', dict),
    'rpc_get_next_guild_battle2_competition_info': ('rpc_get_next_guild_battle2_competition_info_back', dict),
    'get_recommand_cc_hoster': ('rpc_get_recommand_cc_hoster_back', list),
    'get_recommand_luntan_red': ('rpc_get_recommand_luntan_red_back', dict),
    'rpc_request_airdrop_info': ('rpc_request_airdrop_info_back', dict),
}


async def read(session, name, args):
    if name == 'life_attr_fetch_attrs':
        world = session.app.world
        player = world.players.get(session.entity.guid) if world else None
        if player is None or player.session is not session:
            return
        # imp_life_attr:11 -> AttrService:83 dispatches this dict unchanged.
        await session.reply('life_attr_fetch_attrs_back',
                            attribute_panel.life_values(player.actor.properties, world.tw))
        return
    reply, empty = READS[name]
    await session.reply(reply, empty())


# imp_group:29 accepts only a dictionary. imp_formation:28–50 checks e_c
# before reading success fields; ZhenfaSkillService:207 uses event 11.
QUERY_FAILURES = {
    'rpc_get_next_guild_competition_info': lambda: ('rpc_get_next_guild_competition_info_back', {}),
    'rpc_formation_get_all_benefit_event': lambda: ('rpc_formation_operation_back', 11, NOT_OPEN, {}),
}


async def reject_query(session, name):
    await session.reply(*QUERY_FAILURES[name]())
    session.app.gaps.record('local_query', name, 'invalid_request', session=session)


def _delegate(session, owner, symbol):
    """Resolve server-owned helpers from the registry's compiled generation.

    Registry.reload does not replace sys.modules. Each member's own registered
    functions share its globals, including helpers without their own RPC.
    """
    methods = session.app.avatar_members.current.modules[owner]
    for method in methods.values():
        if method.handler.__module__ == __package__ + '.' + owner:
            return method.handler.__globals__[symbol]
    raise RuntimeError(f'No local handler for {owner}')


async def local(session, name, args):
    if name == 'rpc_get_next_guild_competition_info':
        if len(args) != 1 or type(args[0]) is not bytes:
            return await reject_query(session, name)
        await session.reply('rpc_get_next_guild_competition_info_back', {})
    elif name == 'big_home_get_sale_info':
        await session.reply('home2022_do_event', 2031, 0, dict(auction={}, lottery={},
                            auction_end_ts=0, auction_end_ts_each={}, lottery_end_ts=0))
    elif name == 'big_home_get_lottery_status':
        await session.reply('home2022_do_event', 2038, 0, dict(estate_id=''))
    elif name == 'rpc_guild_home_world_stop_offline_work':
        await session.reply('rpc_guild_home_world_stop_offline_work_back', 0, name + '_back', {})
    elif name == 'message_board_get_msg':
        key, = args
        prefix = b'fenzhi_task'
        valid = (type(key) is bytes and key.startswith(prefix)
                 and len(key) <= len(prefix) + 10 and key[len(prefix):].isdigit())
        data = dict(message_key=key, msg_data=[]) if valid else {}
        await session.reply('rpc_message_board_event',
                            dict(event=2, errcode=0 if valid else NOT_OPEN, data=data))
    elif name == 'npc_find_all_collections':
        await _delegate(session, 'imp_p9_jianghu', 'handle')(session, name, args)
    elif name == 'world_event_query_curr_stage_progress':
        await session.reply('rpc_world_event_query_curr_stage_progress', 0, {})
    elif name == 'rpc_formation_get_all_benefit_event':
        if (len(args) != 2 or type(args[0]) is not int or type(args[1]) is not int
                or args[1] not in (0, 1)):
            return await reject_query(session, name)
        await session.reply('rpc_formation_operation_back', 11, 0, dict(eid=args[0], benefit_events={}))
    elif name in ('weather_get_all_spaces_data', 'change_space_weather'):
        await p10_scene.request(session, name, args)
    elif name == 'radio_attention_fetch_rooms':
        await session.reply('radio_attention_fetch_rooms_back', 0, [])
    elif name == 'radio_get_room_info':
        await session.reply('radio_rpc_event', 110280, dict(event=20, data={}))
    elif name == 'rpc_get_privateparam':
        from hjyy.services.trial_charge import purchase
        await purchase(session, args[0])
    elif name == 'rpc_yigui_fetch_friend_event':
        await session.reply('rpc_yigui_fetch_friend_event_back', 0, [])
    elif name == 'mentor_pull_recruitment':
        from hjyy.services import p8_mentor
        await p8_mentor.handle(session, name, args)
    elif name == 'rpc_cloakroom_event':
        await _delegate(session, 'imp_outfits', 'cloakroom_event')(session, name, args)


async def notice(session, name, args):
    if name == 'rpc_bigjianghu_enter_space':
        player = session.app.world.players.get(session.entity.guid)
        if not player or player.session is not session:
            return
        scene = player.actor.body.spaceno
        if type(args[0]) is not int or args[0] != scene or player.pending:
            session.log('protocol', event='scene_notice_rejected', scene=scene)
            return
        session.log('protocol', event='scene_entered', scene=scene)
        await _delegate(session, 'imp_p9_jianghu', 'handle')(session, name, args)
    else:
        # No argument logging, retention or relay of process lists or telemetry.
        if name == 'sa_logger_cg_action':
            from hjyy.services.p8_renwuzhi import movie_exit
            movie_exit(session, args[0])
        session.app.counters['offline_telemetry_dropped'] += 1


ROUTES = {name: Method(read, (0,), 'catalog') for name in READS}
ROUTES.update({name: Method(local, arity, 'catalog') for name, arity in {
    'rpc_get_next_guild_competition_info': (1,), 'big_home_get_sale_info': (0, 1),
    'big_home_get_lottery_status': (0,), 'rpc_guild_home_world_stop_offline_work': (0,),
    'message_board_get_msg': (1,), 'npc_find_all_collections': (0,), 'world_event_query_curr_stage_progress': (0,),
    'rpc_formation_get_all_benefit_event': (2,), 'weather_get_all_spaces_data': (0, 1),
    'radio_attention_fetch_rooms': (0,), 'radio_get_room_info': (0,),
    'rpc_get_privateparam': (1,), 'rpc_yigui_fetch_friend_event': (0,),
    'mentor_pull_recruitment': (1,), 'rpc_cloakroom_event': (1,),
    'change_space_weather': (1,),
}.items()})
ROUTES.update({name: Method(notice, (n,), 'catalog') for name, n in {
    'rpc_bigjianghu_enter_space': 1, 'report_running_process': 1, 'rpc_sa_logger_fps': 3,
    'rpc_us_welfare_page_recomend_salog': 1,
    'sa_logger_client_common_log': 2, 'sa_logger_cg_action': 1,
}.items()})


async def sync(session, name, args):
    """Never dispatch a client-provided method name, entity id or transform."""
    from hjyy.services.tw_contracts import sync_event

    if name == 'gesture_sync':
        mode, data = args
        if type(data) is not dict:
            return
        if mode == b'relax_long_action_end' and not data:
            return await _publish(session, sync_event('GestureEnd'), {})
        if mode == b'relax_long_action' and data.get('mode') == mode:
            return await _gesture(session, data, mode)
        return

    target, positional, fields = args
    if (target != b'client_sync' or positional != [] or type(fields) is not dict
            or set(fields) != {'event', 'data'} or type(fields['event']) is not int
            or type(fields['data']) is not list):
        session.log('protocol', event='observer_sync_rejected', reason='envelope')
        return
    event = fields['event']
    if event == sync_event('GestureEnd') and fields['data'] in ([], [None], [{}]):
        return await _publish(session, event, {})
    if event == sync_event('EmotionEnd'):
        if fields['data'] in ([], [None], [{}]):
            return await _publish(session, event, {})
        if (len(fields['data']) == 1 and type(fields['data'][0]) is dict
                and set(fields['data'][0]) <= {'detach'}
                and _is_flag(fields['data'][0].get('detach', False))):
            payload = {'detach': True} if fields['data'][0].get('detach') else {}
            return await _publish(session, event, payload)
        session.log('protocol', event='observer_sync_rejected', reason='emotion_end_payload', sync=event)
        return
    if len(fields['data']) != 1 or type(fields['data'][0]) is not dict:
        return
    if event == sync_event('Levelup'):
        # growth.levelup publishes the effect only on a committed level change.
        data = fields['data'][0]
        if type(data.get('No')) is int and data == {'No': 44}:
            session.log('protocol', event='levelup_client_echo', sync=event)
        else:
            session.log('protocol', event='observer_sync_rejected', reason='levelup_payload', sync=event)
        return
    if event == sync_event('Gesture'):
        return await _gesture(session, fields['data'][0], b'special_idle')
    if event == sync_event('Emotion'):
        return await _emotion(session, fields['data'][0])
    if event == sync_event('JumpDes'):
        return await _publish(session, event, fields['data'][0])
    from hjyy.services import bath
    observer_sync = getattr(bath, 'observer_sync', None)
    if observer_sync is not None and await observer_sync(session, event, fields['data'][0]):
        return
    if event not in (sync_event('ChangePos'), sync_event('Run'), sync_event('RunStop')):
        session.log('protocol', event='observer_sync_rejected', reason='unsupported_event', sync=event)
        return
    await _publish(session, event, {})


def _is_flag(value):
    return type(value) is bool or (type(value) is int and value in (0, 1))


def _bounded_text(value, limit):
    return type(value) in (str, bytes) and len(value) <= limit


def _clean_var_data(value):
    if type(value) is not dict or len(value) > 32:
        return None
    cleaned = {}
    for k, v in value.items():
        if not _bounded_text(k, 64):
            return None
        if type(v) in (int, float, bool):
            if type(v) is float and not (v == v and abs(v) < 1e12):
                return None
            cleaned[k] = v
        elif _bounded_text(v, 128):
            cleaned[k] = v
        else:
            return None
    return cleaned


async def _emotion(session, data):
    # state_emotion.py:56 sends var_data, graph, anim, use_filter;
    # sync_emotion.py:19 also reads optional use_attach and attach_to_info.
    # Never forward attach_to_info.target_id (unverified entity reference).
    from hjyy.services.tw_contracts import sync_event
    allowed = {'var_data', 'graph', 'anim', 'use_filter', 'use_attach', 'attach_to_info'}
    if data.keys() - allowed:
        session.log('protocol', event='observer_sync_rejected', reason='emotion_keys',
                    sync=sync_event('Emotion'))
        return
    payload = {}
    for key in ('graph', 'anim'):
        if key in data:
            if not _bounded_text(data[key], 256):
                session.log('protocol', event='observer_sync_rejected', reason='emotion_text',
                            sync=sync_event('Emotion'))
                return
            payload[key] = data[key]
    for key in ('use_filter', 'use_attach'):
        if key in data:
            if not _is_flag(data[key]):
                session.log('protocol', event='observer_sync_rejected', reason='emotion_flag',
                            sync=sync_event('Emotion'))
                return
            payload[key] = bool(data[key])
    if 'var_data' in data:
        cleaned = _clean_var_data(data['var_data'])
        if cleaned is None:
            session.log('protocol', event='observer_sync_rejected', reason='emotion_var_data',
                        sync=sync_event('Emotion'))
            return
        payload['var_data'] = cleaned
    if 'attach_to_info' in data and data['attach_to_info']:
        session.log('protocol', event='observer_sync_rejected', reason='emotion_attach',
                    sync=sync_event('Emotion'))
        return
    await _publish(session, sync_event('Emotion'), payload)


async def _gesture(session, data, mode):
    from hjyy.services.tw_contracts import sync_event
    seed = data.get('seed')
    if (data.get('mode') == mode and type(seed) is int and 0 <= seed < 2**31
            and not data.keys() - {'mode', 'seed', 'ris_graph', 'ris_anim'}
            and not data.get('ris_graph') and not data.get('ris_anim')):
        await _publish(session, sync_event('Gesture'), dict(mode=mode, seed=seed))


async def _publish(session, event, payload):
    from hjyy.services.tw_contracts import sync_event
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.pending
                or session.state != 'IN_GAME' or player.combat.dead):
            return
        actor = player.actor
        if event == sync_event('ChangePos'):
            payload = dict(pos=list(actor.body.position), yaw=actor.body.yaw)
        if event == sync_event('JumpDes'):
            from hjyy.services.tables import position
            from hjyy.services.xianyu_roof import navigation
            jump = navigation(player)
            dest, flag = payload.get('dest'), payload.get('flag')
            now = getattr(session, 'frame_received_at', None)
            payload = jump.arm(player, payload, now=now) if jump else None
            if payload is None:
                session.log('protocol', event='observer_sync_rejected', reason='jump_destination',
                            sync=event, scene=actor.body.spaceno, nav=jump.nav if jump else None,
                            stage='jump_des', choice=flag if type(flag) is int else None,
                            candidates=[r.edge.nav for r in jump.candidates] if jump else [],
                            position=dest if type(dest) is list and position(tuple(dest)) else None,
                            on_land=player.air.on_land, jump_state=player.air.jump_state)
                return
        actor.sync(event, payload, owner=False)


ROUTES['call_other_clients'] = Method(sync, (0,), 'catalog', ('rpc_name', 'args', 'kwargs'))
ROUTES['gesture_sync'] = Method(sync, (2,), 'catalog')
