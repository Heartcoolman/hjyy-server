"""A legacy checkpoint enters the real TCP server. Only this test's SQLite is edited."""
import json

from hjyy.services.console import Console
from hjyy.services.secret_book import BAG, BOOK_ROOT
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.store import _dump, _unpack
from tests.integration.lv129_support import Loopback


class SecretBookLoopback(Loopback):
    async def test_legacy_login_compound_activate_equip_upgrade_and_restart(self):
        peer, role = await self.new_peer(0, level=89)
        pid = role.session.char.id
        row = self.tw.get('secret_book', 320047)
        self.assertEqual(row['piece_type'], 321047)
        self.assertEqual(peer.props[BAG], dict(capacity=30, count=0))
        self.assertEqual(peer.props[BOOK_ROOT]['dunwu_total_times'], 0)
        self.assertEqual(peer.props[BOOK_ROOT]['secret_book_plan'],
                         {'current_plan': 1, 1: {}, 2: {}, 3: {}})
        await self.restart()

        def legacy(db):
            with db:
                raw, = db.execute('SELECT document FROM sync_state WHERE entity=?', (pid,)).fetchone()
                saved = _unpack(json.loads(raw))
                del saved[BAG], saved[BOOK_ROOT]
                saved[NORMAL_BAG]['a' * 24] = dict(No=320028, index=1, wrap_count=1)
                saved[NORMAL_BAG]['b' * 24] = dict(No=321047, index=2, wrap_count=row['piece'], bind=1)
                saved['base']['gold'] = 10000000
                db.execute('UPDATE sync_state SET document=? WHERE entity=?', (_dump(saved), pid))

        await self.server.db.chat(legacy)
        peer, role = await self.resume(0)
        wire = peer.props[BAG]
        self.assertEqual(wire['count'], 2)
        self.assertEqual(wire['b' * 24]['wc'], row['piece'])
        self.assertEqual(wire['b' * 24]['bind'], 1)
        self.assertEqual(wire['a' * 24]['index'], 0)
        self.assertEqual(peer.props[NORMAL_BAG]['count'], 0)
        # The repair must already be durable without a gameplay RPC or logout.
        saved = _unpack(json.loads(await self.scalar('SELECT document FROM sync_state WHERE entity=?', pid)))
        self.assertEqual(saved[BAG], self.snapshot(role)[BAG])
        self.assertIn('secret_book_plan', saved[BOOK_ROOT])
        self.assertFalse(list(item_entries(saved[NORMAL_BAG])))

        async def check(name, action, *args):
            success = 0 if name in ('plan_save', 'plan_switch') else 30101
            self.assertEqual(await self.rpc(peer, 'rpc_secret_book_' + name, *args,
                                            back='rpc_secret_book_operation_back'), [action, success, {}])

        initial = peer.props['attr']['XIUWEI']
        await check('compound', 5, 320047)
        self.assertEqual(sorted(item['No'] for _, item in item_entries(peer.props[BAG])), [320028, 320047])
        await check('activate', 1, 320047)
        iid, = [k for k, v in peer.props[BOOK_ROOT].items() if isinstance(v, dict) and v.get('No') == 320047]
        await check('plan_save', 2, 1, {iid: 1})
        self.assertEqual(peer.props[BOOK_ROOT][iid]['equiped'], 1)
        await check('plan_switch', 12, 2)
        self.assertEqual(peer.props[BOOK_ROOT][iid]['equiped'], 0)
        await check('plan_save', 2, 2, {iid: 2})
        self.assertEqual(peer.props[BOOK_ROOT][iid]['equiped'], 2)
        admin = Console(self.world)
        prices = self.tw.get('secret_book_money', row['upgrade_money_mode'])
        materials = self.tw.get('secret_book_level_stuff', row['upgrade_stuff_num_mode'])
        steps = range(1, row['enhanced_secret_level'][0])
        cost = sum(prices[f'money_{i}'] for i in steps) + row['enhanced_money'][0]
        count = sum(materials[f'score_{i}'] for i in steps)
        await admin.execute(f"@add {row['upgrade_stuff_no']} {count}")
        await admin.execute(f"@add 321047 {row['enhanced_piece'][0]}")
        for i in steps:
            await check('level_up', 8, iid)
            self.assertEqual(peer.props[BOOK_ROOT][iid]['level'], i + 1)
        await check('enhance', 4, iid)
        score = peer.props['attr']['XIUWEI']
        self.assertGreater(score, initial)
        await self.restart()
        peer, role = await self.resume(0)
        book = peer.props[BOOK_ROOT][iid]
        self.assertEqual((book['level'], book['enhance_level'], book['equiped']), (10, 10, 2))
        self.assertEqual(peer.props[BOOK_ROOT]['secret_book_plan']['current_plan'], 2)
        self.assertEqual(peer.props['attr']['XIUWEI'], score)
        self.assertEqual(peer.props['base']['gold'], 10000000 - cost)
        self.assertEqual(peer.props[NORMAL_BAG]['count'], 0)
        self.assertEqual([s['No'] for _, s in item_entries(peer.props[BAG])], [320028])

    async def test_r5_long_press_two_books_and_breakthrough_replies(self):
        peer, role = await self.new_peer(0, level=89, school=4)
        back = 'rpc_secret_book_operation_back'
        await self.edit(role, lambda s: s['base'].update(gold=100_000_000))
        await self.grant(role, 301401, 10000)
        await self.grant(role, 321013, 250)
        await self.grant(role, 320014)
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_compound', 320013, back=back),
                         [5, 30101, {}])
        keys = {}
        for no in (320013, 320014):
            self.assertEqual(await self.rpc(peer, 'rpc_secret_book_activate', no, back=back),
                             [1, 30101, {}])
            keys[no], = [k for k, v in peer.props[BOOK_ROOT].items()
                         if isinstance(v, dict) and v.get('No') == no]

        def progression():
            # HP regenerates independently while the long-press packets arrive.
            state = self.snapshot(role)
            return state[BOOK_ROOT], state[BAG], state[NORMAL_BAG], state['base']['gold']

        # Use the observed burst sizes. The original log did not record instance IDs.
        for no, target, extra in ((320013, 10, 2), (320013, 20, 2), (320013, 30, 11),
                                  (320013, 40, 7), (320014, 10, 25)):
            key = keys[no]
            while peer.props[BOOK_ROOT][key]['level'] < target:
                level = peer.props[BOOK_ROOT][key]['level']
                self.assertEqual(await self.rpc(peer, 'rpc_secret_book_level_up', key, back=back),
                                 [8, 30101, {}])
                self.assertEqual(peer.props[BOOK_ROOT][key]['level'], level + 1)
            before = progression()
            for _ in range(extra):
                self.assertEqual(await self.rpc(peer, 'rpc_secret_book_level_up', key, back=back),
                                 [8, 30121, {}])
            self.assertEqual(progression(), before)
            if no == 320013 and target < 40:
                self.assertEqual(await self.rpc(peer, 'rpc_secret_book_enhance', key, back=back),
                                 [4, 30101, {}])
                self.assertEqual(peer.props[BOOK_ROOT][key]['enhance_level'], target)
        self.assertEqual(self.item_count(role, 301401), 9721)
        self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(self.snapshot(role)[BAG])
                             if v['No'] == 321013), 170)
        # 39 + 9 steps and three breakthroughs. No charges for excess packets.
        self.assertEqual(self.base(role)['gold'], 100_000_000 - 60_154_357 - 664_096 - 7_300_000)
        records = [json.loads(line) for line in (self.root / 'logs' / 'protocol.jsonl').read_text().splitlines()]
        progress = [r for r in records if r['event'] == 'secret_book_progress']
        self.assertEqual(len(progress), 98)
        self.assertEqual(sum(r['err'] == 30121 for r in progress), 47)
        self.assertEqual({r['template'] for r in progress}, {320013, 320014})
        for key in keys.values():
            self.assertNotIn(key, str(progress))
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_enhance', keys[320014], back=back),
                         [4, 30119, {}])
        await self.level(role, 90)
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_enhance', keys[320013], back=back),
                         [4, 30101, {}])
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_level_up', keys[320013], back=back),
                         [8, 108857, {}])
        self.assertEqual(self.item_count(role, 301401), 9721)
