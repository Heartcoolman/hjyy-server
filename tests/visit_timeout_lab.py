"""Run one missed-arrival experiment with the isolated local Android lab.

From the project root, run python3 -B -m tests.visit_timeout_lab. Only the
first outbound visit loses movement samples. The timer, return, persistence
and transport are the same as in scripts.serve_lab --travel.
"""
import asyncio
from unittest.mock import patch

from scripts import serve_lab
from hjyy.entities import player_avatar


async def main():
    original = player_avatar.move
    trip = None

    async def omit_first_arrival(session, msg):
        nonlocal trip
        world = session.app.world
        player = world.players.get(session.entity.guid)
        if (player and player.session is session and player.pending
                and player.actor.body.spaceno != world.visits.home):
            key = session.session_id, player.view.epoch
            if trip is None:
                trip = key
            if key == trip:
                session.log('protocol', event='test_omitted_arrival',
                            epoch=player.view.epoch, scene=player.actor.body.spaceno)
                return
        await original(session, msg)

    print('测试模式会忽略首次前往第二张地图期间的位置上报。', flush=True)
    with patch.object(player_avatar, 'move', omit_first_arrival):
        await serve_lab.main(travel=True)


if __name__ == '__main__':
    asyncio.run(main())
