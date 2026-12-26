"""R4 rank requests on a disposable local TCP/Protobuf server."""
from dataclasses import replace
from unittest.mock import patch

from tests.e2e.world_case import WorldCase
from tests.simulator.client import CHARACTER
from tests.unit import test_rank_p4e as base


class CareerWire(WorldCase):
    share = False
    reply, board = base.Server.reply, base.Server.board

    async def test_shengya_4_unlisted_followup_then_committed_score_and_index(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=4, body_type=1):
                player = await self.enter(client)
            await self.admin.execute('@lv 89', guid=player.actor.guid)
            blank = await self.board(client, 'shengya_4')
            self.assertEqual((blank['rank'], blank['my_rank'], blank['bucket']), ([], -1, {}))
            pid = self.server.codec.wire(player.session.char.id)
            await client.call(base.C2S['rank_get_my_data'][0], b'shengya_4', pid)
            mine, request = await self.reply(client, 'rank_rpc_get_my_data')
            self.assertEqual((mine['my_rank'], mine['my_data']['score'], request), (-1, 0, pid))

            def seed(data):
                data['career']['score_data'].update({1: dict(ID=1, score=1000),
                                                     2: dict(ID=2, score=1003)})
                return b''

            async with player.lock:
                await self.world.change_locked(player, 'career-checkpoint', seed)
            page = await self.board(client, 'shengya_4')
            self.assertEqual((page['my_rank'], page['bucket']), (0, {'1': 1}))
            self.assertEqual((page['rank'][0]['pid'], page['rank'][0]['score']), (pid, 1001))
            self.assertEqual((await self.board(client, 'shengya_4', 2))['rank'], [])
            await client.call(base.C2S['rank_get_rank_index'][0], b'shengya_4', pid)
            self.assertEqual(await self.reply(client, 'rank_rpc_get_rank_idx'), [b'shengya_4', pid, 0])
            self.assertEqual((await self.board(client, 'shengya_1'))['rank'], [])
            self.assertFalse(self.server.gaps.counts[('xiuwei_rank', 'rank_get_ranklist', 'unknown_board')])
