"""TW 63.1.1.79 personal inventory, server-only draft.

imp_bank.py:10 -> bank_service.py:20,147..171. imp_temp_bag.py:10 ->
temp_bag_service.py:21,72,78,94: positional event, err, dict. Batch store
uses the store callback. imp_festival_shop.py:52 -> daily_buy_service.py:25
consumes one dict, event from charge_activity_consts and key err_code.
imp_stuffs.py:14 -> stuff_service.py:219 and bag_batch_type.py:378,446
consume a single ACTION_USE_STUFF result for the batched pair of lists.
"""
from hashlib import sha256
from uuid import uuid4

from hjyy.protocol.prop_codec import encode_args
from hjyy.services import p10_inventory as svc, stacks, trade
from hjyy.services.tables import TableError
from hjyy.sync.schema import View
from hjyy.storage import trade as store
from hjyy.sync.p10_inventory import BANK, TEMP
from .registry import Method

_BANK = {
    'bank_store': (2, 'store'), 'bank_store_all': (2, 'store'),
    'bank_fetch': (2, 'fetch'), 'bank_unlock': (1, 'unlock'),
    'bank_clear_up': (1, 'clear_up'), 'bank_expand_capacity': (2, 'expand_capacity'),
}
_TEMP = {
    'temp_bag_fetch': (1, 'fetch'), 'temp_bag_discard': (1, 'discard'),
    'temp_bag_clear_bag': (0, 'discard'),
}
_CART = 'rpc_shopping_cart_settle_stuffs'
_MULTI = 'rpc_use_multi_stuffs'


def _reply(name, code, extra):
    if name in _BANK:
        return 'rpc_bank', _BANK[name][1], code, {}
    if name in _TEMP:
        return 'rpc_temp_bag', _TEMP[name][1], code, {}
    if name == _CART:
        return 'rpc_shopping_cart_event', dict(event='e_shopping_cart_settle_stuffs', err_code=code)
    return 'rpc_stuff_operation_back', stacks.USE, code, extra


def _operation(session):
    frame = getattr(session, 'frame_number', 0)
    if frame > 0 and getattr(session, 'session_id', None):
        return f'p10items.{session.session_id}.{frame}'
    return 'p10items.' + uuid4().hex


async def confirm_snapshot(session, entity_id, revision):
    """A full fresh owner snapshot supersedes a lost incremental delivery."""
    db = session.app.db
    for receipt in await db.pending(entity_id):
        if receipt.operation.startswith('p10items.') and receipt.revision <= revision:
            await db.delivered(receipt)


async def handle(session, name, args):
    async with trade.actor(session) as player:
        if player is None:
            return
        doc = player.actor.properties
        if not all(doc.has_root(k) for k in (BANK, TEMP, 'activity_info')):
            session.app.gaps.record('inventory', name, 'schema_not_integrated', session=session)
            return
        world, now = session.app.world, trade.clock()
        request = sha256(encode_args(args).SerializeToString()).hexdigest()

        effects = {}

        def treasury(db, pid, saved):
            award = effects.get('award')
            if award and award.funds:
                award.guild_commit(world.tw, db, pid)

        def apply(state):
            extra, audit = {}, {}
            try:
                if name in _BANK:
                    svc.bank(state, world.tw, name, *args)
                elif name in _TEMP:
                    svc.temporary(state, world.tw, name, *args)
                elif name == _CART:
                    audit = svc.settle(world, state, *args, now)
                else:
                    extra = svc.use_multi(world, state, *args, player=player, effects=effects)
            except TableError as exc:
                session.app.gaps.record('inventory', name, str(exc), session=session)
                raise svc.Refused(svc.CART_CONFIG if name == _CART else stacks.BAD_ITEM) from None
            return store.pack([name, request, extra, audit]).encode()

        try:
            if name == _MULTI and await svc.festival_batch_locked(
                    world, player, doc.snapshot(View.STORE), *args):
                return
            receipt = await world.change_locked(player, _operation(session), apply,
                                                extra_commit=treasury if name == _MULTI else None)
            original, fingerprint, extra, _ = store.unpack(receipt.result.decode())
            svc.require(original == name and request == fingerprint, stacks.BAD_INPUT)
        except svc.Refused as exc:
            await trade.deliver(session, player, [], [_reply(name, exc.code, exc.data)])
        else:
            messages = [_reply(name, 0, extra)]
            messages.extend(('rpc_renwuzhi_card_obtain_inform', *row)
                            for row in effects.get('informs', ()))
            await trade.deliver(session, player, [receipt], messages)


ROUTES = {
    **{name: Method(handle, (n,), 'catalog') for name, (n, _) in {**_BANK, **_TEMP}.items()},
    _CART: Method(handle, (1,), 'catalog'),
    _MULTI: Method(handle, (2,), 'catalog'),
}
