"""TW sect recruitment and cultivation requests. server-only draft.

The ten founding and building routes stay in imp_zongmen.

Arguments follow the client call sites: place_flag(stuff, part, [x, y], is_free, saiji),
draw_card_multi(part, positions, stuff, is_free, saiji), get_card(part, ids, saiji),
get_accumulative_reward(limit), get_bao_di(saiji, part), place_flag_for_limit(pool, stuff, [x, y]),
draw_card_multi_for_limit(pool, positions, stuff), get_card_for_limit(area, ids),
get_limit_reward(pool), pull_stub_data(reason), card_upgrade(card), card_resolve({card: num}),
open_random_box(stuff, num, is_multi), open_optional_box(stuff, card), skill_unlock/upgrade(skill,
card), skill_reset(skill), allocate_potential(card, {attr: points}), reset_potential(card),
level_up_star(card, star, is_high), revert_star(card), equip_skill(card, skill, slot),
disciple_skill_upgrade(card, slot, level), skill_degrade/decompose(card, slot).

Replies: recruitment answers with zong_meng_draw_card_do_event(err, event, data); collection
requests with *_back(err) or box *_back(err, data); disciple requests and pull_stub_data with
*_back(e_c, back_rpc, info), where info is the full sect snapshot.
"""
from hjyy.services import (zongmen, zongmen_buildings as buildings, zongmen_cultivate as cultivate,
                           zongmen_draw as draw)
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.zongmen_buildings import ERR_OK, Refused
from hjyy.sync.schema import View
from hjyy.sync.zongmen import OBJ
from hjyy.sync.zongmen_draw import BAG, CARDS, DRAW, SKILLS
from .registry import Method

DRAW_EVENT = 'zong_meng_draw_card_do_event'
OBTAIN = 'rpc_zongmen_card_obtain_inform'


def _number(value):
    if type(value) is not int:
        raise Refused(draw.ERR_PARAMS, 'invalid_request')
    return value


def _season(world, player, now):
    props = player.actor.properties
    obj = props.snapshot_root(OBJ, View.STORE) if props.has_root(OBJ) else {}
    return zongmen.active_season(world.tw, obj.get('hostnum', world.app.config.server_id), now)


async def _commit(world, player, operation):
    """Run one operation, move sect stuff to its tab and send the owner projection."""
    sect_bag = BAG in player.actor.properties.schema.children

    def change(state):
        result = operation(state)
        draw.relocate(state, world.tw, sect_bag)
        return result

    receipt, result = await zongmen.commit(world, player, change)
    await zongmen.publish(world, player, receipt, result, result.get('modified', ()))
    return result


async def _send(session, world, player, method, *args):
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply(method, *args)


# Recruitment: name -> (arity, event, operation(args, state, context))

def _place(args, state, ctx):
    return draw.place(state, ctx['tw'], _number(args[0]), _number(args[1]), [args[2]], args[3],
                      args[4], season=ctx['season'], now=ctx['now'])


def _multi(args, state, ctx):
    return draw.place(state, ctx['tw'], _number(args[2]), _number(args[0]), args[1], args[3],
                      args[4], season=ctx['season'], now=ctx['now'])


def _claim(args, state, ctx):
    return draw.claim(state, ctx['tw'], _number(args[0]), args[1], args[2], season=ctx['season'],
                      now=ctx['now'])


def _cumulative(args, state, ctx):
    return draw.accumulative_reward(state, ctx['tw'], args[0], season=ctx['season'],
                                    normal_items=ctx['items'])


def _pity(args, state, ctx):
    return draw.pity(state, ctx['tw'], args[0], _number(args[1]), season=ctx['season'],
                     now=ctx['now'])


def _place_limit(args, state, ctx):
    return draw.place_limit(state, ctx['tw'], _number(args[0]), [args[2]], _number(args[1]),
                            season=ctx['season'], now=ctx['now'])


def _multi_limit(args, state, ctx):
    return draw.place_limit(state, ctx['tw'], _number(args[0]), args[1], _number(args[2]),
                            season=ctx['season'], now=ctx['now'])


def _claim_limit(args, state, ctx):
    return draw.claim_limit(state, ctx['tw'], _number(args[0]), args[1], season=ctx['season'],
                            now=ctx['now'])


def _limit_reward(args, state, ctx):
    return draw.limit_reward(state, ctx['tw'], _number(args[0]), season=ctx['season'],
                             now=ctx['now'], normal_items=ctx['items'])


_DRAWS = {
    'rpc_zongmen_place_flag': (5, draw.EVENT_FLAG, _place),
    'rpc_zongmen_draw_card_multi': (5, draw.EVENT_FLAG_ALL, _multi),
    'rpc_zongmen_draw_card_get_card': (3, draw.EVENT_GET_CARD, _claim),
    'rpc_zongmen_draw_card_get_accumulative_reward': (1, draw.EVENT_GET_REWARD, _cumulative),
    'rpc_zongmen_draw_get_bao_di': (2, draw.EVENT_GET_BAODI, _pity),
    'rpc_zongmen_place_flag_for_limit': (3, draw.EVENT_FLAG_FOR_LIMIT, _place_limit),
    'rpc_zongmen_draw_card_multi_for_limit': (3, draw.EVENT_FLAG_ALL_FOR_LIMIT, _multi_limit),
    'rpc_zongmen_draw_card_get_card_for_limit':
        (2, draw.EVENT_GET_CARD_FOR_LIMIT, _claim_limit),
    'zongmen_draw_card_get_limit_reward': (1, draw.EVENT_GET_LIMIT_REWARD, _limit_reward),
}


def _event_data(event, result):
    if event in (draw.EVENT_FLAG, draw.EVENT_FLAG_FOR_LIMIT):
        return {'flag_id': result['flag_ids'][0]}
    if event in (draw.EVENT_GET_CARD, draw.EVENT_GET_CARD_FOR_LIMIT):
        return {'attr_diff': {}, 'flag_id_to_data': result['flag_id_to_data']}
    if event == draw.EVENT_GET_BAODI:
        return {'card_id': result['card_id'], 'is_zhuan_hua': result['is_zhuan_hua']}
    return {}


async def _draw(session, world, player, name, args):
    _, event, operation = _DRAWS[name]
    now = zongmen.clock()
    context = {'tw': world.tw, 'now': now, 'season': _season(world, player, now),
               'items': world.normal_items}
    result = await _commit(world, player, lambda state: operation(args, state, context))
    await _send(session, world, player, DRAW_EVENT, draw.ERR_OK, event, _event_data(event, result))
    if result.get('informs'):
        await session.reply(OBTAIN, result['informs'])


# Collection: name -> (arity, operation(args, state, context))

def _upgrade_card(args, state, ctx):
    return cultivate.card_upgrade(state, ctx['tw'], args[0])


def _resolve_card(args, state, ctx):
    return cultivate.card_resolve(state, ctx['tw'], args[0], ctx['items'])


def _unlock_skill(args, state, ctx):
    return cultivate.skill_unlock(state, ctx['tw'], args[0], args[1])


def _upgrade_skill(args, state, ctx):
    return cultivate.skill_upgrade(state, ctx['tw'], args[0], args[1])


def _reset_skill(args, state, ctx):
    return cultivate.skill_reset(state, ctx['tw'], args[0])


def _random_box(args, state, ctx):
    return cultivate.open_random_box(state, ctx['tw'], args[0], args[1], season=ctx['season'],
                                     now=ctx['now'])


def _optional_box(args, state, ctx):
    return cultivate.open_optional_box(state, ctx['tw'], args[0], args[1], season=ctx['season'],
                                       now=ctx['now'])


_COLLECTION = {
    'rpc_zongmen_card_upgrade': (1, _upgrade_card),
    'rpc_zongmen_card_resolve': (1, _resolve_card),
    'rpc_zongmen_skill_unlock': (2, _unlock_skill),
    'rpc_zongmen_skill_upgrade': (2, _upgrade_skill),
    'rpc_zongmen_skill_reset': (1, _reset_skill),
    'rpc_zongmen_card_open_random_box': (3, _random_box),
    'rpc_zongmen_card_open_optional_box': (2, _optional_box),
}
_BOXES = {'rpc_zongmen_card_open_random_box': ('card_list', 'dizilevel', 'card_zhuan_hua'),
          'rpc_zongmen_card_open_optional_box': ('card_no', 'dizilevel', 'card_zhuan_hua')}


async def _collection(session, world, player, name, args):
    operation = _COLLECTION[name][1]
    now = zongmen.clock()
    context = {'tw': world.tw, 'now': now, 'season': _season(world, player, now),
               'items': world.normal_items}
    result = await _commit(world, player, lambda state: operation(args, state, context))
    data = [{key: result[key] for key in _BOXES[name]}] if name in _BOXES else []
    await _send(session, world, player, f'{name}_back', ERR_OK, *data)
    if result.get('informs'):
        await session.reply(OBTAIN, result['informs'])


# Disciples: name -> (arity, operation)

_DISCIPLES = {
    'rpc_zongmen_disciple_allocate_potential': (2, cultivate.allocate_potential),
    'rpc_zongmen_disciple_reset_potential': (1, cultivate.reset_potential),
    'rpc_zongmen_disciple_level_up_star': (3, cultivate.level_up_star),
    'rpc_zongmen_disciple_revert_star': (1, cultivate.revert_star),
    'rpc_zongmen_disciple_equip_skill': (3, cultivate.equip_skill),
    'rpc_zongmen_disciple_skill_upgrade': (3, cultivate.disciple_skill_upgrade),
    'rpc_zongmen_disciple_skill_degrade': (2, cultivate.skill_degrade),
    'rpc_zongmen_disciple_skill_decompose': (2, cultivate.skill_decompose),
}


async def _disciple(session, world, player, name, args):
    operation = _DISCIPLES[name][1]
    await _commit(world, player, lambda state: operation(state, world.tw, *args))
    await _send(session, world, player, f'{name}_back', ERR_OK, '',
                zongmen.player_info(world, player))


# Sect snapshot -------------------------------------------------------------------------------

PULL = 'rpc_zongmen_pull_stub_data'


async def _pull(session, world, player, name, args):
    reason = args[0].decode('utf-8', 'replace') if type(args[0]) is bytes else args[0]
    if type(reason) not in (str, int):
        raise Refused(None, 'invalid_request')
    props = player.actor.properties
    obj = props.snapshot_root(OBJ, View.STORE) if props.has_root(OBJ) else {}
    if not obj:
        raise Refused(buildings.ERR_ZONGMEN_NO_ZONGMEN_DATA, 'no_zongmen')
    if BAG in props.schema.children and props.has_root(NORMAL_BAG):
        bag = props.snapshot_root(NORMAL_BAG, View.STORE)
        if any(draw.is_sect_item(world.tw, item['No']) for _, item in item_entries(bag)):
            await _commit(world, player, lambda state: {})
    skills = props.snapshot_root(SKILLS, View.STORE) if props.has_root(SKILLS) else None
    bag = props.snapshot_root(BAG, View.STORE) if props.has_root(BAG) else None
    await _send(session, world, player, f'{PULL}_back', ERR_OK, '',
                zongmen.pull_stub_data(world.tw, obj, world.app.codec, reason, skills=skills, bag=bag))


async def _fail(session, name, code):
    if name in _DRAWS:
        await session.reply(DRAW_EVENT, code, _DRAWS[name][1], {})
    elif name in _COLLECTION:
        await session.reply(f'{name}_back', code, *([{}] if name in _BOXES else []))
    else:
        await session.reply(f'{name}_back', code, '', {})


_KINDS = ((_DRAWS, _draw), (_COLLECTION, _collection), (_DISCIPLES, _disciple),
          ({PULL: (1,)}, _pull))
_HANDLERS = {name: handler for table, handler in _KINDS for name in table}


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
        children = player.actor.properties.schema.children
        if any(root not in children for root in (DRAW, CARDS, SKILLS)):
            session.app.gaps.record('zongmen', name, 'root_not_declared', session=session)
            return
        try:
            await zongmen.settle_locked(world, player, pulling=name == PULL)
            await _HANDLERS[name](session, world, player, name, args)
        except Refused as exc:
            session.app.gaps.record('zongmen', name, exc.reason, session=session)
            if exc.code is not None:
                await _fail(session, name, exc.code)


ROUTES = {name: Method(request, (entry[0],), requires='catalog')
          for table, _ in _KINDS for name, entry in table.items()}
