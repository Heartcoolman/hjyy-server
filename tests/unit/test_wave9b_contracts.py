"""TW 63.1.1.79 server-only draft. Ground samples from fullgame-android-20261228."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import (attribute_panel, bag_decompose, battle_range, combat, equipment,
                           mail, mounts, p8_achieve_book, story_navigation, trade)
from hjyy.services.tw_data import TwData
from hjyy.services.movement import MoveError
from hjyy.sync.live import FieldError
from tests.unit import test_equip_repair_decompose_p3c as equip, test_xianyu_roof as roof

# Exact multiset difference of mail.json and salvaged.json. Every equips
# row points to rewards[8003], including two distinct copies of 102470.
SALVAGED = (101176, 103570, 105870, 108770, 109770, 111670, 101276, 103876,
            105570, 108570, 109670, 111770, 102470, 102470, 106570)


class ClientContracts(equip._Tables):
    def test_batch_sources_and_returns_are_distinct(self):
        state = self.state()
        ids = [equipment.grant(state, self.tw, no) for no in SALVAGED]
        result = bag_decompose.decompose_many(self.world, state, [k.encode() for k in ids])
        self.assertEqual((result.err, result.item_no, result.returned), (0, SALVAGED[0], {302003: 15}))
        self.assertEqual(self.held(state, 302003), 15)

    def test_full_equipment_grant_does_not_partially_pay(self):
        state = self.state()
        capacity = state[equipment.BAG]['capacity']
        for _ in range(capacity):
            equipment.grant(state, self.tw, 101160)
        gold = state['base']['gold']
        with self.assertRaises(FieldError) as failure:
            mail.apply_reward(self.world, state, dict(stuffs=[[101160, 1]], tokens=[[3, gold]]))
        self.assertEqual(failure.exception.reason, 'bag_full')
        self.assertEqual(state['base']['gold'], gold)
        self.assertEqual(mail.ERR_BAG_NORMAL_FULL, 112051)

    def test_partial_sale_uses_quantity_sold_and_net_income(self):
        listing = dict(stuff_no=304001, kind='normal', seller=new_id().hex(), wc=2, money_type=2)
        gross = self.tw.get('peddler_items', 304001)['price']
        net = gross - trade.tax(self.tw, trade.PEDDLER, 304001, gross)
        with patch.object(trade.store, 'queue_mail') as enqueue:
            trade.queue_sold_notice(None, self.tw, trade.PEDDLER, listing, 1, net, 0)
        _, _, owner, title, content, _, _, template = enqueue.call_args.args
        row = mail.prepare_record(self.tw, owner, etype=1, title=title, content=content,
                                  template_no=template, source='trade')
        row.update(is_claimed=0, is_read=0)
        em = mail.serialize_email(row)
        self.assertEqual(em['info'], dict(sender_npc=row['sender_npc'], tran_num=1, stuff_no=304001,
                                          stuff_num=1, price=92, price_type=2))
        self.assertIn('初级萃石', em['content'])
        row['content'] = em['content']
        self.assertEqual(mail.serialize_email(row)['info'], dict(sender_npc=row['sender_npc']))

    def test_life_controls_use_formula_targets_and_slot(self):
        props = Mock()
        props.snapshot_root.side_effect = lambda name, view: {
            'attr': {}, 'anqi_data': dict(slot_1=dict(No=902001))}[name]
        self.assertEqual(attribute_panel.life_values(props, self.tw),
                         dict(power=0, endur=0, night=0, fate=0, equip_hit=2760,
                              equip_hit_def=0, temp=0, hum=0))

    def test_peach_mount_and_wardrobe_open_share_the_real_template(self):
        item = self.tw.get('stuff_items', 206043)
        self.assertEqual(self.tw.get('stuff_button_config', item['click_button_config'])['button1_function'], 65)
        self.assertEqual(item['horse_change'], 39)
        self.assertTrue(mounts.ride_available(self.tw, 39))
        self.assertIn(item['no'], self.tw.get('mount_stuffs', 39)['stuff_nos'])
        self.assertFalse(item.get('saddle'))
        state = dict(equip_views={}, mounts_data={'has_mounts': {39: -1}})
        self.assertEqual(p8_achieve_book.recalculate_yayun(state, self.tw),
                         [('rpc_yayun_achieve_finish', 152, [])])
        self.assertEqual(p8_achieve_book.recalculate_yayun(state, self.tw), [])


class Movement(unittest.IsolatedAsyncioTestCase):
    setUp = roof.XianyuRoof.setUp
    jump = roof.XianyuRoof.jump
    move = roof.XianyuRoof.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def test_buffered_fall_still_charges_horizontal_and_requires_contact(self):
        # P4237–4244 record height and horizontal length only on rejection.
        # Use the measured heading for the missing horizontal components.
        self.home.position = (319.75, -209.34, 577.60)
        await self.jump(1., 4352)
        self.p.air.contact(self.p, False, 1.12)
        self.move(1.15, (320.17, -210.26, 578.20))
        await self.jump(1.16, 5120)
        self.move(1.20, (320.90, -212.66, 579.19))
        old = (321.6791687011719, -214.62486267089844, 580.2750854492188)
        self.move(1.32, old)
        await self.jump(1.40, 6144)
        self.assertEqual(self.p.air.jump_state, 0)

        def sample(distance, height):
            return old[0] + distance * math.sin(.621239), height, old[2] + distance * math.cos(.621239)

        for bad in (sample(7.249152, -225.3686), sample(4.861505, -200.4434),
                    sample(4.861505, -216.8928), sample(4.861505, -228.4777)):
            with self.assertRaises(MoveError):
                self.move(1.80, bad)
        dest = sample(4.861505, -225.3686)
        self.assertFalse(self.move(1.80, dest))
        self.assertEqual(self.p.travel.remaining, 0)
        with self.assertRaises(MoveError):
            self.move(1.80, old)
        self.assertFalse(self.move(1.92, dest))
        self.assertTrue(self.p.air.contact(self.p, True, 1.93))
        self.assertEqual(self.home.position, dest)

    def test_skill_still_rejects_stationary_target_at_reset_position(self):
        self.home.position = (181.7841, -221.7791, 557.0317)
        row = self.tw.get('spaces.s2040.monster', 31)
        target = SimpleNamespace(body=SimpleNamespace(position=row['position']),
                                 entity=SimpleNamespace(kind='Monster'), template=row['monster_no'])
        skill = self.tw.get('skill', '301_1')
        self.assertFalse(battle_range.in_reach(self.tw, self.p.actor, target, skill))
        self.assertEqual(combat._cast_error(self.tw, self.p, target, skill), 'cast_out_of_reach')

    def test_deck_residual_is_bound_to_cast_heading_and_single_use(self):
        p = self.p
        self.home.spaceno, self.home.school = 74, 6
        self.home.position = (37.3653, -26.0559, 73.8610)
        p.roof = None
        p.combat.last_ended = (p.view.epoch, 605, 605, 1)
        dash = (p.view.epoch, 1, (37.3653, -26.017, 68.2559), 0.)
        with patch.object(story_navigation, '_current', return_value=(new_id().hex(), 50608, p.view.epoch)):
            for pos in ((43.7817, -27.0568, 76.7491),
                        self.tw.get('tasks', 50608)['target_position']):
                p.travel.banquet_dash = dash
                with self.assertRaises(MoveError):
                    self.move(332., pos)
            p.travel.banquet_dash = dash
            self.move(332., (37.3653, -26.2587, 79.032))
            self.assertIsNone(p.travel.banquet_dash)

    def test_deck_height_does_not_mask_later_or_off_route_motion(self):
        ground = self.tw.get('tasks', 50608)['target_position']
        end = self.tw.get('spaces.s74.navipoint', 31)['qinggong_coordinate']
        flight = SimpleNamespace(ground=ground, air_end=end, epoch=self.p.view.epoch)
        self.home.position = ground
        self.p.travel.deck_end = flight, 0.
        self.assertEqual(story_navigation.deck_height(self.p, end, .072), ground)
        self.assertIsNone(self.p.travel.deck_end)
        self.p.travel.deck_end = flight, 0.
        self.assertEqual(story_navigation.deck_height(self.p, end, 1.), end)
        self.p.travel.deck_end = flight, 0.
        elsewhere = self.tw.get('spaces.s74.navipoint', 31)['position']
        self.assertEqual(story_navigation.deck_height(self.p, elsewhere, .072), elsewhere)
