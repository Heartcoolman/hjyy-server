"""Map arrival hints and stop requests, separate from position frames."""
import asyncio
import time

from hjyy.services import chapter, friends, mail, skill_panel
from hjyy.services.movement import movement_delivery
from .registry import Method


def _current(player, session):
    received = getattr(session, 'frame_received_at', None)
    return (player.session is session and session.state == 'IN_GAME'
            and session.app.world.players.get(session.entity.guid) is player
            and (received is None or received >= player.transfer_started))


async def loading(session, name, args):
    if len(args) != 1 or not isinstance(args[0], dict):
        # WorldManager.__all_load_complete:1050 builds a map. Reject
        # malformed hints before consuming the per-transfer pose resend.
        session.app.gaps.record('movement', name, 'invalid_loading_info', session=session)
        return
    if world := session.app.world:
        player = world.players.get(session.entity.guid)
        if not player:
            return
        async with player.lock:
            if not _current(player, session) or await world.visits.expire_locked(player):
                return
            now = time.monotonic()
            if player.pending and player.retained_transfer:
                if not await world.visits.confirm_loading_locked(player, now):
                    return
            else:
                # A normal load only earns one reminder. Never copy main_pos
                # or main_spos, or extend the server's arrival deadline.
                if player.arrival_deadline and player.travel and not player.travel.loading_hint_seen:
                    body = player.actor.body
                    async with movement_delivery(session):
                        await session.reply('on_transform_updated', list(body.position), body.yaw)
                    player.travel.loading_hint_seen = True
                if session.app.config.auto_chapter:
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
    if (world := session.app.world) and (player := world.players.get(session.entity.guid)):
        async with player.lock:
            if _current(player, session):
                await world.visits.failed(player, 'client_load_failure')


async def stop(session, name, args):
    if (world := session.app.world) and (player := world.players.get(session.entity.guid)):
        async with player.lock:
            if _current(player, session) and not player.pending:
                player.actor.stop_run(time.monotonic())
    session.app.counters['run_stops'] += 1


ROUTES = {
    'loading_completed': Method(loading, (1,), 'base'),
    'space_force_enter_space': Method(failure, (0,), 'base'),
    'rpc_stop_run': Method(stop, (0,), 'base'),
}
