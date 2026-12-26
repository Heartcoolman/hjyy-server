"""Owner-only TW secret book RPCs and committed property updates."""
from copy import deepcopy
from uuid import uuid4

from hjyy.services import secret_book
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from .registry import Method

_ACTIONS = {
    'rpc_secret_book_compound': secret_book.E_OP_COMPOUND,
    'rpc_secret_book_activate': secret_book.E_OP_ACTIVATE,
    'rpc_secret_book_plan_save': secret_book.E_OP_EQUIP,
    'rpc_secret_book_plan_switch': secret_book.E_OP_PLAN_SWITCH,
    'rpc_secret_book_level_up': secret_book.E_OP_LEVEL_UP,
    'rpc_secret_book_enhance': secret_book.E_OP_ENHANCE,
}


def _run(name, draft, tw, args):
    if name == 'rpc_secret_book_compound':
        return secret_book.compound(draft, tw, args[0])
    if name == 'rpc_secret_book_activate':
        return secret_book.activate(draft, tw, args[0])
    if name == 'rpc_secret_book_plan_save':
        return secret_book.plan_save(draft, tw, args[0], args[1])
    if name == 'rpc_secret_book_plan_switch':
        return secret_book.plan_switch(draft, tw, args[0])
    if name == 'rpc_secret_book_level_up':
        return secret_book.level_up(draft, tw, args[0])
    return secret_book.enhance(draft, tw, args[0])


async def handle(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        draft = player.actor.properties.snapshot(View.STORE)
        owner_base = player.actor.properties.snapshot_root('base', View.OWNER)
        if isinstance(draft.get('base'), dict) and 'school' in owner_base:
            # school is public, not persistent; formula recalculation still needs it.
            draft['base']['school'] = owner_base['school']
        action = _ACTIONS[name]
        err = _run(name, draft, world.tw, args)
        receipt = None
        if err == secret_book.E_SECRET_BOOK_OK:
            def apply(state):
                if 'secret_book' in draft:
                    state['secret_book'] = deepcopy(draft['secret_book'])
                if 'secret_book_stuffs_data' in draft:
                    new = draft['secret_book_stuffs_data']
                    if 'secret_book_stuffs_data' not in state:
                        state['secret_book_stuffs_data'] = deepcopy(new)
                    else:
                        old = state['secret_book_stuffs_data']
                        for key in list(old):
                            if key not in new:
                                del old[key]
                        for key, value in new.items():
                            if key == 'capacity' or key not in old or not isinstance(old[key], dict):
                                old[key] = deepcopy(value)
                            else:
                                old[key]['No'] = value['No']
                                old[key]['wrap_count'] = value['wrap_count']
                                old[key]['index'] = value['index']
                if 'base' in state and 'base' in draft and 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
                if NORMAL_BAG in state and NORMAL_BAG in draft:
                    old, new = state[NORMAL_BAG], draft[NORMAL_BAG]
                    for key in old.keys() - new.keys():
                        if key not in ('capacity', 'count'):
                            del old[key]
                    for key, stack in item_entries(new):
                        if key in old:
                            old[key]['wrap_count'] = stack['wrap_count']
                        else:
                            old[key] = stack
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        code = secret_book.callback_code(action, err)
        if action in (secret_book.E_OP_LEVEL_UP, secret_book.E_OP_ENHANCE):
            book, _ = secret_book._book_target(draft, args[0])
            session.log('protocol', event='secret_book_progress', action=action, err=code,
                        template=book['No'] if book else None,
                        level=book.get('level') if book else None,
                        enhance_level=book.get('enhance_level') if book else None)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            # SecretBookService.rpc_callback -> imp_secret_book.py:13.
            await session.reply('rpc_secret_book_operation_back', action, code, {})
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_secret_book_compound': Method(handle, (1,), 'catalog'),
    'rpc_secret_book_activate': Method(handle, (1,), 'catalog'),
    'rpc_secret_book_plan_save': Method(handle, (2,), 'catalog'),
    'rpc_secret_book_plan_switch': Method(handle, (1,), 'catalog'),
    'rpc_secret_book_level_up': Method(handle, (1,), 'catalog'),
    'rpc_secret_book_enhance': Method(handle, (1,), 'catalog'),
}
