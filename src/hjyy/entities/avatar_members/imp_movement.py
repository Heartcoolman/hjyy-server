"""Map arrival hints and stop requests, separate from position frames."""
import asyncio
import time

from hjyy.entities.player_avatar import correct
from hjyy.services import chapter, friends, mail, skill_panel
from .registry import Method


async def loading(session, name, args):
    if not isinstance(args[0], dict):
        # WorldManager.__all_load_complete:1050 builds a map. Reject
        # malformed hints before consuming the per-transfer pose resend.
        session.app.gaps.record('movement', name, 'invalid_loading_info', session=session)
        return
    if world := session.app.world:
        player = world.players[session.entity.guid]
        async with player.lock:
            if (player.session is not session or session.state != 'IN_GAME'
                    or world.players.get(session.entity.guid) is not player):
                return
            # A local load notification cannot confirm the map or change its timer.
            if player.arrival_deadline and player.travel and not player.travel.loading_hint_seen:
                player.travel.loading_hint_seen = True
                await correct(player, 'loaded_without_position', time.monotonic())
            if session.app.config.auto_chapter:
                # WorldManager.__all_load_complete:1050. On rejoin the server
                # can see nearby story mobs while the loading screen is up.
                player.view.scene_loaded = True
                await chapter.recover_locked(world, player)
                await chapter.begin_locked(world, player, initial_load=True)
            # WorldManager.__all_load_complete:1050 also runs after map changes.
            # Keep the first task on the player until logout, even after it finishes.
            if session.app.config.catalog_items and player.mail_login_task is None:
                player.mail_login_task = asyncio.create_task(
                    mail.on_login(world, player), name=f'world-mail-login-{player.actor.guid}')
                # Older clients no longer acknowledge an already opened tab.
                await skill_panel.purify_hint_locked(world, player)
        if session.app.config.catalog_items and not player.friends_ready:
            await friends.online(world, player)


async def failure(session, name, args):
    if world := session.app.world:
        player = world.players[session.entity.guid]
        async with player.lock:
            await world.visits.failed(player, 'client_load_failure')


async def stop(session, name, args):
    if world := session.app.world:
        player = world.players[session.entity.guid]
        async with player.lock:
            if not player.pending:
                player.actor.stop_run(time.monotonic())
    session.app.counters['run_stops'] += 1


ROUTES = {
    'loading_completed': Method(loading, (1,), 'base'),
    'space_force_enter_space': Method(failure, (0,), 'base'),
    'rpc_stop_run': Method(stop, (0,), 'base'),
}
