"""TW 63.1.1.79 server-only draft. Isolated TCP/SQLite, only the sect clock advances."""
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import zongmen, zongmen_buildings as buildings
from hjyy.sync.zongmen import OBJ, ROOT, TASK_FIELD
from hjyy.sync.zongmen_draw import DRAW
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class SectLife(Loopback):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('back_zongmen_building', 'rpc_zongmen_pull_stub_data_back'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.now = int(time.time())
        self.enterContext(patch.object(zongmen, 'clock', lambda: self.now))
        self.peer, self.role = await self.new_peer(0, level=64)
        self.period = self.tw.get('zongmen_building_misc', 1)['product_timer']
        self.assertEqual(self.period, 1800)

    def state(self):
        return self.snapshot(self.role)

    async def submit(self, action, *args):
        name = 'rpc_zongmen_' + action
        code, _, info = await self.rpc(self.peer, name, *args, back=name + '_back')
        self.assertEqual(code, 0, action)
        return info['__cc_zongmen__']

    async def pull(self):
        await self.peer.call('rpc_zongmen_pull_stub_data', 'panel')
        code, _, info = await self.peer.wait_rpc('rpc_zongmen_pull_stub_data_back',
            pred=lambda r: r[2].get('__para__', {}).get('reason') == b'panel')
        self.assertEqual(code, 0)
        return info['__cc_zongmen__']

    async def order(self, op, *args):
        # An upgrade completion uses the same RPC as the command.
        await self.peer.call('rpc_zongmen_' + op, *args)
        result, = await self.peer.wait_rpc('back_zongmen_building',
            pred=lambda r: r[0]['event'] != zongmen.UPGRADE_DONE.encode())
        self.assertEqual(result['err_code'], 0, (op, args))
        return result['data']['__cc_zongmen__']

    async def build(self, n, level=1):
        await self.order('build_upgrade', n, level)
        self.now += buildings.config(self.tw, n, level)['pro_time']
        await self.pull()
        self.assertEqual(buildings.level(self.state()[OBJ], n), level)

    async def roll(self, count):
        event = 'zong_meng_draw_card_do_event'
        code, *_ = await self.rpc(self.peer, 'rpc_zongmen_draw_card_multi', 1,
                                  [[float(i), 0.] for i in range(count)], 3171046, False, 1,
                                  back=event)
        self.assertEqual(code, 0)
        flags = self.state()[DRAW]['season_to_part_id_to_card'][1][1]
        code, *_ = await self.rpc(self.peer, 'rpc_zongmen_draw_card_get_card', 1, list(flags), 1,
                                  back=event)
        self.assertEqual(code, 0)

    async def assign(self, n, disciple, strength=4):
        return await self.order('bd_add_disciple_work', n, disciple, {'strength': strength,
                                's_t': 0, 'settled_ts': 0, 'now': 0})

    async def remove(self, n, disciple):
        await self.order('bd_dec_disciple_work', n, disciple, {})

    def task(self, number):
        return next(v for v in self.state()['tasks_data'].values()
                    if isinstance(v, dict) and v['No'] == number)

    async def test_founding_to_training_across_restarts(self):
        raw = await self.submit('create_zongmen', '山水宗')
        self.assertEqual(raw['buildings_info']['cangku']['stock'][3027], 1000)
        await self.roll(9)
        for n in (5, 6, 7):
            await self.build(n)
        # Even a duplicate-heavy roll suffices: one disciple may perform each job in turn.
        who = next(iter(self.state()[OBJ]['disciples']))
        for n in (4, 5, 6, 7):
            await self.assign(n, who)
            await self.remove(n, who)
        await self.peer.call('rpc_batch_try_fetch_zongmen_task_reward', [8], 1)
        await self.pull()
        self.assertEqual(self.state()[ROOT]['zongmen_task_finish_phase'], [1])
        self.assertEqual(self.task(9309)[TASK_FIELD], [])
        await self.roll(1)
        self.assertEqual(self.task(9309)[TASK_FIELD], [3])
        self.assertEqual(self.state()[OBJ]['recruit_count'], 10)
        await self.peer.call('rpc_try_fetch_zongmen_task_reward', self.task(9309)['ID'])
        await self.pull()
        self.assertIn(9309, self.state()[ROOT]['zongmen_finish_task'])
        self.assertEqual(self.task(9313)[TASK_FIELD], [])
        await self.peer.call('rpc_try_fetch_zongmen_task_reward', self.task(9313)['ID'])
        await self.pull()
        self.assertNotIn(9313, self.state()[ROOT]['zongmen_finish_task'])

        # One worker at the relay station. No other production complicates the two balances.
        before = self.state()[OBJ]['stock']
        raw = await self.assign(5, who)
        worker = raw['buildings_info']['buildings_5']['worker'][who]
        self.assertEqual(worker['s_t'], self.now)
        self.now += self.period - 1
        await self.pull()
        self.assertEqual(self.state()[OBJ]['stock'], before)
        await self.restart()
        self.now += self.period + 1
        self.peer, self.role = await self.resume(0)
        projected = (await self.pull())['buildings_info']
        stock = projected['cangku']['stock']
        self.assertAlmostEqual(stock[3027], before[3027] - 2 * 1.92, places=2)
        self.assertAlmostEqual(stock[3028], before[3028] + 2 * 12.6, places=2)
        worker = projected['buildings_5']['worker'][who]
        self.assertNotIn('settled_ts', worker)
        self.assertAlmostEqual(worker['output'][3028], 25.2, places=3)
        saved = self.state()[OBJ]
        await self.restart()
        self.peer, self.role = await self.resume(0)
        await self.pull()
        self.assertEqual(self.state()[OBJ], saved)
        await self.remove(5, who)

        # Use production to finance every prerequisite. No preloaded building, book or resource.
        await self.build(10)
        for _ in range(3):
            if len(self.state()[OBJ]['disciples']) >= 4:
                break
            await self.roll(10)
        workers = dict(zip((4, 5, 6, 7), self.state()[OBJ]['disciples']))
        self.assertEqual(len(workers), 4)
        for n, d in workers.items():
            await self.assign(n, d, 7)
        self.now += 150 * self.period
        await self.pull()
        for n, d in workers.items():
            await self.remove(n, d)
        start = (await self.assign(10, who))['buildings_info']['cangku']['stock']
        self.assertTrue(6360 <= start[3030] < 2 * 6360)
        self.now += 2 * self.period
        raw = (await self.pull())['buildings_info']
        worker = raw['buildings_10']['worker'][who]
        self.assertEqual(worker['unwork'], 1)
        self.assertEqual(worker['output'], {3031: 20000})
        self.assertEqual(raw['cangku']['stock'][3031], raw['cangku']['stock_limit'][3031])
        for resource, debit in self.tw.get('zongmen_work_content_conf', 10)['resource']:
            self.assertAlmostEqual(raw['cangku']['stock'][int(resource)], start[int(resource)] - debit,
                                   places=2)
        self.now += self.period
        self.assertEqual((await self.pull())['buildings_info']['cangku'], raw['cangku'])
        await self.remove(10, who)
        for n, d in workers.items():
            await self.assign(n, d, 7)
        self.now += 9000 * self.period
        await self.pull()
        for n, d in workers.items():
            await self.remove(n, d)
        for lv in range(2, 7):
            await self.build(1, lv)
        await self.build(2)
        for lv in range(1, 7):
            await self.build(3, lv)
        goods = self.tw.get('zongmen_npc_shop_items_stuff_id', 3171001)
        await self.submit('npcshop_buy', goods['npcshop_np'], goods['goods_no'], 1)
        study = (await self.submit('disciple_study_book', who, 3171001, 0))['book']['study_task'][0]
        self.now += study['study_time']
        await self.pull()
        train = (await self.submit('disciple_yanwu', who, 1, 1))['yanwu'][1]
        await self.restart()
        self.now += train['study_time']
        self.peer, self.role = await self.resume(0)
        raw = await self.pull()
        self.assertEqual(raw['yanwu'], {})
        disciple = self.state()[OBJ]['disciples'][who]
        self.assertEqual(disciple['book_exp_data'][3171001], study['study_exp'])
        self.assertTrue(disciple['exp'] or disciple['level'] > train['cur_level'])
        self.assertEqual(self.task(9313)[TASK_FIELD], [])
