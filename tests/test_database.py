from pathlib import Path

from tools.db.database import MigrationIntegrityError, initialize_database, load_migrations


def test_initialize_database_applies_migrations(tmp_path: Path):
    db_path = tmp_path / "app.sqlite"
    db = initialize_database(db_path)

    with db.connection() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        migrations = [
            row[0]
            for row in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]

    assert db_path.exists()
    assert "tasks" in tables
    assert "documents" in tables
    assert "positions" in tables
    assert "patches" in tables
    assert "schema_migrations" in tables
    assert "content_blocks" in tables
    assert "template_slots" in tables
    assert "migration_plans" in tables
    assert "rebuild_runs" in tables
    assert "provider_capabilities" in tables
    assert "visual_review_runs" in tables
    assert "position_edit_requests" in tables
    assert "position_edit_plans" in tables
    assert "position_edit_runs" in tables
    with db.connection() as conn:
        position_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(positions)").fetchall()
        }

    assert "metadata_json" in position_columns
    assert migrations == [1, 2, 3, 4, 5, 6, 7]


def test_initialize_database_rejects_migration_checksum_mismatch(tmp_path: Path):
    db_path = tmp_path / "app.sqlite"
    db = initialize_database(db_path)
    first_migration = load_migrations()[0]
    with db.connection() as conn:
        conn.execute(
            "UPDATE schema_migrations SET checksum = ? WHERE version = ?",
            ("tampered-checksum", first_migration.version),
        )

    try:
        initialize_database(db_path)
    except MigrationIntegrityError as exc:
        assert "迁移记录" in str(exc)
        assert "备份数据" in str(exc)
    else:
        raise AssertionError("Expected migration checksum mismatch to stop initialization")
