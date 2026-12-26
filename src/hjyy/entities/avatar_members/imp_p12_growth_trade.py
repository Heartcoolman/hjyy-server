"""TW 63.1.1.79 P12-B1 avatar requests, server-only draft.

SaleServiceBase:91–110 builds market_ and peddler_ names. imp_sale:10–18
and imp_npcshop:10 receive (event, err, data). MoneyExchangeService:40
uses imp_money:28. imp_stuffs:14 uses action 19 for single and bulk sales.
imp_secret_book:17,28 each expects just Int. imp_shenbing:12–44 receives a
single event dictionary, with event names from shenbing_consts:123–140.
Never turn a callback into an extra positional argument on the wire.
"""
from hashlib import sha256
import time
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.protocol.prop_codec import decode, encode, encode_args
from hjyy.services import chapter, equip_upgrade, p12_growth_trade_gaps as svc, qinggong, shop, trade
from hjyy.services.movement import MoveError, movement_delivery
from hjyy.services.tables import TableError
from hjyy.services.visibility import frame
from hjyy.sync import p12_growth_trade as props
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method

_ORDERS = {f'{kind}_{op}': (shop_type, op, size)
           for kind, shop_type in svc.SHOPS.items()
           for op, size in zip(svc.ORDER_METHODS, (4, 6, 2, 1), strict=True)}
_ORBS = {
    'rpc_dragon_diamond_zlz_compose': ('zlz_compose', 1),
    'rpc_dragon_diamond_zlz_inlay': ('zlz_inlay', 3),
    'rpc_dragon_diamond_zlz_remove': ('zlz_remove', 2),
    'rpc_dragon_diamond_zlz_replace': ('zlz_replace', 2),
}
_CHANGE = {
    'rpc_dragon_diamond_change_school_prop': ('shenbing_change_school_prop', 1),
    'rpc_dragon_diamond_change_school_skill': ('shenbing_change_school_skill', 2),
}
_FAVOR = {'shenbing_sale_reset_favors': 1, 'shenbing_sale_set_favor': 3}
_FAIR = 'rpc_secret_book_fair_lunjian_equip'
_GEM = 'rpc_diamond_change_by_change_school'
_TRANSFER = 'rpc_transfer_diamond_equip'
_SINGLE, _BULK = 'rpc_exchange_stuff2money', 'rpc_multi_exchange_stuff2money'
_SILVER = 'rpc_exchange_silver_to'
_ALARM, _CUSTOM = 'rpc_set_npc_alarm_clock_switch', 'rpc_set_npc_alarm_clock_custom_switch'
_RETURN = 'rpc_qianxing_task_back_to_position'
_NAV = 'rpc_task_npc_start_navigation'
_FINISH = 'task_try_finish_transfer'
_MOVEMENT = {'rpc_start_move': 0, 'rpc_end_move': 0, 'rpc_enter_sea_dive': 1,
             _NAV: 4, _RETURN: 1, _FINISH: 1}


def _responses(name, args, code, data):
    if name in _ORDERS:
        kind, event, _ = _ORDERS[name]
        return [(kind.rpc, event, code, data)]
    if name in _FAVOR:
        # ArtifactShopService:815–829 sends reset after merging both
        # searches. There is no rpc_reset_favors listener.
        if name.endswith('reset_favors'):
            return []
        # ArtifactShopService:630 clears the entire cache on an empty dict.
        if code:
            data = {'sid': trade.text_id(args[0])}
        return [('rpc_shenbing_sale', 'set_favor', code, data)]
    if name.startswith('npcshop_'):
        return [('rpc_npcshop', name.removeprefix('npcshop_'), code, data)]
    if name == _SILVER:
        return [('rpc_money_exchange_back', code, data)]
    if name in (_SINGLE, _BULK):
        return [('rpc_stuff_operation_back', 19, code, data)]
    if name in (_FAIR, _GEM):
        return [(name + '_back', code)]
    if name == _TRANSFER:
        # pick_stuff:267–273 compares err to equip_attr_consts.SUCCEED,
        # not ERR_OK. imp_rpc_helper:72 forwards (callback_id, Dict).
        if type(args[-1]) is not int:
            return []
        return [('rpc_helper_from_server', args[-1], data if not code else {'err': equip_upgrade.FAILED})]
    if name in _ORBS or name in _CHANGE:
        event = (_ORBS.get(name) or _CHANGE[name])[0]
        return [('shenbing_do_event', dict(event=event, errcode=code, data=data))]
    return []


async def _movement(world, player, name, args):
    """sync_main_player:93–100 and water_space:208–211. No direct reply.
    No destination, speed, kill, XP or task state comes from a motion notice.
    """
    actor = player.actor
    scene = actor.body.spaceno
    if name == 'rpc_start_move':
        actor.set_speed(None, time.monotonic())
    elif name == 'rpc_end_move':
        actor.stop_run(time.monotonic())
    elif name == 'rpc_enter_sea_dive':
        # common/consts/consts:302–303 SEA_DIVE_ENTER=0, LEAVE=1.
        # qinggong._water uses those enter/leave codes, preserving deep
        # state on entry and clearing it through the regular exit path.
        svc.require(type(args[0]) is int and args[0] in (0, 1), svc.INVALID)
        await qinggong._water(world, player, args[0], scene)
    elif name == _NAV:
        visible = {}
        current = world.candidates(scene, simulator=player.session.is_simulator, viewer=player)
        for member in player.view.members.values():
            npc = member.actor
            if npc.entity.kind in ('Npc', 'BattleNpc') and current.get(npc.guid) is npc:
                visible[npc.entity.wire_id] = npc
        steps = svc.navigation(actor.properties.snapshot(View.OWNER), world.tw, scene, args, visible)
        # SERVER_DRAFT_POLICY: one owner-local presentation update using
        # visibility.Actor.transform. Never move another viewer's NPC.
        packet = pb.AoiInfo()
        for npc, xyz, yaw, speed in steps:
            pose = npc.transform((*xyz, yaw, speed))
            pose.speed = speed
            packet.pos.add().CopyFrom(pose)
        async with movement_delivery(player.session):
            await player.session.conn.send_batch([frame('update_aoi_info', packet)])
    else:
        svc.require(not player.combat.dead and not player.combat.forbid_move, svc.INVALID)
        target = svc.task_destination(actor.properties.snapshot(View.OWNER), world.tw, scene,
                                      args[0], failed=name == _RETURN)
        await chapter._teleport_locked(world, player, *target, reason=name)


def _mutate(state, tw, name, args, now, bound):
    if name in (_ALARM, _CUSTOM):
        # alarm_clock_setting:177–195 sends 0/1, npc_alarm_clock:107,145.
        value = int(svc._flag(args[0]))
        alarm = state[props.ALARM]
        if name == _CUSTOM:
            alarm['alarm_clock_info']['custom_switch'] = value
        else:
            alarm['switch'] = value
        return {}
    if name == 'npcshop_refresh':
        svc.refresh_shop(state, tw, now)
        return {}
    if name == 'npcshop_exchange':
        return svc.npc_exchange(state, tw, args, now, bound)
    if name == _SILVER:
        return svc.silver_to(state, tw, args, now)
    if name in (_SINGLE, _BULK):
        return svc.recycle(state, tw, args, name == _BULK)
    if name in _CHANGE:
        return svc.dragon_change(state, tw, args, now)
    if name in _ORBS:
        action = _ORBS[name][0].removeprefix('zlz_')
        if action == 'compose':
            return svc.compose_orbs(state, tw, args[0], now)
        return svc.orb_socket(state, tw, action, args, now)
    if name == _GEM:
        return svc.change_gems(state, tw, args, now)
    if name == _TRANSFER:
        return svc.transfer_gems(state, tw, args)
    if name == _FAIR:
        return svc.fair_books(state, tw, args[0], now)
    raise svc.Refused(svc.INVALID)


async def _refresh_locked(world, player):
    # A seller can deliver to an offline buyer. Use only the committed
    # ledger, never a stale snapshot read before sale. P6 stall keys survive.
    owner = trade.owner_of(player)

    def load(db):
        return {kind.root: svc.project_purchases(db, kind, owner, {})['pub_purchase']
                for kind in svc.SHOPS.values()}

    values = await world.app.db.chat(load)
    document = player.actor.properties
    if all(document.snapshot_root(k, View.OWNER).get('pub_purchase', {}) == v
           for k, v in values.items()):
        return []

    def update(state):
        for k, value in values.items():
            state[k]['pub_purchase'] = value
        return b'purchases'

    return [await world.change_locked(player, 'p12b1.view.' + uuid4().hex, update)]


async def _touch_buyer(app, owner):
    buyer = trade.online(app, owner)
    if buyer is None:
        return
    async with trade.actor(buyer.session) as current:
        if current is buyer:
            receipts = await _refresh_locked(app.world, current)
            if receipts:
                await trade.deliver(buyer.session, current, receipts, [])


def _operation(session):
    # SERVER_DRAFT_POLICY: as in P10, an RPC frame is a transport replay
    # key. New frames are new purchases. Claim/cancel also guard ledger state.
    frame_no = getattr(session, 'frame_number', 0)
    if frame_no and getattr(session, 'session_id', None):
        return f'p12b1.{session.session_id}.{frame_no}'
    return 'p12b1.' + uuid4().hex


async def _settle(session, player, name, args):
    app, owner = session.app, trade.owner_of(player)
    operation = _operation(session)
    world, now = app.world, trade.clock()
    tw, bound = world.tw, trade.bound_supported(player)
    transaction = None
    if name in _ORDERS:
        kind, event, _ = _ORDERS[name]
        transaction = svc.Purchase(tw, kind, event, owner, now, bound)
        await transaction.prepare(app, args)
    elif name in _FAVOR:
        transaction = svc.Favorites(tw, app.config.server_id, now)
        await transaction.prepare(app, args)
    if (world.players.get(player.actor.guid) is not player or player.session is not session
            or player.pending or session.state != 'IN_GAME'):
        return None
    fingerprint = sha256(encode_args([name, *args]).SerializeToString()).digest()

    def change(state):
        if name in _ORDERS:
            data = transaction.change(state, args)
        elif name in _FAVOR:
            data = transaction.change(state)
        else:
            data = _mutate(state, tw, name, args, now, bound)
        return fingerprint + encode(data).SerializeToString()

    receipt = await world.change_locked(player, operation, change,
                                        extra_commit=transaction.commit if transaction else None)
    svc.require(receipt.result.startswith(fingerprint), svc.INVALID)
    result = decode(pb.PropItem.FromString(receipt.result[len(fingerprint):]))
    receipts = [receipt]
    if name in _ORDERS and event != 'pub_sell':
        receipts.extend(await _refresh_locked(world, player))
    notify = transaction.notify if name in _ORDERS else None
    return receipts, _responses(name, args, 0, result), notify


async def _handle(session, name, args):
    notify = None
    try:
        async with trade.actor(session) as player:
            if player is None:
                return
            try:
                if name in _MOVEMENT:
                    await _movement(session.app.world, player, name, args)
                    return
                settled = await _settle(session, player, name, args)
            except (svc.Refused, TableError, FieldError, MoveError) as exc:
                code = exc.code if isinstance(exc, svc.Refused) else svc.INVALID
                responses = _responses(name, args, code, {})
                if responses:
                    await trade.deliver(session, player, [], responses)
                if name in (_SINGLE, _BULK) and code == shop.CANNOT_SELL:
                    session.app.gaps.record('growth_trade', name, 'no_verified_smith_rate_or_receipt',
                                            session=session)
                elif not responses or not isinstance(exc, svc.Refused):
                    session.app.gaps.record('growth_trade', name, str(exc), session=session)
            else:
                if settled is not None:
                    receipts, messages, notify = settled
                    await trade.deliver(session, player, receipts, messages)
    finally:
        # A seller can disconnect after commit but before their acknowledgement.
        # Notify the buyer independently, without nesting the two actor locks.
        if notify is not None:
            try:
                await _touch_buyer(session.app, notify)
            except OSError:
                session.app.gaps.record('growth_trade', name, 'buyer_delivery_interrupted',
                                        session=session)


async def confirm_snapshot(session, entity_id, revision):
    """A fresh owner snapshot supersedes replies lost on an earlier connection."""
    for receipt in await session.app.db.pending(entity_id):
        if receipt.operation.startswith('p12b1.') and receipt.revision <= revision:
            await session.app.db.delivered(receipt)


# net_rpc_helper:26–33 consumes callback. imp_rpc_helper:33–38 puts
# callback_id in kwargs. The registry appends checked keywords to args.
ROUTES = {
    name: Method(_handle, (size,), 'catalog') for name, size in {
        **_MOVEMENT, **_FAVOR, _FAIR: 1, _GEM: 2, _SINGLE: 3, _BULK: 2, _SILVER: 3,
        _ALARM: 1, _CUSTOM: 1, 'npcshop_exchange': 5, 'npcshop_refresh': 0,
        **{name: size for name, (_, size) in {**_ORBS, **_CHANGE}.items()},
        **{name: size for name, (_, _, size) in _ORDERS.items()},
    }.items()
}
ROUTES[_TRANSFER] = Method(_handle, (3,), 'catalog', ('callback_id',))
