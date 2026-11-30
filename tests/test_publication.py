import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import create_engine, select
import db_store as db
from utils import common_utils as common


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "players.xlsx"
        with pd.ExcelWriter(self.path) as writer:
            pd.DataFrame({"PlayerId": [1, 2], "Name": ["A", "B"]}).to_excel(writer, index=False)
            pd.DataFrame({"Name": []}).to_excel(writer, sheet_name="Empty", index=False)
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        from publication_migrations.runner import migrate
        migrate(self.engine)
        db.initialize(self.engine)
        self.context = dict(season=2026, projection_system="atc", period="preseason")

    def ingest(self, **kwargs):
        return db.ingest_file(self.engine, self.path, "projections/players.xlsx", **self.context, **kwargs)

    def test_versioning_verification_and_failed_run(self):
        first = self.ingest()
        self.assertEqual(db.verify_file(self.engine, first, self.path), 2)
        with self.assertRaises(OSError):
            self.ingest(before_success=lambda: (_ for _ in ()).throw(OSError("upload failed")))
        latest = db.latest_successful_run(self.engine, "projections/players.xlsx", **self.context)
        self.assertEqual(latest["run_id"], first)
        with self.engine.connect() as conn:
            self.assertCountEqual(conn.execute(select(db.runs.c.status)).scalars().all(), ["successful", "failed"])
            self.assertEqual(len(conn.execute(select(db.datasets)).all()), 2)
        second = self.ingest()
        self.assertNotEqual(first, second)
        pd.DataFrame({"Name": ["changed"]}).to_excel(self.path, index=False)
        with self.assertRaises(ValueError):
            db.verify_file(self.engine, second, self.path)

    def test_partial_publication_failure_is_explicit(self):
        config = {"use_gcs": True, "write_database": True, "publication": self.context}
        def fail_after_upload(*args, **kwargs):
            kwargs["before_success"]()
            raise OSError("commit failed")
        with patch.object(common, "load_config", return_value=config), patch.object(db, "get_engine", return_value=self.engine), patch.object(common, "upload_to_bucket") as upload, patch.object(db, "ingest_file", side_effect=fail_after_upload):
            with self.assertRaisesRegex(RuntimeError, "GCS status: successful"):
                common.publish_dataset(self.path, "projections/players.xlsx")
            upload.assert_called_once()

    def test_independent_switches_and_database_failure(self):
        config = {"use_gcs": False, "write_database": True, "publication": self.context}
        with patch.object(common, "load_config", return_value=config), patch.object(db, "get_engine", return_value=self.engine):
            result = common.publish_dataset(self.path, "projections/players.xlsx")
            self.assertEqual(result["gcs"], "skipped")
            self.assertEqual(result["database"], "successful")
        config["use_gcs"] = True
        with patch.object(common, "load_config", return_value=config), patch.object(db, "get_engine", return_value=self.engine), patch.object(common, "upload_to_bucket"), patch.object(db, "ingest_file", side_effect=OSError("database failed")):
            with self.assertRaises(RuntimeError):
                common.publish_dataset(self.path, "projections/players.xlsx")
        config["write_database"] = False
        with patch.object(common, "load_config", return_value=config), patch.object(common, "upload_to_bucket") as upload, patch.object(db, "get_engine") as connect:
            result = common.publish_dataset(self.path, "projections/players.xlsx")
            upload.assert_called_once()
            connect.assert_not_called()
            self.assertEqual(result["database"], "skipped")


if __name__ == "__main__":
    unittest.main()
