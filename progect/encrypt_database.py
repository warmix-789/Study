"""Convert a plaintext SQLite database to SQLCipher without clobbering data."""

import argparse
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path


KEY_ENV = "DATABASE_ENCRYPTION_KEY"


def load_sqlcipher():
    try:
        import sqlcipher3
    except ImportError as exc:
        raise RuntimeError("Install requirements first; encrypted conversion needs sqlcipher3-binary.") from exc
    return sqlcipher3


def validate_key(key: str) -> str:
    key = str(key or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        raise RuntimeError(f"{KEY_ENV} must be exactly 64 hexadecimal characters (32 random bytes).")
    return key.lower()


def get_key() -> str:
    return validate_key(os.getenv(KEY_ENV, ""))


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def set_private_file_mode(path: Path) -> None:
    if os.name != "posix":
        return  # Windows access control must be enforced with the parent directory ACL.
    try:
        os.chmod(path, 0o600)
        if path.stat().st_mode & 0o777 != 0o600:
            raise RuntimeError(f"Could not restrict permissions on {path} to the owner.")
    except OSError as exc:
        raise RuntimeError(f"Could not set private permissions on {path}.") from exc


def create_snapshot(sqlcipher, source: Path, snapshot: Path) -> None:
    source_connection = snapshot_connection = None
    failed = False
    try:
        source_connection = sqlcipher.connect(str(source))
        source_connection.execute("PRAGMA cipher_memory_security = ON")
        source_check = source_connection.execute("PRAGMA integrity_check").fetchall()
        if source_check != [("ok",)]:
            raise RuntimeError(f"Source database failed integrity_check: {source_check!r}")
        snapshot_connection = sqlcipher.connect(str(snapshot))
        source_connection.backup(snapshot_connection)
        snapshot_check = snapshot_connection.execute("PRAGMA integrity_check").fetchall()
        if snapshot_check != [("ok",)]:
            raise RuntimeError(f"Temporary database snapshot failed integrity_check: {snapshot_check!r}")
    except Exception:
        failed = True
        raise
    finally:
        if snapshot_connection is not None:
            snapshot_connection.close()
        if source_connection is not None:
            source_connection.close()
        if failed:
            snapshot.unlink(missing_ok=True)
    set_private_file_mode(snapshot)


def export_encrypted(sqlcipher, snapshot: Path, encrypted: Path, key: str) -> None:
    connection = None
    failed = False
    try:
        connection = sqlcipher.connect(str(snapshot))
        connection.execute("PRAGMA cipher_memory_security = ON")
        connection.execute(
            "ATTACH DATABASE "
            + sql_literal(str(encrypted))
            + f" AS encrypted KEY \"x'{key}'\""
        )
        connection.execute("SELECT sqlcipher_export('encrypted')").fetchone()
        connection.execute("DETACH DATABASE encrypted")
    except Exception:
        failed = True
        raise
    finally:
        if connection is not None:
            connection.close()
        if failed:
            encrypted.unlink(missing_ok=True)
    set_private_file_mode(encrypted)


def verify_encrypted_file(sqlcipher, path: Path, key: str) -> None:
    connection = sqlcipher.connect(str(path))
    try:
        connection.execute(f'PRAGMA key = "x\'{key}\'"')
        connection.execute("PRAGMA cipher_memory_security = ON")
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        result = connection.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise RuntimeError(f"Encrypted database failed integrity_check: {result!r}")
        cipher_result = connection.execute("PRAGMA cipher_integrity_check").fetchall()
        if cipher_result:
            raise RuntimeError(f"Encrypted database failed cipher_integrity_check: {cipher_result!r}")
    finally:
        connection.close()


def create_private_temp(directory: Path, name: str) -> Path:
    path = directory / f".{name}.{secrets.token_hex(8)}.tmp.db"
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    return path


def convert_database(source: Path, destination: Path, key: str) -> None:
    key = validate_key(key)
    sqlcipher = load_sqlcipher()
    source = source.expanduser().resolve(strict=True)
    destination = destination.expanduser().resolve(strict=False)
    if not source.is_file():
        raise RuntimeError("The source database must be a regular file.")
    if source == destination:
        raise RuntimeError("Use --in-place to encrypt at the current database path.")
    if destination.exists():
        raise RuntimeError(f"Destination already exists; refusing to overwrite: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    snapshot = create_private_temp(destination.parent, f"{destination.name}.snapshot")
    try:
        encrypted = create_private_temp(destination.parent, f"{destination.name}.encrypted")
    except Exception:
        snapshot.unlink(missing_ok=True)
        raise
    try:
        create_snapshot(sqlcipher, source, snapshot)
        export_encrypted(sqlcipher, snapshot, encrypted, key)
        verify_encrypted_file(sqlcipher, encrypted, key)
        # Hard-link install is atomic and will fail rather than overwrite a file
        # created by another process after the initial existence check.
        os.link(encrypted, destination)
    finally:
        snapshot.unlink(missing_ok=True)
        encrypted.unlink(missing_ok=True)


def convert_in_place(database: Path, key: str) -> Path:
    key = validate_key(key)
    sqlcipher = load_sqlcipher()
    source = database.expanduser().resolve(strict=True)
    if not source.is_file():
        raise RuntimeError("The source database must be a regular file.")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = source.with_name(f"{source.stem}.plaintext-backup-{timestamp}{source.suffix or '.db'}")
    snapshot = create_private_temp(source.parent, f"{source.name}.backup")
    try:
        encrypted = create_private_temp(source.parent, f"{source.name}.encrypted")
    except Exception:
        snapshot.unlink(missing_ok=True)
        raise
    try:
        create_snapshot(sqlcipher, source, snapshot)
        os.link(snapshot, backup)
        snapshot.unlink()
        export_encrypted(sqlcipher, backup, encrypted, key)
        verify_encrypted_file(sqlcipher, encrypted, key)
        sidecars = [Path(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")]
        if any(sidecar.exists() for sidecar in sidecars):
            raise RuntimeError(
                "SQLite WAL sidecars remain. Stop the app, checkpoint/close all DB connections, and retry. "
                "The original database remains unchanged."
            )
        os.replace(encrypted, source)
        return backup
    finally:
        snapshot.unlink(missing_ok=True)
        encrypted.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Encrypt a SQLite database with SQLCipher.")
    parser.add_argument("--database", required=True, type=Path, help="Path to the existing plaintext SQLite file")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--in-place", action="store_true", help="Keep DATABASE_URL unchanged; retain a plaintext recovery copy")
    mode.add_argument("--output", type=Path, help="Write a separate encrypted database without modifying the source")
    args = parser.parse_args()

    try:
        key = get_key()
        if args.in_place:
            backup = convert_in_place(args.database, key)
            print(f"Encrypted database installed at {args.database.expanduser().resolve()}")
            print(f"Restricted plaintext recovery copy retained at {backup}")
        else:
            convert_database(args.database, args.output, key)
            print(f"Encrypted database verified at {args.output.expanduser().resolve()}")
        return 0
    except Exception as exc:
        print(f"Encryption failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
