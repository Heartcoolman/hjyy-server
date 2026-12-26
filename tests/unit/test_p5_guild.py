"""帮派 rewards rows and treasury rules against the locked TW tables."""
import random
import sqlite3
import unittest

from hjyy.services import guild_rewards
from hjyy.services.day_play import Unsupported
from hjyy.services.tw_data import TwData
from hjyy.storage import guild as store

TW = TwData.load()


class Rows(unittest.TestCase):
    def test_ring_rows_pay_fixed_columns_and_level_gated_extras(self):
        for number, gold, silver in ((7004, 6000, 20), (7008, 30000, 200)):
            items, tokens = guild_rewards.roll(TW, number, 64, random.Random(1))
            self.assertEqual(tokens, {7: 115, 9: 10000, 3: gold, 2: silver})
            self.assertEqual(items[3118022], 1)
            self.assertFalse(items.keys() & {301609, 3113001, 13151019, 3130122})
        items, _ = guild_rewards.roll(TW, 7004, 160, random.Random(1))
        self.assertEqual((items[3113001], items[13151019], items[301609]), (1, 2, 1))

    def test_meditation_rows(self):
        self.assertEqual(guild_rewards.roll(TW, 230094, 64),
                         ({}, {1: 10, 7: 10, 1255: 3, 1254: 2, 9: 540, 3: 5000}))
        self.assertEqual(guild_rewards.roll(TW, 230102, 64), ({10505758: 1}, {}))

    def test_a_row_with_an_unreviewed_column_is_refused(self):
        with self.assertRaises(Unsupported):
            guild_rewards.roll(TW, 21001, 64)


class Treasury(unittest.TestCase):
    def test_add_found_stops_at_the_level_limit_and_disband_removes_it(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(store.SCHEMA)
        gid = bytes(12)
        limit = TW.get('guild_level', 1)['fortune_storage_max']
        self.assertEqual(store.assets(db, gid), (0, 0, 0))
        store.add_assets(db, gid, limit - 1, 2, 0, limit)
        store.add_assets(db, gid, 540, 2, 7, limit)
        self.assertEqual(store.assets(db, gid), (limit, 4, 7))
        # Already above the limit, e.g. after a downgrade: nothing more, nothing lost.
        store.add_assets(db, gid, 540, 0, 0, limit - 100)
        self.assertEqual(store.assets(db, gid)[0], limit)
        store.delete_guild(db, gid)
        self.assertEqual(store.assets(db, gid), (0, 0, 0))


if __name__ == '__main__':
    unittest.main()
