"""TW MainPlayerService.set_run_mode and reset_run_mode (main_player.py:252–283)."""
from uuid import uuid4
import time

from hjyy.services import item_settings, mounts
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def switch(session, name, args):
    mode, = args
    if type(mode) is not int or mode not in (0, 1):
        return
    manual = name == 'rpc_run_set_mode_manually'
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        if player.combat.in_battle or (manual and player.air.active):
            return
        if mode and world.tw.get('scene_info', player.actor.body.spaceno).get('fb_run'):
            return
        props = player.actor.properties
        move = props.snapshot_root('move_data', View.OWNER) if props.has_root('move_data') else {}
        if move.get('run_mode', 0) == mode:
            if not manual:
                return
            prefs = (props.snapshot_root(item_settings.DATA, View.OWNER)
                     if props.has_root(item_settings.DATA) else {})
            if prefs.get('saved_run_mode', 0) == mode:
                return

        patch = mounts.live_speed(world, player, run_mode=mode)

        def change(state):
            state.setdefault('move_data', {})['run_mode'] = mode
            mounts.apply_speed(state, patch)
            if manual:
                state.setdefault(item_settings.DATA, {})['saved_run_mode'] = mode
            return name.encode('ascii')

        if player.travel:
            player.travel.reconcile_rate(player, time.monotonic())
        receipt = await world.change_locked(player, uuid4().hex, change)
        async with movement_delivery(session):
            await world.flush_owner(player)
        await world.app.db.delivered(receipt)


ROUTES = {name: Method(switch, (1,), 'catalog')
          for name in ('rpc_run_set_mode', 'rpc_run_set_mode_manually')}
