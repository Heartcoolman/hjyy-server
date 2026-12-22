from dataclasses import replace
import json
from unittest.mock import patch

from .support import OfflineTest


class LoginHandoff(OfflineTest):
    async def test_account_timer_fires_after_selection_before_avatar_creation(self):
        self.config = replace(self.config, id_format='base64')
        server = await self.start()
        async with self.client() as client:
            await client.login()
            pid = await client.create()
            call = client.call

            async def with_pending_timer(name, *args):
                await call(name, *args)
                if name == 'player_login':
                    await call('account_heart_bit')

            with patch.object(client, 'call', with_pending_timer):
                await client.enter(pid)
            await client.heartbeat()
            await client.time_sync()  # The reply follows both timer frames.
            self.assertEqual(server.counters['account_heartbeats'], 0)
            self.assertEqual(server.counters['avatar_heartbeats'], 1)
            self.assertNotIn('heart_bit_callback', client.calls)
            self.assertEqual(server.snapshot()['online'], 1)
        await self.wait_empty()
        lines = (self.config.runtime / 'logs/protocol.jsonl').read_text().splitlines()
        self.assertEqual(sum(json.loads(line)['event'] == 'discard_previous_account_heartbeat'
                             for line in lines), 1)
