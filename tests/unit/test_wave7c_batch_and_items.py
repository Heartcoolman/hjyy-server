"""TW 63.1.1.79 server-only draft. Only locked templates and disposable states."""
from collections import ChainMap
from copy import deepcopy
from datetime import datetime
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_quick_drug
from hjyy.services import b1_equip_combat, b3_scene_interact as scene, consumables as boxes, day_play
from hjyy.services import diamonds, equipment, equip_gems, equip_upgrade, mail, p10_inventory as inventory
from hjyy.services import p10_shenbing as weapons
from hjyy.services import p8_achieve_book as reading, p8_renwuzhi as rw, zongmen, zongmen_buildings as buildings
from hjyy.services import zongmen_draw as draw, zongmen_tasks as tasks
from hjyy.services.task_items import NormalItems, NORMAL_BAG
from hjyy.services.tw_data import TwData
from hjyy.sync import p10_shenbing as weapon_fields
from hjyy.sync.equipment import BAG
from hjyy.sync.p8_achieve_book import CUSTOM_KEYS
from hjyy.sync.zongmen import OBJ


class Batch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.stuffs = cls.tw.rows['stuff_items']
        cls.world = SimpleNamespace(tw=cls.tw)

    def setUp(self):
        self.state = {'base': dict(school=1, level=109, exp=self.tw.level_start(109), gold=1000000),
                      'attr': {}, 'tasks_data': {}}
        self.items.initialize(self.state)

    def test_all_book_keys_include_shared_content_without_invented_first_reward(self):
        self.assertEqual(len(self.tw.rows['books']), 440)
        for no, book in self.tw.rows['books'].items():
            with self.subTest(no=no):
                state = {}
                row = self.stuffs[no]
                plan = boxes.plan_playtest_item(state, self.tw, row)
                self.assertEqual(plan.replies, (('rpc_use_book_back', book['book_content']),))
                self.assertEqual(state['book_stuffs_got'], {no: 1})
                self.assertNotEqual(boxes.plan_playtest_item(state, self.tw, row).errcode, 0)
        self.assertNotIn('reward_money', self.tw.rows)
        self.assertEqual(self.tw.get('rewards', 58002)['token_id'], (58004,))
        for no in (830600, 830100, 830243):
            state = {'book_stuffs_got': {no: 1}}
            read = reading.plan_finish_read(state, self.tw, no, 109)
            self.assertTrue(read.ok)
            self.assertFalse(read.marked)
            self.assertIn('book_first_reward_unavailable', read.gaps)

    def test_all_cosmetics_reverse_link_type_duration_and_rejection(self):
        links = self.tw.rows['chat_custom_stuffs']
        self.assertEqual(len(links), 201)
        now = int(datetime(2019, 1, 15, 12, tzinfo=day_play.TZ).timestamp())
        types = set()
        for no, link in links.items():
            with self.subTest(no=no):
                state = {}
                custom = link['custom_no']
                key = CUSTOM_KEYS[self.tw.get('chat_custom_touxiang', custom)['type'] - 1]
                types.add(key)
                plan = boxes.plan_playtest_item(state, self.tw, self.stuffs[no], now)
                self.assertEqual(plan.errcode, 0)
                expires = state['chat']['custom_show_expire_ts'][key][custom]
                self.assertEqual(reading.chat_equip(state, key, custom, now)[0], 0)
                if link['xianshi'] == -1:
                    self.assertEqual(expires, -1)
                    self.assertNotEqual(boxes.plan_playtest_item(state, self.tw, self.stuffs[no], now).errcode, 0)
                else:
                    self.assertGreater(expires, now)
                    self.assertNotEqual(reading.chat_equip(state, key, custom, expires)[0], 0)
                    if link['xianshi'] > 0:
                        self.assertEqual(expires - now, link['xianshi'] * 86400)
        self.assertEqual(types, set(CUSTOM_KEYS))
        for no, row in self.stuffs.items():
            if row.get('type') == 3 and row.get('subtype') == 105 and no not in links:
                state = {}
                self.assertNotEqual(boxes.plan_playtest_item(state, self.tw, row, now).errcode, 0)
                self.assertFalse(state)
        now = int(datetime(2026, 12, 28, tzinfo=day_play.TZ).timestamp())
        self.assertNotEqual(boxes.plan_playtest_item({}, self.tw, self.stuffs[3105102], now).errcode, 0)

    def test_school_boxes_resolve_only_the_selected_school(self):
        rows = [row for row in self.stuffs.values() if row.get('school_box_id')]
        self.assertEqual(len(rows), 41)
        missing = []
        for row in rows:
            for school, group in enumerate(row['school_box_id'], 1):
                with self.subTest(no=row['no'], school=school):
                    if any(i not in self.tw.rows['rewards'] for i in group):
                        missing.append((row['no'], school, group))
                        with self.assertRaises(mail.MailError):
                            boxes.inventory_boxes(self.tw, [(row, 1)], 109, None, school=school)
                        continue
                    with patch.object(boxes, '_randint', side_effect=lambda low, high: low):
                        award = boxes.inventory_boxes(self.tw, [(row, 1)], 109, None, school=school)
                    self.assertTrue(award.reward['stuffs'])
        self.assertEqual(missing, [(507066, 6, (10537,))])
        for school in (0, True, 11, None):
            with self.assertRaises(mail.MailError):
                boxes.inventory_boxes(self.tw, [(self.stuffs[501064], 1)], 109, None, school=school)

    def test_signed_character_wine_and_food_rewards(self):
        for no in (*range(509030, 509048), *range(509049, 509059)):
            with self.subTest(no=no):
                row = self.stuffs[no]
                rid, = row['related_box_num']
                (attr, delta), = self.tw.get('rewards', rid)['zhijie_zengjia_guding_xingge']
                state = deepcopy(self.state)
                boxes.inventory_boxes(self.tw, [(row, 2)], 109, None).apply(self.world, state)
                self.assertEqual(state['character']['character_values'][attr], 2 * delta)

    def test_unavailable_money_curves_and_festival_bypass_leave_all_sources(self):
        for no in (505027, 505028, 512001, 512002, 512003, 500063, 531702):
            with self.subTest(no=no):
                state = deepcopy(self.state)
                self.items.grant(state, no, 1)
                key = next(k for k, v in state[NORMAL_BAG].items() if isinstance(v, dict) and v.get('No') == no)
                before = deepcopy(state)
                with self.assertRaises(inventory.Refused):
                    inventory.use_multi(self.world, state, [key], [1])
                self.assertEqual(state, before)
        self.assertNotIn(3313501, self.tw.rows['rewards'])

    def test_empty_box_cannot_borrow_a_previous_character_grant(self):
        with self.assertRaisesRegex(mail.MailError, 'empty box'):
            boxes.inventory_boxes(self.tw, [(self.stuffs[509030], 1), (self.stuffs[500399], 1)],
                                  109, None)

    def test_each_forged_weapon_is_preserved_without_a_verified_refund(self):
        state = self.state
        weapon_fields.restore(state)
        weapons.grant(state, self.tw, 3167001, 3)
        rng = Random(1)
        keys = []
        for config in (1, 2, 3):
            original = rng.choices
            def choose(values, **kwargs):
                if values == list(self.tw.rows['shenbing_outlook_config']):
                    return [config]
                return original(values, **kwargs)
            with patch.object(rng, 'choices', choose):
                key = weapons.forge(state, self.tw, 3167001, 1, 0, rng=rng)['ID']
            keys.append(key)
            item = state[weapons.BAG][key]
            self.assertEqual(item['No'], self.tw.get('shenbing_outlook_config', config)['shenbing_item'])
            self.assertFalse(item['dragon_diamonds'])
            before = deepcopy(state)
            with self.assertRaises(weapons.Refused):
                weapons.operate(state, self.tw, weapons.Workshop.decompose_many, ([key], [1]))
            self.assertEqual(state, before)
        with self.assertRaises(weapons.Refused):
            weapons.operate(state, self.tw, weapons.Workshop.decompose_many, (keys, [1] * len(keys)))
        self.assertEqual(state, before)

    def test_empty_paid_draw_rolls_back_tickets_and_counters(self):
        state = self.state
        pool = self.tw.get('renwuzhi_draw_card', 1)
        for no in pool['stuff']:
            self.items.grant(state, no, pool['consume'][1])
        before = deepcopy(state)
        with patch.object(rw, 'roll_reward', return_value=({}, {})):
            with self.assertRaisesRegex(ValueError, 'empty draw'):
                rw.draw_ten_times(state, self.tw, self.items, 1, {}, now=1800000000, rng=Random(1))
        self.assertEqual(state, before)

    def test_star_overflow_and_empty_refund_rollback(self):
        state = self.state
        rw.obtain_cards(state, self.tw, {10011: 2, 10012: 2}, Random(1), [])
        one, two = [cid for cid, _ in rw._iter_cards(state[rw.CARDS_ROOT])]
        self.items.grant(state, 3154101, 2)
        state[rw.CARDS_ROOT][one]['power'] = 399999
        state[rw.CARDS_ROOT][one]['enhance_level'] = 9
        before = deepcopy(state)
        self.assertEqual(rw.card_enhance(state, self.tw, self.items, one, {3154101: 2}), 129269)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_enhance(state, self.tw, self.items, one, {3154101: 1}), 0)
        self.assertEqual(rw.card_enhance(state, self.tw, self.items, one, {3154101: 1}), 129268)
        self.assertEqual(rw._bag_count(state, 3154101), 1)
        rid, = self.tw.get('renwuzhi_card', 10012)['dismantle_reward']
        rows = dict(self.tw.rows['rewards'])
        del rows[rid]
        incomplete = TwData(ChainMap({'rewards': rows}, self.tw.rows))
        before = deepcopy(state)
        self.assertEqual(rw.card_resolve(state, incomplete, self.items, {one: 1, two: 1}), 129276)
        self.assertEqual(state, before)

    def test_equipment_final_unit_and_empty_socket_pile(self):
        state = self.state
        equipment.initialize(state, self.tw)
        key = equipment.grant(state, self.tw, 101172)
        for no, qty in ((302005, 1), (302004, 1), (302001, 1)):
            self.items.grant(state, no, qty)
        before = deepcopy(state)
        lines = [[302005, 1], [302004, 1], [302001, 1]]
        self.assertEqual(equip_upgrade.enhance(state, self.tw, key.encode(), lines, 1, multi=True),
                         equip_upgrade.MAX_ENHANCE)
        self.assertEqual(state, before)
        self.assertEqual(equip_upgrade.enhance(state, self.tw, key.encode(), lines[:2], 1, multi=True), 0)
        bag = diamonds.DiamondItems.load(self.tw)
        bag.initialize(state)
        bag.grant(state, 303001, 1)
        key = equipment.grant(state, self.tw, 103007)
        self.assertEqual(equip_gems.socket(state, self.tw, key.encode(), 1, 303001)[0], 0)
        self.assertFalse(b1_equip_combat._plain(state[BAG][key]))
        self.assertEqual(equip_gems.socket(state, self.tw, key.encode(), 1, remove=True)[0], 0)
        self.assertNotIn('diamond_info', state[BAG][key])
        state[BAG][key]['diamond_info'] = {}
        b1_equip_combat.pile(state, self.tw, [key.encode()])
        self.assertEqual(state[BAG][key]['pile_up_count'], 1)
        self.assertNotIn('diamond_info', state[BAG][key])
        equipment.validate(state, self.tw)

    def test_sect_combined_capacity_and_limit_positions(self):
        state = self.state
        now = int(datetime(2024, 3, 10, tzinfo=day_play.TZ).timestamp())
        zid, space = zongmen.new_ids()
        zongmen.create(state, self.tw, '山水宗', hostnum=10001, owner_name='山水', now=now,
                       zid=zid, space_id=space, normal_items=self.items)
        for number in (6, 5, 7):
            buildings.upgrade(state, self.tw, number, 1, now)
        buildings.finalize(state, self.tw, now + 6)
        tasks.mark(state, self.tw)
        obj = state[OBJ]
        room = buildings.stock_limits(self.tw, obj)
        amounts = []
        for _, item in tasks.stage_instances(state, self.tw):
            row = self.tw.get('tasks', item['No'])
            if tasks.complete(row, item.get(tasks.TASK_FIELD, ())):
                amounts.append(dict(tasks.parse_reward(self.tw, row['reward_hand'])[0]).get(3027, 0))
        self.assertGreater(len(amounts), 1)
        obj['stock'][3027] = room[3027] - max(amounts)
        before = deepcopy(state)
        with self.assertRaisesRegex(buildings.Refused, 'stock_full'):
            tasks.claim_batch(state, self.tw, [8], 1, self.items)
        self.assertEqual(state, before)
        season = zongmen.active_season(self.tw, 10001, now)
        stuff = self.tw.get('zongmen_draw_limit_card_data', 3)['extract_item'][0]
        for positions in ([[1, 2], [1.0, 2.0]], [[i, 0] for i in range(11)]):
            with self.assertRaises(buildings.Refused) as rejected:
                draw.place_limit(state, self.tw, 3, positions, stuff, season=season, now=now)
            self.assertIn(rejected.exception.code, (draw.ERR_PARAMS, draw.ERR_FULL_FLAG))
            self.assertEqual(state, before)

    def test_raw_mail_bounds_and_drug_padding_types(self):
        self.assertIsNone(mail._clean_eids(['a'] * (mail.EMAIL_NUM_DELETE_OR_GET + 1)))
        self.assertEqual(mail._clean_eids([b'a', 'a', 'b', b'a']), ['a', 'b'])
        for value in (None, True, False, b'0', 0.0, 315000, []):
            self.assertIsNone(imp_quick_drug._quick_drug_update(
                self.tw, [-1, -1, value], 109, set(), {}))


class Scene(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_seats_and_map_keys_are_rejected_before_mutation(self):
        world = SimpleNamespace(tw=TwData.load())
        row = world.tw.get('vehicle_data', 8090)
        actor = SimpleNamespace(template=row['corres_npc_id'], entity=SimpleNamespace(kind='BattleNpc'),
                                body=SimpleNamespace(position=(0., 0., 0.)))
        player = SimpleNamespace(actor=actor)
        with patch.object(scene, 'root', return_value={}), patch.object(scene, '_visible', return_value=actor), \
                patch.object(scene.scene, 'idle', return_value=True):
            for seats in ([0, 0], [True], list(range(row['max_num'] + 1))):
                with self.assertRaisesRegex(scene.Refused, 'invalid_seat'):
                    await scene._vehicle(world, player, 'multi_mount_attach_request', (b'', seats))
        keys = list(world.tw.rows['components'])[:4]
        for raw in (keys, [keys[0], keys[0].encode()], [], [[]]):
            with self.assertRaises(scene.Refused):
                await scene._props(world, player, 'rpc_interactcom_get_spaceno_multi', (raw,))
