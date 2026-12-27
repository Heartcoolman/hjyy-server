"""TW 63.1.1.79 replace_effect.py:107,110,228. server-only draft.

Both calls send one effect ID. imp_replace_effect:11 declares a single
response rpc_replace_ef_equip(Int, Dict) for the wardrobe refresh.
"""
import time
from uuid import uuid4

from hjyy.services import day_play, replace_effects
from hjyy.services.movement import movement_delivery
from hjyy.sync.replace_effects import ROOT
from hjyy.sync.schema import View
from .registry import Method


async def change(session, name, args):
    async with day_play.owner(session, ROOT, name) as player:
        if player is None:
            return
        world = session.app.world
        draft = player.actor.properties.snapshot(View.STORE)
        before = draft.get(ROOT)
        now = int(time.time())
        code = replace_effects.equip(draft, world.tw, args[0], name == 'rpc_replace_ef_unequip', now)
        # A request for an expired effect still clears a previously worn slot.
        if not code or before is not None and draft[ROOT] != player.actor.properties.snapshot_root(ROOT, View.STORE):
            def save(state):
                state[ROOT] = draft[ROOT]
                return b'replace_effect_equip'

            receipt = await world.change_locked(player, uuid4().hex, save)
        else:
            receipt = None
        async with movement_delivery(session):
            await world.flush_owner(player)
            await session.reply('rpc_replace_ef_equip', code, {})
        if receipt:
            await world.app.db.delivered(receipt)


ROUTES = {name: Method(change, (1,), 'catalog')
          for name in ('rpc_replace_ef_equip', 'rpc_replace_ef_unequip')}
