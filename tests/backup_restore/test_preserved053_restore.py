"""Restore a genuine 2.0.45 SQLite backup constructed only by preserved053 sources."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved053
from modules.system import backup_service as backup


def test_released_2045_backup_restores_and_boots_054_055(tmp_path):
    historical = tmp_path / 'released.db'
    # -I plus the pinned loader makes importing any live E3 code impossible.
    code = '''
import runpy,sys
runpy.run_path(sys.argv[1],run_name='frozen053')['prepare_sources']()
from sqlalchemy import create_engine
from core.schema import bootstrap_database
from modules.system.backup_service import create_online_backup
engine=create_engine('sqlite:///'+sys.argv[2])
result=bootstrap_database(engine)
assert 'python:053-term-retention' in result['applied']
assert not any('054-' in m or '055-' in m for m in result['applied'])
with engine.begin() as c:
 c.exec_driver_sql("INSERT INTO groups(id,name) VALUES(91,'released-2.0.45')")
 c.exec_driver_sql("INSERT INTO jobs(id,item_name) VALUES(7,'retained-release-job')")
engine.dispose()
path,_=create_online_backup('sqlite:///'+sys.argv[2])
print('BACKUP='+str(path))
'''
    run = subprocess.run([sys.executable, '-I', '-c', code,
                          str(Path(preserved053.__file__).with_name('runner.py')), str(historical)],
                         env={**os.environ, 'PYTHONPYCACHEPREFIX': '/tmp/e3pyc'},
                         capture_output=True, text=True, timeout=180)
    assert run.returncode == 0, run.stderr
    candidate = Path(next(line.removeprefix('BACKUP=') for line in run.stdout.splitlines() if line.startswith('BACKUP=')))
    with sqlite3.connect(candidate) as c:
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'controlled_%'").fetchone()
    live = tmp_path / 'current' / 'odin.db'
    live.parent.mkdir()
    url = 'sqlite:///' + str(live)
    engine = create_engine(url)
    bootstrap_database(engine)
    engine.dispose()
    backup.stage_restore(candidate, url)
    assert backup.apply_pending_restore(url, pid_file=None)['status'] == 'applied_pending_validation'
    engine = create_engine(url)
    assert bootstrap_database(engine)['applied'] == ['python:054-controlled-parts', 'python:055-controlled-history', 'python:056-dispatch-recovery-global', 'python:057-slot-feed-policy',
        'python:058-filament-catalogue', 'python:059-six-materials',
        'python:060-print-files-stored-path-index', 'python:061-print-filament-evidence',
        'python:062-ams-humidity-percent', 'python:063-mfa-recovery-codes', 'python:064-mfa-code-attempts',
        'python:065-mfa-last-totp-step', 'python:066-maintenance-task-targets', 'python:067-printer-offline-alert',
        'python:068-maintenance-intervals', 'python:069-alert-send-claims', 'python:070-printer-delete-history',
        'python:071-spool-weight-readings',
        'python:072-filament-record', 'python:073-spoolman-filament-id', 'python:074-open-catalogue', 'python:075-custom-fields', 'python:076-spool-tags', 'python:077-label-designs', 'python:078-job-not-before-printer-bed-clear', 'python:079-slicer-arrival', 'python:080-first-layer-done-alert', 'python:081-serial-sequences', 'python:082-automation-hooks', 'python:083-label-subject', 'python:084-serial-packing', 'python:085-printer-reservations', 'python:086-plate-clear-gate', 'python:087-alert-external-handoffs', 'python:088-printer-api-type-backfill', 'python:089-print-attempt-evidence', 'python:090-spoolman-delivery', 'python:091-timelapse-frame-retirement', 'python:092-timelapse-publication-recovery', 'python:093-print-started-alert', 'python:094-plug-energy-open', 'python:095-ams-reported-units', 'python:096-power-unsent', 'python:097-store-orders', 'python:098-power-attested', 'python:099-timelapse-archive', 'python:100-library-folders', 'python:101-ams-drying', 'python:102-timelapse-original', 'python:103-printer-firmware', 'python:104-timelapse-removal', 'python:105-pctg', 'python:106-printer-availability', 'python:107-plug-energy-source', 'python:108-system-alert-type', 'python:109-printer-pause-log', 'python:110-slot-reports', 'python:111-traceability-fields', 'python:112-filament-corrections', 'python:113-plate-plans', 'python:114-ams-evidence-v2', 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']
    assert bootstrap_database(engine)['applied'] == []
    engine.dispose()
    backup.finalize_pending_restore(url, pid_file=None)
    with sqlite3.connect(live) as c:
        assert c.execute('SELECT name FROM groups WHERE id=91').fetchone()[0] == 'released-2.0.45'
        assert c.execute('SELECT item_name FROM jobs WHERE id=7').fetchone()[0] == 'retained-release-job'
        assert c.execute('SELECT high_water FROM job_id_high_water').fetchone()[0] >= 7
