"""Schedule experience on the initial TCP frame, level transition, game day and restart."""
from hjyy.services import day_play, mail
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class ScheduleExperience(Loopback):
    def check_limits(self, base):
        limit = self.tw.get('player_max_exp', base['level'])['routine_exp_max_init']
        self.assertGreater(base['today_max_base_exp'], 0)
        self.assertEqual(base['today_max_base_exp'], limit)
        self.assertEqual(float(base['today_max_server_exp']) / limit, 0)
        self.assertEqual(base['yingfu_exp'], 0)

    async def test_created_upgraded_rolled_and_reloaded(self):
        raw = await self.client().__aenter__()
        await raw.login(self.config.users[0])
        pid = await raw.create('日程少侠')
        await raw.enter(pid)
        peer = coop.Peer(raw, raw.properties)
        self.open_peers.append(peer)
        role = self.world.players[raw.entity.guid]
        self.check_limits(peer.props['base'])
        old = peer.props['base']['today_max_base_exp']
        eid = await mail.send_mail(self.server, pid, title='经验', content='升级验证',
                                   reward={'exp': self.tw.level_start(90) - self.base(role)['exp']})
        name = 'rpc_email_receive_email_reward'
        reply = await self.rpc(peer, name, mail.SYS_EMAIL, eid, back=name + '_back')
        self.assertEqual(reply[0], 0)
        await peer.wait_for(lambda: peer.props['base']['level'] == 90)
        self.check_limits(peer.props['base'])
        self.assertNotEqual(peer.props['base']['today_max_base_exp'], old)

        last = peer.props['day_play']['refresh_time']
        stamp = last + 86400
        async with role.lock:
            await self.world._rollover_locked(role, stamp, day_play.game_day(self.tw, last),
                                              day_play.game_day(self.tw, stamp))
        await peer.wait_for(lambda: peer.props['day_play']['refresh_time'] == stamp)
        self.check_limits(peer.props['base'])
        await self.restart()
        peer, _ = await self.resume(0)
        self.assertEqual(peer.props['base']['level'], 90)
        self.check_limits(peer.props['base'])
