"""Education persists the expanded vocabulary on 114 and respects a frozen database."""
import time
from importlib import import_module
import pytest
from types import SimpleNamespace
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session
from core.schema import bootstrap_database
from core.schema.migrator import apply_dedicated_python_migration
from tests.test_contracts.test_api_token_delegation_behavior import token_client,review_db
from tests.test_contracts.test_six_materials import SIX
from tests.test_contracts.test_ams_evidence_transactions import db, pending, RUNTIME
from tests.test_contracts.test_ams_evidence_migration import engine
from tests.test_contracts.test_ams_evidence_schema import generation, packet

migration = import_module('core.schema.migrations.114_ams_evidence_v2')
ADDED = SIX + ('PCTG',)


@pytest.mark.parametrize('material', ADDED)
def test_teacher_read_survives_bootstrap(token_client,review_db,monkeypatch,material):
    from modules.organizations import education_access,routes_education_reviews
    from modules.organizations import education_ams_read_service as service
    from modules.printers.telemetry.bambu import ams_evidence_transactions as transactions,ams_database_clock
    from modules.printers.telemetry.bambu.ams_acquisition_collector import RawAMSSnapshot
    from modules.printers.telemetry.bambu.ams_evidence import RawTrayFact
    from modules.printers.telemetry.bambu.trusted_ams_acquisition import RuntimeBoundAMSResult
    monkeypatch.setattr(education_access,'require_education_license',lambda:None)
    key=Fernet.generate_key();monkeypatch.setenv('ENCRYPTION_KEY',key.decode())
    review_db.execute(text('UPDATE printers SET api_host=:host,api_key=:credential WHERE id=9'),
        {'host':'printer.local','credential':Fernet(key).encrypt(b'SYNTHETIC|test-only-access').decode()})
    review_db.commit()
    runtime=SimpleNamespace(incarnation='a'*32,clock_domain='synthetic-domain')
    import core.runtime_identity as runtime_identity
    monkeypatch.setattr(runtime_identity,'read_runtime_identity',lambda:runtime)
    monkeypatch.setattr(transactions,'revalidate_runtime_identity',lambda value:None)
    monkeypatch.setattr(ams_database_clock,'revalidate_runtime_identity',lambda value:None)
    active=[]
    class OwnedSession(Session):
        def __enter__(self):active.append(self);return super().__enter__()
        def __exit__(self,*args):
            try:return super().__exit__(*args)
            finally:active.remove(self)
    monkeypatch.setattr(service,'SessionLocal',lambda:OwnedSession(review_db.get_bind()))
    observed=[]
    def network(config,**kwargs):
        assert not active,'Owned DB session must close before network'
        observed.append(kwargs['operation_id'])
        snapshot=RawAMSSnapshot(kwargs['operation_id'],'b'*32,1,time.monotonic(),kwargs['configuration_key'],
            kwargs['owner_org_id'],(RawTrayFact(1,0,0,material,'reported'),))
        return RuntimeBoundAMSResult(True,snapshot,runtime.incarnation,runtime.clock_domain,True,None)
    from modules.printers.telemetry.bambu import trusted_ams_acquisition
    monkeypatch.setattr(trusted_ams_acquisition,'read_current_selected_ams',network)
    client,issue=token_client;client.app.include_router(routes_education_reviews.router)
    headers=issue(['write:education'])
    response=client.post('/education/submissions/14/ams-read',headers=headers,
        json={'revision':1,'printer_id':9,'selected_slots':[1]})
    assert not active
    assert len(observed) == 1
    assert response.status_code == 200, response.text
    assert response.json()['trays'] == [dict(slot_number=1, material=material,
                                             material_state='reported', mechanically_ready=None)]
    assert bootstrap_database(review_db.get_bind())['applied'] == []
    with Session(review_db.get_bind()) as fresh:
        assert fresh.execute(text('SELECT state FROM ams_read_generations')).scalar_one() == 'ready'
        assert fresh.execute(text('SELECT material, material_state, mechanically_ready FROM ams_report_trays')).one() == (material, 'reported', None)
        assert fresh.execute(text('SELECT count(*) FROM ams_report_packets')).scalar_one() == 1
        assert fresh.execute(text('SELECT count(*) FROM ams_current_reads')).scalar_one() == 1


@pytest.mark.parametrize('material', ADDED)
def test_writer_respects_installed_schema(db, pending, material):
    from dataclasses import replace
    from modules.printers.telemetry.bambu import ams_evidence_transactions as transactions
    from modules.printers.telemetry.bambu.ams_evidence import RawTrayFact
    from core.ams_evidence_schema import packets, trays
    changed = replace(pending, facts=(RawTrayFact(1,0,0,material,'reported'),))
    with pytest.raises(transactions.AMSMaterialUnavailable):
        transactions._persist_report(db, pending=changed, runtime=RUNTIME)
    assert db.execute(packets.select()).first() is None
    assert db.execute(trays.select()).first() is None
    db.rollback()
    assert apply_dedicated_python_migration(db.get_bind(), migration.__name__)
    sequence = transactions._persist_report(db, pending=changed, runtime=RUNTIME)
    assert db.execute(packets.select()).one().packet_sequence == sequence
    assert db.execute(text('SELECT material, material_state, mechanically_ready FROM ams_report_trays')).one() == (material, 'reported', None)


@pytest.mark.parametrize('material', ADDED)
def test_expanded_database_check_accepts_new_labels(engine, material):
    from core.ams_evidence_schema import trays
    with engine.begin() as connection:
        migration.legacy.apply(connection)
    assert apply_dedicated_python_migration(engine, migration.__name__)
    with engine.begin() as connection:
        generation(connection)
        sequence = packet(connection)
        connection.execute(trays.insert().values(packet_sequence=sequence, slot_number=1,
            unit_id=0, tray_id=0, material=material, material_state='reported'))
        assert connection.execute(trays.select()).one().material == material


def test_evidence_covers_every_recognized_label():
    from core.ams_evidence_schema import SCHEMA_MATERIALS
    from core.ams_evidence_schema_v2 import SCHEMA_MATERIALS_V2
    from core.material_identity import _MATERIALS
    assert len(SCHEMA_MATERIALS) == 29
    assert SCHEMA_MATERIALS_V2 == SCHEMA_MATERIALS + ADDED
    assert set(SCHEMA_MATERIALS_V2) == _MATERIALS
