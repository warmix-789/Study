import os
import re

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base

# Keep the existing database URL stable; SQLCipher transparently encrypts the
# same SQLite file when DATABASE_ENCRYPTION_KEY is configured.
SQLALCHEMY_DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./app.db")
DATABASE_ENCRYPTION_KEY = os.getenv("DATABASE_ENCRYPTION_KEY", "").strip()
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()


def create_database_engine(database_url, encryption_key=None, app_env=None):
    """Build a SQLAlchemy engine, requiring SQLCipher for production SQLite."""
    environment = (app_env or APP_ENV).strip().lower()
    key = (DATABASE_ENCRYPTION_KEY if encryption_key is None else encryption_key).strip()
    is_sqlite = database_url.startswith("sqlite:") or database_url.startswith("sqlite+")

    if not is_sqlite:
        if key:
            raise RuntimeError(
                "DATABASE_ENCRYPTION_KEY is for SQLite only. Configure encryption/TLS "
                "using the production database server instead."
            )
        return create_engine(database_url)

    if environment == "production" and not key:
        raise RuntimeError(
            "Production SQLite requires DATABASE_ENCRYPTION_KEY. Use SQLCipher and "
            "encrypt the existing database before starting the application."
        )

    engine_options = {"connect_args": {"check_same_thread": False}}
    if key:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
            raise RuntimeError("DATABASE_ENCRYPTION_KEY must be exactly 64 hexadecimal characters (32 random bytes).")
        try:
            import sqlcipher3
        except ImportError as exc:
            raise RuntimeError(
                "Encrypted SQLite requires the project's SQLCipher driver. Install the project requirements."
            ) from exc
        engine_options["module"] = sqlcipher3

    engine = create_engine(database_url, **engine_options)
    quoted_key = key.lower() if key else None

    @event.listens_for(engine, "connect")
    def configure_sqlite(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            if quoted_key:
                cursor.execute(f'PRAGMA key = "x\'{quoted_key}\'"')
                cursor.execute("PRAGMA cipher_memory_security = ON")
                cursor.execute("PRAGMA secure_delete = ON")
                database_path = engine.url.database
                if (
                    os.name == "posix"
                    and database_path
                    and database_path != ":memory:"
                    and not database_path.startswith("file:")
                ):
                    try:
                        os.chmod(os.path.abspath(database_path), 0o600)
                    except OSError as exc:
                        if environment == "production":
                            raise RuntimeError("Cannot restrict SQLCipher database file permissions in production.") from exc
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 5000")
            cursor.execute("PRAGMA temp_store = MEMORY")
            if quoted_key:
                # Fail immediately on a wrong key or a plaintext database. Without
                # this read, SQLite can appear to connect before touching a page.
                cursor.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            cursor.close()

    return engine


engine = create_database_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()
