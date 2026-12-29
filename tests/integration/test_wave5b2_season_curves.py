"""TW 63.1.1.79 server-only draft. Real loopback sockets, temporary SQLite only."""
import argparse
from dataclasses import replace
from datetime import datetime
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import adventure, chapter, day_play, draft_rewards, growth
from hjyy.services import lunjian, lunjian_battle as duel, p8_achieve_book as achievements, p8_jieyi as jieyi
from hjyy.services import p9_jianghu as jianghu, p9_jianghu_world as events, piaomiaolu as pm
from hjyy.sync.b1_bag_daily import LOCAL
from scripts import serve_lab
from tests.integration import test_wave3b_pvp, test_wave3d2_bounty_jail, test_wave3e_play
from tests.integration.lv129_support import Loopback


class Seasons(Loopback):
    swing = test_wave3b_pvp.Battles.swing
    exchange = test_wave3b_pvp.Battles.exchange
    open_duel = test_wave3b_pvp.Battles.open_duel
    board = test_wave3e_play.Play.board

    async def start(self):
        self.config = replace(self.config, users=tuple(f'test_user_{n:03d}' for n in range(1, 22)))
        return await super().start()

    async def test_page_two_uses_earlier_finish_even_for_offline_characters(self):
        stamp = int(time.time())
        for index in range(21):
            peer, player = await self.new_peer(index, level=45)
            def result(data):
                root = data['lunjian']
                lunjian.settle_root(root, True, stamp - index)
                lunjian.settle_score(root, self.tw, 1000, True)
                lunjian.settle_season(data['arena'], root)
            await self.edit(player, result)
            if index == 0:
                requester = peer
            else:
                await peer.close()
                self.open_peers.remove(peer)
        first = await self.board(requester, 'arena')
        second = await self.board(requester, 'arena', 2)
        self.assertEqual((len(first['rank']), first['my_rank']), (20, 20))
        self.assertEqual(second['rank'], [first['my_data']])
        self.assertEqual(second['my_data']['pid'], requester.raw.entity.id)
        await self.restart()
        requester, _ = await self.resume(0)
        self.assertEqual(await self.board(requester, 'arena', 2), second)

    async def test_two_players_fight_and_query_committed_result_after_restart(self):
        a, left, b, right, battle = await self.open_duel(45)
        while battle.state == duel.FIGHTING:
            hp = b.props['attr']['HP']
            await self.swing(a, left, right)
            await b.wait_for(lambda: battle.state != duel.FIGHTING or b.props['attr']['HP'] < hp)
        await b.wait_for(lambda: battle.state == duel.SETTLED)
        self.assertEqual(battle.winner, left.actor.guid)
        for role, score in ((left, 212), (right, 194)):
            saved = self.snapshot(role)
            arena = saved['arena']
            self.assertEqual(arena['season_score'], score)
            self.assertEqual(arena['last_finish_time'], saved['lunjian']['last_finish_time'])
            self.assertGreater(arena['last_finish_time'], 0)
        page = await self.board(b, 'arena')
        self.assertEqual([r['score'] for r in page['rank']], [212, 194])
        self.assertEqual((page['my_rank'], page['my_data']), (1, page['rank'][1]))
        mine, token = await self.rpc(a, 'rank_get_my_data', 'arena', b'mine', back='rank_rpc_get_my_data')
        self.assertEqual((mine['my_rank'], token), (0, b'mine'))
        self.assertEqual((await self.rpc(b, 'rank_get_rank_index', 'arena', a.raw.entity.id,
                                         back='rank_rpc_get_rank_idx'))[-1], 0)
        self.assertEqual((await self.board(b, 'arena', 2))['rank'], [])
        await self.edit(left, lambda d: d['arena'].update(arena_score=0))
        self.assertEqual(await self.board(b, 'arena'), page)
        await self.restart()
        b, right = await self.resume(1)
        self.assertEqual(await self.board(b, 'arena'), page)
        self.assertEqual(b.props['arena']['season_score'], 194)
        self.assertNotIn('last_finish_time', b.props['arena'])

    async def test_milestone_season_threshold_claim_and_restart(self):
        when = self.tw.get('jieyi_achievement_season', 1)['time'][0]
        stamp = int(datetime(*when, tzinfo=day_play.TZ).timestamp()) + 60
        self.enterContext(patch.object(jieyi, '_now', return_value=stamp))
        peer, role = await self.new_peer(0, level=89)
        event = 'rpc_jieyi_event'
        created, = await self.rpc(peer, 'jieyi_create_team', back=event)
        self.assertEqual(created['errcode'], 0)
        with patch.object(growth, 'time', SimpleNamespace(time=lambda: stamp)):
            await self.level(role, 90)
        ledger = self.snapshot(role)['achievement']
        self.assertTrue(ledger['achievements']['1010109']['finish'])
        self.assertEqual(ledger['season_to_score'], {1: {1: 1}})
        self.assertNotIn('season_to_score', peer.props['achievement'])

        async def claim(code):
            reply, = await self.rpc(peer, 'jieyi_request_season_reward', 1, 1, 1, back=event)
            self.assertEqual((reply['event'], reply['errcode']), (jieyi.EVENT_REQUEST_SCORE_REWARD, code))

        await claim(jieyi.ERR_SCORE_LACK)
        # Exercise the server completion handler with all mapped achievement
        # IDs. No client RPC can set a score or report an achievement win.
        def complete(data):
            for aid in self.tw.rows['jieyi_achievement']:
                achievements.finish_achievement(data, self.tw, aid, stamp)
        await self.edit(role, complete)
        await self.edit(role, complete)
        points = 1 + sum(r['integral'] for r in self.tw.rows['jieyi_achievement'].values())
        self.assertEqual(self.snapshot(role)['achievement']['season_to_score'], {1: {1: points}})
        def fill(data):
            bag = data['normal_stuffs_data']
            available = bag['capacity'] - sum(isinstance(v, dict) for v in bag.values())
            items = self.world.normal_items
            items.grant(data, 201043, available * items.limits(201043)[0])
        await self.edit(role, fill)
        await claim(jieyi.E_JIEYI_TEAM_ERR)
        self.assertFalse(self.snapshot(role)['achievement']['season_claims'])
        def free(data):
            bag = data['normal_stuffs_data']
            del bag[next(k for k, v in bag.items() if isinstance(v, dict) and v.get('No') == 201043)]
        await self.edit(role, free)
        await claim(0)
        self.assertEqual(self.item_count(role, 3105382), 1)
        self.assertEqual(peer.props['jieyi_data']['achievement']['season_to_score'], {1: {1: points}})
        self.assertEqual(peer.props['jieyi_data']['season_score_reward'], {1: {1: 1}})
        await claim(jieyi.ERR_REWARD_HAS_GOT)
        await self.restart()
        peer, role = await self.resume(0)
        await claim(jieyi.ERR_REWARD_HAS_GOT)
        self.assertEqual(self.item_count(role, 3105382), 1)
        self.assertEqual(self.snapshot(role)['achievement']['season_to_score'], {1: {1: points}})


class DraftRewards(Loopback):
    normal_trade = test_wave3d2_bounty_jail.Encounters.normal_trade

    flags = ('--no-skip-intro', '--no-trial-charge', '--draft-kill-rewards')

    def setUp(self):
        super().setUp()
        # Resolve the actual lab flags against a private, empty realm.
        lab = self.root.resolve() / 'HJYY-Dev'
        keys = lab / 'server/keys'
        keys.mkdir(parents=True)
        for name in ('private.pem', 'public.pem'):
            (keys / name).touch()
        (lab / 'emulator.toml').write_text('users=["test_user_001"]\nport=19001\nspaceno=74\n')
        parser = argparse.ArgumentParser()
        serve_lab.add_trial_options(parser)
        options = serve_lab.trial_options(parser.parse_args(self.flags))
        config, _ = serve_lab.lab_config(lab, False, catalog_fresh=True, **options)
        self.config = replace(config, port=0)
        self.assertEqual(self.config.draft_kill_rewards, '--pure' not in self.flags)

    async def test_adventure_5313(self):
        peer, role = await self.new_peer(0, level=68)
        npc = self.world.adventure_npc
        await self.arrive(peer, role, adventure.SCENE, npc.body.position)
        await peer.wait_for(lambda: npc.guid in role.view.members)
        tid = []
        def stage(data):
            data['adventure'] = adventure._accepted(int(time.time()))
            data[chapter.FINISHED].update(dict.fromkeys(adventure.CHAIN[:-1], True))
            tid.append(chapter._start(data[chapter.TASKS], adventure.LAST))
        await self.edit(role, stage)
        await self.objective(peer, tid[0], 'finish_npc_dialog', 'finish_dialog')
        before = self.snapshot(role)
        if self.config.draft_kill_rewards:
            # Reject incomplete token pairs and a later failed item grant on
            # the same connection. Neither may retire the task or pay points.
            row = self.tw.get('tasks', adventure.LAST)
            pack = self.tw.get('rewards', row['reward_table_no'])
            for broken in (dict(pack, token_id=()), dict(pack, fixed_stuff=(pack['fixed_stuff'][0][:1],))):
                with patch('hjyy.services.p12_growth_trade_gaps.reward_row', return_value=broken):
                    failed = await self.rpc(peer, 'finish_task', tid[0], back='finish_task_back')
                self.assertEqual(failed[:2], [False, chapter.STATE_ERROR])
                for key in ('adventure', chapter.FINISHED, chapter.TASKS, 'normal_stuffs_data', 'base'):
                    self.assertEqual(self.snapshot(role)[key], before[key])
        reply = await self.rpc(peer, 'finish_task', tid[0], back='finish_task_back')
        if not self.config.draft_kill_rewards:
            self.assertEqual(reply[:2], [False, chapter.STATE_ERROR])
            for key in ('adventure', chapter.FINISHED, chapter.TASKS, 'normal_stuffs_data', 'base'):
                self.assertEqual(self.snapshot(role)[key], before[key])
            return
        self.assertEqual(reply[:2], [True, 0])
        base = self.base(role)
        self.assertEqual(base['tianji_point'] - before['base'].get('tianji_point', 0),
                         draft_rewards.amount(self.config, 'token_id', 58003, 68))
        self.assertEqual(base['exp'] - before['base']['exp'], 500)
        self.assertEqual(base['gold'] - before['base'].get('gold', 0), 20000)
        for no, count in ((339126, 1), (301172, 5), (301012, 10), (509050, 1)):
            self.assertEqual(self.item_count(role, no), count)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['adventure']['finally_finished'][295], 1)
        self.assertTrue(self.snapshot(role)[chapter.FINISHED][5313])
        self.assertNotIn(tid[0], self.snapshot(role)[chapter.TASKS])
        self.assertEqual(self.base(role)['tianji_point'], base['tianji_point'])

    async def test_normal_trade(self):
        role, before = await self.normal_trade()
        for key in ('exp', 'silver', 'yueli'):
            field = key + '_id'
            amount = draft_rewards.amount(self.config, field, 14120, before['level'])
            self.assertEqual(self.base(role).get(key, 0) - before.get(key, 0), amount or 0)
            gap = ('daily', 'paoshang_baochao_exchange', 'reward_curve_missing.' + field)
            self.assertEqual(self.server.gaps.counts.get(gap, 0), int(not self.config.draft_kill_rewards))
        await self.restart()
        _, rejoined = await self.resume(0)
        for key in ('exp', 'silver', 'yueli'):
            self.assertEqual(self.base(rejoined).get(key, 0), self.base(role).get(key, 0))

    async def test_sweep(self):
        peer, role = await self.new_peer(0, level=68)
        await self.edit(role, lambda d: d['piaomiaolu'].update(boss_idx=5, max_ins_avail=405))
        start = self.base(role)['exp']
        amount = draft_rewards.amount(self.config, 'exp_id', 47225, 68) or 0
        for i in range(1, 4):
            reply, = await self.rpc(peer, 'piaomiaolu_sao_dang', back='piaomiaolu_do_event')
            self.assertEqual((reply['event'], reply['errcode']), (pm.E_SHAO_DANG, pm.ERR_OK))
            self.assertEqual(self.base(role)['exp'] - start, min(i, 2) * amount)
        self.assertEqual(self.item_count(role, 310001), 9)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.base(role)['exp'], start + 2 * amount)
        self.assertEqual(self.snapshot(role)[LOCAL].get('events', {}).get('today_richang_exp', 0), 2 * amount)

    async def test_server_rescue_settlement(self):
        # Only the server clear record is supplied. There is no installed
        # 11985 entry/flow and no client RPC for reporting this victory.
        peer, role = await self.new_peer(0, level=68)
        await self.edit(role, lambda d: d['identity'].update(craft_cultivate_level=1))
        pid = role.session.entity.wire_id
        flow = SimpleNamespace(fired={18, 19, 29, 30, 31}, killed={15, 16, 17, 18},
                               ready_for_clear=lambda: True)
        record = SimpleNamespace(space_id=new_id(), spaceno=11985, destroyed=False, flow=flow,
                                 clear_time=int(time.time()), clear_pending={pid}, departed=set(),
                                 members_in_space={pid})
        before = self.base(role)['exp']
        async with role.lock:
            with self.assertRaises(jianghu.Rejected):
                await events.settle_xiayi_rescue_locked(self.world, role)
            with patch.object(self.world.dungeons, 'instance_for_player', return_value=record):
                with self.assertRaisesRegex(jianghu.Rejected, 'instance_completion'):
                    await events.settle_xiayi_rescue_locked(self.world, role)
                flow.killed.add(19)
                if self.config.draft_kill_rewards:
                    for _ in range(2):
                        await events.settle_xiayi_rescue_locked(self.world, role)
                else:
                    with self.assertRaisesRegex(jianghu.Rejected, 'reward_curve_missing'):
                        await events.settle_xiayi_rescue_locked(self.world, role)
        amount = draft_rewards.amount(self.config, 'exp_id', 14120, 68) or 0
        await peer.wait_for(lambda: peer.props['base']['exp'] == before + amount)
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.base(role)['exp'], before + amount)


class PureRewards(DraftRewards):
    flags = ('--pure',)
