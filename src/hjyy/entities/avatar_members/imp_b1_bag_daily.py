"""TW 63.1.1.79. Signatures and call sites in docs/M3_WAVE_B1_SPEC.md.

Replies from imp_{stuffs,send_gift,present,shops,timelimit_shop,gift,keju,
afk_player,offline_work,numerical_plan}. Generic action numbers come from
common/consts/stuff_consts.py; a client notification never grants a reward.
"""
from hashlib import sha256
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.protocol.prop_codec import decode, encode, encode_args
from hjyy.services import auction, b1_bag_daily as svc, p9_guanshan, p9_zongpai, shop, trade
from hjyy.services.tables import TableError
from hjyy.sync import b1_bag_daily as fields
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method

_PLAN = {'numerical_plan_apply_one': 'e_numerical_apply_plan',
         'numerical_plan_unlock_one': 'e_numerical_unlock',
         'rpc_numerical_plan_set_name': 'e_numerical_change_name'}
_ITEM = {'rpc_compound_stuff': 10, 'rpc_compound_stuff_and_collect': 10,
         'rpc_freedom_synthetic': 12, 'rpc_formula_synthetic': 13,
         # stuff_service:236–240 dispatches the completion on 13;
         # 15 is exclusively EVENT_CAN_ONEKEY_FORMULA.
         'rpc_onekey_formula_synthetic_one': 15, 'rpc_onekey_formula_synthetic_two': 13,
         'rpc_upgrade_stuff': 16, 'rpc_swap_stuff': 17, 'rpc_edit_engrave_word': 21,
         'rpc_transfer_paimai_stuff': 22, 'rpc_use_stuff_specific': 1}
_HISTORY = {'rpc_send_gift_get_receive_gift_history': 4, 'rpc_send_gift_get_send_gift_history': 3}
_TRANSFER = {'request_send_stuff_item_message', 'send_stuff_item_to_other',
             'rpc_present_send_present', 'rpc_present_stuff2', 'rpc_send_gift_send_gift'}
_BODY = 'rpc_change_body_type_by_stuff'
_CHEAP = 'rpc_shopping_cart_get_daily_cheap_gift'
_WEEK = 'rpc_receive_weekly_rewards_by_money'
_RECYCLE = 'rpc_auto_recycle_stuff'
_EXAM_INFO = 'keju_tianshi_fetch_reward_info'
_OFFER = 'rpc_get_shop_recommend_price'
_QUERY = {*_HISTORY, _OFFER, _EXAM_INFO, 'wanfa_do_event', 'giftbag_query_giftbag',
          'rpc_onekey_formula_synthetic_one',
          'get_auction_bid_info'}


def _reply(name, args, code, result):
    if name in _PLAN:
        return 'rpc_numerical_plan_back', _PLAN[name], code, {}
    if name in _ITEM:
        return 'rpc_stuff_operation_back', _ITEM[name], code, result
    if name in (_BODY, _RECYCLE):
        return name + '_back', code, result
    if name == 'rpc_gadget_trans_from_stuff':
        return name, code, []
    if name == 'get_auction_bid_info':
        return 'auction_rpc_event', code, dict(event=2, data=result)
    if name == 'giftbag_query_giftbag':
        return 'giftbag_do_event', dict(event=1, errcode=code)
    if name in _HISTORY or name == 'rpc_send_gift_send_gift':
        return 'rpc_send_gift_event', dict(event=_HISTORY.get(name, 1), errcode=code, data=result)
    if name == 'rpc_present_send_present':
        return name + '_back', dict(e_c=code, way=2, **result)
    if name == 'rpc_present_stuff2':
        return name + '_back', dict(e_c=code)
    if name in _TRANSFER:
        event = 1 if name == 'request_send_stuff_item_message' else 2
        return 'send_item_do_event', dict(event=event, errcode=code, data=result)
    if name == _OFFER:
        return name, code, result
    if name == _CHEAP:
        return 'rpc_shopping_cart_event', dict(event='e_shopping_cart_buy_cheap_box', err_code=code)
    if name == 'rpc_tlshop_buy':
        return name, code, [] if code else [result['sid'], result['count']]
    if name == 'rpc_tlshop_get_process_reward':
        return 'tpshop_rpc_back', dict(errcode=code)
    if name == 'rpc_tlshop_open' and not code:
        return 'rpc_tlshop_refresh',
    if name in ('rpc_shop_buy_ex', 'rpc_shop_try_refresh'):
        # imp_shops:13,17 both take (Int err, Int shop_no, List ldata).
        method = 'rpc_shop_buy' if name == 'rpc_shop_buy_ex' else 'rpc_shop_refresh'
        shop_no = args[0] if type(args[0]) is int and 0 <= args[0] < 2**31 else 0
        return method, code, shop_no, [] if code else list(args[1:])
    if name == 'rpc_get_offline_work_reward':
        return 'rpc_receive_offline_work_back', code, result
    if name == 'offline_work_reward_back_get':
        return 'rpc_receive_offline_work_back_reward', code, result
    if name.startswith('afk_receive_') and not code:
        return name + '_back',
    if name.startswith('afk_task_'):
        event = ('e_afk_task_rec_task_rwd' if name.endswith('tasks_reward')
                 else 'e_afk_task_rec_token_rwd')
        return 'rpc_afk_task_back', dict(event=event, errcode=code, data=result)
    if name == _EXAM_INFO:
        return 'rpc_keju_tianshi_fetch_reward_info_back', result.get('reward_info', {}), {}
    if name.endswith('_answer_quest'):
        info = (name + '_back', code, result.get('quest_id', ''), bool(result.get('is_right')))
        return info if '_renshi_' in name else (*info, 0)
    if name in ('rpc_keju_dishi_try_to_start', 'rpc_keju_dishi_start_reconfirm'):
        return 'rpc_keju_dishi_start_back', code, not code
    if name == 'rpc_keju_renshi_fetch_stuff':
        return name + '_back', not code, code
    if name == 'rpc_keju_dishi_play_stuff_skill':
        return name + '_back', not code, args[0] if type(args[0]) is int else 0
    if name == 'wanfa_do_event' and not code:
        if 'reset' in result:
            return None  # transform_locked already sent on_transform_updated
        return 'rpc_wanfa_do_event', result['wanfa_no'], result['event'], result['data']
    if code:
        return 'rpc_notice_pop', code, []
    return None


async def _query(session, player, name, args, now):
    app = session.app
    tw = app.world.tw
    owner = trade.owner_of(player)
    if name == 'giftbag_query_giftbag':
        # gift_bag_service:19,27 queries a serial number. gift_bag contains
        # level rewards only, not redeem codes. No remote lookup is permitted.
        text = svc._text(args[0], limit=256)
        raise svc.Refused(112305 if text.strip() else 112303)
    if name == _OFFER:
        return svc.recommend(tw, args, app.config.server_id)
    if name in _HISTORY:
        return await app.db.chat(svc.gift_history, owner, app.codec, app.config.server_id,
                                 _HISTORY[name] == 3)
    if name == 'get_auction_bid_info':
        ids = args[0]
        svc.require(type(ids) is list and len(ids) <= trade.PAGE_MAX
                    and all(trade.text_id(i) for i in ids), shop.INVALID)
        call = auction.Call(session, player)
        lots = await call.attended(dict.fromkeys(trade.text_id(i) for i in ids))
        return dict(auctions=await call.entries([lot for lot in lots if lot['end_time'] > now]))
    if name == 'wanfa_do_event':
        result = svc.wanfa(app.world, player, *args)
        if 'reset' in result:
            await app.world.transform_locked(player, *result['reset'], source='reset_player_pos')
        return result
    state = player.actor.properties.snapshot(View.STORE)
    if name == 'rpc_onekey_formula_synthetic_one':
        return svc.one_key(state, tw, args[0], now)
    return svc.exam(state, tw, name, args, now, player.actor.body.spaceno)


def _mutate(world, state, name, args, now, scene):
    tw = world.tw
    if name == _RECYCLE:
        return svc.set_recycle(state, tw, *args)
    if name in _PLAN:
        return svc.plan(state, tw, name, args, now)
    if name in ('rpc_formula_synthetic', 'rpc_onekey_formula_synthetic_two'):
        return svc.formula(state, tw, *args, now)
    if name == 'rpc_freedom_synthetic':
        return svc.free_formula(state, tw, *args)
    if name in ('rpc_compound_stuff', 'rpc_compound_stuff_and_collect'):
        return svc.compound(state, tw, *args, now)
    if name in _ITEM or name in ('rpc_change_badge_text', 'rpc_gadget_trans_from_stuff'):
        return svc.item_change(state, tw, name, args, now=now)
    if name == 'rpc_put_stuff_to_quick_launch_bar':
        return svc.quick_launch(state, tw, args[0])
    if name == 'rpc_tlshop_open':
        return svc.open_shop(state, tw, args[0], now)
    if name == 'rpc_tlshop_buy':
        return svc.buy_limited(state, tw, *args, now)
    if name == 'rpc_tlshop_get_process_reward':
        return svc.claim_stage(world, state, args[0])
    if name == _CHEAP:
        return svc.cheap_gift(state, tw)
    if name == _WEEK:
        return svc.weekly(world, state, args[0])
    if name == 'rpc_money_recycle_box_shangwuling_recycle':
        return svc.recycle_box(state, tw, *args, now)
    if name == 'rpc_fetch_coupon_liveness_reward':
        return svc.coupon(world, state, args[0], now)
    if name in ('rpc_shop_buy_ex', 'rpc_shop_try_refresh'):
        return svc.shop_action(state, tw, name, args, now)
    if name in ('rpc_get_offline_work_reward', 'offline_work_reward_back_get'):
        return svc.recover(world, state, args)
    if name.startswith('afk_'):
        return svc.afk_reward(world, state, name, args[0])
    if 'keju_' in name:
        return svc.exam(state, tw, name, args, now, scene)
    raise svc.Refused(shop.INVALID)


async def _settle(session, player, name, args, now):
    world = session.app.world
    # SERVER_DRAFT_POLICY: session/frame identifies redelivery. Separate
    # frames still hit the durable per-period and transfer constraints.
    frame = getattr(session, 'frame_number', 0)
    sid = getattr(session, 'session_id', '')
    op = 'b1bag.' + (f'{sid}.{frame}' if frame and sid else uuid4().hex)
    marker = sha256(encode_args([name, *args]).SerializeToString()).digest()
    tx = None
    preview = None
    if name in _TRANSFER:
        tx = svc.Transfer(session.app, trade.owner_of(player), name, args, op, now)
    scene = player.actor.body.spaceno

    def mutate(state):
        nonlocal preview
        try:
            svc.refresh(state, world.tw, now)
            svc.require(state[fields.LOCAL]['day'] == svc._day_week(world.tw, now)[0], shop.CLOSED)
            if tx:
                data = tx.change(state)
                if name == 'rpc_present_send_present':
                    data.update(to_pid=session.app.codec.wire(tx.peer))
            elif name == _BODY:
                preview = svc.change_body(state, world.tw, args)
                data = {}
            else:
                data = _mutate(world, state, name, args, now, scene)
            return marker + encode(data).SerializeToString()
        except FieldError as exc:
            raise svc.Refused(shop.FULL if exc.reason in ('bag_full', 'over_limit') else shop.INVALID) from None
        except (ValueError, TypeError, OverflowError) as exc:
            if isinstance(exc, svc.Refused):
                raise
            raise svc.Refused(shop.INVALID) from exc

    def commit(db, entity, saved):
        if tx:
            tx.commit(db, entity, saved)
        elif preview is not None:
            # Login checks the selection row against the saved body before restoring dyes.
            p9_guanshan.commit_school(db, entity, saved)
            p9_zongpai.commit_appearance(db, entity, saved, preview)

    receipt = await world.change_locked(player, op, mutate, extra_commit=commit if tx or name == _BODY else None)
    svc.require(receipt.result.startswith(marker), shop.INVALID)
    data = decode(pb.PropItem.FromString(receipt.result[len(marker):]))
    if preview is not None:
        p9_zongpai.update_appearance(session, preview)
    return receipt, data, tx


async def _project_favor(app, entity_id):
    player = trade.online(app, entity_id)
    if player is None:
        return
    async with trade.actor(player.session) as active:
        if active is not player or not trade.has_roots(player, fields.FAVOR):
            return
        current = player.actor.properties.snapshot_root(fields.FAVOR, View.OWNER)
        favors = await app.db.chat(svc.favor_projection, entity_id, app.codec)
        if current['favors'] == favors:
            return
        def apply(state):
            state[fields.FAVOR]['favors'] = favors
        receipt = await trade.change(app.world, player, apply)
        await trade.deliver(player.session, player, [receipt], [])


async def handle(session, name, args):
    recipient = None
    changed_favors = ()
    try:
        async with trade.actor(session) as player:
            if player is None:
                return
            receipts = []
            try:
                if name in _QUERY:
                    result = await _query(session, player, name, args, trade.clock())
                else:
                    receipt, result, transfer = await _settle(session, player, name, args, trade.clock())
                    receipts.append(receipt)
                    if transfer and transfer.parcel:
                        recipient = transfer.peer
                    if transfer and transfer.favor:
                        changed_favors = (transfer.owner, transfer.peer)
                code = 0
            except (svc.Refused, TableError, ValueError, TypeError, OverflowError) as exc:
                code = exc.code if isinstance(exc, svc.Refused) else shop.INVALID
                result = {}
            response = _reply(name, args, code, result)
            await trade.deliver(session, player, receipts, [response] if response else [])
    finally:
        if recipient:
            # No recipient lock until after releasing the sender. A disconnect
            # leaves the parcel outstanding and does not undo its debit.
            await auction.collect(session.app, recipient)
        for owner in changed_favors:
            await _project_favor(session.app, owner)


async def confirm_snapshot(session, entity_id, revision):
    await _project_favor(session.app, entity_id)
    for receipt in await session.app.db.pending(entity_id):
        if receipt.operation.startswith('b1bag.') and receipt.revision <= revision:
            await session.app.db.delivered(receipt)


# 36 bag/shop and 20 daily signatures verified against audit_calls.
ROUTES = {name: Method(handle, (arity,), 'catalog') for name, arity in {
    'get_auction_bid_info': 1, 'giftbag_query_giftbag': 1,
    'numerical_plan_apply_one': 1, 'numerical_plan_unlock_one': 1,
    'request_send_stuff_item_message': 2, _RECYCLE: 2, 'rpc_change_badge_text': 2,
    _BODY: 6, 'rpc_compound_stuff': 2, 'rpc_compound_stuff_and_collect': 2,
    'rpc_edit_engrave_word': 2, 'rpc_formula_synthetic': 3, 'rpc_freedom_synthetic': 4,
    'rpc_gadget_trans_from_stuff': 2, _OFFER: 3, 'rpc_money_recycle_box_shangwuling_recycle': 2,
    'rpc_numerical_plan_set_name': 2, 'rpc_onekey_formula_synthetic_one': 1,
    'rpc_onekey_formula_synthetic_two': 3, 'rpc_present_send_present': 6, 'rpc_present_stuff2': 6,
    'rpc_put_stuff_to_quick_launch_bar': 1, **dict.fromkeys(_HISTORY, 0),
    'rpc_send_gift_send_gift': 5, 'rpc_shop_buy_ex': 2, 'rpc_shop_try_refresh': 1,
    _CHEAP: 0, 'rpc_swap_stuff': 2, 'rpc_tlshop_buy': 2, 'rpc_tlshop_get_process_reward': 1,
    'rpc_tlshop_open': 1, 'rpc_transfer_paimai_stuff': 2, 'rpc_upgrade_stuff': 1,
    'rpc_use_stuff_specific': 2, 'send_stuff_item_to_other': 6,
    'afk_receive_day_reward': 1, 'afk_receive_reward': 1,
    'afk_task_finish_rec_tasks_reward': 1, 'afk_task_finish_resident_token': 1,
    'keju_tianshi_collect': 1, _EXAM_INFO: 0, 'offline_work_reward_back_get': 3,
    'rpc_fetch_coupon_liveness_reward': 1, 'rpc_get_offline_work_reward': 1,
    'rpc_keju_dishi_abandon': 0, 'rpc_keju_dishi_allow_navi': 0,
    'rpc_keju_dishi_answer_quest': 2, 'rpc_keju_dishi_play_stuff_skill': 1,
    'rpc_keju_dishi_start_reconfirm': 0, 'rpc_keju_dishi_temporary_exit': 0,
    'rpc_keju_dishi_try_to_start': 0, 'rpc_keju_renshi_answer_quest': 2,
    'rpc_keju_renshi_fetch_stuff': 0, _WEEK: 1,
}.items()}
ROUTES['wanfa_do_event'] = Method(handle, (0,), 'catalog', ('mid', 'event', 'data'))
