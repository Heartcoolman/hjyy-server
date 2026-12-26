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
            self.assertEqual(await self.rpc(peer, 'rpc_secret_book_' + name, *args,
                                            back='rpc_secret_book_operation_back'), [action, 0, {}])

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
