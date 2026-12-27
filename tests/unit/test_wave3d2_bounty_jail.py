"""TW 63.1.1.79 archival contracts and recovery boundaries. server-only draft."""
from copy import deepcopy
from unittest import TestCase

from hjyy.protocol.entity_id import new_id
from hjyy.services import assassination as hunt, b2_xingdang_jail as jail, trade
from hjyy.sync.b2_xingdang_jail import LOCAL, restore
from tests.unit.test_p7b_xingdang_growth import NOW, TW, character


class Rules(TestCase):
    def test_every_white_listing_has_a_loaded_battle_npc_and_expiry(self):
        rows = TW.rows['assassination_baibang_base']
        self.assertEqual(len(rows), 45)
        for no, entry in rows.items():
            with self.subTest(task=no):
                self.assertEqual(no, entry['task_id'])
                task = TW.get('tasks', no)
                self.assertEqual(task['kill_battle_npc_list'], task['kill_battle_npc_no_evil'])
                (scene, npc), = task['kill_battle_npc_list']
                self.assertTrue(TW.get('npcs', npc)['is_battle_type'])
                self.assertTrue(any(r.get('is_loaded') and r.get('npc_no') == npc
                                    for r in TW.rows[f'spaces.s{scene}.npc'].values()))
                record = dict(No=no, ts=NOW)
                ident = new_id().hex()
                root = dict(current_task=dict(task_lv=entry['task_level'], task_id=ident), pool={ident: record})
                self.assertEqual(hunt._objective(root, TW, scene, NOW), (record, npc))
                self.assertIsNone(hunt._objective(root, TW, scene, NOW + task['invalid_time_period']))
                record['secure'] = True
                self.assertIsNone(hunt._objective(root, TW, scene, NOW))

    def test_legacy_receipt_is_consumed_once_and_unrelated_rows_are_untouched(self):
        data = character()
        cfg = TW.get('assassination_pvp', 1)
        ident, other = new_id().hex(), new_id().hex()
        record = dict(task_lv=20, target=new_id().hex(), price=cfg['least_award'], ts=NOW,
                      money_type=cfg['money_type'])
        data[hunt.ROOT]['published'] = {ident: record, other: dict(record, money_type=trade.TYPE_GOLD)}
        hunt.recover(data, TW, NOW)
        self.assertEqual(data['base']['silver'], cfg['least_award'])
        self.assertEqual(list(data[hunt.ROOT]['published']), [other])
        once = deepcopy(data)
        hunt.recover(data, TW, NOW)
        self.assertEqual(data, once)

    def test_market_expiry_drops_only_its_task_cargo_and_capital(self):
        data = restore(character())
        cfg = TW.get('xingshang_config', 1)
        data['guild'] = {'gid': new_id()}
        data['identity']['identity'] = TW.get('identity_craft_skill_data', 30101)['job_id']
        no = cfg['link_paoshang_task']
        jail.market(data, TW, NOW, 'paoshang_guild_money_exchange', (), 5)
        tid = data[LOCAL]['market_task']
        price = TW.get('paoshang_price_base', '8_409020')['buy_exp']
        jail.market(data, TW, NOW, 'xingshang_buy_goods', (8, 409020, 1, price, 0, 0), 5)
        deadline = NOW + TW.get('tasks', no)['invalid_time_period']
        jail.market(data, TW, deadline, 'paoshang_check_today', (), 5)
        self.assertNotIn(tid, data['tasks_data'])
        self.assertEqual(data['base']['baochao'], 0)
        self.assertEqual(data['paoshang']['basic_goods_inventory'], {})
        self.assertFalse(data['paoshang']['is_during'])
        self.assertEqual(data['paoshang']['exchange_count'], 1)
