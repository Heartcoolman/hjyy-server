"""Offline property and checkpoint integration, with a new database per test."""
import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from hjyy.services.wardrobe import BAG, EQUIP, WARDROBE, Wardrobe, WardrobeError
from hjyy.storage.database import Database
from hjyy.sync.avatar import KEEP, PUBLIC
from hjyy.sync.delta import apply
from hjyy.sync.schema import Rule, View
from hjyy.sync.store import Checkpoints

SCHEMA = Rule(dict, PUBLIC | KEEP, children={
    'equip_views': EQUIP, 'normal_stuffs_data': BAG, 'wardrobe': WARDROBE,
})
ENTITY = b'wardrobe-lab'


class WardrobeCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Wardrobe.load()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'wardrobe.sqlite3'

    def load(self, db, guid=1, entity=ENTITY):
        defaults = dict(equip_views={'hide_weapon': False}, normal_stuffs_data={})
        return db.load(entity, guid, SCHEMA, 1, defaults, post_restore=self.catalog.restore)

    def command(self, db, state, key, *commands):
        def change(data):
            for command in commands:
                self.catalog.apply(data, *command)
            return b'ok'
        return db.execute(ENTITY, state, key, change)

    def test_private_changes_invisible_and_equipped_deltas_replay(self):
        with Checkpoints(self.path) as db:
            state = self.load(db)
            observer = state.join('observer', 1, 2)
            initial = state.prepare(observer)
            visible = initial.snapshot
            state.sent(initial)
            self.assertEqual(visible, {'equip_views': {'hide_weapon': False}})
            for i, command in enumerate([('grant', 91001, 2), ('unlock', 92001),
                                         ('dye', 92001, 2)]):
                self.command(db, state, f'private-{i}', command)
                self.assertIsNone(state.prepare(observer))
            for i, command in enumerate([('wear', 92001), ('dye', 92001, 1),
                                         ('weapon', 1), ('off', 92001), ('reset',)]):
                expected = self.catalog.preview(state.snapshot(View.OWNER), *command)
                self.command(db, state, f'public-{i}', command)
                batch = state.prepare(observer)
                self.assertEqual({c.path[0] for c in batch.delta}, {'equip_views'})
                visible = apply(visible, batch.delta)
                self.assertEqual(visible, expected)
                self.assertEqual(visible, state.snapshot(View.OBSERVER))
                state.sent(batch)
            self.assertEqual(visible, initial.snapshot)

    def test_reopen_rebuild_dyes_and_duplicate_avoid_second_ticket(self):
        with Checkpoints(self.path) as db:
            state = self.load(db)
            receipt = self.command(db, state, 'outfit', ('grant', 91001, 2), ('unlock', 92001),
                                   ('wear', 92001), ('dye', 92001, 2), ('weapon', 1))
            owner, peer = state.snapshot(View.OWNER), state.snapshot(View.OBSERVER)
            stored = state.snapshot(View.STORE)
            self.assertEqual(stored['wardrobe']['unlocked'], {92001: 2})
            self.assertEqual(stored['equip_views']['dress_views'], {92001: {'index': 1}})
            self.assertEqual(owner['normal_stuffs_data'][1]['wrap_count'], 1)
        with Checkpoints(self.path) as db:
            state = self.load(db, guid=8)
            self.assertEqual(state.snapshot(View.STORE), stored)
            self.assertEqual(state.snapshot(View.OWNER), owner)
            self.assertEqual(state.snapshot(View.OBSERVER), peer)
            self.assertEqual(state.prepare(state.join('rejoin', 2, 9)).snapshot, peer)
            self.assertEqual(receipt, db.execute(ENTITY, state, 'outfit',
                                                 lambda _: self.fail('duplicate mutation')))
            other = self.load(db, guid=9, entity=b'other-player')
            self.assertNotIn('wardrobe', other.snapshot(View.OWNER))
            self.assertFalse(other.snapshot(View.OWNER)['normal_stuffs_data'])

    def test_failed_combined_change_leaves_no_partial_unlock_or_receipt(self):
        with Checkpoints(self.path) as db:
            state = self.load(db)
            self.command(db, state, 'starter', ('grant', 91002, 1))
            before = state.snapshot(View.OWNER)
            with self.assertRaises(WardrobeError):
                self.command(db, state, 'invalid', ('unlock', 92002), ('wear', 92002),
                             ('dye', 92002, 2))
            self.assertIsNone(db.receipt(ENTITY, 'invalid'))
            self.assertEqual(state.revision, 1)
            self.assertEqual(state.snapshot(View.OWNER), before)
        with Checkpoints(self.path) as db:
            self.assertEqual(self.load(db).snapshot(View.OWNER), before)

    def test_restore_isolated_from_defaults_and_disk_including_failures(self):
        schema = Rule(dict, PUBLIC | KEEP, children={
            'equip_views': EQUIP,
            'transient': Rule(dict, PUBLIC, children={'level': Rule(int, PUBLIC)}),
        })
        defaults = {'equip_views': {'hide_weapon': False}, 'transient': {'level': 1}}
        original = deepcopy(defaults)

        def fill(data):
            data['transient']['level'] += 1

        def fail(data):
            fill(data)
            raise RuntimeError('restore_failed')

        def save(data):
            data['equip_views']['hide_weapon'] = True
            return b'ok'

        with Checkpoints(self.path) as db:
            args = ENTITY, 1, schema, 1, defaults
            state = db.load(*args, post_restore=fill)
            self.assertEqual(state.snapshot(View.OWNER)['transient']['level'], 2)
            self.assertEqual(defaults, original)
            self.assertEqual(db.db.total_changes, 0)
            db.execute(ENTITY, state, 'legacy', save)
            changes = db.db.total_changes
            with self.assertRaisesRegex(RuntimeError, 'restore_failed'):
                db.load(*args, post_restore=fail)
            state = db.load(*args, post_restore=fill)
            self.assertEqual(state.snapshot(View.OWNER),
                             {'equip_views': {'hide_weapon': True}, 'transient': {'level': 2}})
            self.assertEqual(state.revision, 1)
            self.assertEqual(defaults, original)
            self.assertEqual(db.load(*args).snapshot(View.OWNER)['transient']['level'], 1)
            self.assertEqual(db.db.total_changes, changes)

    def test_database_worker_forwards_restore_before_first_snapshot(self):
        with Checkpoints(self.path) as db:
            state = self.load(db)
            self.command(db, state, 'hair', ('grant', 91002, 1), ('unlock', 92002),
                         ('wear', 92002), ('dye', 92002, 1))
            expected = state.snapshot(View.OBSERVER)

        async def reopen():
            database = Database(self.path)
            try:
                await database.enable_properties()
                args = ENTITY, 4, SCHEMA, 1, dict(equip_views={'hide_weapon': False},
                                                  normal_stuffs_data={})
                restored = await database.load_properties(*args, post_restore=self.catalog.restore)
                self.assertEqual(restored.snapshot(View.OBSERVER), expected)
                raw = await database.load_properties(*args)
                views = raw.snapshot(View.OBSERVER)['equip_views']['dress_views']
                self.assertEqual(views, {92002: {'index': 2}})
            finally:
                await database.close()

        asyncio.run(reopen())
