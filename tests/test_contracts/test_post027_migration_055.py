"""E3 history follows every released migration and preserves audit integrity."""
import ast
import importlib
from pathlib import Path
from sqlalchemy import create_engine, text
from core.audit_integrity import verify
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS


def test_literal_registry_orders_released_then_controlled_migrations():
    from core.schema import bootstrap
    tree = ast.parse(Path(bootstrap.__file__).read_text())
    assignments = [n for n in tree.body if isinstance(n, ast.Assign)
                   and any(getattr(t, 'id', None) == 'POST027_MIGRATIONS' for t in n.targets)]
    assert len(assignments) == 1
    assert ast.literal_eval(assignments[0].value) == POST027_MIGRATIONS
    ids = [mid for mid, _ in POST027_MIGRATIONS]
    assert ids[ids.index('python:053-term-retention'):] == [
        'python:053-term-retention', 'python:054-controlled-parts', 'python:055-controlled-history',
        'python:056-dispatch-recovery-global', 'python:057-slot-feed-policy',
        'python:058-filament-catalogue', 'python:059-six-materials',
        'python:060-print-files-stored-path-index', 'python:061-print-filament-evidence',
        'python:062-ams-humidity-percent', 'python:063-mfa-recovery-codes', 'python:064-mfa-code-attempts',
        'python:065-mfa-last-totp-step', 'python:066-maintenance-task-targets', 'python:067-printer-offline-alert',
        'python:068-maintenance-intervals', 'python:069-alert-send-claims', 'python:070-printer-delete-history',
        'python:071-spool-weight-readings',
        'python:072-filament-record', 'python:073-spoolman-filament-id', 'python:074-open-catalogue', 'python:075-custom-fields', 'python:076-spool-tags', 'python:077-label-designs', 'python:078-job-not-before-printer-bed-clear', 'python:079-slicer-arrival', 'python:080-first-layer-done-alert', 'python:081-serial-sequences', 'python:082-automation-hooks', 'python:083-label-subject', 'python:084-serial-packing', 'python:085-printer-reservations', 'python:086-plate-clear-gate', 'python:087-alert-external-handoffs', 'python:088-printer-api-type-backfill', 'python:089-print-attempt-evidence', 'python:090-spoolman-delivery', 'python:091-timelapse-frame-retirement', 'python:092-timelapse-publication-recovery', 'python:093-print-started-alert', 'python:094-plug-energy-open', 'python:095-ams-reported-units', 'python:096-power-unsent', 'python:097-store-orders', 'python:098-power-attested', 'python:099-timelapse-archive', 'python:100-library-folders', 'python:101-ams-drying', 'python:102-timelapse-original', 'python:103-printer-firmware', 'python:104-timelapse-removal', 'python:105-pctg', 'python:106-printer-availability', 'python:107-plug-energy-source', 'python:108-system-alert-type', 'python:109-printer-pause-log', 'python:110-slot-reports', 'python:111-traceability-fields', 'python:112-filament-corrections', 'python:113-plate-plans', 'python:114-ams-evidence-v2', 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']


def test_history_repair_commits_a_valid_audit_chain(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'history.db'))
    bootstrap_database(engine)
    history = importlib.import_module('core.schema.migrations.055_controlled_history')
    with engine.begin() as c:
        c.execute(text("INSERT INTO jobs(id,item_name) VALUES(80,'retained')"))
        c.exec_driver_sql('DROP TRIGGER jobs_high_water_insert')
    bootstrap_database(engine)
    with engine.connect() as c:
        history.validate(c)
        assert c.execute(text('SELECT high_water FROM job_id_high_water')).scalar_one() >= 80
        assert c.execute(text("SELECT count(*) FROM audit_logs WHERE action='job_identity.repaired'")).scalar_one() == 1
        assert verify(c)['ok']
    engine.dispose()
