"""TW 63.1.1.79 server-only draft. Ground samples from fullgame-android-20261228."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import (attribute_panel, bag_decompose, battle_range, combat, equipment,
                           mail, mounts, p8_achieve_book, trade)
from hjyy.services.tw_data import TwData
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

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_battle_range_rejects_out_of_reach_target(self):
        self.home.position = (181.7841, -221.7791, 557.0317)
        row = self.tw.get('spaces.s2040.monster', 31)
        target = SimpleNamespace(body=SimpleNamespace(position=row['position']),
                                 entity=SimpleNamespace(kind='Monster'), template=row['monster_no'])
        skill = self.tw.get('skill', '301_1')
        self.assertFalse(battle_range.in_reach(self.tw, self.p.actor, target, skill))
        self.assertEqual(combat._cast_error(self.tw, self.p, target, skill), 'cast_out_of_reach')
