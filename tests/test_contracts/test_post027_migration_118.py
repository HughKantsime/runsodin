"""Power limits and printer membership survive migration and restore."""
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system import backup_service as backup
from tests.test_contracts.test_observed_print_name_match import both, native_engine, pg_engine

ID = "python:118-power-circuits"
INSERT = "INSERT INTO power_circuits(name,limit_watts,created_at,updated_at) VALUES ('East',600,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"


@both
def test_schema(native_engine):
    assert ID in bootstrap_database(native_engine)["applied"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as db:
        assert inspect(db).get_pk_constraint("power_circuit_printers")["constrained_columns"] == ["printer_id"]
        db.exec_driver_sql(INSERT)
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'One')")
        db.exec_driver_sql("INSERT INTO power_circuit_printers(printer_id,circuit_id,print_watts) VALUES(1,1,400)")
    for sql in (INSERT.replace("East", "east"), INSERT.replace("East", ""), INSERT.replace("'East',600", "'West',99"),
                "UPDATE power_circuit_printers SET print_watts=10001",
                "INSERT INTO power_circuit_printers(printer_id,circuit_id,print_watts) VALUES(1,1,10)"):
        with pytest.raises(IntegrityError), native_engine.begin() as db:
            db.exec_driver_sql(sql)
    with native_engine.begin() as db:
        db.exec_driver_sql("DROP INDEX ix_power_circuit_printers_circuit_id")
    with pytest.raises(MigrationError):
        bootstrap_database(native_engine)


def test_backup_and_restore(tmp_path):
    url = "sqlite:///" + str(tmp_path / "live.db")
    engine = create_engine(url)
    assert ID in bootstrap_database(engine)["applied"]
    with engine.begin() as db:
        db.exec_driver_sql(INSERT)
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'One')")
        db.exec_driver_sql("INSERT INTO power_circuit_printers(printer_id,circuit_id,print_watts) VALUES(1,1,200)")
    candidate, _ = backup.create_online_backup(url)
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE power_circuit_printers SET print_watts=100")
    engine.dispose()
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    assert bootstrap_database(engine)["applied"] == []
    backup.finalize_pending_restore(url, pid_file=None)
    with engine.begin() as db:
        assert db.exec_driver_sql("SELECT print_watts FROM power_circuit_printers").scalar_one() == 200
        db.exec_driver_sql("DROP TABLE power_circuit_printers")
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match="power circuit"):
        backup.validate_database(tmp_path / "live.db")
