"""Encryption-at-rest tests for the SQLite/SQLCipher adapter and migration."""

import os
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

import encrypt_database


class DatabaseEncryptionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="sqlcipher-tests-")
        self.root = Path(self.temp_dir.name)
        self.key = "9d" * 32

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_plain_database(self, path):
        connection = sqlite3.connect(path)
        try:
            connection.execute("CREATE TABLE employee_secret (value TEXT NOT NULL)")
            connection.execute("INSERT INTO employee_secret VALUES (?)", ("sensitive fixture",))
            connection.commit()
        finally:
            connection.close()

    def plain_query(self, path, query):
        connection = sqlite3.connect(path)
        try:
            return connection.execute(query).fetchone()[0]
        finally:
            connection.close()

    def engine_factory(self):
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "sqlite://", "DATABASE_ENCRYPTION_KEY": "", "APP_ENV": "development"},
        ):
            module = runpy.run_path(str(PROJECT_DIR / "database.py"), run_name="database_encryption_test")
        return module["create_database_engine"]

    def test_sqlalchemy_engine_writes_encrypted_sqlite_and_rejects_wrong_key(self):
        create_database_engine = self.engine_factory()
        path = self.root / "encrypted.db"
        url = f"sqlite:///{path}"
        engine = create_database_engine(url, self.key, app_env="development")
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE secret_data (value TEXT NOT NULL)"))
                connection.execute(text("INSERT INTO secret_data VALUES ('private')"))
        finally:
            engine.dispose()

        self.assertNotEqual(path.read_bytes()[:16], b"SQLite format 3\x00")
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        correct = create_database_engine(url, self.key, app_env="development")
        try:
            with correct.connect() as connection:
                self.assertEqual(connection.execute(text("SELECT value FROM secret_data")).scalar_one(), "private")
        finally:
            correct.dispose()

        wrong = create_database_engine(url, "ab" * 32, app_env="development")
        try:
            with self.assertRaises(Exception):
                with wrong.connect() as connection:
                    connection.execute(text("SELECT value FROM secret_data")).all()
        finally:
            wrong.dispose()

    def test_production_app_boots_on_encrypted_sqlite_with_same_url(self):
        path = self.root / "production.db"
        environment = os.environ.copy()
        environment.update(
            {
                "APP_ENV": "production",
                "APP_DEMO_MODE": "0",
                "COOKIE_SECURE": "1",
                "APP_SECRET_KEY": "test-only-production-secret-not-for-use-123456",
                "DATABASE_URL": f"sqlite:///{path}",
                "DATABASE_ENCRYPTION_KEY": self.key,
            }
        )
        result = subprocess.run(
            [sys.executable, "-c", "import main"],
            cwd=PROJECT_DIR,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(path.read_bytes()[:16], b"SQLite format 3\x00")

    def test_plain_sqlite_enables_foreign_keys_and_busy_timeout(self):
        create_database_engine = self.engine_factory()
        engine = create_database_engine(
            f"sqlite:///{self.root / 'plain.db'}",
            encryption_key="",
            app_env="development",
        )
        try:
            with engine.connect() as connection:
                self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one(), 1)
                self.assertEqual(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one(), 5000)
                connection.exec_driver_sql("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
                connection.exec_driver_sql(
                    "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id))"
                )
                with self.assertRaises(IntegrityError):
                    with connection.begin_nested():
                        connection.exec_driver_sql("INSERT INTO child(parent_id) VALUES (999)")
        finally:
            engine.dispose()

    def test_production_sqlite_refuses_to_start_without_encryption_key(self):
        create_database_engine = self.engine_factory()
        with self.assertRaisesRegex(RuntimeError, "requires DATABASE_ENCRYPTION_KEY"):
            create_database_engine(
                f"sqlite:///{self.root / 'production.db'}",
                encryption_key="",
                app_env="production",
            )

    def test_in_place_conversion_keeps_url_path_and_retains_recovery_copy(self):
        source = self.root / "app.db"
        self.make_plain_database(source)
        backup = encrypt_database.convert_in_place(source, self.key)

        self.assertEqual(source.name, "app.db")
        self.assertTrue(backup.exists())
        self.assertEqual(self.plain_query(backup, "PRAGMA integrity_check"), "ok")
        self.assertEqual(self.plain_query(backup, "SELECT value FROM employee_secret"), "sensitive fixture")
        self.assertNotEqual(source.read_bytes()[:16], b"SQLite format 3\x00")

        import sqlcipher3

        connection = sqlcipher3.connect(str(source))
        try:
            connection.execute(f'PRAGMA key = "x\'{self.key}\'"')
            self.assertEqual(connection.execute("SELECT value FROM employee_secret").fetchone()[0], "sensitive fixture")
        finally:
            connection.close()

    def test_separate_conversion_does_not_modify_plain_source_or_overwrite_output(self):
        source = self.root / "source.db"
        output = self.root / "encrypted.db"
        self.make_plain_database(source)
        encrypt_database.convert_database(source, output, self.key)

        self.assertEqual(source.read_bytes()[:16], b"SQLite format 3\x00")
        self.assertNotEqual(output.read_bytes()[:16], b"SQLite format 3\x00")
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            encrypt_database.convert_database(source, output, self.key)


if __name__ == "__main__":
    unittest.main()
