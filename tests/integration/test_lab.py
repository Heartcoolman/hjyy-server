from contextlib import closing
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

from scripts.prepare_pair import DISKS, prepare, verify_avd
from scripts.serve_lab import lab_config, seed


class LabDatabase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/'previous.sqlite3'
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('CREATE TABLE counter(n INTEGER)')
            db.execute('INSERT INTO counter VALUES (7)')

    def test_copy_once_then_reopen_the_new_database_without_changing_either(self):
        original = self.source.read_bytes()
        target = self.root/'new experiment/character.sqlite3'
        seed(self.source, target)
        self.assertFalse(self.source.samefile(target))
        with closing(sqlite3.connect(target)) as db, db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (7,))
            db.execute('UPDATE counter SET n=8')
        saved = target.read_bytes()
        seed(self.source, target)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(target.read_bytes(), saved)

    def test_missing_input_or_shared_file_rejected(self):
        link = self.root/'link.sqlite3'
        alias = self.root/'alias.sqlite3'
        link.symlink_to(self.source)
        os.link(self.source, alias)
        for path in [link, alias, self.source, self.root]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                seed(self.source, path)
        with self.assertRaises(ValueError):
            seed(self.root/'absent.sqlite3', self.root/'new.sqlite3')
        self.assertFalse((self.root/'new.sqlite3').exists())

    def lab(self):
        lab = self.root.resolve() / 'runtime' / 'HJYY-Dev'
        keys = lab / 'server/keys'
        keys.mkdir(parents=True)
        for file in ('private.pem', 'public.pem'):
            (keys / file).touch()  # These tests never open a listener or read a key.
        (lab / 'emulator.toml').write_text('users=["test_user_001"]\nport=19001\nspaceno=74\n')
        seed(self.source.resolve(), lab / 'server/data/hjyy.sqlite3')
        return lab

    def test_lab_modes_keep_three_independent_databases(self):
        lab = self.lab()
        solo, keys = lab_config(lab, False)
        self.assertFalse(solo.share_avatars)
        with closing(sqlite3.connect(solo.database)) as db, db:
            db.execute('UPDATE counter SET n=11')
        pair, used = lab_config(lab, True)
        self.assertTrue(pair.share_avatars)
        self.assertEqual(used, keys)
        with closing(sqlite3.connect(pair.database)) as db, db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (11,))
            db.execute('UPDATE counter SET n=17')
        reopened, _ = lab_config(lab, True)
        for path, expected in [(lab / 'server/data/hjyy.sqlite3', 7), (solo.database, 11),
                               (reopened.database, 17)]:
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
                self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (expected,))

    def test_travel_seeds_from_pair_once_and_cannot_alias_older_databases(self):
        lab = self.lab()
        solo, _ = lab_config(lab, False)
        pair, _ = lab_config(lab, True)
        with closing(sqlite3.connect(pair.database)) as db, db:
            db.execute('UPDATE counter SET n=19')
        daily = lab.parent / 'data/hjyy.sqlite3'
        seed(self.source.resolve(), daily)
        target = lab / 'm1d-server/data/hjyy.sqlite3'
        target.parent.mkdir(parents=True)
        with self.assertRaises(ValueError):
            lab_config(lab, True, travel=True)
        for path in (lab / 'server/data/hjyy.sqlite3', daily, solo.database, pair.database):
            os.link(path, target)
            try:
                with self.assertRaises(ValueError):
                    lab_config(lab, False, travel=True)
            finally:
                target.unlink()
        current, _ = lab_config(lab, False, travel=True)
        self.assertTrue(current.travel_checks and current.share_avatars)
        self.assertFalse(pair.travel_checks or solo.travel_checks)
        with closing(sqlite3.connect(current.database)) as db, db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (19,))
            db.execute('UPDATE counter SET n=23')
        again, _ = lab_config(lab, False, travel=True)
        for path, count in ((pair.database, 19), (again.database, 23)):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (count,))

    def test_tour_seeds_once_from_travel_and_protects_previous_experiments(self):
        lab = self.lab()
        solo, _ = lab_config(lab, False)
        pair, _ = lab_config(lab, True)
        travel, _ = lab_config(lab, False, travel=True)
        target = lab / 'm1g-server/data/hjyy.sqlite3'
        target.parent.mkdir(parents=True)
        with self.assertRaises(ValueError):
            lab_config(lab, False, travel=True, tour=True)
        for previous in (solo, pair, travel):
            os.link(previous.database, target)
            try:
                with self.assertRaises(ValueError):
                    lab_config(lab, False, tour=True)
            finally:
                target.unlink()
        with closing(sqlite3.connect(travel.database)) as db, db:
            db.execute('UPDATE counter SET n=21')
        before = travel.database.read_bytes()
        combined, _ = lab_config(lab, False, tour=True)
        self.assertEqual(combined.database, target)
        self.assertTrue(combined.travel_checks and combined.share_avatars)
        self.assertTrue(combined.chat_tariff)
        self.assertFalse(any(config.chat_tariff for config in (solo, pair, travel)))
        self.assertIn('test_tour_helper', combined.users)
        self.assertNotIn('test_tour_helper', travel.users)
        with closing(sqlite3.connect(target)) as db, db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (21,))
            db.execute('UPDATE counter SET n=23')
        self.assertEqual(lab_config(lab, False, tour=True)[0], combined)
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (23,))
        self.assertEqual(travel.database.read_bytes(), before)

    def test_catalog_forks_tour_only_once_and_never_shares_a_save(self):
        lab = self.lab()
        earlier = [lab_config(lab, p, **options)[0] for p, options in (
            (False, {}), (True, {}), (False, dict(travel=True)), (False, dict(tour=True)))]
        self.assertTrue(all(not c.catalog_items for c in earlier))
        path = lab / 'catalog-server/data/hjyy.sqlite3'
        path.parent.mkdir(parents=True)
        for parent in earlier:
            os.link(parent.database, path)
            try:
                with self.assertRaises(ValueError):
                    lab_config(lab, False, catalog=True)
            finally:
                path.unlink()
        trial, _ = lab_config(lab, False, catalog=True)
        self.assertEqual(trial.database, path)
        self.assertTrue(trial.catalog_items and trial.chat_tariff)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE counter SET n=33')
        again, _ = lab_config(lab, False, catalog=True)
        for config, value in ((earlier[-1], 7), (again, 33)):
            with closing(sqlite3.connect(config.database)) as db:
                self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (value,))

    def test_catalog_copy_keeps_each_run_and_original_separate(self):
        lab = self.lab()
        with self.assertRaises(ValueError):
            lab_config(lab, False, catalog_copy=True)
        src = lab / 'catalog-server/data/hjyy.sqlite3'
        seed(self.source.resolve(), src)
        original = src.read_bytes()
        first, _ = lab_config(lab, False, catalog_copy=True)
        self.assertTrue(first.catalog_items and first.share_avatars)
        with closing(sqlite3.connect(first.database)) as db, db:
            db.execute('UPDATE counter SET n=11')
        second, _ = lab_config(lab, False, catalog_copy=True)
        self.assertNotEqual(first.runtime, second.runtime)
        with closing(sqlite3.connect(second.database)) as db:
            self.assertEqual(db.execute('SELECT n FROM counter').fetchone(), (7,))
        self.assertEqual(src.read_bytes(), original)

    def test_catalog_fresh_resume_requires_marked_unshared_copy(self):
        lab = self.lab()
        config, _ = lab_config(lab, False, catalog_fresh=True)
        self.assertTrue(config.auto_chapter and config.catalog_items)
        self.assertFalse(config.database.exists())
        name = config.runtime.name
        for other in (name, 'catalog-server', '../' + name, str(config.runtime)):
            with self.assertRaises(ValueError):
                lab_config(lab, False, catalog_resume=other)
        seed(self.source.resolve(), config.database)
        self.assertEqual(lab_config(lab, False, catalog_resume=name)[0], config)
        os.link(config.database, lab / 'another.sqlite3')
        with self.assertRaises(ValueError):
            lab_config(lab, False, catalog_resume=name)
        (lab / 'another.sqlite3').unlink()
        (config.runtime / '.lab-session').unlink()
        with self.assertRaises(ValueError):
            lab_config(lab, False, catalog_resume=name)

    def test_pair_refuses_existing_lab_and_daily_save_aliases(self):
        lab = self.lab()
        solo, _ = lab_config(lab, False)
        daily = lab.parent / 'data/hjyy.sqlite3'
        seed(self.source.resolve(), daily)
        dest = lab / 'm1c-server/data/hjyy.sqlite3'
        dest.parent.mkdir(parents=True)
        for path in (lab / 'server/data/hjyy.sqlite3', solo.database, daily):
            with self.subTest(path=path):
                os.link(path, dest)
                try:
                    with self.assertRaises(ValueError):
                        lab_config(lab, True)
                finally:
                    dest.unlink()


class PairDrives(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Path(temp.name).resolve()
        self.device = self.lab / 'm1c-avds/HJYY-A.avd'
        self.device.mkdir(parents=True)
        (self.device / 'config.ini').write_text(
            'avd.name=HJYY-A\navd.id=HJYY-A\ndisk.dataPartition.path=<temp>\n')
        (self.device / 'bootcompleted.ini').touch()
        (self.device / 'version_num.cache').write_text('12960925\n')
        for name in DISKS:
            (self.device / name).write_bytes(b'fixture')
            self.overlay(name, name.encode())

    def overlay(self, name, backing):
        (self.device / (name+'.qcow2')).write_bytes(
            struct.pack('>4sIQI', b'QFI\xfb', 3, 20, len(backing)) + backing)

    def test_markers_and_independent_backing_file_required(self):
        verify_avd(self.device, 'HJYY-A')
        with self.assertRaises(FileExistsError):
            prepare(self.lab)
        with self.assertRaises(ValueError):
            verify_avd(self.device, 'HJYY-B')
        marker = self.device / 'version_num.cache'
        marker.unlink()
        with self.assertRaises(ValueError):
            verify_avd(self.device, 'HJYY-A')
        marker.write_text('12960925\n')
        os.link(self.device / 'cache.img', self.lab / 'alias')
        with self.assertRaises(ValueError):
            verify_avd(self.device, 'HJYY-A')

    def test_bad_external_or_truncated_disk_path(self):
        for path in (b'../fn.img', b'/private/cache.img', b'other.img', b''):
            with self.subTest(path=path):
                self.overlay('cache.img', path)
                with self.assertRaises(ValueError):
                    verify_avd(self.device, 'HJYY-A')
        (self.device / 'cache.img.qcow2').write_bytes(b'QFI')
        with self.assertRaises(ValueError):
            verify_avd(self.device, 'HJYY-A')
