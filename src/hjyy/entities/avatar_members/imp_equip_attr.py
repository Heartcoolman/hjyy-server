"""Owner-only TW equipment operations, committed before the client callback."""
import sys
import time
from uuid import uuid4

from hjyy.services import (chamber, diamonds, equip_gems, equip_growth, equip_refine,
                           equip_upgrade as upgrade)
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.schema import View
from .registry import Method

_GROWTH_NAMES = ('rpc_inherit_equip', 'rpc_upgrade_equip', 'rpc_compound_equip', 'rpc_upstage_equip')


class _InheritMethod(Method):
    """rpc_inherit_equip has two wire shapes (rpc_catalog_full.json index 1375347618).

    EquipAttrService.inherit_equip:582 calls ``avatar.server.rpc_inherit_equip``
    with 8 positional args and no kwargs (8, 0). EquipInherit:947 and
    AutoInheritDialog:184 go through NetCallHelper.call_server:30, which attaches
    ``callback_id`` as the only kwarg (12, 1).

    gateway/dispatcher.py checks ``kwargs.keys() != set(keys)`` against
    ``member.keywords`` and extends ``args`` with ``kwargs[key]`` for each key.
    Reporting ``('callback_id',)`` only while inside ``dispatch`` with exactly
    ``{'callback_id'}`` lets both shapes pass and delivers 8 or 9 args (8+kw /
    12+kw) to ``operate``. ``signatures`` stays pinned to the catalog arities.
    """

    @property
    def keywords(self):
        frame = sys._getframe(1)
        code = frame.f_code
        if code.co_name == 'dispatch' and code.co_filename.endswith('gateway/dispatcher.py'):
            kwargs = frame.f_locals.get('kwargs')
            if isinstance(kwargs, dict) and set(kwargs) == {'callback_id'}:
                return ('callback_id',)
        return ()

    @keywords.setter
    def keywords(self, value):
        pass

    @property
    def signatures(self):
        return {(8, 0), (12, 1)}


def _inherit_args(args):
    """Return (service_args, callback_id). callback_id is None for direct 8-pos calls."""
    if len(args) == 8:
        return args, None
    if len(args) == 9:
        return args[:8], args[8]
    if len(args) == 12:
        return args, None
    if len(args) == 13:
        return args[:12], args[12]
    return (), None


async def operate(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        draft = player.actor.properties.snapshot(View.STORE)
        if name in _GROWTH_NAMES:
            # school is PUBLIC (not PERSISTENT) in LIVE base, so View.STORE omits
            # it, while equipment._eligible / equip_compose need base['school'].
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
            extra = (info,)
        elif name == 'rpc_inherit_equip':
            params, inherit_callback = _inherit_args(args)
            raw_id = params[-1] if params else b''
            if isinstance(raw_id, (str, bytes)):
                inherit_id_wire = raw_id
            extra = (inherit_id_wire,)
            err = equip_growth.inherit(draft, world.tw, *params) if params else equip_growth.INVALID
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
        else:
            err = upgrade.enhance(draft, world.tw, *args, multi=name.endswith('_multi'))
            # EquipEnhance:441–456. No fortune bonus without an evidenced active benefit.
            extra = (0,)
        receipt = None
        if not err:
            def save(state):
                state[BAG], state[WORN] = draft[BAG], draft[WORN]
                if 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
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
ROUTES['rpc_inherit_equip'] = _InheritMethod(operate, (8, 12), 'catalog', ('callback_id',))
