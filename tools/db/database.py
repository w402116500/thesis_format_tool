"""SQLite database bootstrap and migration utilities."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from tools.runtime_paths import DATA_DIR, PROJECT_ROOT

DEFAULT_DB_PATH = DATA_DIR / "thesis_format_tool.sqlite"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    checksum: str
    sql: str


class MigrationIntegrityError(RuntimeError):
    """Raised when an already-applied migration no longer matches disk."""


class Database:
    """Small sqlite3 wrapper used by repositories and services."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Apply all migrations. Safe to call repeatedly."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            self._ensure_migration_table(conn)
            for migration in load_migrations():
                applied = self._applied_record(conn, migration.version)
                if applied is not None:
                    self._verify_applied_migration(migration, applied)
                    continue
                else:
                    conn.executescript(migration.sql)
                    conn.execute(
                        """
                        INSERT INTO schema_migrations(version, name, applied_at, checksum)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            migration.version,
                            migration.name,
                            utc_now_iso(),
                            migration.checksum,
                        ),
                    )

    def _ensure_migration_table(self, conn: sqlite3.Connection) -> None:
        if SCHEMA_PATH.exists():
            schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
            # Only execute the migration table DDL if table is absent. The full schema
            # is applied by migrations, but this bootstrap lets migration tracking work.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    checksum TEXT NOT NULL
                )
                """
            )
        else:
            raise FileNotFoundError(f"Missing schema file: {SCHEMA_PATH}")

    def _applied_record(self, conn: sqlite3.Connection, version: int) -> sqlite3.Row | None:
        row = conn.execute(
            "SELECT version, name, checksum FROM schema_migrations WHERE version = ?", (version,)
        ).fetchone()
        return row

    def _verify_applied_migration(self, migration: Migration, row: sqlite3.Row) -> None:
        stored_name = str(row["name"])
        stored_checksum = str(row["checksum"])
        if stored_name != migration.name or stored_checksum != migration.checksum:
            raise MigrationIntegrityError(
                "数据库迁移记录与当前迁移脚本不一致；请先备份数据，再执行兼容的数据迁移。"
            )


def load_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations: list[Migration] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        prefix = path.name.split("_", 1)[0]
        if not prefix.isdigit():
            continue
        sql = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        migrations.append(
            Migration(
                version=int(prefix),
                name=path.stem,
                path=path,
                checksum=checksum,
                sql=sql,
            )
        )
    if not migrations:
        raise FileNotFoundError(f"No migrations found in {migrations_dir}")
    return migrations


def initialize_database(db_path: str | Path = DEFAULT_DB_PATH) -> Database:
    db = Database(db_path)
    db.initialize()
    return db
