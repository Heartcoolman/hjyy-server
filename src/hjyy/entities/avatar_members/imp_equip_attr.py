"""Owner-only TW equipment operations. Commit before the callback. server-only draft."""
import time
from uuid import uuid4

from hjyy.services import (chamber, diamonds, equip_gems, equip_growth, equip_refine,
                           equip_upgrade as upgrade, p9_equip_deep, trade)
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.schema import View
from .registry import Method

_GROWTH_NAMES = ('rpc_inherit_equip', 'rpc_upgrade_equip', 'rpc_compound_equip', 'rpc_upstage_equip')


def _log_diamond_rejection(session, name, args, level, err):
    # Keep malformed wire strings, binary values and nested payloads out of JSON.
    def number(value):
        return value if type(value) is int else None

    def amounts(values):
        if (type(values) is dict and len(values) <= 16
                and all(type(k) is int and type(v) is int for k, v in values.items())):
            return values
        return None

    no, count, source, *purchases = args
    session.log('protocol', event='diamond_combine_rejected', rpc_name=name,
                No=number(no), count=number(count), level=level, err=err,
                source=amounts(source) if purchases else number(source),
                purchases=amounts(purchases[0]) if purchases else {})


async def operate(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        if name in ('rpc_enhance_equip', 'rpc_enhance_equip_multi'):
            # EquipEnhance:441–456 has no order id. Check the transport
            # receipt first, even when the previous call used the last stone.
            def enhance(state):
                code = upgrade.enhance(state, world.tw, *args, multi=name.endswith('_multi'))
                return code, [upgrade.SUCCEED, upgrade.OK, 0]

            try:
                receipts, err, reply = await trade.settle_wallet_locked(
                    player, name, [trade.fingerprint(args)], enhance)
            except ValueError:
                receipts, err = [], upgrade.INVALID
            async with movement_delivery(session):
                if receipts:
                    await world.flush_owner(player)
                await session.reply(name + '_back', *([upgrade.FAILED, err, 0] if err else reply))
            for receipt in receipts:
                await session.app.db.delivered(receipt)
            return
        draft = player.actor.properties.snapshot(View.STORE)
        if name in _GROWTH_NAMES:
            # Eligibility uses the current character identity, including legacy saves.
            draft['base']['school'] = session.char.school
        extra = ()
        inherit_callback = None
        inherit_id_wire = b''
        if name == 'rpc_refine_equip':
            err = equip_refine.preview(draft, world.tw, *args, now=int(time.time()),
                                       created=session.char.created_at, in_battle=player.combat.in_battle)
        elif name == 'rpc_confirm_refine':
            err = equip_refine.confirm(draft, world.tw, *args)
        elif name in ('rpc_take_on_diamond', 'rpc_take_off_diamond'):
            err, extra = equip_gems.socket(draft, world.tw, *args, remove=name == 'rpc_take_off_diamond')
        elif name in ('rpc_sym_diamond', 'rpc_quick_sym_diamond'):
            err, info = equip_gems.combine(draft, world.tw, *args, now=int(time.time()),
                                          quick=name == 'rpc_quick_sym_diamond')
            if err:
                _log_diamond_rejection(session, name, args, draft['base']['level'], err)
            extra = (info,)
        elif name == 'rpc_inherit_equip':
            params = args
            if len(args) == 13:
                params, inherit_callback = args[:-1], args[-1]
            raw_id = params[-1]
            if isinstance(raw_id, (str, bytes)):
                inherit_id_wire = raw_id
            extra = (inherit_id_wire,)
            err = p9_equip_deep.inherit(draft, world.tw, *params)
        elif name == 'rpc_upgrade_equip':
            err = equip_growth.upgrade(draft, world.tw, *args) if len(args) == 1 else upgrade.INVALID
            raw_id = args[0] if args else b''
            extra = (raw_id if isinstance(raw_id, (str, bytes)) else b'',)
        elif name == 'rpc_compound_equip':
            err = equip_growth.compound(draft, world.tw, *args) if len(args) == 1 else upgrade.INVALID
            # imp_equip_attr:138 skips E_PLAY_FLY_TO_BAG only when e_No == -1.
            e_no = args[0] if (not err and args and type(args[0]) is int) else -1
            extra = (e_no,)
        elif name == 'rpc_upstage_equip':
            err = equip_growth.upstage(draft, world.tw, *args) if len(args) == 1 else upgrade.INVALID
        receipt = None
        if not err:
            def save(state):
                state[BAG], state[WORN] = draft[BAG], draft[WORN]
                if 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
                # guider_activity_task_complete[4,5,49] are updated by
                # enhance, socket and upgrade on the same detached draft.
                if 'green_hand' in draft:
                    state['green_hand'] = draft['green_hand']
                if name == 'rpc_quick_sym_diamond':
                    state[chamber.BOOK] = draft[chamber.BOOK]
                # Preserve transient metadata on partially consumed stacks.
                for root in (NORMAL_BAG, diamonds.BAG):
                    old, new = state[root], draft[root]
                    for key in old.keys() - new.keys():
                        del old[key]
                    for key, stack in item_entries(new):
                        if key in old:
                            old[key]['wrap_count'] = stack['wrap_count']
                        else:
                            old[key] = stack
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            action = upgrade.FAILED if err else upgrade.SUCCEED
            if name in _GROWTH_NAMES:
                # imp_equip_attr:90-153 and equip_attr_consts.py:122-123.
                code = equip_growth.OK if not err else err
                await session.reply(name + '_back', action, code, *extra)
                if name == 'rpc_inherit_equip' and type(inherit_callback) is int and 0 < inherit_callback < 2 ** 63:
                    # NetCallHelper.callback_from_server:41 pops the registered
                    # callback and calls _rpc_jicheng_back / rpc_back(data).
                    payload = {'r': 0 if err else 1, 'err': code, 'inherit_id': inherit_id_wire}
                    await session.reply('rpc_helper_from_server', inherit_callback, payload)
            else:
                # imp_equip_attr:66,81 refresh the required list on errcode == SUCCEED.
                code = upgrade.SUCCEED if not err and name.endswith('_diamond') else err
                await session.reply(name + '_back', action, code, *extra)
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(operate, (arity,), 'catalog') for name, arity in (
    ('rpc_enhance_equip', 3), ('rpc_enhance_equip_multi', 3),
    ('rpc_refine_equip', 5), ('rpc_confirm_refine', 3),
    ('rpc_take_on_diamond', 3), ('rpc_take_off_diamond', 2),
    ('rpc_sym_diamond', 3), ('rpc_quick_sym_diamond', 4),
    ('rpc_upgrade_equip', 1), ('rpc_compound_equip', 1), ('rpc_upstage_equip', 1),
)}
# EquipAttrService.inherit_equip:588 calls directly. EquipInherit:1001 and
# AutoInheritDialog:206 use NetCallHelper.call_server with a callback.
ROUTES['rpc_inherit_equip'] = Method(
    operate, (8,), 'catalog', alternatives=((12, ('callback_id',)),))
