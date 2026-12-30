"""Drop folders on fresh, upgraded, adopted and damaged databases."""
from importlib import import_module

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.115_drop_folders")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_ladder(native_engine):
    fresh = bootstrap_database(native_engine)
    assert fresh["applied"][-10:] == [migration.MIGRATION_ID, "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted", "orm-baseline:1"]
    with native_engine.begin() as db:
        db.exec_driver_sql("DROP INDEX uq_api_tokens_drop_folder")
        db.exec_driver_sql("ALTER TABLE api_tokens DROP COLUMN drop_folder")
        db.exec_driver_sql("ALTER TABLE api_tokens DROP COLUMN drop_hold")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        db.exec_driver_sql("INSERT INTO users(id, username, email, password_hash) VALUES (901,'owner','o@test.invalid','demo')")
        db.exec_driver_sql("INSERT INTO api_tokens (id,user_id,name,token_prefix,token_hash) VALUES "
                           "(901,901,'A','a','demo'),(902,901,'B','b','demo')")
    upgrade = bootstrap_database(native_engine)
    assert upgrade["applied"] == [migration.MIGRATION_ID]
    assert upgrade["schema_fingerprint"] == fresh["schema_fingerprint"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as db:
        migration.apply(db)
        assert db.exec_driver_sql("SELECT drop_folder,drop_hold FROM api_tokens WHERE id=901").one() == (None, True)
    with pytest.raises(IntegrityError), native_engine.begin() as db:
        db.exec_driver_sql("UPDATE api_tokens SET drop_folder='same'")
    with native_engine.begin() as db:
        db.exec_driver_sql("DROP INDEX uq_api_tokens_drop_folder")
    with pytest.raises(MigrationError):
        bootstrap_database(native_engine)


def test_backup_refuses_partial_folder_index(tmp_path):
    from sqlalchemy import create_engine
    from modules.system import backup_service

    path = tmp_path / "drop.db"
    engine = create_engine("sqlite:///" + str(path))
    try:
        bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql("DROP INDEX uq_api_tokens_drop_folder")
            db.exec_driver_sql("CREATE UNIQUE INDEX uq_api_tokens_drop_folder ON api_tokens (drop_folder) WHERE id=1")
        with pytest.raises(backup_service.BackupValidationError, match="drop folder"):
            backup_service.validate_database(path)
        with pytest.raises(MigrationError):
            bootstrap_database(engine)
    finally:
        engine.dispose()
