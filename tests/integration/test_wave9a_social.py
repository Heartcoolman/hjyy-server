"""TW 63.1.1.79 server-only draft. Real loopback TCP, disposable SQLite."""
import asyncio
from dataclasses import replace

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import lunjian_battle as duel, p8_mentor as mentor
from tests.integration import test_dungeon_coop as coop, test_wave3b_pvp
from tests.integration.lv129_support import Loopback


class Social(Loopback):
    make_team = coop.DungeonCoop.make_team
    swing = test_wave3b_pvp.Battles.swing

    def setUp(self):
        super().setUp()
        # common/IdManager.is_valid_id:46 checks 16-byte Base64 ids.
        self.config = replace(self.config, id_format='base64')

    async def arena(self, peer, number):
        packet, = await peer.wait_rpc('arena_do_event', lambda d: d[0]['event'] == number, timeout=6)
        self.assertEqual(packet['errcode'], 1)
        return packet['data']

    async def match(self):
        self.use_lunjian_window()
        coop.IDX_MAP[calculate_rpc_index('arena_do_event')] = 'arena_do_event'
        a, left = await self.new_peer(0, level=19)
        b, right = await self.new_peer(1, level=19)
        for peer, role in ((a, left), (b, right)):
            await self.arrive(peer, role, 5)
            peer.inbox.clear()
            result, = await self.rpc(peer, 'lunjian_match', back='lunjian_do_event')
            self.assertEqual(result['errcode'], 1)
        await self.acknowledge_transfer([a, b], [left, right])
        battle = duel.battle_for(self.world, left)
        await a.wait_for(lambda: battle.state == duel.PREPARING)
        self.assertEqual(battle.arena, 1005)
        self.assertFalse(duel.can_damage(self.world, left, right))
        return a, left, b, right, battle

    async def test_preparation_real_hits_result_return_and_restart(self):
        a, left, b, right, battle = await self.match()
        pids = [peer.raw.entity.id for peer in (a, b)]
        for peer in (a, b):
            owner = peer.props['arena']
            self.assertTrue(owner['is_in_prepare'])
            self.assertEqual(owner['arena_type'], b'lunjian')
            self.assertEqual(owner['battle_ids'], {p.decode(): b'person' for p in pids})
            self.assertEqual(owner['battle_hostnums'], {p.decode(): self.config.server_id for p in pids})
            await peer.call('after_loading_completed_for_test', pids)
            await peer.call('arena_get_prepare')
            flags = (await self.arena(peer, 5))['prepare_list']
            self.assertEqual(flags, dict.fromkeys((p.decode() for p in pids), 1))
            profiles = [await self.arena(peer, 7) for _ in pids]
            self.assertCountEqual([profile['id'] for profile in profiles], pids)
            for profile in profiles:
                self.assertEqual(set(profile['base']), {'nickname', 'school', 'body_type'})
            await peer.call('arena_get_battle_prepare_state')
            self.assertEqual((await self.arena(peer, 11))['state'], b'prepare')
        await a.call('arena_prepare')
        for peer in (a, b):
            self.assertEqual(await self.arena(peer, 3), {'pid': pids[0]})
        await a.call('arena_prepare')
        await a.call('arena_get_prepare')
        self.assertEqual((await self.arena(a, 5))['prepare_list'],
                         {pids[0].decode(): 2, pids[1].decode(): 1})
        self.assertFalse(a.has_rpc('arena_do_event', lambda d: d[0]['event'] == 7))
        self.assertIsNone(duel.apply_damage(self.world, left, right, 1))
        await b.call('arena_prepare')
        for peer in (a, b):
            self.assertEqual(await self.arena(peer, 3), {'pid': pids[1]})
            self.assertEqual((await self.arena(peer, 2))['barrier'],
                             list(self.tw.get('arena_battle', 1)['barrier']))
            self.assertCountEqual((await self.arena(peer, 1))['pids'], pids)
            self.assertTrue(peer.props['arena']['is_in_battle'])
            self.assertFalse(peer.props['arena']['is_in_prepare'])
        await b.call('arena_prepare')
        self.assertEqual((await self.arena(b, 11))['state'], b'battle')
        self.assertFalse(b.has_rpc('arena_do_event', lambda d: d[0]['event'] == 1))
        while battle.state == duel.FIGHTING:
            before = battle.vitals(right)[0]
            await self.swing(a, left, right)
            await b.wait_for(lambda: battle.vitals(right)[0] < before)
        for peer in (a, b):
            result = await self.arena(peer, 4)
            self.assertEqual([result[k]['pid'] for k in ('win', 'lose')], pids)
        self.assertEqual(battle.reason, 'death')
        for peer in (a, b):
            await peer.call('arena_leave_battle_space')
        await self.acknowledge_transfer([a, b], [left, right])
        for peer in (a, b):
            self.assertEqual(peer.raw.map_no, 5)
            self.assertFalse(peer.props['arena']['battle_ids'])
        await self.restart()
        for idx in (0, 1):
            peer, _ = await self.resume(idx)
            self.assertFalse(peer.props['lunjian']['is_in_lunjian'])
            self.assertEqual(peer.props['lunjian']['day_finish_num'], 1)
            self.assertEqual(peer.props['lunjian']['is_win'], idx == 0)

    async def test_deadline_only_uses_server_time_and_rejects_outsider(self):
        a, left, b, right, battle = await self.match()
        third, _ = await self.new_peer(2, level=19)
        await third.call('arena_prepare')
        await third.call('after_loading_completed_for_test', [a.raw.entity.id, b.raw.entity.id])
        await self.rpc(third, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')
        self.assertFalse(third.has_rpc('arena_do_event'))
        self.assertFalse(any(s.prepared for s in battle.sides.values()))
        deadline = battle.created + self.tw.get('arena', 1)['prepare_during']
        await duel.tick_battles(self.world, deadline - .01)
        self.assertEqual(battle.state, duel.PREPARING)
        await duel.tick_battles(self.world, deadline)
        await asyncio.gather(self.arena(a, 1), self.arena(b, 1))
        self.assertTrue(duel.can_damage(self.world, left, right))
        await a.call('arena_battle_end')
        await self.arena(b, 4)
        self.assertEqual(battle.winner, right.actor.guid)

    async def test_team_panel_query_and_kick_clear_owner_before_callback(self):
        (a, left, _), [(b, right)] = await self.make_team(0, (1,))
        reply = 'rpc_helper_from_server'
        coop.IDX_MAP[calculate_rpc_index(reply)] = reply
        for client, other in ((a, b), (b, a)):
            pid = other.raw.entity.id
            info = client.props['team']['players_base'][pid.decode()]
            self.assertEqual(info['pid'], pid)
            await self.keyword_call(client, 'query_player_info', pid=info['pid'],
                                    hostnum=info['server_hostnum'], callback_id=1)
            callback, result = await client.wait_rpc(reply)
            self.assertEqual(callback, 1)
            panel = result[pid.decode()]
            self.assertEqual(panel['appearance'], {k: other.props['appearance'][k]
                                                   for k in ('hair', 'face', 'cloth')})
            self.assertIsInstance(panel['equip_views'], list)
            self.assertEqual(panel['base']['nickname'], info['nickname'])
            self.assertEqual(panel['attr']['XIUWEI'], info['XIUWEI'])
            self.assertNotIn('gold', panel['base'])
            self.assertNotIn('has_views', panel)
            await self.keyword_call(client, 'query_player_equips', pid=pid, callback_id=2,
                                    hostnum=info['server_hostnum'])
            self.assertEqual((await client.wait_rpc(reply))[0], 2)
        await a.call('team_kick', b.raw.entity.id)
        notice = await b.wait_rpc('team_event', lambda d: d[0] == 11)
        self.assertEqual(notice[1], 1)
        self.assertEqual(notice[2]['leader_nickname'], a.props['base']['nickname'])
        self.assertFalse(b.props['team']['team_id'])
        self.assertFalse(b.props['team']['players_base'])
        kicked = await a.wait_rpc('team_event', lambda d: d[0] == 2011)
        self.assertEqual(kicked[2]['pid'], b.raw.entity.id)
        await self.keyword_call(b, 'query_player_info', pid=a.raw.entity.id,
                                hostnum=self.config.server_id, callback_id=3)
        panel = (await b.wait_rpc(reply))[1][a.raw.entity.id.decode()]
        self.assertEqual(panel['appearance'], {k: a.props['appearance'][k]
                                               for k in ('hair', 'face', 'cloth')})
        for key in ('HP', 'HP_MAX', 'XIUWEI'):
            self.assertEqual(panel['attr'][key], a.props['attr'][key])
            self.assertGreater(panel['attr'][key], 0)
        self.assertIsInstance(panel['equip_views'], list)
        self.assertTrue({'team', 'position', 'has_views'}.isdisjoint(panel))
        self.assertNotIn('face_info', panel['base'])  # Opaque legacy fixture.
        await self.restart()
        b, _ = await self.resume(1)
        self.assertFalse(b.props['team']['team_id'])

    async def test_mentor_and_mail_friend_threshold_after_restart(self):
        a, first = await self.new_peer(0, level=62)
        b, second = await self.new_peer(1, level=40)
        for msg in ('', '長' * 21, self.tw.get('sensitive_shield', 1)['word']):
            info, = await self.rpc(a, 'master_post_recruitment', {'msg': msg}, back='mentor_do_event')
            self.assertEqual(info['errcode'], mentor.ERR_INVALID_MSG)
        info, = await self.rpc(a, 'master_post_recruitment', {'msg': 'Welcome'}, back='mentor_do_event')
        self.assertEqual((info['event'], info['errcode']), (3, 0))
        self.assertEqual(a.props['mentor']['my_poster']['msg'], b'Welcome')
        aid, bid = a.raw.entity.id, b.raw.entity.id
        await self.rpc(a, 'friend_send_friend_request', bid, self.config.server_id, back='friend_do_event')
        await b.wait_rpc('friend_do_event', lambda args: args[0]['event'] == 28)
        await b.call('friend_add_friend', aid)
        await a.wait_rpc('friend_do_event', lambda args: args[0]['event'] == 5)
        threshold = self.tw.get('player_favor', 2)['range'][0]
        self.assertLess(a.props['friend_favor']['favors'].get(bid.decode(), 0), threshold)
        # Exercise the client boundary, using only the disposable DB. No
        # automatic favor is awarded for accepting a friend or sending a chat.
        pair = sorted((first.session.char.id, second.session.char.id))
        def seed(db):
            with db:
                db.execute('INSERT INTO b1_friend_favor(first_id,second_id,points) VALUES(?,?,?)',
                           (*pair, threshold))
        await self.server.db.chat(seed)
        await self.restart()
        a, _ = await self.resume(0)
        b, _ = await self.resume(1)
        for peer, pid in ((a, bid), (b, aid)):
            await peer.wait_for(lambda: peer.props['friend_favor']['favors'].get(pid.decode()) == threshold)
        info, = await self.rpc(b, 'mentor_pull_recruitment', {}, back='mentor_do_event')
        self.assertEqual(info['data'][aid.decode()]['msg'], b'Welcome')
