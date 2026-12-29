"""TW 63.1.1.79 神机万象 requests and replies. server-only draft.

imp_shenbing.shenbing_do_event:12 switches on shenbing_consts.E_* and
passes the *whole* object to ArtifactForgeService:54 and LongshouyuService:
121,140. ID, is_trigger_forge, revert_num and lsy_dianhua:147,197's
refine_idx/push_attrs belong inside data. E_SHENBING_MOYIN is declared
but the receiver has no dedicated branch (SERVER_DRAFT_POLICY).
imp_sale.rpc_shenbing_sale:18 -> SaleServiceBase:475 -> artifact_shop_service:
534,593,768 receives positional event, err, data instead.

The three common stuff operations remain registered in the equipment modules.
artifact_shop_service:27 + sale_service_base:74–81,177–179,217–221 compose
shenbing_sale_{sell,unsell,draw_money}. Their calculated indices 1506142933,
1383980943 and 145526608 are absent in both TW catalogs. Only try_buy,
set_favor and reset_favors were exported. No HTTP calls or seller routes.
"""
from hashlib import sha256
from uuid import uuid4

from hjyy.protocol.prop_codec import encode_args
from hjyy.services import p10_shenbing as svc, trade
from hjyy.services.tables import TableError
from hjyy.storage import trade as store
from hjyy.sync.p10_shenbing import (ACTIVITY_CHILDREN, BAG, DIAMONDS, DRAGON_DIAMOND_CHILDREN,
                                   ROOTS, WORN, entries)
from hjyy.sync.schema import View
from .registry import Method

W = svc.Workshop
# C2S names are not always the same as the corresponding E_* string.
_EVENTS = {
    'rpc_shenbing_build': ((3,), W.build, 'shenbing_build'),
    'rpc_shenbing_enhance': ((3,), W.enhance, 'enhance_shenbing'),
    'rpc_shenbing_enhance_revert': ((1,), W.revert, 'enhance_revert'),
    'rpc_take_off_shenbing': ((0,), W.take_off, 'take_off_shenbing'),
    'rpc_shenbing_open_slot': ((2,), W.open_slot, 'shenbing_open_slot'),
    'rpc_shenbing_inherit_slots': ((2,), W.inherit_slots, 'shenbing_inherit_slots'),
    'rpc_shenbing_engrave': ((1,), W.engrave, 'shenbing_moyin'),
    'rpc_shenbing_view_apply': ((2,), W.apply_view, 'shenbing_view_apply'),
    'rpc_shenbing_skill_switch': ((2,), W.switch, 'shenbing_skill_switch'),
    'rpc_shenbing_take_on_diamond': ((3,), W.take_on_gem, 'shenbing_take_on_diamond'),
    'rpc_shenbing_take_off_diamond': ((2,), W.take_off_gem, 'shenbing_take_off_diamond'),
    'rpc_dragon_diamond_build': ((2,), W.forge_gem, 'dragon_diamond_build'),
    'rpc_dragon_diamond_free_treasure_box': ((4,), W.open_boxes, 'dragon_diamond_free_box'),
    'rpc_dragon_diamond_enhance': ((3,), W.enhance_gem, 'dragon_diamond_enhance'),
    'rpc_dragon_diamond_inherit_enhance': ((2,), W.inherit_enhance, 'dragon_diamond_enhance_inherit'),
    'rpc_dragon_diamond_dianhua': ((2,), W.refine, 'dragon_diamond_dianhua'),
    'rpc_dragon_diamond_sym': ((2,), W.combine, 'dragon_diamond_sym'),
    'rpc_change_dragon_diamond_teji': ((2,), W.change_skill, 'dragon_diamond_change_teji'),
    'rpc_dragon_diamond_inherit_skill': ((2, 4), W.inherit_skill, 'dragon_diamond_skill_inherit'),
    'rpc_dragon_diamond_skill_collection_up': ((2,), W.level_skill, 'skill_collection_up'),
    # LongshouyuService:515,518,523,526 via E_TRANS_SKILL_LEVEL and
    # E_DECOMPOSE_DIAMOND_SKILL, not the change_school or switch routes.
    'rpc_dragon_diamond_trans_skill_level': ((1,), W.exchange_skill_levels, 'trans_skill_level'),
    'rpc_dragon_diamond_decompose_skill': ((2,), W.decompose_skill, 'decompose_diamond_skill'),
}
_GIFTS = {'rpc_shenbing_fetch_free_gift': (0,), 'rpc_shenbing_buy_gift': (2,)}
# imp_stuffs:14 and imp_equip_attr.rpc_clear_equip_by_decompose_back.
_SHARED = {
    'rpc_equip_stuff': (W.equip, 3),
    'rpc_decompose_stuff': (W.decompose, 4),
    'rpc_decompose_multi_stuffs': (W.decompose_many, 18),
}
_BUY = 'shenbing_sale_try_buy'


def _messages(name, code, data):
    if name in _EVENTS:
        return [('shenbing_do_event', dict(event=_EVENTS[name][2], errcode=code, data=data))]
    if name in _GIFTS:
        # imp_shenbing:46,51 declares (Str, Int, Dict). ArtifactForgeService:
        # 699,709 reads err/data only. SERVER_DRAFT_POLICY: leave the unused
        # event string empty, without guessing a new event name.
        return [(name + '_back', '', code, data)]
    if name in _SHARED:
        action = _SHARED[name][1]
        extra = {'No': data['No']} if action == 4 and 'No' in data else {}
        messages = [('rpc_stuff_operation_back', action, code, extra)]
        if not code and data.get('special_stuffs'):
            # LongshouyuService:400 and lsy_zlz_huoqu:358 consume actual stack deltas.
            messages.append(('rpc_reward_recieve', dict(
                reason='decompose dragon diamond',
                reward=dict(stuffs=[], tokens=[], special_stuffs=data['special_stuffs']))))
        if not code and data.get('stuffs'):
            messages.append(('rpc_clear_equip_by_decompose_back', 0, {'stuffs': data['stuffs']}))
        return messages
    return [('rpc_shenbing_sale', name.removeprefix('shenbing_sale_'), code, data)]


def _operation(session):
    frame = getattr(session, 'frame_number', 0)
    if frame > 0 and getattr(session, 'session_id', None):
        return f'p10a.{session.session_id}.{frame}'
    return 'p10a.' + uuid4().hex


async def confirm_snapshot(session, entity_id, revision):
    """A fresh owner snapshot supersedes a lost delivery (services/trades.py)."""
    db = session.app.db
    for receipt in await db.pending(entity_id):
        if receipt.operation.startswith('p10a.') and receipt.revision <= revision:
            await db.delivered(receipt)


async def _sale(session, player, name, args, now):
    db, tw = session.app.db, session.app.world.tw
    owner = trade.owner_of(player)
    await db.chat(store.ensure_schema)
    sale = svc.Sale(tw, now)
    if name == 'shenbing_sale_sell':
        return lambda s: sale.offer(s, owner, session.char.nickname, *args), sale.post
    if name == _BUY:
        # ArtrifactShopService.buy:262. A foreign host is never contacted.
        pid, host, raw, count, price, no = args
        svc.require(type(host) is int and host == session.app.config.server_id, 150127)
        try:
            seller = session.app.codec.parse(pid)
        except ValueError:
            raise svc.Refused(150127) from None
    else:
        raw, = args
    sid = trade.text_id(raw)
    svc.require(sid, 150127)
    sale.listing = await db.chat(store.listing, svc.SHOP, sid)
    if name == _BUY:
        return lambda s: sale.buy(s, owner, seller, count, price, no), sale.settle
    if name == 'shenbing_sale_unsell':
        return lambda s: sale.unsell(s, owner), sale.withdraw
    return lambda s: sale.draw(s, owner), sale.collect


async def _handle_locked(session, player, name, args):
    world = session.app.world
    document = player.actor.properties
    if (not trade.has_roots(player, *ROOTS, DIAMONDS) or
            not DRAGON_DIAMOND_CHILDREN.keys() <= document.schema.children[DIAMONDS].children.keys()
            or not all(document.has_root(r) for r in (*ROOTS, DIAMONDS))):
        session.app.gaps.record('shenbing', name, 'schema_not_integrated', session=session)
        return
    now = trade.clock()
    # A server-local seller call has no incoming transport frame. Reusing
    # the last client frame would collide with a preceding forge or sale.
    local = name in ('shenbing_sale_sell', 'shenbing_sale_unsell', 'shenbing_sale_draw_money')
    operation = 'p10a.' + uuid4().hex if local else _operation(session)
    # SERVER_DRAFT_POLICY: use the same frame + encoded arguments convention
    # as the inventory receipts. A previous success for another item is unsafe.
    fingerprint = sha256(encode_args(args).SerializeToString()).hexdigest()
    try:
        if name in _GIFTS:
            svc.require(len(args) in _GIFTS[name], 150200)
            activity = document.schema.children.get('activity_info')
            svc.require(activity and ACTIVITY_CHILDREN.keys() <= activity.children.keys()
                        and document.has_root('activity_info'), 150202)
            extra = None

            def mutate(state):
                return svc.daily_gift(state, world.tw, *args, now=now)
        elif name in _EVENTS or name in _SHARED:
            action = _EVENTS[name][1] if name in _EVENTS else _SHARED[name][0]
            extra = None

            def mutate(state):
                return svc.operate(state, world.tw, action, args, now=now)
        else:
            mutate, extra = await _sale(session, player, name, args, now)
            if (world.players.get(player.actor.guid) is not player or player.session is not session
                    or player.pending or session.state != 'IN_GAME'):
                return

        def apply(state):
            try:
                return store.pack([name, fingerprint, mutate(state)]).encode()
            except TableError as exc:
                session.app.gaps.record('shenbing', name, str(exc), session=session)
                raise svc.Refused(svc.SYS_D) from None

        receipt = await world.change_locked(player, operation, apply, extra_commit=extra)
        result = store.unpack(receipt.result.decode())
        # Unverifiable older two-field receipts are cleared by confirm_snapshot.
        svc.require(len(result) == 3 and result[:2] == [name, fingerprint], svc.BAD_INPUT)
        data = result[2]
        if name in _SHARED and getattr(session, 'frame_number', 0) > 0:
            # A retry can arrive after decompose removed the very ID used for
            # routing. Remember one frame only, before attempting delivery.
            session._shenbing_shared_operation = operation
    except svc.Refused as exc:
        data = exc.data
        if name == _BUY:
            data = {'sale_id': trade.text_id(args[2])}
        await trade.deliver(session, player, [], _messages(name, exc.code, data))
    else:
        await trade.deliver(session, player, [receipt], _messages(name, 0, data))


async def _handle(session, name, args):
    async with trade.actor(session) as player:
        if player is not None:
            await _handle_locked(session, player, name, args)


async def sell(session, item_id, count, price):
    """Local seller entry, SaleServiceBase.sell:74. No new wire index."""
    await _handle(session, 'shenbing_sale_sell', [item_id, count, price])


async def unsell(session, sale_id):
    """Return unsold escrow, SaleServiceBase:177 / ArtrifactShopService:526."""
    await _handle(session, 'shenbing_sale_unsell', [sale_id])


async def draw_money(session, sale_id):
    """Local seller entry, SaleServiceBase.draw_money:217."""
    await _handle(session, 'shenbing_sale_draw_money', [sale_id])


async def try_shared(session, name, args):
    """Call before acquiring either equipment lock. Never claim an ordinary ID."""
    if name not in _SHARED:
        return False
    many = name == 'rpc_decompose_multi_stuffs'
    ids = args[0] if many else [args[0]]
    if type(ids) is not list:
        return False
    async with trade.actor(session) as player:
        if player is None:
            return True
        document = player.actor.properties
        if not all(document.has_root(r) for r in (BAG, DIAMONDS, WORN)):
            return False
        worn = document.snapshot_root(WORN, View.STORE)
        artifacts = document.snapshot_root(BAG, View.STORE)
        keys = {key for key, _ in entries(document.snapshot_root(DIAMONDS, View.STORE))}
        for key, item in entries(artifacts):
            keys.add(key)
            keys.update(item.get('dragon_diamonds', {}))
        if worn:
            keys.add(worn['ID'])
            keys.update(worn['dragon_diamonds'])
        retry = (getattr(session, 'frame_number', 0) > 0 and
                 getattr(session, '_shenbing_shared_operation', None) == _operation(session))
        if not retry and not any(trade.text_id(raw) in keys for raw in ids):
            return False
        await _handle_locked(session, player, name, args)
        return True


async def _preview(session, name, args):
    """ArtifactUnlockConfirm._init_content:67 logs the preceding slot.

    The UI waits for no RPC result. Only a separate open_slot can change a hole.
    """
    previous, raw = args
    async with trade.actor(session) as player:
        if player is None:
            return
        doc = player.actor.properties
        tw = session.app.world.tw
        if (not doc.has_root(BAG) or not doc.has_root(WORN) or type(previous) is not int
                or previous + 1 not in tw.rows['shenbing_hole_open_upgrade']):
            return
        # Combat.in_battle is live owner state, not part of a checkpoint.
        state = {r: doc.snapshot_root(r, View.OWNER)
                 for r in ('base', BAG, WORN, 'combat', 'arena', 'pvp_battle') if doc.has_root(r)}
        try:
            svc._gate(state, tw)
            _, item = svc._artifact(state, raw)
            if previous + 1 in item['dragon_diamonds_info']:
                return
        except svc.Refused:
            return
        session.log('protocol', event='shenbing_unlock_preview', previous_slot=previous)


ROUTES = {
    **{name: Method(_handle, count, 'catalog') for name, (count, _, _) in _EVENTS.items()},
    **{name: Method(_handle, count, 'catalog') for name, count in _GIFTS.items()},
    _BUY: Method(_handle, (6,), 'catalog'),
    'rpc_shenbing_unlock_slot_salog': Method(_preview, (2,), 'catalog'),
}
