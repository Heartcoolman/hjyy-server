"""R6 panel checks mixed into the local TCP/Protobuf preflight suite."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import guides, p8_renwuzhi as cards, p11_fair_lunjian as fair
from hjyy.sync.schema import View
from hjyy.sync.store import _dump, _unpack
from tests.integration import test_dungeon_coop as coop


class PanelChecks:
    async def test_cross_rank_tip_supplies_the_boss_widget_duration(self):
        peer, _ = await self.new_peer(0, level=129)
        back = 'rpc_check_cross_pvp_rank_back'
        coop.IDX_MAP[calculate_rpc_index(back)] = back
        for _ in range(2):
            tip, = await self.rpc(peer, 'rpc_check_cross_pvp_rank', b'lunjian',
                                  back='rpc_show_client_tip')
            self.assertEqual(peer.expect_rpc(back), [b'lunjian', False])
            self.assertEqual(tip['text_id'], fair.CLOSED)
            self.assertIs(type(tip['hint_time']), float)
            self.assertEqual(tip['hint_time'], 5.0)

    async def test_base_draw_first_pity_and_ten_use_three_payments(self):
        peer, role = await self.new_peer(0, level=129)
        root = 'renwuzhi_draw_card'
        row = self.tw.get(root, 1)
        for item in row['stuff']:
            await self.grant(role, item, sum(row['consume']))
        await self.edit(role, lambda s: s[root][1].update(no_rarity_times=row['latest_trigger'] - 1))

        async def draw(name, *args):
            event, = await self.rpc(peer, 'rpc_renwuzhi_draw_' + name, 1, *args,
                                    back='rpc_persona_drawcard_draw')
            self.assertEqual(event['e_c'], cards.ERR_OK)
            return event['data']['reward_info']

        # Seed 0 rolls a rarity-2 card from the archived base reward pool.
        handler = self.routes.by_name['rpc_renwuzhi_draw_once'].handler
        with patch.dict(handler.__globals__, secrets=SimpleNamespace(randbits=lambda _: 0)):
            self.assertEqual(len(await draw('once', {})), 1)
        self.assertTrue(peer.props[root][1]['rarity_extra_reward_ls'])
        self.assertEqual(len(await draw('receive_rarity_extra_reward')), 1)
        self.assertEqual(len(await draw('ten_times', {})), 10)
        await self.restart()
        peer, _ = await self.resume(0)
        self.assertEqual(peer.props[root][1]['monthly_rewards']['draw_times'], 11)
        self.assertEqual(peer.props[root][1]['rarity_extra_reward_ls'], [])

    async def test_initial_legacy_draw_once_ten_claim_and_relogin(self):
        peer, role = await self.new_peer(0, level=129)
        pid = role.session.char.id
        root = 'renwuzhi_draw_card'
        rows = self.tw.rows[root]
        row = rows[7]
        for index, config in rows.items():
            pool = peer.props[root][index]
            self.assertEqual(pool['total_draw_times_reward']['received'], 0)
            self.assertEqual(pool['total_draw_times_reward']['draw_times'], 0)
            if config['type'] == 5:
                self.assertEqual(pool['xy_lottery'][1]['reward_records'], {})
        self.assertEqual(peer.props['valentine']['pre_task_finished'], 0)
        self.assertFalse({'valentine', root} & role.actor.properties.snapshot(View.OBSERVER).keys())
        await self.restart()

        def legacy(db):
            # A partial, near-threshold checkpoint in the test's isolated DB.
            with db:
                raw, = db.execute('SELECT document FROM sync_state WHERE entity=?', (pid,)).fetchone()
                saved = _unpack(json.loads(raw))
                del saved['valentine']
                saved[root] = {7: dict(total_draw_times_reward={
                    'draw_times': row['condition_times'] - sum(row['consume'])})}
                db.execute('UPDATE sync_state SET document=? WHERE entity=?', (_dump(saved), pid))

        await self.server.db.chat(legacy)
        peer, role = await self.resume(0)
        self.assertEqual(set(peer.props[root]), set(rows))
        self.assertEqual(peer.props['valentine']['pre_task_finished'], 0)
        saved = _unpack(json.loads(await self.scalar('SELECT document FROM sync_state WHERE entity=?', pid)))
        self.assertEqual(saved[root], self.snapshot(role)[root])
        self.assertEqual(saved['valentine']['pre_task_finished'], False)
        await self.grant(role, row['stuff'][0], sum(row['consume']))

        async def draw(suffix, *args):
            event, = await self.rpc(peer, 'rpc_renwuzhi_draw_' + suffix, 7, *args,
                                    back='rpc_persona_drawcard_draw')
            return event

        # Malformed reward keys previously reached dict.get(list) and ended
        # the TCP session. Keep the same connection for the valid draw.
        for action, pool, args in (('fanli_reward', 7, ([], -1)),
                                   ('monthly_baodi_reward', 1, ({}, {})),
                                   ('theme_collection_reward', 7, ([],))):
            event, = await self.rpc(peer, 'rpc_renwuzhi_draw_receive_' + action, pool, *args,
                                    back='rpc_persona_drawcard_draw')
            self.assertEqual(event['e_c'], cards.ERR_INVALID_PARA)
        # Set only this handler's clock to the archived event's opening instant.
        stamp = int(datetime(*row['start_time'], tzinfo=ZoneInfo('Asia/Taipei')).timestamp())
        handler = self.routes.by_name['rpc_renwuzhi_draw_once'].handler
        with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
            for name, count in (('once', 1), ('ten_times', 10)):
                event = await draw(name, {})
                self.assertEqual(event['e_c'], cards.ERR_OK)
                self.assertEqual(len(event['data']['reward_info']), count)
                self.assertEqual(peer.props[root][7]['total_draw_times_reward']['draw_times'],
                                 row['condition_times'] - (10 if count == 1 else 0))
            selected = row['condition_reward'][0][0]
            event = await draw('receive_total_times_reward', selected)
            self.assertEqual(event['e_c'], cards.ERR_OK)
            self.assertTrue(event['data']['random_reward'])
            self.assertEqual(peer.props[root][7]['total_draw_times_reward']['received'], stamp)
        await self.restart()
        peer, _ = await self.resume(0)
        self.assertEqual(peer.props[root][7]['total_draw_times_reward']['received'], stamp)
        self.assertEqual((await draw('receive_total_times_reward', selected))['e_c'],
                         cards.ERR_DRAW_REWARD_GOTTEN)

    async def test_guide_resume_interleaved_sections_and_duplicate_finish(self):
        peer, role = await self.new_peer(0, level=129)
        tasks = self.tw.rows['guider_task']
        # The four UI sections refer to nonconsecutive quests in 浮生星阵.
        # Follow TW post_task from 50400 through the last prerequisite (50406).
        required = {tasks[step]['related_task_id'] for step in (1068, 1076, 1091, 1099)}
        guide = self.tw.get('beginner_treasury_task', 18)
        number = guide['initiating_task']
        history = {number: True}
        while not required.issubset(history):
            number, = self.tw.get('tasks', number)['post_task']
            self.assertNotIn(number, history)
            history[number] = True
        await self.edit(role, lambda s: s['tasks_finish_map'].update(history))
        for no, first in ((168, 1099), (165, 1068), (166, 1076), (167, 1091)):
            await peer.call(guides.START, no)
            await peer.call(guides.STEP, no, first, 1)
            await peer.call(guides.STEP, no, first, 0)
            await peer.call(guides.STEP, no, first + 1, 1)
        for step in range(1069, 1076):
            await peer.call(guides.STEP, 165, step, 1)
            if not tasks[step].get('end_mark'):
                await peer.call(guides.STEP, 165, step, 0)
        self.assertEqual(await self.rpc(peer, guides.FINISH, 165, back='guide_finish_back'), [165])
        await peer.call(guides.STEP, 165, 1075, 0)
        await peer.call(guides.FINISH, 165)
        await peer.call(guides.STEP, 168, 1100, 0)
        await peer.wait_for(lambda: role.guide_progress.expected.get(168) == 1101)
        self.assertFalse(peer.seen('guide_finish_back'))
        self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'guide'])
        await self.restart()
        peer, _ = await self.resume(0)
        records = [v for v in peer.props['guides'].values() if isinstance(v, dict)]
        self.assertEqual([v['No'] for v in records if v['is_finished']], [165])
        self.assertTrue(history.keys() <= peer.props['tasks_finish_map'].keys())
        self.assertNotIn(guide['ending_task'], peer.props['tasks_finish_map'])
