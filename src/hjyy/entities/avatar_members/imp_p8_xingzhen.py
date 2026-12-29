"""浮生星阵 (renwuzhi) + 紫微斗数 (ziwei) C2S routes at TW 63.1.1.79.

server-only draft. Client evidence for every argument list and callback name:
- imp_ziwei_doushu.py declares ziwei_do_event(Dict) reading
  {errcode, event, data}; upgrade/break take (1,) / (0,).
- imp_renwuzhi_draw_card.py declares rpc_persona_drawcard_draw(Dict) reading
  event / e_c / data; the draw RPCs take pool_index, extra_param
  ({'reject_stuff': stuff}) for once/ten, pool_index for 100, and claim
  arguments (see services/p8_renwuzhi.py). rpc_renwuzhi_card_obtain_inform is
  (Str card_id, Int card_no, Int count, Bool is_new), one call per obtained
  card, sent after the draw answer.
- imp_renwuzhi_card.py declares rpc_renwuzhi_card_{enhance,rankup,resolve,
  inherit,refine,refine_confirm,plan_save,plan_switch}_back(Int err_code);
  RPC argument orders follow renwuzhi_card_manager / card UI call sites:
  enhance(card_id, materials), rankup(card_id), resolve({card_id: pieces}),
  inherit(card_id, from_card_id), refine(card_id, refine_type, stuff_no),
  refine_confirm(card_id, refine_type), plan_save(plan_index, plan_dict,
  miaowu_link), plan_switch(plan_index).
- imp_renwuzhi_task.py / renwuzhi_task_service.py declare
  renwuzhi_task_start_back(Int e_c, Dict data) and
  renwuzhi_task_continue_back(Int e_c, Dict data); continue data carries
  fetch_task. renwuzhi_task_get_stage_reward sends no wait and has no S2C
  callback; the route commits and flushes without replying.
- imp_renwuzhi_poker.py / poker UI: rpc_renwuzhi_poker_exchange_token_back
  (Dict {e_c, token_num}) and rpc_persona_poker_signature_back
  (Dict {event, e_c}) with EVENT_POKER_UPDATE_SIGNATURE = 5.
- rpc_renwuzhi_draw_receive_fanli_reward is sampled with 3 and 0 arguments
  (RpcCatalog / renwuzhi_catalog). Three arguments are
  (pool_index, fanli_id, choose_index); a zero-argument call uses the UI
  fallback (pool_index=7, fanli_id=1, choose_index=-1) per server draft policy.

Every request runs under player.lock, checks the merged schema declares the
touched roots and that world.normal_items exists, previews on a copy of the
View.STORE snapshots with a seeded RNG, and only when the preview changed state
commits through world.change_locked with the same seed and timestamp. Framed
draws and dismantling settle once inside the checkpoint and replay its result. On
success it flushes the owner projection and replies before marking delivery. Errors and no-op answers
reply without committing or flushing.
"""
import copy
import random
import secrets
import time
from uuid import uuid4

from hjyy.services import level_cap, p8_renwuzhi as rw, p8_ziwei as ziwei, trade
from hjyy.services.movement import movement_delivery
from hjyy.services.item_routing import GRANT_BAGS
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.p8_xingzhen import (
    CARDS_ROOT, DRAW_ROOT, POKER_ROOT, TASK_ROOT, ZIWEI_ROOT,
)
from hjyy.sync.schema import View
from .registry import Method

ZIWEI_EVENT = 'ziwei_do_event'
DRAW_EVENT = 'rpc_persona_drawcard_draw'
OBTAIN = 'rpc_renwuzhi_card_obtain_inform'
TASK_START_BACK = 'renwuzhi_task_start_back'
TASK_CONTINUE_BACK = 'renwuzhi_task_continue_back'
EXCHANGE_BACK = 'rpc_renwuzhi_poker_exchange_token_back'
SIGNATURE_BACK = 'rpc_persona_poker_signature_back'

FANLI_EMPTY_ARGS = (7, 1, -1)

_ZIWEI_ROOTS = (ZIWEI_ROOT, NORMAL_BAG, 'base')
_DRAW_ROOTS = (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG, 'base')


def _arg(args, index, default=None):
    return args[index] if len(args) > index else default


# --------------------------------------------------------------------------
# Operations: (args, state, ctx, rng) -> (payload, informs)

def _ziwei_upgrade(args, state, ctx, rng):
    return ziwei.upgrade(state, ctx['tw'], _arg(args, 0), ctx['now'], rng), []


def _ziwei_break(args, state, ctx, rng):
    return ziwei.break_piece(state, ctx['tw'], ctx['now']), []


def _draw_once(args, state, ctx, rng):
    return rw.draw_once(state, ctx['tw'], ctx['items'], _arg(args, 0),
                        _arg(args, 1), ctx['now'], rng)


def _draw_ten(args, state, ctx, rng):
    return rw.draw_ten_times(state, ctx['tw'], ctx['items'], _arg(args, 0),
                             _arg(args, 1), ctx['now'], rng)


def _draw_100(args, state, ctx, rng):
    return rw.draw_100_times(state, ctx['tw'], ctx['items'], _arg(args, 0),
                             ctx['now'], rng)


def _draw_buy(args, state, ctx, rng):
    return rw.buy_stuff(state, ctx['tw'], ctx['items'], _arg(args, 0),
                        _arg(args, 1), _arg(args, 2), ctx['now'], rng)


def _draw_exchange(args, state, ctx, rng):
    return rw.exchange_stuff(state, ctx['tw'], ctx['items'], _arg(args, 0),
                             _arg(args, 1), ctx['now'], rng)


def _receive_total(args, state, ctx, rng):
    return rw.receive_total_times_reward(state, ctx['tw'], ctx['items'],
                                         _arg(args, 0), _arg(args, 1),
                                         ctx['now'], rng)


def _receive_total_new(args, state, ctx, rng):
    return rw.receive_total_times_reward_new(state, ctx['tw'], ctx['items'],
                                             _arg(args, 0), _arg(args, 1),
                                             _arg(args, 2), ctx['now'], rng)


def _receive_fanli(args, state, ctx, rng):
    if not args:
        pool_index, fanli_id, choose_index = FANLI_EMPTY_ARGS
    else:
        pool_index = _arg(args, 0)
        fanli_id = _arg(args, 1)
        choose_index = _arg(args, 2)
    return rw.receive_fanli_reward(state, ctx['tw'], ctx['items'], pool_index,
                                   fanli_id, choose_index, ctx['now'], rng)


def _receive_monthly(args, state, ctx, rng):
    # persona_base_card_float:323, persona_base_card_main:251,293 send a
    # third positional dictionary, empty for fixed and random prizes.
    options = _arg(args, 2)
    if type(options) is not dict or options.keys() - {'selected_stuff'}:
        return rw._err(rw.EVENT_RECEIVE_MONTHLY_BAODI_REWARD, rw.ERR_INVALID_PARA), []
    return rw.receive_monthly_baodi_reward(state, ctx['tw'], ctx['items'], _arg(args, 0),
                                           _arg(args, 1), options.get('selected_stuff'), ctx['now'], rng)


def _receive_extra(args, state, ctx, rng):
    return rw.receive_rarity_extra_reward(state, ctx['tw'], ctx['items'],
                                          _arg(args, 0), ctx['now'], rng)


def _receive_theme(args, state, ctx, rng):
    return rw.receive_theme_collection_reward(state, ctx['tw'], ctx['items'],
                                              _arg(args, 0), _arg(args, 1),
                                              ctx['now'], rng)


def _card_id(args, index=0):
    # prop_codec decodes dictionary keys only. The two positional IDs in
    # inherit must match the same text keys used by the stored plans.
    key = _arg(args, index)
    if isinstance(key, bytes) and len(key) == 16 and key.isascii():
        return key.decode('ascii')
    return key


def _card_enhance(args, state, ctx, rng):
    return rw.card_enhance(state, ctx['tw'], ctx['items'], _card_id(args),
                           _arg(args, 1)), []


def _card_rankup(args, state, ctx, rng):
    return rw.card_rankup(state, ctx['tw'], ctx['items'], _card_id(args)), []


def _card_resolve(args, state, ctx, rng):
    return rw.card_resolve(state, ctx['tw'], ctx['items'], _arg(args, 0), rng), []


def _card_inherit(args, state, ctx, rng):
    return rw.card_inherit(state, ctx['tw'], _card_id(args), _card_id(args, 1)), []


def _card_refine(args, state, ctx, rng):
    return rw.card_refine(state, ctx['tw'], ctx['items'], _card_id(args),
                          _arg(args, 1), _arg(args, 2), rng), []


def _card_refine_confirm(args, state, ctx, rng):
    return rw.card_refine_confirm(state, ctx['tw'], _card_id(args), _arg(args, 1)), []


def _card_plan_save(args, state, ctx, rng):
    return rw.card_plan_save(state, ctx['tw'], _arg(args, 0), _arg(args, 1),
                             _arg(args, 2)), []


def _card_plan_switch(args, state, ctx, rng):
    return rw.card_plan_switch(state, ctx['tw'], _arg(args, 0), ctx['now']), []


def _task_start(args, state, ctx, rng):
    return rw.task_start(state, ctx['tw'], _arg(args, 0), ctx['now']), []


def _task_continue(args, state, ctx, rng):
    return rw.task_continue(state, ctx['tw'], _arg(args, 0), _arg(args, 1, 0)), []


def _task_stage_reward(args, state, ctx, rng):
    return rw.task_stage_reward(state, ctx['tw'], ctx['items'], _arg(args, 0),
                                _arg(args, 1), ctx['now'], rng), []


def _poker_exchange(args, state, ctx, rng):
    return rw.poker_exchange_token(state, ctx['tw'], ctx['now'],
                                   festival_coins=ctx['festival_coins']), []


def _poker_signature(args, state, ctx, rng):
    return rw.poker_update_signature(state, ctx['tw'], _arg(args, 0)), []


class _Spec:
    __slots__ = ('operation', 'roots', 'reply', 'arity', 'alternatives', 'fallback')

    def __init__(self, operation, roots, reply, arity, fallback,
                 alternatives=()):
        self.operation = operation
        self.roots = tuple(roots)
        self.reply = reply
        self.arity = arity
        self.alternatives = tuple(alternatives)
        self.fallback = fallback


def _ziwei_fallback(name):
    event = ziwei.EVENT_UPGRADE if name.endswith('_upgrade') else ziwei.EVENT_BREAK
    return {'errcode': rw.ERR_UNKNOWN, 'event': event, 'data': {}}


_DRAW_EVENT_BY_NAME = {
    'rpc_renwuzhi_draw_once': rw.EVENT_DRAW_ONCE,
    'rpc_renwuzhi_draw_ten_times': rw.EVENT_DRAW_TEN,
    'rpc_renwuzhi_draw_100_times': rw.EVENT_DRAW_100,
    'rpc_renwuzhi_draw_buy_stuff': rw.EVENT_BUY_STUFF,
    'rpc_renwuzhi_draw_exchange_stuff': rw.EVENT_EXCHANGE_STUFF,
    'rpc_renwuzhi_draw_receive_rarity_extra_reward': rw.EVENT_RECEIVE_EXTRA_REWARD,
    'rpc_renwuzhi_draw_receive_total_times_reward': rw.EVENT_RECEIVE_TOTAL_TIMES_REWARD,
    'rpc_renwuzhi_draw_receive_total_times_reward_new':
        rw.EVENT_RECEIVE_TOTAL_TIMES_REWARD_NEW,
    'rpc_renwuzhi_draw_receive_fanli_reward': rw.EVENT_RECEIVE_FANLI_REWARD,
    'rpc_renwuzhi_draw_receive_monthly_baodi_reward':
        rw.EVENT_RECEIVE_MONTHLY_BAODI_REWARD,
    'rpc_renwuzhi_draw_receive_theme_collection_reward':
        rw.EVENT_RECEIVE_THEME_COLLECTION_REWARD,
}


def _draw_fallback(name):
    return {'event': _DRAW_EVENT_BY_NAME[name], 'e_c': rw.ERR_UNKNOWN, 'data': {}}


# renwuzhi_card_peiyang_tab:367–395,500. Keep the full TW numeric helpers
# available to offline diagnostics. A pre-existing high-level save cannot open
# a late-game operation through a preview or an old pending confirmation.
_OPENINGS = {
    'rpc_renwuzhi_card_rankup': 138, 'rpc_renwuzhi_card_enhance': 139,
    'rpc_renwuzhi_card_inherit': 140, 'rpc_renwuzhi_card_refine': 137,
    'rpc_renwuzhi_card_refine_confirm': 137,
}

_SPECS = {
    'rpc_ziwei_doushu_upgrade': _Spec(_ziwei_upgrade, _ZIWEI_ROOTS, 'ziwei', 1,
                                      _ziwei_fallback),
    'rpc_ziwei_doushu_break': _Spec(_ziwei_break, _ZIWEI_ROOTS, 'ziwei', 0,
                                    _ziwei_fallback),
    'rpc_renwuzhi_draw_once': _Spec(_draw_once, _DRAW_ROOTS, 'draw', 2, _draw_fallback),
    'rpc_renwuzhi_draw_ten_times': _Spec(_draw_ten, _DRAW_ROOTS, 'draw', 2,
                                         _draw_fallback),
    'rpc_renwuzhi_draw_100_times': _Spec(_draw_100, _DRAW_ROOTS, 'draw', 1,
                                         _draw_fallback),
    'rpc_renwuzhi_draw_buy_stuff': _Spec(_draw_buy, _DRAW_ROOTS, 'draw', 3,
                                         _draw_fallback),
    'rpc_renwuzhi_draw_exchange_stuff': _Spec(_draw_exchange, _DRAW_ROOTS, 'draw', 2,
                                              _draw_fallback),
    'rpc_renwuzhi_draw_receive_total_times_reward':
        _Spec(_receive_total, _DRAW_ROOTS, 'draw', 2, _draw_fallback),
    'rpc_renwuzhi_draw_receive_total_times_reward_new':
        _Spec(_receive_total_new, _DRAW_ROOTS, 'draw', 3, _draw_fallback),
    'rpc_renwuzhi_draw_receive_fanli_reward':
        _Spec(_receive_fanli, _DRAW_ROOTS, 'draw', 3, _draw_fallback,
              alternatives=((0, ()),)),
    'rpc_renwuzhi_draw_receive_monthly_baodi_reward':
        _Spec(_receive_monthly, _DRAW_ROOTS, 'draw', 3, _draw_fallback),
    'rpc_renwuzhi_draw_receive_rarity_extra_reward':
        _Spec(_receive_extra, _DRAW_ROOTS, 'draw', 1, _draw_fallback),
    'rpc_renwuzhi_draw_receive_theme_collection_reward':
        _Spec(_receive_theme, _DRAW_ROOTS, 'draw', 2, _draw_fallback),
    'rpc_renwuzhi_card_enhance': _Spec(_card_enhance, (CARDS_ROOT, NORMAL_BAG, 'base'),
                                       'card', 2, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_rankup': _Spec(_card_rankup, (CARDS_ROOT, NORMAL_BAG, 'base'),
                                      'card', 1, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_resolve': _Spec(_card_resolve, (CARDS_ROOT, NORMAL_BAG),
                                       'card', 1, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_inherit': _Spec(_card_inherit, (CARDS_ROOT, 'base'),
                                       'card', 2, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_refine': _Spec(_card_refine,
                                      (CARDS_ROOT, NORMAL_BAG, 'base'), 'card', 3,
                                      lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_refine_confirm': _Spec(_card_refine_confirm, (CARDS_ROOT, 'base'),
                                              'card', 2, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_plan_save': _Spec(_card_plan_save, (CARDS_ROOT,),
                                         'card', 3, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_card_plan_switch': _Spec(_card_plan_switch, (CARDS_ROOT,),
                                           'card', 1, lambda name: rw.ERR_UNKNOWN),
    'renwuzhi_task_start': _Spec(_task_start, (TASK_ROOT, 'base'), 'task_start', 1,
                                 lambda name: (rw.ERR_UNKNOWN, {})),
    'renwuzhi_task_continue': _Spec(_task_continue, (TASK_ROOT, 'base', 'tasks_data'), 'task_continue', 2,
                                    lambda name: (rw.ERR_UNKNOWN, {})),
    'renwuzhi_task_get_stage_reward': _Spec(_task_stage_reward,
                                            (TASK_ROOT, 'base', CARDS_ROOT, NORMAL_BAG), 'task_stage',
                                            2, lambda name: rw.ERR_UNKNOWN),
    'rpc_renwuzhi_poker_exchange_token':
        _Spec(_poker_exchange, (POKER_ROOT, 'base'), 'poker_exchange', 0,
              lambda name: {'e_c': rw.ERR_UNKNOWN, 'token_num': 0}),
    'rpc_renwuzhi_poker_update_signature':
        _Spec(_poker_signature, (POKER_ROOT,), 'poker_signature', 1,
              lambda name: {'event': rw.EVENT_POKER_UPDATE_SIGNATURE,
                            'e_c': rw.ERR_UNKNOWN}),
}


def _gap(world, session, name, reason):
    gaps = getattr(getattr(world, 'app', None), 'gaps', None)
    if gaps is not None:
        gaps.record('xingzhen', name, reason, session=session)


async def _send_replies(session, spec, name, payload, informs):
    if spec.reply == 'ziwei':
        await session.reply(ZIWEI_EVENT, payload)
    elif spec.reply == 'draw':
        await session.reply(DRAW_EVENT, payload)
        for inform in informs:
            await session.reply(OBTAIN, *inform)
    elif spec.reply == 'card':
        await session.reply(f'{name}_back', payload if type(payload) is int else 1)
    elif spec.reply == 'task_start':
        code, data = payload if isinstance(payload, tuple) else (rw.ERR_UNKNOWN, {})
        await session.reply(TASK_START_BACK, code, data)
    elif spec.reply == 'task_continue':
        code, data = payload if isinstance(payload, tuple) else (rw.ERR_UNKNOWN, {})
        await session.reply(TASK_CONTINUE_BACK, code, data)
    elif spec.reply == 'task_stage':
        return
    elif spec.reply == 'poker_exchange':
        await session.reply(EXCHANGE_BACK, payload)
    elif spec.reply == 'poker_signature':
        await session.reply(SIGNATURE_BACK, payload)


def _fallback(spec, name):
    return spec.fallback(name), []


def _has_festival_coins(props):
    base = props.schema.children.get('base')
    if base is None or base.kind is not dict:
        return False
    return 'festival_coins' in base.children


async def _unseen_draw(player, name, fingerprint):
    # PersonaDrawcardMain:2825 sends (pool_index, extra_param), no nonce.
    # A login snapshot restores cards but cannot show a lost draw result.
    # Replay only this owner's matching pending result from a previous
    # connection. Keep its new frame associated until the next request.
    session = player.session
    frame = trade.wallet_frame(session)
    owner = trade.owner_of(player)
    last = getattr(session, '_draw_retry', None)
    if last and last[:2] == (owner, frame):
        return [last[2]], rw.ERR_OK, trade.wallet_result(last[2], name, [fingerprint])
    for receipt in await session.app.db.pending(owner):
        if (not receipt.operation.startswith('trade.')
                or receipt.operation.startswith(f'trade.{session.session_id}.')
                or receipt.revision > player.actor.properties.revision):
            continue
        try:
            result = trade.wallet_result(receipt, name, [fingerprint])
        except ValueError:
            continue  # Different order or legacy non-JSON receipt.
        session._draw_retry = (owner, frame, receipt)
        return [receipt], rw.ERR_OK, result


async def _settle_cards(player, spec, name, args, ctx, seed):
    """Return the original draw (including generated card IDs) on frame replay."""
    session = player.session
    fingerprint = trade.fingerprint(args)

    def operate(state):
        payload, informs = spec.operation(args, state, ctx, random.Random(seed))
        code = payload['e_c'] if spec.reply == 'draw' else payload
        return code, (payload, informs)

    try:
        retry = await _unseen_draw(player, name, fingerprint) if spec.operation is _draw_once else None
        receipts, code, result = retry or await trade.settle_wallet_locked(
            player, name, [fingerprint], operate)
    except ValueError:
        _gap(session.app.world, session, name, 'grant_failed')
        receipts, code = [], rw.ERR_UNKNOWN
    if code:
        payload = rw._err(_DRAW_EVENT_BY_NAME[name], code) if spec.reply == 'draw' else code
        result = payload, []
    async with movement_delivery(session):
        if receipts:
            await session.app.world.flush_owner(player)
        await _send_replies(session, spec, name, *result)
    for receipt in receipts:
        await session.app.db.delivered(receipt)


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
        spec = _SPECS[name]
        props = player.actor.properties
        children = props.schema.children
        if any(root not in children for root in spec.roots):
            _gap(world, session, name, 'root_not_declared')
            return
        if getattr(world, 'normal_items', None) is None:
            _gap(world, session, name, 'normal_items_missing')
            return
        if spec.reply == 'task_continue':
            from hjyy.services import visits
            if (player.combat.dead or not player.travel or visits.occupied(world, player)
                    or world.visits.is_dungeon(player.actor.body.spaceno)
                    or player.actor.body.spaceno in world.tw.get('renwuzhi_consts', 1)['space_list']):
                await _send_replies(session, spec, name, (rw.ERR_TASK_NO_CONTINUE, {}), [])
                return
        now = int(time.time())
        if spec.reply == 'draw':
            try:
                await rw.expire_month_locked(world, player, now)
            except ValueError:
                _gap(world, session, name, 'monthly_rollover_failed')
                await _send_replies(session, spec, name, *_fallback(spec, name))
                return
        roots = set(spec.roots)
        if NORMAL_BAG in roots:
            roots.update(children.keys() & set(GRANT_BAGS))
        before = {root: (props.snapshot_root(root, View.STORE)
                         if props.has_root(root) else None)
                  for root in roots}
        trial = {root: copy.deepcopy(value) for root, value in before.items()
                 if value is not None}
        if rule := _OPENINGS.get(name):
            base = trial.get('base', {})
            cap = level_cap.realm_cap(world.tw, getattr(world.app, 'config', None), now)
            if (base.get('rebirth_level') or base.get('level', 0) > level_cap.HARD_CAP
                    or world.tw.get('gameplay_opening_rule', rule)['level'] > cap):
                async with movement_delivery(session):
                    await _send_replies(session, spec, name, rw.ERR_CARD_LEVEL[rule], [])
                return
        seed = secrets.randbits(64)
        ctx = {'tw': world.tw, 'items': world.normal_items, 'now': now,
               'festival_coins': _has_festival_coins(props)}
        # Use the bounded frame-receipt transaction for paid draws and
        # dismantling. A replay can arrive after the last ticket was spent.
        if (getattr(session, 'session_id', None) and getattr(session, 'frame_number', 0)
                and spec.operation in (_draw_once, _draw_ten, _draw_100, _draw_buy, _card_resolve)
                and (spec.operation is not _card_resolve or args[0])):
            return await _settle_cards(player, spec, name, args, ctx, seed)
        try:
            preview = spec.operation(args, trial, ctx, random.Random(seed))
        except ValueError:
            _gap(world, session, name, 'grant_failed')
            async with movement_delivery(session):
                await _send_replies(session, spec, name, *_fallback(spec, name))
            return
        changed = any(trial.get(root) != before.get(root) for root in roots)
        if not changed:
            async with movement_delivery(session):
                await _send_replies(session, spec, name, preview[0], preview[1])
            if spec.reply == 'task_continue' and preview[0][0] == rw.ERR_OK:
                await rw.enter_story(world, player, preview[0][1]['fetch_task'])
            return
        captured = {}

        def mutate(state):
            result = spec.operation(args, state, ctx, random.Random(seed))
            captured['result'] = result
            return name.encode('ascii')

        try:
            # Draw and card RPCs have no business nonce. Redelivery of one
            # transport frame shares a receipt, separate clicks remain distinct.
            token = uuid4().hex
            if spec.reply in ('draw', 'card'):
                sid, frame = getattr(session, 'session_id', None), getattr(session, 'frame_number', None)
                if sid and frame:
                    token = f'{sid}.{frame}'
            receipt = await world.change_locked(player, f'p8b:{name}:{token}', mutate)
        except ValueError:
            _gap(world, session, name, 'grant_failed')
            fallback = _fallback(spec, name)
            async with movement_delivery(session):
                await _send_replies(session, spec, name, fallback[0], fallback[1])
            return
        result = captured.get('result', preview)
        async with movement_delivery(session):
            await world.flush_owner(player)
            await _send_replies(session, spec, name, result[0], result[1])
        await world.app.db.delivered(receipt)
        if spec.reply == 'task_continue' and result[0][0] == rw.ERR_OK:
            from hjyy.services import chapter
            number = result[0][1]['fetch_task']
            tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
            tid = next(key for key, entry in chapter.instances(tasks) if entry['No'] == number)
            await chapter._announce(player, world.tw, tid, number, chapter.INSERT)
            await rw.enter_story(world, player, number)


ROUTES = {
    name: Method(request, (spec.arity,), requires='catalog',
                 alternatives=spec.alternatives)
    for name, spec in _SPECS.items()
}
