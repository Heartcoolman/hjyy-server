"""TW sect requests (ZongMenService, ZongmenTaskHandler). server-only draft.

Arguments follow the client call sites: create_zongmen(name); change_name(name, free);
apply_enter_zongmen_space(); build_upgrade / cancel_upgrade(build_no, next_level);
bd_add / bd_dec / bd_change_work_strength(building_no, disciple_no, params) with params
{'strength'} or {'strength', 'is_change_work'}; try_fetch(task instance id);
batch_try_fetch(task_type_list, current_stage).

Replies: create and rename have *_back(e_c, back_rpc, info); building calls answer with
back_zongmen_building(data). Entry and task claims have no verified failure callback, so a refusal
is only recorded and a claim shows up through the owner property sync.
"""
from hjyy.services import zongmen, zongmen_buildings as buildings, zongmen_tasks as tasks
from hjyy.services.movement import MoveError, movement_delivery
from hjyy.services.zongmen_buildings import ERR_OK, Refused
from hjyy.storage import zongmen as store
from hjyy.sync.schema import View
from .registry import Method

CREATE_BACK = 'rpc_zongmen_create_zongmen_back'
RENAME_BACK = 'rpc_zongmen_change_name_back'
BUILDING_BACK = 'back_zongmen_building'
# zongmen_building_consts event names
EVENTS = {
    'rpc_zongmen_build_upgrade': 'e_zongmen_build_upgrade',
    'rpc_zongmen_build_cancel_upgrade': 'e_zongmen_build_cancel_upgrade',
    'rpc_zongmen_bd_add_disciple_work': 'e_zongmen_build_work_deploy_add',
    'rpc_zongmen_bd_dec_disciple_work': 'e_zongmen_build_work_deploy_dec',
    'rpc_zongmen_bd_change_work_strength': 'e_zongmen_build_work_change_stress',
}


def _text(value):
    if type(value) is not bytes:
        raise Refused(None, 'invalid_request')
    try:
        return value.decode('utf-8')
    except UnicodeDecodeError:
        raise Refused(None, 'invalid_request') from None


def _number(value):
    if type(value) is not int:
        raise Refused(None, 'invalid_request')
    return value


def _params(value):
    """Keep only the two keys the client sends; they are echoed back in data.paras.paras."""
    if type(value) is not dict:
        raise Refused(None, 'invalid_request')
    return {key: value[key] for key in ('strength', 'is_change_work')
            if type(value.get(key)) in (int, bool)}


async def _reply(session, world, player, method, *args):
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply(method, *args)


async def _create(session, world, player, args):
    name = _text(args[0])
    zongmen.check_name(name)
    server, character = session.app.config.server_id, session.char.id
    if await session.app.db.chat(store.name_taken, server, name, character):
        raise Refused(buildings.ERR_ZONGMEN_NAME_DUPLICATION, 'name_taken')
    zid, space_id = zongmen.new_ids()
    now = zongmen.clock()
    # nickname is not a persisted property, so it is read from the owner view here.
    owner = player.actor.properties.snapshot_root('base', View.OWNER)['nickname']

    def change(state):
        return zongmen.create(state, world.tw, name, hostnum=server, owner_name=owner, now=now,
                              zid=zid, space_id=space_id, normal_items=world.normal_items)

    def reserve(db, entity, _saved):
        store.claim_name(db, server, entity, name)

    try:
        receipt, result = await zongmen.commit(world, player, change, extra_commit=reserve)
    except store.NameTaken:
        raise Refused(buildings.ERR_ZONGMEN_NAME_DUPLICATION, 'name_taken') from None
    await zongmen.publish(world, player, receipt, result)
    await _reply(session, world, player, CREATE_BACK, ERR_OK, '',
                 zongmen.player_info(world, player))


async def _rename(session, world, player, args):
    name = _text(args[0])
    if type(args[1]) not in (bool, int) or args[1] not in (0, 1):
        raise Refused(None, 'invalid_request')
    zongmen.check_name(name)
    server, character = session.app.config.server_id, session.char.id
    if await session.app.db.chat(store.name_taken, server, name, character):
        raise Refused(buildings.ERR_ZONGMEN_NAME_DUPLICATION, 'name_taken')

    def change(state):
        zongmen.rename(state, world.tw, name, bool(args[1]))

    def reserve(db, entity, _saved):
        store.claim_name(db, server, entity, name)

    try:
        receipt, _ = await zongmen.commit(world, player, change, extra_commit=reserve)
    except store.NameTaken:
        raise Refused(buildings.ERR_ZONGMEN_NAME_DUPLICATION, 'name_taken') from None
    await session.app.db.delivered(receipt)
    await _reply(session, world, player, RENAME_BACK, ERR_OK, '',
                 zongmen.player_info(world, player))


async def _enter(session, world, player, args):
    try:
        await zongmen.enter_space(world, player)
    except MoveError as exc:
        raise Refused(None, str(exc) or 'transfer_failed') from None


def _building_args(name, args):
    """(positional values for the operation, reply fields)."""
    if name.endswith('_upgrade'):
        no, next_level = _number(args[0]), _number(args[1])
        return (no, next_level), {'building_no': no}
    no, disciple = _number(args[0]), _number(args[1])
    params = _params(args[2])
    fields = {'building_no': no, 'disciple_no': disciple, 'params': params}
    if name == 'rpc_zongmen_bd_dec_disciple_work':
        return (no, disciple), fields
    return (no, disciple, _number(params.get('strength'))), fields


async def _building(session, world, player, name, args):
    values, fields = _building_args(name, args)
    now = zongmen.clock()
    operation = {
        'rpc_zongmen_build_upgrade': lambda s: buildings.upgrade(s, world.tw, *values, now),
        'rpc_zongmen_build_cancel_upgrade': lambda s: buildings.cancel(s, world.tw, *values),
        'rpc_zongmen_bd_add_disciple_work': lambda s: buildings.add_work(s, world.tw, *values, now),
        'rpc_zongmen_bd_dec_disciple_work': lambda s: buildings.dec_work(s, world.tw, *values),
        'rpc_zongmen_bd_change_work_strength':
            lambda s: buildings.change_strength(s, world.tw, *values),
    }[name]

    def change(state):
        operation(state)
        return {'modified': tasks.mark(state, world.tw)}

    try:
        receipt, result = await zongmen.commit(world, player, change)
    except Refused as exc:
        if exc.code is not None:
            await session.reply(BUILDING_BACK,
                                zongmen.building_reply(EVENTS[name], exc.code, **dict(fields)))
        session.app.gaps.record('zongmen', name, exc.reason, session=session)
        return
    await zongmen.publish(world, player, receipt, result, result['modified'])
    data = zongmen.player_info(world, player)
    data['building_no'] = fields['building_no']
    if 'disciple_no' in fields:
        data.update(disciple_no=fields['disciple_no'], is_build_job=True)
    await _reply(session, world, player, BUILDING_BACK,
                 zongmen.building_reply(EVENTS[name], ERR_OK, data, **fields))


async def _claim(session, world, player, name, args):
    if name == 'rpc_try_fetch_zongmen_task_reward':
        tid = _text(args[0])

        def change(state):
            return tasks.claim(state, world.tw, tid, world.normal_items)
    else:
        types, stage = args[0], _number(args[1])
        if type(types) is not list:
            raise Refused(None, 'invalid_request')

        def change(state):
            return tasks.claim_batch(state, world.tw, types, stage, world.normal_items)

    receipt, result = await zongmen.commit(world, player, change)
    # No claim callback is declared: the finished lists, bag and instances sync as properties.
    await zongmen.publish(world, player, receipt, result)


_HANDLERS = {
    'rpc_zongmen_create_zongmen': (_create, 1, CREATE_BACK),
    'rpc_zongmen_change_name': (_rename, 2, RENAME_BACK),
    'rpc_zongmen_apply_enter_zongmen_space': (_enter, 0, None),
}
_CLAIMS = {'rpc_try_fetch_zongmen_task_reward': 1, 'rpc_batch_try_fetch_zongmen_task_reward': 2}


async def request(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        back = None
        try:
            # Apply upgrades that elapsed since the last request or login.
            await zongmen.settle_locked(world, player)
            if name in EVENTS:
                await _building(session, world, player, name, args)
            elif name in _CLAIMS:
                await _claim(session, world, player, name, args)
            else:
                handler, _, back = _HANDLERS[name]
                await handler(session, world, player, args)
        except Refused as exc:
            session.app.gaps.record('zongmen', name, exc.reason, session=session)
            if name in _CLAIMS and exc.reason in ('stock_full', 'bag_full', 'over_limit'):
                await session.reply('rpc_notice_pop', exc.code or 30, [])
            elif back is not None and exc.code is not None:
                await session.reply(back, exc.code, '', {})


ROUTES = {
    **{name: Method(request, (arity,), requires='catalog')
       for name, (_, arity, _) in _HANDLERS.items()},
    **{name: Method(request, (arity,), requires='catalog') for name, arity in _CLAIMS.items()},
    **{name: Method(request, (2,) if name.endswith('_upgrade') else (3,), requires='catalog')
       for name in EVENTS},
}
