"""SyncMainPlayer.start_local_move:42 and stop_local_move:51 without route checks."""
import time

from .registry import Method

START, STOP = 'start_local_move', 'stop_local_move'


async def local_move(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid) if world else None
    if player is None or player.session is not session:
        return
    async with player.lock:
        now = time.monotonic()
        if (world.players.get(session.entity.guid) is not player
                or player.session is not session or player.pending
                or session.state != 'IN_GAME' or player.combat.dead):
            return
        if player.travel is not None:
            player.travel.local_move(player, name == START, args, now)
        if name == STOP:
            player.actor.stop_run(now)


ROUTES = {
    START: Method(local_move, (0,), 'catalog', ('space_id',)),
    STOP: Method(local_move, (0,), 'catalog', ('pos', 'b')),
}
