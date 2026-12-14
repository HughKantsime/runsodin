"""Fresh and upgraded databases keep the same pending meter readings on restart."""
from importlib import import_module

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine,
)


def test_postgres_sweep_fallback_preserves_the_database_instant():
    readings = import_module("core.schema.migrations.094_plug_energy_open").readings
    assert readings.c.started_at.type.compile(dialect=postgresql.dialect()) == "TIMESTAMP WITH TIME ZONE"


@both_databases
def test_plug_energy_fresh_upgrade_and_restart(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    migration = "python:094-plug-energy-open"
    fresh = bootstrap_database(engine)
    assert migration in fresh["applied"]
    assert "plug_energy_open" in canonical_tables()
    assert not inspect(engine).get_foreign_keys("plug_energy_open")
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE plug_energy_open"))
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration})
        conn.execute(text("INSERT INTO printers(id,name) VALUES(955,'Workshop')"))
    assert bootstrap_database(engine)["applied"] == [migration]
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO plug_energy_open(printer_id,print_job_id,plug_fingerprint,start_kwh) "
                          "VALUES(955,42,:fingerprint,1.25)"), {"fingerprint": "a" * 64})
    again = bootstrap_database(engine)
    assert not again["applied"] and again["schema_fingerprint"] == fresh["schema_fingerprint"]
    with engine.begin() as conn:
        assert conn.execute(text("SELECT name,start_kwh,meter_epoch FROM printers JOIN plug_energy_open "
                                 "ON printer_id=id WHERE started_at IS NOT NULL")).one() == ("Workshop", 1.25, None)
        conn.execute(text("ALTER TABLE plug_energy_open ADD COLUMN unexpected INTEGER"))
    with pytest.raises(MigrationError, match="shape differs"):
        bootstrap_database(engine)
