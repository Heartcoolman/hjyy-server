"""Merged TW roots, checkpoint restore and real-table growth contributions."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from hjyy.protocol.entity_id import new_id
from hjyy.services import equipment, growth
from hjyy.services.formula import evaluate
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE_VERSION, P8_ROOTS, restore_p8
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints


class WaveP8(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_fresh_and_old_checkpoint_restore_preserves_r2_and_p8_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, pid = Path(tmp) / 'p8.sqlite', new_id()
            old = {'chat': {'custom_show_expire_ts': {'touxiang': {137: -1}}},
                   'book_stuffs_got': {830400: 1},
                   'activity_info': {'small_gift': {10086: {'free_gift_ts': 123}}}}
            with Checkpoints(path) as db:
                props = db.load(pid, 1, CATALOG, LIVE_VERSION, old)
                db.execute(pid, props, 'old-checkpoint', lambda _: b'old')
            with Checkpoints(path) as db:
                props = db.load(pid, 2, CATALOG, LIVE_VERSION, {}, post_restore=restore_p8)
                owner = props.snapshot(View.OWNER)
                self.assertTrue((set(P8_ROOTS) - {'book_read_got'}) <= owner.keys())
                self.assertEqual(owner['chat']['custom_show_expire_ts']['touxiang'], {137: -1})
                self.assertEqual(owner['book_stuffs_got'], old['book_stuffs_got'])
                self.assertEqual(owner['activity_info']['small_gift'],
                                 old['activity_info']['small_gift'])

                def progress(state):
                    state['character']['ability_points'] = 3
                    state['dragon_diamond_stuffs_data']['is_send_email_new_prop'] = 1
                    state['mentor']['new_master'] = new_id()
                    return b'progress'

                db.execute(pid, props, 'p8-progress', progress)
            with Checkpoints(path) as db:
                props = db.load(pid, 3, CATALOG, LIVE_VERSION, {}, post_restore=restore_p8)
                owner = props.snapshot(View.OWNER)
                self.assertEqual(owner['character']['ability_points'], 3)
                self.assertEqual(owner['dragon_diamond_stuffs_data']['is_send_email_new_prop'], 1)
                self.assertEqual(owner['mentor']['new_master'], b'')
                self.assertFalse(set(P8_ROOTS) & props.snapshot(View.OBSERVER).keys())
                fresh = db.load(new_id(), 4, CATALOG, LIVE_VERSION, {}, post_restore=restore_p8)
                self.assertEqual(fresh.snapshot(View.OWNER)['character']['ability_points'], 0)

    def test_empty_p8_is_numerically_identical_and_talent_uses_tw_formula_leaves(self):
        state = {'base': {'school': 1, 'level': 41, 'exp': self.tw.level_start(41)},
                 'attr': {'HP': 100, 'HP_MAX': 100}}
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        baseline = deepcopy(state['attr'])
        inputs = growth.formula_inputs(state, self.tw)
        restore_p8(state)
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr'], baseline)
        self.assertEqual(growth.formula_inputs(state, self.tw), inputs)
        # TW character_talent -> character_talent_effect -> buffs: 0.12 and 0.10.
        state['character']['talent'] = {1: 146, 2: 119}
        merged = growth.formula_inputs(state, self.tw)
        self.assertEqual(merged['BUFF_QP_RECOVERY_RATE'], 0.12)
        self.assertEqual(merged['BUFF_SPD_RIDE_FAST_RATE'], 0.10)
        expected = evaluate(self.tw, 'player', ('QP_RECOVERY_RATE',),
                            dict(inputs, BUFF_QP_RECOVERY_RATE=0.12, BUFF_SPD_RIDE_FAST_RATE=0.10))
        self.assertEqual(evaluate(self.tw, 'player', tuple(expected), merged), expected)
        state['character']['talent'].clear()
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr'], baseline)
