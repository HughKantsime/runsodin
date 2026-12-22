"""Every SQLite engine role enforces foreign keys (fresh boot needs it for migration 025)."""
import pytest
from sqlalchemy import text


@pytest.mark.parametrize('role',['api','bootstrap'])
def test_sqlite_engine_enables_foreign_keys_on_every_connection(tmp_path,role):
    from core.database_config import create_database_engine
    engine=create_database_engine(f'sqlite:///{tmp_path}/fk.db',role=role)
    for attempt in range(2):
        with engine.connect() as conn:
            assert conn.execute(text('PRAGMA foreign_keys')).scalar_one()==1
            if attempt==0:
                first=conn.connection.driver_connection
                conn.execute(text('PRAGMA foreign_keys=OFF'))
                assert conn.execute(text('PRAGMA foreign_keys')).scalar_one()==0
            elif role=='api':
                assert conn.connection.driver_connection is first
    engine.dispose()
