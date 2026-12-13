"""Move complete integrated IVI workspaces using synthetic accounts and files only."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from vghks_bot.database_format import FORMAT
from vghks_bot.databases import DatabaseManager
from vghks_bot.retina_case import all_images
from vghks_bot.retina_download import demo
from vghks_bot.retina_download.archive import checkpoints, encoded, filtered
from vghks_bot.retina_download.collect import Patient
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_workbench import dispatch
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.selftest_databases import contents
from vghks_bot.settings import Settings, today
from vghks_bot.storage import StorageError

MRN = "900051"
COHORT = "a" * 32


class RetinaDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = self.create_manager("source")
        self.key = self.manager.current.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.manager.current.workspace(self.key)
        self.library = self.work.retina.library
        self.day = today().isoformat()

    def create_manager(self, name):
        manager = DatabaseManager(self.folder / name, Settings(), BotSyntheticSDK)
        self.addCleanup(manager.close)
        return manager

    def seed(self):
        self.work.analysis.store.save_document("analysis_cohorts", {
            "id": COHORT, "members": [{"mrn": MRN, "account_id": self.key}]})
        job = Job(self.library.folder / "acquisition", [MRN], connector=demo.connect)
        with demo.connect(None, job) as sdk, checkpoints(job.folder, self.work.username) as cache:
            patient = Patient(job, sdk, cache, 1, MRN)
            patient.collect_default()
            self.library.save_live(filtered(patient.result(), export=True), cache.root)
            self.asset = next(iter(patient.files.values()))
            cache.put("synthetic", self.asset)
        self.library.save_intake(COHORT, self.day, {"paused": True})
        self.library.save_coverage(MRN, {"start": "2024-01-01", "end": self.day})
        with self.library.db(write=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], FORMAT)
            db.execute("UPDATE blobs SET prediction=?", (encoded({"eye": "OD", "status": "candidate"}),))
        chart = self.library.read(MRN)
        image = next(all_images(chart))
        self.image = self.library.blob(MRN, image["asset"])
        current = self.library.annotate(MRN, chart["version"], {"kind": "image", "id": image["id"], "eye": "OS"})
        event = current["events"][0]
        self.chart = self.library.annotate(MRN, current["version"], {
            "kind": "event", "id": event["id"], "eye": "OS", "date": event["date"], "drug": "E8"})

    def restored(self, manager):
        manager.current.offline(self.key)
        work = manager.current.workspace(self.key)
        self.assertEqual(work.retina.handle("list", {"cohort": COHORT})["cohort"], [MRN])
        chart = work.retina.handle("read", {"mrn": MRN})
        self.assertEqual(chart, self.chart)
        self.assertTrue(chart["reviews"])
        self.assertTrue(chart["events"][0]["edited"])
        self.assertTrue(next(all_images(chart))["edited"])
        library = work.retina.library
        self.assertEqual(library.blob(MRN, next(all_images(chart))["asset"]), self.image)
        self.assertEqual(library.coverage(MRN)["start"], "2024-01-01")
        self.assertTrue(library.intake(COHORT, self.day)["paused"])
        with checkpoints(library.folder / "acquisition", work.username) as cache:
            self.assertEqual(cache.get("synthetic", max_days=None), self.asset)
            self.assertTrue(cache.valid(1, self.asset))
        return work

    def test_legacy_backup_readonly_copy_and_import_into_another_home(self):
        self.seed()
        with closing(sqlite3.connect(self.library.path)) as db:
            db.execute("PRAGMA user_version=0")
        original = self.manager.current.directory
        before = contents(original)
        backup = self.manager.handle("backup", {})
        self.assertEqual(contents(original), before)
        saved = Path(backup["database"]["path"])
        unchanged = contents(saved)
        self.manager.open_entry(backup["entry"]["id"], readonly=False)
        self.assertTrue(self.manager.current.read_only)
        work = self.restored(self.manager)
        with self.assertRaisesRegex(ValueError, "唯讀"):
            dispatch(None, work, "/api/analysis/retina/save", readonly=True)
        copied = self.manager.handle("copy", {"id": backup["entry"]["id"]})
        self.manager.open_entry(copied["entry"]["id"])
        self.assertFalse(self.manager.current.read_only)
        self.restored(self.manager)
        target = self.create_manager("import")
        preview = target.handle("import-preview", {"path": str(saved)})
        imported = target.handle("import", {"preview_id": preview["preview_id"]})
        target.open_entry(imported["entry"]["id"])
        self.assertFalse(target.current.read_only)
        work = self.restored(target)
        updated = work.retina.handle("save", {"mrn": MRN, "version": self.chart["version"],
                                              "change": {"kind": "image", "id": next(all_images(self.chart))["id"],
                                                         "eye": "OD"}})
        self.assertNotEqual(updated["version"], self.chart["version"])
        self.assertEqual(contents(saved), unchanged)

    def test_legacy_core_tables_remain_readable_without_mutating_the_source(self):
        self.seed()
        with closing(sqlite3.connect(self.library.path)) as db:
            db.executescript("DROP TABLE intake; DROP TABLE subject_state; PRAGMA user_version=0;")
        before = contents(self.manager.current.directory)
        self.assertTrue(self.library.read(MRN)["events"][0]["edited"])
        self.manager.handle("copy", {})
        self.assertEqual(contents(self.manager.current.directory), before)
        self.library.save_intake(COHORT, self.day, {"paused": True})
        with self.library.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], FORMAT)

    def test_wal_checkpoint_is_included_and_busy_ivi_blocks_copy(self):
        self.seed()
        with patch.object(self.work.retina, "busy", return_value=True), self.assertRaisesRegex(ValueError, "暫停"):
            self.manager.handle("backup", {})
        with checkpoints(self.library.folder / "acquisition", self.work.username) as cache:
            cache.db.execute("PRAGMA journal_mode=WAL")
            cache.db.execute("PRAGMA wal_autocheckpoint=0")
            cache.put("wal", {"synthetic": True})
            self.assertTrue((cache.root / "history.sqlite-wal").exists())
            copied = self.manager.handle("copy", {})
        self.manager.open_entry(copied["entry"]["id"])
        work = self.restored(self.manager)
        with checkpoints(work.retina.library.folder / "acquisition", work.username) as cache:
            self.assertEqual(cache.get("wal"), {"synthetic": True})

    def test_wrong_sidecar_and_unrelated_unversioned_databases_are_rejected(self):
        self.seed()
        with closing(sqlite3.connect(self.library.path)) as db:
            db.execute("PRAGMA user_version=0")
        unrelated = self.library.folder.parent / "retina.sqlite3"
        unrelated.write_bytes(self.library.path.read_bytes())
        with self.assertRaises(StorageError):
            self.manager.handle("copy", {})
        unrelated.unlink()
        for sql in ("PRAGMA user_version=999", "PRAGMA user_version=0; ALTER TABLE blobs RENAME COLUMN sha TO invalid"):
            with closing(sqlite3.connect(self.library.path)) as db:
                db.executescript(sql)
            before = contents(self.manager.current.directory)
            with self.assertRaises(StorageError):
                self.manager.handle("backup", {})
            self.assertEqual(contents(self.manager.current.directory), before)
