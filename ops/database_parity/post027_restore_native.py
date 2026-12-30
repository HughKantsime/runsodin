"""Owned native PostgreSQL proof of post-027 migrations and preserved029 historical restores.

Live source on PYTHONPATH. Archives of each era are written by the preserved029 sources
(post027_archive_fixtures.py). Prints post027-native-* facts; the last is post027-native-pass.
"""
# Raw job INSERT exemption: fixed-ID historical PostgreSQL restore fixtures
# must preserve the archived schema and links; SQLite allocation is not involved.
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import uuid


# Run with PYTHONPATH=<released commit>/backend: the released sources write their own database.
RELEASED056_ARCHIVE_SOURCE = '''
import json,os,sys
import core
assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
from sqlalchemy import inspect,text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS
assert POST027_MIGRATIONS[-1][0]=='python:056-dispatch-recovery-global'
engine=create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
assert not {c['name'] for c in inspect(engine).get_columns('filament_slots')}&{'do_not_feed','do_not_feed_note'}
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"),{'v':json.dumps('source56')})
    c.execute(text("INSERT INTO printers(id,name,api_type,slot_count) VALUES(990560,'Released 056','moonraker',4)"))
    c.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(990560,'Released 056','Fixture')"))
    c.execute(text('INSERT INTO spools(id,filament_id) VALUES(990560,990560)'))
    c.execute(text('INSERT INTO filament_slots(id,printer_id,slot_number,tray_observation) VALUES(990560,990560,2,:state)'),{'state':'{"id":"released056"}'})
    c.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) VALUES(:state,990560,'same',990560)"),{'state':'7'*32})
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''


RELEASED057_ARCHIVE_SOURCE = '''
import json,os,sys
import core
assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
from sqlalchemy import inspect,text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS
assert POST027_MIGRATIONS[-1][0]=='python:057-slot-feed-policy'
engine=create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
assert {'do_not_feed','do_not_feed_note'} <= {c['name'] for c in inspect(engine).get_columns('filament_slots')}
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"),{'v':json.dumps('source57')})
    c.execute(text("INSERT INTO printers(id,name,api_type,slot_count,ace_status) VALUES(990570,'Released 057','moonraker',4,'ready')"))
    c.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(990570,'Released 057','Fixture')"))
    c.execute(text('INSERT INTO spools(id,filament_id) VALUES(990570,990570)'))
    c.execute(text('INSERT INTO filament_slots(id,printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note) VALUES(990570,990570,2,:state,TRUE,:note)'),{'state':'{"id":"released057"}', 'note':'Reserved material'})
    c.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) VALUES(:state,990570,'same',990570)"),{'state':'7'*32})
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''

RELEASED060_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
from sqlalchemy import inspect,text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS
assert POST027_MIGRATIONS[-1][0]=='python:060-print-files-stored-path-index'
engine=create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
assert {'do_not_feed','do_not_feed_note'} <= {c['name'] for c in inspect(engine).get_columns('filament_slots')}
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"),{'v':json.dumps('source60')})
    c.execute(text("INSERT INTO printers(id,name,api_type,slot_count,ace_status) VALUES(990600,'Released 060','moonraker',4,'ready')"))
    c.execute(text("INSERT INTO filament_library(id,brand,name,catalogue_type,catalogue_code,catalogue_colors) VALUES(990600,'Released 060','Fixture','ASA Aero','owned-code','[]')"))
    c.execute(text("INSERT INTO print_files(id,filename,stored_path) VALUES(990600,'Shared','/owned/shared'),(990601,'Alias','/owned/shared')"))
    c.execute(text('INSERT INTO spools(id,filament_id) VALUES(990600,990600)'))
    c.execute(text('INSERT INTO filament_slots(id,printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note) VALUES(990600,990600,2,:state,TRUE,:note)'),{'state':'{"id":"released060"}', 'note':'Reserved material'})
    c.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) VALUES(:state,990600,'same',990600)"),{'state':'7'*32})
    c.execute(text("UPDATE filament_slots SET filament_type='ASA_AERO' WHERE id=990600"))
    for name in ('058_filament_catalogue','059_six_materials','060_print_files_stored_path_index'):
        importlib.import_module('core.schema.migrations.'+name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''


RELEASED062_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert [mid for mid,_ in POST027_MIGRATIONS[-2:]] == ['python:061-print-filament-evidence','python:062-ams-humidity-percent']
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source62')})
    c.execute(text("INSERT INTO printers(id,name) VALUES(990620,'Released 062')"))
    c.execute(text("INSERT INTO print_filament_evidence(print_job_id,print_birth_nonce,kind,claim,source,spool_id,grams) VALUES(481,:nonce,'usage',1,'backfill',51,12.75)"), {'nonce':'a'*32})
    c.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,humidity_percent) VALUES(990620,0,2,37.75),(990620,1,3,NULL)"))
    for name in ('061_print_filament_evidence', '062_ams_humidity_percent'):
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''


RELEASED065_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert [mid for mid,_ in POST027_MIGRATIONS[-3:]] == [
    'python:063-mfa-recovery-codes', 'python:064-mfa-code-attempts', 'python:065-mfa-last-totp-step',
]
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source65')})
    c.execute(text("INSERT INTO users(id,username,password_hash,role,mfa_last_totp_step) "
                   "VALUES(990650,'released065','fixture','viewer',990065)"))
    c.execute(text("INSERT INTO mfa_recovery_codes(id,user_id,code_salt,code_hash,created_at,used_at) "
                   "VALUES(1,990650,:salt1,:hash1,CURRENT_TIMESTAMP,NULL),"
                   "(2,990650,:salt2,:hash2,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"),
              {'salt1':'a'*32, 'hash1':'b'*64, 'salt2':'c'*32, 'hash2':'d'*64})
    c.execute(text("INSERT INTO mfa_code_attempts(user_id,failure_times) VALUES(990650,'[100,101]')"))
    for name in ('063_mfa_recovery_codes', '064_mfa_code_attempts', '065_mfa_last_totp_step'):
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''


def verify_released065_data(connection):
    from sqlalchemy import text

    assert connection.execute(text("SELECT mfa_last_totp_step FROM users WHERE id=990650")).scalar_one() == 990065
    assert connection.execute(text("SELECT failure_times FROM mfa_code_attempts WHERE user_id=990650")).scalar_one() == '[100,101]'
    rows = connection.execute(text("SELECT id, code_salt, code_hash, used_at IS NOT NULL "
                                   "FROM mfa_recovery_codes WHERE user_id=990650 ORDER BY id")).all()
    assert rows == [(1, 'a'*32, 'b'*64, False), (2, 'c'*32, 'd'*64, True)]


RELEASED066_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert POST027_MIGRATIONS[-1][0] == 'python:066-maintenance-task-targets'
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source66')})
    c.execute(text("INSERT INTO maintenance_tasks(id,name,applies_to,applies_to_values) "
                   "VALUES(990660,'Model service','models',:models),(990661,'General service',NULL,NULL)"),
              {'models': json.dumps(['X1', 'P1S'])})
    importlib.import_module('core.schema.migrations.066_maintenance_task_targets').validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''


def verify_released066_data(connection):
    from sqlalchemy import text

    rows = connection.execute(text("SELECT name,applies_to,applies_to_values FROM maintenance_tasks "
                                   "WHERE id IN (990660,990661) ORDER BY id")).all()
    assert rows == [('Model service', 'models', json.dumps(['X1', 'P1S'])), ('General service', None, None)]


RELEASED086_MIGRATIONS = (
    'python:067-printer-offline-alert', 'python:068-maintenance-intervals', 'python:069-alert-send-claims',
    'python:070-printer-delete-history', 'python:071-spool-weight-readings', 'python:072-filament-record',
    'python:073-spoolman-filament-id', 'python:074-open-catalogue', 'python:075-custom-fields',
    'python:076-spool-tags', 'python:077-label-designs', 'python:078-job-not-before-printer-bed-clear',
    'python:079-slicer-arrival', 'python:080-first-layer-done-alert', 'python:081-serial-sequences',
    'python:082-automation-hooks', 'python:083-label-subject', 'python:084-serial-packing',
    'python:085-printer-reservations', 'python:086-plate-clear-gate',
)


RELEASED086_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert POST027_MIGRATIONS[-21][0] == 'python:066-maintenance-task-targets'
assert tuple(mid for mid,_ in POST027_MIGRATIONS[-20:]) == RELEASED086_MIGRATIONS
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source86')})
    c.execute(text("INSERT INTO users(id,username,password_hash,role) VALUES(990860,'released086','fixture','viewer')"))
    c.execute(text("INSERT INTO printers(id,name,bed_clear_minutes,wait_for_plate_clear) "
                   "VALUES(990860,'Released 086 gated',15,TRUE),(990861,'Released 086 open',NULL,FALSE)"))
    c.execute(text("INSERT INTO jobs(id,item_name,status,not_before) VALUES(990860,'released086','pending','2027-01-03 17:30:00')"))
    c.execute(text("INSERT INTO printer_reservations(printer_id,reserved_for_user_id,created_by,starts_at,ends_at,note,created_at) "
                   "VALUES(990860,990860,990860,'2027-01-03 17:00:00','2027-01-03 18:00:00','Released 086 class','2026-12-09 22:00:00')"))
    for name in ('078_job_not_before_printer_bed_clear', '085_printer_reservations', '086_plate_clear_gate'):
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''.replace('RELEASED086_MIGRATIONS', repr(RELEASED086_MIGRATIONS))


def verify_released086_data(connection):
    from sqlalchemy import text

    rows = connection.execute(text("SELECT id,bed_clear_minutes,wait_for_plate_clear FROM printers "
                                   "WHERE id IN (990860,990861) ORDER BY id")).all()
    assert rows == [(990860, 15, True), (990861, None, False)], rows
    assert str(connection.execute(text("SELECT not_before FROM jobs WHERE id=990860")).scalar_one()) == '2027-01-03 17:30:00'
    reservation = connection.execute(text("SELECT printer_id,org_id,reserved_for_user_id,created_by,starts_at,ends_at,note,"
                                          "created_at,cancelled_at FROM printer_reservations WHERE printer_id=990860")).one()
    assert tuple(str(value) if index in (4, 5, 7) else value for index, value in enumerate(reservation)) == (
        990860, None, 990860, 990860, '2027-01-03 17:00:00', '2027-01-03 18:00:00', 'Released 086 class',
        '2026-12-09 22:00:00', None), reservation


RELEASED090_MIGRATIONS = (
    'python:087-alert-external-handoffs', 'python:088-printer-api-type-backfill',
    'python:089-print-attempt-evidence', 'python:090-spoolman-delivery',
)
RELEASED090_CHECKS = ('087_alert_external_handoffs', '089_print_attempt_evidence', '090_spoolman_delivery')


RELEASED090_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert POST027_MIGRATIONS[-5][0] == 'python:086-plate-clear-gate'
assert tuple(mid for mid,_ in POST027_MIGRATIONS[-4:]) == RELEASED090_MIGRATIONS
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source90')})
    c.execute(text("INSERT INTO alert_external_handoffs(id,channel,alert_type,severity,title,source,boot_id,attempts) "
                   "VALUES('released087','email','bed_cooled','info','Bed cooled','daemon','released090',2)"))
    c.execute(text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,slot,payload) "
                   "VALUES(990089,:nonce,'tray',3,:payload)"), {'nonce':'c'*32, 'payload':json.dumps({'spool_id':990090})})
    c.execute(text("INSERT INTO filament_delivery_outbox(id,spool_id,spoolman_spool_id,grams_used,state,attempts,"
                   "upstream_used_before,spool_birth_nonce,server_id) "
                   "VALUES('released090',990090,42,-1.5,'set_aside',3,120.5,'fixture-spool','fixture-server')"))
    from core.power_target_operations import PowerFacts, _stage_operation, _stage_transition
    owner = _stage_operation(c, PowerFacts(990090, 'a'*64, 'b'*64, 'c'*64, 'manual_on',
                             request_nonce='d'*32, actor_user_id=1, auth_kind='bearer_jwt', authority_key='e'*64))
    _stage_transition(c, owner, 0, 'preparing', 'command_started')
    for name in RELEASED090_CHECKS:
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''.replace('RELEASED090_MIGRATIONS', repr(RELEASED090_MIGRATIONS)).replace('RELEASED090_CHECKS', repr(RELEASED090_CHECKS))


def verify_released090_data(connection):
    from sqlalchemy import text

    assert connection.execute(text("SELECT request_nonce,state,revision,attested_at FROM power_target_operations "
                                   "WHERE printer_id=990090")).one() == ('d'*32, 'command_started', 1, None)
    assert connection.execute(text("SELECT channel,alert_type,severity,title,source,boot_id,attempts "
                                   "FROM alert_external_handoffs WHERE id='released087'")).one() == (
        'email', 'bed_cooled', 'info', 'Bed cooled', 'daemon', 'released090', 2)
    evidence = connection.execute(text("SELECT print_birth_nonce,kind,slot,CAST(payload AS TEXT) "
                                       "FROM print_attempt_evidence WHERE print_job_id=990089")).one()
    assert evidence[:3] == ('c' * 32, 'tray', 3) and json.loads(evidence[3]) == {'spool_id': 990090}
    assert connection.execute(text("SELECT print_job_id,spool_id,spoolman_spool_id,grams_used,state,attempts,"
                                   "upstream_used_before,spool_birth_nonce,server_id,legacy "
                                   "FROM filament_delivery_outbox WHERE id='released090'")).one() == (
        None, 990090, 42, -1.5, 'set_aside', 3, 120.5, 'fixture-spool', 'fixture-server', False)


RELEASED104_MIGRATIONS = (
    'python:091-timelapse-frame-retirement', 'python:092-timelapse-publication-recovery',
    'python:093-print-started-alert', 'python:094-plug-energy-open', 'python:095-ams-reported-units',
    'python:096-power-unsent', 'python:097-store-orders', 'python:098-power-attested',
    'python:099-timelapse-archive', 'python:100-library-folders', 'python:101-ams-drying',
    'python:102-timelapse-original', 'python:103-printer-firmware', 'python:104-timelapse-removal',
)
# 102 validates the expanded version of the 099 archive table.
RELEASED104_CHECKS = (
    '094_plug_energy_open', '097_store_orders', '100_library_folders', '101_ams_drying',
    '102_timelapse_original', '103_printer_firmware', '104_timelapse_removal',
)


RELEASED104_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert POST027_MIGRATIONS[-15][0] == 'python:090-spoolman-delivery'
assert tuple(mid for mid,_ in POST027_MIGRATIONS[-14:]) == RELEASED104_MIGRATIONS
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source104')})
    c.execute(text("INSERT INTO printers(id,name) VALUES(990104,'Released 104')"))
    c.execute(text("INSERT INTO plug_energy_open(printer_id,print_job_id,plug_fingerprint,meter_epoch,start_kwh) "
                   "VALUES(990104,990094,:fingerprint,'meter094',12.25)"), {'fingerprint':'a'*64})
    c.execute(text("INSERT INTO store_order_lines(owner,channel,external_order_id,external_line_id,"
                   "order_name,ordered_at,fulfilment_status,quantity,state) "
                   "VALUES(1,'shopify','order097','line097','#97',CURRENT_TIMESTAMP,'UNFULFILLED',2,'waiting')"))
    c.execute(text("INSERT INTO store_sync_state(owner,channel,failures) VALUES(1,'shopify',3)"))
    c.execute(text("INSERT INTO timelapse_archive_copies(nonce,timelapse_id,digest,byte_count,relative_name,"
                   "phase,verified_at,original,original_changed_at) VALUES('released099',990099,:digest,123,"
                   "'2026/released.mp4','verified',CURRENT_TIMESTAMP,'removed',CURRENT_TIMESTAMP)"), {'digest':'b'*64})
    c.execute(text("INSERT INTO print_files(id,filename) VALUES(990100,'tool.gcode')"))
    c.execute(text("INSERT INTO library_folders(id,name,relpath,excludes) VALUES(990100,'Tools','parts','[]')"))
    c.execute(text("INSERT INTO library_folder_files(folder_id,relpath,print_file_id,size,mtime_ns) "
                   "VALUES(990100,'tool.gcode',990100,32,1799999999999999999)"))
    c.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,dry_status,dry_minutes_left,"
                   "dry_target_temp,dry_filament) VALUES(990104,0,3,'drying',200,65,'PETG')"))
    c.execute(text("INSERT INTO printer_firmware(printer_id,first_seen_at,version,last_seen_at,new_version) "
                   "VALUES(990104,CURRENT_TIMESTAMP,'1.2.3',CURRENT_TIMESTAMP,'1.2.4')"))
    c.execute(text("INSERT INTO timelapse_removal_confirmations(id,root_device,root_inode,live_inode,live_uid,"
                   "live_gid,live_mode,locks_inode,actor_id,confirmed_at,pending) "
                   "VALUES(:id,1,2,3,10001,10001,448,4,5,CURRENT_TIMESTAMP,'{}')"), {'id':'c'*32})
    for name in RELEASED104_CHECKS:
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''.replace('RELEASED104_MIGRATIONS', repr(RELEASED104_MIGRATIONS)).replace('RELEASED104_CHECKS', repr(RELEASED104_CHECKS))


def verify_released104_data(connection):
    from sqlalchemy import text

    assert connection.execute(text("SELECT print_job_id,plug_fingerprint,meter_epoch,start_kwh,end_kwh "
                                   "FROM plug_energy_open WHERE printer_id=990104")).one() == (
        990094, 'a'*64, 'meter094', 12.25, None)
    assert connection.execute(text("SELECT external_order_id,quantity,state FROM store_order_lines "
                                   "WHERE owner=1 AND channel='shopify' AND external_line_id='line097'")).one() == (
        'order097', 2, 'waiting')
    assert connection.scalar(text("SELECT failures FROM store_sync_state WHERE owner=1 AND channel='shopify'")) == 3
    # A verified copy must be checked again on the restored mount.
    assert connection.execute(text("SELECT timelapse_id,digest,byte_count,relative_name,phase,verified_at IS NOT NULL,"
                                   "original,original_changed_at IS NOT NULL FROM timelapse_archive_copies "
                                   "WHERE nonce='released099'")).one() == (
        990099, 'b'*64, 123, '2026/released.mp4', 'claimed', True, 'removed', True)
    assert connection.execute(text("SELECT f.name,f.relpath,l.relpath,l.print_file_id,l.size,l.mtime_ns "
                                   "FROM library_folders f JOIN library_folder_files l ON l.folder_id=f.id "
                                   "WHERE f.id=990100")).one() == ('Tools', 'parts', 'tool.gcode', 990100, 32, 1799999999999999999)
    assert connection.execute(text("SELECT dry_status,dry_minutes_left,dry_target_temp,dry_filament "
                                   "FROM ams_telemetry WHERE printer_id=990104 AND ams_unit=0")).one() == (
        'drying', 200, 65, 'PETG')
    assert connection.execute(text("SELECT version,new_version FROM printer_firmware WHERE printer_id=990104")).one() == (
        '1.2.3', '1.2.4')
    assert connection.execute(text("SELECT root_device,root_inode,actor_id,pending FROM timelapse_removal_confirmations "
                                   "WHERE id=:id"), {'id':'c'*32}).one() == (1, 2, 5, '{}')


RELEASED119_MIGRATIONS = (
    'python:105-pctg', 'python:106-printer-availability', 'python:107-plug-energy-source',
    'python:108-system-alert-type', 'python:109-printer-pause-log', 'python:110-slot-reports',
    'python:111-traceability-fields', 'python:112-filament-corrections', 'python:113-plate-plans',
    'python:114-ams-evidence-v2', 'python:115-drop-folders', 'python:116-job-name-match',
    'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue',
)
RELEASED119_CHECKS = (
    '106_printer_availability', '109_printer_pause_log', '110_slot_reports', '111_traceability_fields',
    '112_filament_corrections', '113_plate_plans', '114_ams_evidence_v2', '115_drop_folders',
    '118_power_circuits', '119_printer_connection_issue',
)


RELEASED119_ARCHIVE_SOURCE = '''
import importlib,json,os,sys
import core
from sqlalchemy import text
from core.database_config import create_database_engine
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS

assert core.__file__.startswith(sys.argv[1]) and '/preserved' not in core.__file__,core.__file__
assert POST027_MIGRATIONS[-16][0] == 'python:104-timelapse-removal'
assert tuple(mid for mid,_ in POST027_MIGRATIONS[-15:]) == RELEASED119_MIGRATIONS
engine = create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE'])
bootstrap_database(engine)
with engine.begin() as c:
    c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker',:v)"), {'v':json.dumps('source119')})
    c.execute(text("INSERT INTO printers(id,name,connection_issue,connection_issue_at) "
                   "VALUES(990119,'Released 119','auth','2026-12-01 09:15:00')"))
    c.execute(text("INSERT INTO printer_availability(printer_id,enabled,runs_past_end,weekly,updated_at) "
                   "VALUES(990119,TRUE,TRUE,:weekly,CURRENT_TIMESTAMP)"),
              {'weekly':json.dumps({'mon':[['09:00','17:00']]})})
    c.execute(text("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,gap_before,process) "
                   "VALUES(990119,'paused',CURRENT_TIMESTAMP,1,'monitor109')"))
    c.execute(text("INSERT INTO filament_slots(printer_id,slot_number,reported_type,reported_color_hex,edited_at) "
                   "VALUES(990119,1,'PCTG','#103050',CURRENT_TIMESTAMP)"))
    c.execute(text("INSERT INTO traceability_field_definitions(owner_id,field_key,label,kind,required,position,retired) "
                   "VALUES(0,'batch','Batch number','text',1,2,0)"))
    c.execute(text("INSERT INTO filament_corrections(id,archive_id,print_job_id,print_birth_nonce,recorded_usage_id,"
                   "spool_id,grams_recorded,grams_corrected,balance_changed,note,corrected_at) "
                   "VALUES(:id,990112,990111,:nonce,12,25,22.5,20.25,TRUE,'Reweighed',CURRENT_TIMESTAMP)"),
              {'id':'a'*32, 'nonce':'b'*32})
    c.execute(text("INSERT INTO plate_plans(id,name,printer_id,printer_model,bed_x_mm,bed_y_mm,spacing_mm,margin_mm,"
                   "items_json,layout_json,revision,created_at,updated_at) "
                   "VALUES('plan113','Parts',990119,'X1C',256,256,5,3,'[]','[]',2,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    c.execute(text("INSERT INTO ams_read_generations(generation_id,printer_id,configuration_key,runtime_incarnation,"
                   "started_at,state,completed_at) VALUES(:gen,990119,:key,:runtime,'2026-12-01 09:00:00','ready',"
                   "'2026-12-01 09:02:00')"), {'gen':'1'*32, 'key':'2'*64, 'runtime':'3'*32})
    sequence = c.execute(text("INSERT INTO ams_report_packets(packet_id,generation_id,received_at,receipt_provenance) "
                              "VALUES(:pid,:gen,'2026-12-01 09:01:00','db-clock-estimate-v1') RETURNING packet_sequence"),
                         {'pid':'4'*32, 'gen':'1'*32}).scalar_one()
    c.execute(text("INSERT INTO ams_report_trays(packet_sequence,slot_number,unit_id,tray_id,material_state,material) "
                   "VALUES(:seq,1,0,0,'reported','PCTG')"), {'seq':sequence})
    c.execute(text("INSERT INTO users(id,username,password_hash,role) VALUES(990115,'released115','fixture','viewer')"))
    c.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes,arrival,printer_id,drop_folder,drop_hold) "
                   "VALUES(990115,'Slicer','unusable','fixture',:scopes,'queue',990119,'parts',FALSE)"),
              {'scopes':json.dumps(['submit:slicer'])})
    c.execute(text("INSERT INTO power_circuits(id,name,limit_watts,created_at,updated_at) "
                   "VALUES(990118,'Workshop',1800,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    c.execute(text("INSERT INTO power_circuit_printers(printer_id,circuit_id,print_watts) VALUES(990119,990118,350)"))
    for name in RELEASED119_CHECKS:
        importlib.import_module('core.schema.migrations.' + name).validate(c)
    print(json.dumps(sorted(row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations')))))
engine.dispose()
'''.replace('RELEASED119_MIGRATIONS', repr(RELEASED119_MIGRATIONS)).replace('RELEASED119_CHECKS', repr(RELEASED119_CHECKS))


def verify_released119_data(connection):
    from sqlalchemy import JSON, text

    assert connection.execute(text("SELECT connection_issue,connection_issue_at='2026-12-01 09:15:00' "
                                   "FROM printers WHERE id=990119")).one() == ('auth', True)
    assert connection.execute(text("SELECT enabled,runs_past_end,weekly FROM printer_availability "
                                   "WHERE printer_id=990119").columns(weekly=JSON)).one() == (
        True, True, {'mon':[['09:00','17:00']]})
    assert connection.execute(text("SELECT kind,gap_before,process FROM printer_pause_log "
                                   "WHERE printer_id=990119")).one() == ('paused', 1, 'monitor109')
    assert connection.execute(text("SELECT reported_type,reported_color_hex,edited_at IS NOT NULL FROM filament_slots "
                                   "WHERE printer_id=990119 AND slot_number=1")).one() == ('PCTG', '#103050', True)
    assert connection.execute(text("SELECT label,kind,required,position FROM traceability_field_definitions "
                                   "WHERE owner_id=0 AND field_key='batch'")).one() == ('Batch number', 'text', 1, 2)
    assert connection.execute(text("SELECT spool_id,grams_recorded,grams_corrected,balance_changed,note "
                                   "FROM filament_corrections WHERE archive_id=990112")).one() == (
        25, 22.5, 20.25, True, 'Reweighed')
    assert connection.execute(text("SELECT printer_id,printer_model,spacing_mm,revision FROM plate_plans "
                                   "WHERE id='plan113'")).one() == (990119, 'X1C', 5, 2)
    assert connection.execute(text("SELECT t.slot_number,t.material_state,t.material,t.mechanically_ready "
                                   "FROM ams_report_trays t JOIN ams_report_packets p USING(packet_sequence) "
                                   "JOIN ams_read_generations g USING(generation_id) WHERE g.printer_id=990119")).one() == (
        1, 'reported', 'PCTG', None)
    assert connection.execute(text("SELECT printer_id,drop_folder,drop_hold FROM api_tokens "
                                   "WHERE user_id=990115")).one() == (990119, 'parts', False)
    assert connection.execute(text("SELECT c.name,c.limit_watts,p.print_watts FROM power_circuits c "
                                   "JOIN power_circuit_printers p ON p.circuit_id=c.id "
                                   "WHERE p.printer_id=990119")).one() == ('Workshop', 1800, 350)


def restore_pre098_power_guard(c):
    """Recreate the empty predecessor for in-place upgrade tests."""
    from importlib import import_module
    from sqlalchemy import text
    migration = import_module('core.schema.migrations.096_power_unsent')
    schema = migration.schema
    assert not c.scalar(text('SELECT count(*) FROM power_target_operations'))
    c.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id='python:098-power-attested'"))
    pg = c.dialect.name == 'postgresql'
    c.exec_driver_sql('DROP TABLE power_operation_observations')
    c.exec_driver_sql('DROP TABLE power_target_operations')
    if pg:
        c.exec_driver_sql('DROP FUNCTION public.power_target_operation_guard()')
    schema.apply(c)
    migration.apply(c)
    migration.validate(c)


def historical_power_rows(c):
    """Load a historical fixture before installing and validating the live guards."""
    from importlib import import_module
    migration = import_module('core.schema.migrations.098_power_attested')
    if c.dialect.name == 'sqlite':
        c.exec_driver_sql('DROP TRIGGER ptop_update_guard')
        stamp = "strftime('%Y-%m-%dT%H:%M:%fZ',{},'-10 minutes')"
    else:
        c.exec_driver_sql('DROP TRIGGER power_target_operations_row_guard ON power_target_operations')
        stamp = "{} - interval '10 minutes'"
    assignments = ','.join(name+'='+stamp.format(name) for name in migration.schema.TIMES)
    c.exec_driver_sql('UPDATE power_target_operations SET ' + assignments)
    c.exec_driver_sql(migration.sqlite_triggers()['ptop_update_guard'] if c.dialect.name == 'sqlite'
                      else migration.schema.pg_triggers()['power_target_operations_row_guard'])
    migration.validate(c)


def restore_pre096_power_guard(c):
    restore_pre098_power_guard(c)
    from importlib import import_module
    from sqlalchemy import text
    migration = import_module('core.schema.migrations.096_power_unsent')
    c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
    if c.dialect.name == 'sqlite':
        c.exec_driver_sql('DROP TRIGGER ptop_update_guard')
        c.exec_driver_sql(migration.schema.sqlite_triggers()['ptop_update_guard'])
    else:
        c.exec_driver_sql('CREATE OR REPLACE FUNCTION public.power_target_operation_guard() RETURNS trigger '
                          'LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog, public AS $$'
                          + migration.schema.pg_functions()[migration.FUNCTION] + '$$')
    migration.legacy.validate(c)


def stage_power_operation(c, pid):
    from core.power_target_operations import PowerFacts, _stage_operation
    return _stage_operation(c, PowerFacts(pid, f'{pid:064x}', 'a' * 64, f'{pid:064x}', 'manual_on',
                                         request_nonce=f'{pid:032x}', actor_user_id=1,
                                         auth_kind='bearer_jwt', authority_key='b' * 64))


def stage_power_history(c):
    from core.power_target_operations import _stage_transition
    for pid in range(1, 7):
        owner = stage_power_operation(c, pid)
        if pid == 1:
            continue
        if pid == 2:
            _stage_transition(c, owner, 0, 'preparing', 'cleanup_uncertain', reason='authority_drift')
            continue
        _stage_transition(c, owner, 0, 'preparing', 'command_started')
        if pid == 3:
            continue
        if pid == 4:
            _stage_transition(c, owner, 1, 'command_started', 'cleanup_uncertain', reason='command_uncertain')
            continue
        _stage_transition(c, owner, 1, 'command_started', 'release_pending', outcome='on_observed')
        if pid == 6:
            _stage_transition(c, owner, 2, 'release_pending', 'complete')


# Run the unmodified isolated runner. Its first journal rename happens after
# CREATE commits and before the intent becomes a confirmed entry.
KILL_AT_JOURNAL_CONFIRMATION = """
import os, re, runpy, signal, sys
from pathlib import Path
receipt = int(sys.argv.pop(1))
sys.argv.pop(0)
def kill_at_confirmation(event, args):
    if event == 'os.rename' and isinstance(args[0], str) and args[0].endswith('.intent'):
        source, target = map(Path, args[:2])
        if (source == target.with_suffix('.intent') and
                target.parent.parent.name == '.odin-stage-journal' and
                re.fullmatch('odin_validate_[0-9a-f]{20}', target.name)):
            os.write(receipt, target.name.encode('ascii'))
            os.killpg(os.getpid(), signal.SIGKILL)
sys.addaudithook(kill_at_confirmation)
runpy.run_path(sys.argv[0], run_name='__main__')
"""


class SubstepTimings:
    """Time consecutive parts of a block without emitting post027-native facts."""

    def __enter__(self):
        self.rows = []
        self.active = None
        return self

    def start(self, block, step):
        self.finish()
        self.active = block, step, time.monotonic()

    def finish(self, failed=False):
        if self.active is None:
            return
        block, step, started = self.active
        self.active = None
        seconds = time.monotonic() - started
        self.rows.append((block, step, seconds))
        status = ' failed' if failed else ''
        print(f'restore-substep [{seconds:.3f}s] {block} {step}{status}', flush=True)

    def __exit__(self, exc_type, exc, traceback):
        self.finish(failed=exc_type is not None)
        if not self.rows:
            return
        totals = {}
        print('block | sub-step | seconds')
        for block, step, seconds in sorted(self.rows, key=lambda row: row[0]):
            print(f'{block} | {step} | {seconds:.3f}')
            totals[step] = totals.get(step, 0) + seconds
        for step, seconds in sorted(totals.items()):
            print(f'total | {step} | {seconds:.3f}')
        sys.stdout.flush()


def main(root, timings, unit=None):
    from contextlib import nullcontext
    from unittest.mock import patch
    from sqlalchemy.engine import make_url
    from ops.database_parity import restore_proof_units as jobs
    from ops.database_parity.restore_proof_support import PROOF_TIMEOUT

    folder = str(root)
    target_name = jobs.target_database(unit)
    credential = root / 'credential'; credential.write_text(secrets.token_urlsafe(48)); credential.chmod(0o600)
    maintenance_credential = root / 'maintenance'; maintenance_credential.write_text(secrets.token_urlsafe(48)); maintenance_credential.chmod(0o600)
    raw = os.environ['POST027_NATIVE_URL']
    maintenance = raw.replace('postgresql+psycopg://', 'postgresql://')
    server = maintenance.rsplit('/', 1)[0]
    target = server + '/' + target_name
    os.environ.update(DATABASE_URL=target, DATABASE_PASSWORD_FILE=str(credential), ODIN_DATA_DIR=folder, JWT_SECRET_KEY=secrets.token_urlsafe(48))
    from sqlalchemy import create_engine, inspect, text
    import core
    assert '/preserved029/' not in core.__file__
    from core.database_config import create_database_engine
    from core.schema import bootstrap_database
    from core.schema.bootstrap import POST027_MIGRATIONS
    from core.schema import preserved029
    from modules.system import postgres_backup_service as b
    from modules.system.backup_service import BackupValidationError
    from modules.system.postgres_canonical_executables import validate_executables
    from modules.system import restore_artifacts
    admin = create_engine(raw, isolation_level='AUTOCOMMIT', hide_parameters=True)
    post_ids = [migration_id for migration_id, _ in POST027_MIGRATIONS]
    from core.quiet_hours_deferral_schema import TABLE as DEFERRED, EXPECTED_COLUMNS
    from core.quiet_hours_deferral_schema import validate as validate_032
    from core.timelapse_capture_tenancy_schema import TABLE as TENANCY, validate as validate_033
    import importlib
    _m034 = importlib.import_module('core.schema.migrations.034_alert_outbox')
    OUTBOX, validate_034 = _m034.TABLE, _m034.validate
    validate_filament_enum = importlib.import_module('core.schema.migrations.105_pctg').validate

    def fresh(name):
        with admin.connect() as c:
            c.exec_driver_sql('DROP DATABASE IF EXISTS ' + name + ' WITH (FORCE)'); c.exec_driver_sql('CREATE DATABASE ' + name)
        return create_database_engine(server + '/' + name, role='restore', password_file=str(credential))

    def has_index(engine):
        # Migration 032's table, exactly shaped (name kept from the 030 proof's helper).
        with engine.connect() as c:
            validate_032(c)
            validate_033(c)
            validate_034(c)
            return {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t"), {'t': DEFERRED})} == EXPECTED_COLUMNS

    current_era = int(post_ids[-1].split(':')[1][:3])
    current_only = os.environ.get('POST027_CURRENT_ONLY') == '1'
    units = (('era27',) if current_only else jobs.ERAS) + jobs.RELEASES + (jobs.PREVIOUS,)
    if unit is None:
        # 1. Fresh PostgreSQL boot, twice.
        boot = fresh('post027_fresh')
        first = bootstrap_database(boot); second = bootstrap_database(boot)
        assert first['applied'][-2:] == post_ids[-1:] + ['orm-baseline:1'] and second['applied'] == []
        assert second['schema_fingerprint'] == first['schema_fingerprint'] and has_index(boot)
        with boot.connect() as c:validate_executables(c)
        boot.dispose()
        print('post027-native-fresh-boot-twice-032-applied-once-fingerprint-stable-pass', flush=True)

        # 2. Archives of each era from the preserved sources.
        archives = root / 'archives'; archives.mkdir()
        bundle, _ = preserved029.integrity.check_package()
        made = subprocess.run([sys.executable, str(Path(__file__).with_name('post027_archive_fixtures.py')), raw, server, str(credential), str(archives)],
                              env={**os.environ, 'PYTHONPATH': str(bundle), 'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True, timeout=1800)
        assert made.returncode == 0, made.stderr[-3000:]
        facts = {int(k): v for k, v in json.loads(made.stdout.strip().splitlines()[-1]).items()}
        assert not set(post_ids) & set(facts[27]['ledger']) and len(facts[27]['ledger']) == 52
        assert len(facts[25]['ledger']) == 50 and len(facts[26]['ledger']) == 51
        print('post027-native-preserved-sources-wrote-real-025-026-027-archives-pass', flush=True)

    else:
        assert unit in units
        facts = {int(k): v for k, v in json.loads(os.environ['POST027_FIXTURES']).items()}
        assert make_url(raw).username == jobs.owner(unit)
        # Preserved supervisors snapshot pre-existing names before launching a
        # child. The role boundary also prevents a foreign drop on collision.
        restore_artifacts.existing_databases = lambda *args, **kwargs: jobs.validation_databases(admin, unit)
        if unit != jobs.PREVIOUS:
            timings.start(unit, 'create target database')
            engine = fresh(target_name)
            timings.start(unit, 'target bootstrap')
            bootstrap_database(engine)
            with engine.begin() as c:c.execute(text("INSERT INTO system_config(key,value) VALUES('historical_marker','\"target\"')"))
            timings.finish()

    def marker():
        # system_config.value is a JSON column: the driver returns the decoded string.
        with engine.connect() as c:return c.execute(text("SELECT value FROM system_config WHERE key='historical_marker'")).scalar_one()

    args = {'password_file': str(credential), 'maintenance_password_file': str(maintenance_credential), 'base_dir': root}
    # A non-credential libpq parameter on the maintenance URL must not break historical restores.
    maintenance = maintenance + '?sslmode=disable'
    backups = b.postgres_paths(root).backups
    backups.mkdir(parents=True, exist_ok=True)

    def leftover():
        return len(jobs.validation_databases(admin, unit))

    def release_sessions(pool):
        # Closed sessions end asynchronously on the server, and an apply refuses any it still sees.
        pool.dispose()
        deadline = time.monotonic() + 30
        while True:
            with admin.connect() as c:
                active = c.execute(text('SELECT count(*) FROM pg_stat_activity WHERE datname=:name'), {'name': pool.url.database}).scalar_one()
            if not active:
                return
            assert time.monotonic() < deadline, 'Sessions still open on ' + pool.url.database
            time.sleep(.1)

    if unit in jobs.ERAS:
        if not current_only:
            era = int(unit[3:])
            block = f'era{era}'
            timings.start(block, 'validate')
            archive = Path(facts[era]['archive'])
            before = marker()
            metadata = b.validate_postgres_restore(archive, target, maintenance, **args)
            assert metadata['sha256'] == facts[era]['sha256'] and metadata['source_schema_version'] == era
            assert metadata['prepared_schema_version'] == int(post_ids[-1].split(':')[1][:3]) and metadata['prepared_sha256'] != facts[era]['sha256']
            assert marker() == before and b._sha256(archive) == facts[era]['sha256'] and leftover() == 0
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive, target, maintenance, **args)
            assert staged['candidate_sha256'] == facts[era]['sha256']
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=facts[era]['sha256'], **args)
            assert result['status'] == 'restored' and marker() == f'source{era}'
            timings.start(block, 'verify restored data')
            with engine.connect() as c:
                ids = {row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
                assert set(facts[era]['ledger']) <= ids and set(post_ids) <= ids
                assert c.execute(text('SELECT count(*) FROM filament_library WHERE id IN (80,81)')).scalar_one() == 2
                validate_executables(c)
            timings.start(block, 'check leftovers')
            assert has_index(engine) and leftover() == 0
            assert not list(b.postgres_paths(root).backups.glob('.odin-upgraded029-*'))
            timings.finish()
            print(f'post027-native-era{era}-archive-preserved029-stage-live-upgrade-validated-staged-applied-data-ledger-032-sslmode-query-pass', flush=True)
            if era != 27:
                engine.dispose()
                admin.dispose()
                return

            # 4. Refusals: a changed 027-era ledger and an extra table are refused, target untouched.
            before = marker()
            for path, expected in ((Path(facts[27]['tampered']), 'Migration history mismatch: python:027-power-target-operations'),
                                   (Path(facts[26]['tampered']), 'Unsupported PostgreSQL archive schema version or partial table inventory')):
                try:b.validate_postgres_restore(path, target, maintenance, **args)
                except BackupValidationError as error:
                    import re
                    assert re.search(expected, str(error)), str(error)
                else:raise AssertionError('Tampered historical archive admitted: ' + path.name)
                assert marker() == before and leftover() == 0
            print('post027-native-tampered-checksum-and-extra-table-refused-target-untouched-no-stage-left-pass', flush=True)

        else:
            # A scoped rerun after the historical phases have already passed.
            # Keep skipped phases explicit; do not print their pass markers.
            with engine.begin() as c:
                c.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(80,'Owned','Era fixture','PLA'),(81,'Owned','Second','PETG')"))
            print('post027-native-current-only-historical-phases-not-repeated',flush=True)

        # Released034 archive must pass its own frozen validation, then live035 upgrade.
        from core.schema import preserved034
        frozen034, _ = preserved034.check_package()
        old034 = fresh('post027_published034'); old034.dispose()
        env034 = {**os.environ, 'DATABASE_URL':server+'/post027_published034', 'PYTHONPATH':str(frozen034), 'PYTHONDONTWRITEBYTECODE':'1'}
        make034 = subprocess.run([sys.executable,'-c',
            "from core.database_config import create_database_engine; from core.schema import bootstrap_database; import os; "
            "e=create_database_engine(os.environ['DATABASE_URL'],role='restore',password_file=os.environ['DATABASE_PASSWORD_FILE']); bootstrap_database(e); e.dispose()"],
            cwd=root,env=env034,capture_output=True,text=True,timeout=300)
        assert make034.returncode==0, make034.stderr
        archive034=root/'published034.dump'
        b._run_pg_tool(['pg_dump','--format=custom','--schema','public','--no-owner','--no-privileges','--no-comments','--file',str(archive034),'--dbname',server+'/post027_published034'],maintenance,str(credential),root)
        facts034=b.validate_postgres_restore(archive034,target,maintenance,**args)
        assert facts034['source_schema_version']==34 and facts034['prepared_schema_version']==current_era
        assert leftover()==0
        print('post027-native-published034-frozen-stage-live-upgrade-validated-pass',flush=True)

    from core.schema import bootstrap
    from modules.system import pre026_restore_stage as stage

    identify = stage.identify_contract
    def identify_future(*a):
        registry = bootstrap.POST027_MIGRATIONS + (('python:999-future-synthetic', 'core.schema.migrations.999_future'),)
        with patch.object(bootstrap, 'POST027_MIGRATIONS', registry):
            return identify(*a)

    def dump_released(database, path):
        b._run_pg_tool(['pg_dump','--format=custom','--schema','public','--no-owner','--no-privileges','--no-comments','--file',str(path),'--dbname',server+'/'+database],maintenance,str(credential),root)

    if unit == 'released060':
        # Release 2.3.0 writes an independent archive, then exercises the frozen 060 stage.
        # Before a later migration ships, simulate a future registry only for identification;
        # all schema validation, import, bootstrap, staging and application use real sources.
        from core.schema import preserved060
        released060 = os.environ['POST027_RELEASED060_SOURCE']
        block = 'released060'
        timings.start(block, 'create source database')
        old060 = fresh('post027_released060'); old060.dispose()
        env060 = {**os.environ, 'DATABASE_URL':server+'/post027_released060', 'PYTHONPATH':released060, 'PYTHONDONTWRITEBYTECODE':'1'}
        timings.start(block, 'released-source bootstrap')
        made060 = subprocess.run([sys.executable,'-c',RELEASED060_ARCHIVE_SOURCE,released060],cwd=root,env=env060,capture_output=True,text=True,timeout=600)
        assert made060.returncode==0, made060.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger060 = json.loads(made060.stdout.strip().splitlines()[-1])
        assert set(ledger060)==set(preserved060.ledger_ids()) and 'python:060-print-files-stored-path-index' in ledger060
        archive060 = root/'released060.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump','--format=custom','--schema','public','--no-owner','--no-privileges','--no-comments','--file',str(archive060),'--dbname',server+'/post027_released060'],maintenance,str(credential),root)
        timings.start(block, 'hash archive')
        sha060 = b._sha256(archive060)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if set(ledger060) >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive060,target,str(credential),root) is stage.PRESERVED060
            before = marker()
            timings.start(block, 'validate')
            metadata060 = b.validate_postgres_restore(archive060,target,maintenance,**args)
            assert metadata060['sha256']==sha060 and metadata060['source_schema_version']==60
            assert metadata060['prepared_schema_version']==current_era and marker()==before
            timings.start(block, 'stage')
            staged060 = b.stage_postgres_restore(archive060,target,maintenance,**args)
            assert staged060['candidate_sha256']==sha060
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target,maintenance,acknowledgement=sha060,**args)
            assert result['status']=='restored' and marker()=='source60'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            ids = {row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
            assert ids==set(ledger060)|set(post_ids)
            validate_filament_enum(c)
            if current_era >= 60:
                importlib.import_module('core.schema.migrations.060_print_files_stored_path_index').validate(c)
            assert c.execute(text('SELECT printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note FROM filament_slots WHERE id=990600')).one()==(990600,2,'{"id":"released060"}',True,'Reserved material')
            assert c.execute(text('SELECT slot_id,decision,spool_id FROM tray_confirmations WHERE state_id=:state'),{'state':'7'*32}).one()==(990600,'same',990600)
            assert c.execute(text('SELECT ace_status FROM printers WHERE id=990600')).scalar_one()=='ready'
            assert c.execute(text('SELECT catalogue_type,catalogue_code,catalogue_colors FROM filament_library WHERE id=990600')).one()==('ASA Aero','owned-code',[])
            assert c.execute(text('SELECT filament_type::text FROM filament_slots WHERE id=990600')).scalar_one()=='ASA_AERO'
            assert c.execute(text('SELECT id,stored_path FROM print_files ORDER BY id')).all()==[(990600,'/owned/shared'),(990601,'/owned/shared')]
            importlib.import_module('core.schema.migrations.058_filament_catalogue').validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again060 = bootstrap_database(engine)
        assert again060['applied']==[]
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint']==again060['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive060)==sha060 and leftover()==0 and has_index(engine)
        assert not list(backups.glob('.odin-preserved060-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved060-*'))
        timings.finish()
        print('post027-native-released060-independent-archive-frozen-stage-validated-staged-applied-catalogue-materials-files-preserved-no-leftovers-pass',flush=True)

    if unit == 'released062':
        # Build the 2.4.0 archive independently of the bundle that must read it.
        from core.schema import preserved062
        released062 = os.environ['POST027_RELEASED062_SOURCE']
        block = 'released062'
        timings.start(block, 'create source database')
        fresh('post027_released062').dispose()
        db062 = server + '/post027_released062'
        env062 = {**os.environ, 'DATABASE_URL': db062, 'PYTHONPATH': released062, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made062 = subprocess.run([sys.executable, '-c', RELEASED062_ARCHIVE_SOURCE, released062],
                                 cwd=root, env=env062, capture_output=True, text=True, timeout=600)
        assert made062.returncode == 0, made062.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger062 = set(json.loads(made062.stdout.strip().splitlines()[-1]))
        assert ledger062 == preserved062.ledger_ids()
        archive062 = root / 'released062.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive062), '--dbname', db062], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha062 = b._sha256(archive062)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger062 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive062, target, str(credential), root) is stage.PRESERVED062
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive062, target, maintenance, **args)
            assert metadata['sha256'] == sha062 and metadata['source_schema_version'] == 62
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive062, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha062
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha062, **args)
            assert result['status'] == 'restored' and marker() == 'source62'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger062 | set(post_ids)
            assert c.execute(text('SELECT print_birth_nonce,kind,claim,source,spool_id,grams FROM print_filament_evidence WHERE print_job_id=481')).one() == ('a'*32,'usage',1,'backfill',51,12.75)
            assert c.execute(text('SELECT ams_unit,humidity,humidity_percent FROM ams_telemetry WHERE printer_id=990620 ORDER BY ams_unit')).all() == [(0,2,37.75),(1,3,None)]
            for name in ('061_print_filament_evidence','062_ams_humidity_percent'):
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again062 = bootstrap_database(engine)
        assert again062['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again062['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive062) == sha062 and leftover() == 0
        assert not list(backups.glob('.odin-preserved062-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved062-*'))
        timings.finish()
        print('post027-native-released062-independent-archive-frozen-stage-validated-staged-applied-filament-evidence-and-humidity-preserved-no-leftovers-pass', flush=True)

    if unit == 'released065':
        # Build the 2.7.0 archive independently of the bundle that must read it.
        from core.schema import preserved065
        released065 = os.environ['POST027_RELEASED065_SOURCE']
        block = 'released065'
        timings.start(block, 'create source database')
        fresh('post027_released065').dispose()
        db065 = server + '/post027_released065'
        env065 = {**os.environ, 'DATABASE_URL': db065, 'PYTHONPATH': released065, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made065 = subprocess.run([sys.executable, '-c', RELEASED065_ARCHIVE_SOURCE, released065],
                                 cwd=root, env=env065, capture_output=True, text=True, timeout=600)
        assert made065.returncode == 0, made065.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger065 = set(json.loads(made065.stdout.strip().splitlines()[-1]))
        assert ledger065 == preserved065.ledger_ids()
        archive065 = root / 'released065.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive065), '--dbname', db065], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha065 = b._sha256(archive065)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger065 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive065, target, str(credential), root) is stage.PRESERVED065
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive065, target, maintenance, **args)
            assert metadata['sha256'] == sha065 and metadata['source_schema_version'] == 65
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive065, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha065
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha065, **args)
            assert result['status'] == 'restored' and marker() == 'source65'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger065 | set(post_ids)
            verify_released065_data(c)
            for name in ('063_mfa_recovery_codes', '064_mfa_code_attempts', '065_mfa_last_totp_step'):
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again065 = bootstrap_database(engine)
        assert again065['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again065['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive065) == sha065 and leftover() == 0
        assert not list(backups.glob('.odin-preserved065-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved065-*'))
        timings.finish()
        print('post027-native-released065-independent-archive-frozen-stage-validated-staged-applied-mfa-data-preserved-no-leftovers-pass', flush=True)

    if unit == 'released066':
        # Build the 2.9.0 archive independently of the bundle that must read it.
        from core.schema import preserved066
        released066 = os.environ['POST027_RELEASED066_SOURCE']
        block = 'released066'
        timings.start(block, 'create source database')
        fresh('post027_released066').dispose()
        db066 = server + '/post027_released066'
        env066 = {**os.environ, 'DATABASE_URL': db066, 'PYTHONPATH': released066, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made066 = subprocess.run([sys.executable, '-c', RELEASED066_ARCHIVE_SOURCE, released066],
                                 cwd=root, env=env066, capture_output=True, text=True, timeout=600)
        assert made066.returncode == 0, made066.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger066 = set(json.loads(made066.stdout.strip().splitlines()[-1]))
        assert ledger066 == preserved066.ledger_ids()
        archive066 = root / 'released066.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive066), '--dbname', db066], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha066 = b._sha256(archive066)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger066 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive066, target, str(credential), root) is stage.PRESERVED066
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive066, target, maintenance, **args)
            assert metadata['sha256'] == sha066 and metadata['source_schema_version'] == 66
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive066, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha066
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha066, **args)
            assert result['status'] == 'restored' and marker() == 'source66'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger066 | set(post_ids)
            verify_released066_data(c)
            assert c.execute(text("SELECT count(*) FROM alert_send_claims")).scalar_one() == 0
            importlib.import_module('core.schema.migrations.066_maintenance_task_targets').validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again066 = bootstrap_database(engine)
        assert again066['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again066['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive066) == sha066 and leftover() == 0
        assert not list(backups.glob('.odin-preserved066-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved066-*'))
        timings.finish()
        print('post027-native-released066-independent-archive-frozen-stage-validated-staged-applied-maintenance-targets-preserved-no-leftovers-pass', flush=True)

    if unit == 'released086':
        # Build the 2.10.0 archive independently of the bundle that must read it.
        from core.schema import preserved086
        released086 = os.environ['POST027_RELEASED086_SOURCE']
        block = 'released086'
        timings.start(block, 'create source database')
        fresh('post027_released086').dispose()
        db086 = server + '/post027_released086'
        env086 = {**os.environ, 'DATABASE_URL': db086, 'PYTHONPATH': released086, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made086 = subprocess.run([sys.executable, '-c', RELEASED086_ARCHIVE_SOURCE, released086],
                                 cwd=root, env=env086, capture_output=True, text=True, timeout=600)
        assert made086.returncode == 0, made086.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger086 = set(json.loads(made086.stdout.strip().splitlines()[-1]))
        assert ledger086 == preserved086.ledger_ids()
        archive086 = root / 'released086.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive086), '--dbname', db086], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha086 = b._sha256(archive086)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger086 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive086, target, str(credential), root) is stage.PRESERVED086
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive086, target, maintenance, **args)
            assert metadata['sha256'] == sha086 and metadata['source_schema_version'] == 86
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive086, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha086
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha086, **args)
            assert result['status'] == 'restored' and marker() == 'source86'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger086 | set(post_ids)
            verify_released086_data(c)
            for name in ('078_job_not_before_printer_bed_clear', '085_printer_reservations', '086_plate_clear_gate'):
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again086 = bootstrap_database(engine)
        assert again086['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again086['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive086) == sha086 and leftover() == 0
        assert not list(backups.glob('.odin-preserved086-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved086-*'))
        timings.finish()
        print('post027-native-released086-independent-archive-frozen-stage-validated-staged-applied-plate-clear-and-reservations-preserved-no-leftovers-pass', flush=True)

    if unit == 'released090':
        # Build the 2.11.0 archive independently of the bundle that must read it.
        from core.schema import preserved090
        released090 = os.environ['POST027_RELEASED090_SOURCE']
        block = 'released090'
        timings.start(block, 'create source database')
        fresh('post027_released090').dispose()
        db090 = server + '/post027_released090'
        env090 = {**os.environ, 'DATABASE_URL': db090, 'PYTHONPATH': released090, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made090 = subprocess.run([sys.executable, '-c', RELEASED090_ARCHIVE_SOURCE, released090],
                                 cwd=root, env=env090, capture_output=True, text=True, timeout=600)
        assert made090.returncode == 0, made090.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger090 = set(json.loads(made090.stdout.strip().splitlines()[-1]))
        assert ledger090 == preserved090.ledger_ids()
        archive090 = root / 'released090.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive090), '--dbname', db090], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha090 = b._sha256(archive090)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger090 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive090, target, str(credential), root) is stage.PRESERVED090
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive090, target, maintenance, **args)
            assert metadata['sha256'] == sha090 and metadata['source_schema_version'] == 90
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive090, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha090
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha090, **args)
            assert result['status'] == 'restored' and marker() == 'source90'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger090 | set(post_ids)
            verify_released090_data(c)
            for name in RELEASED090_CHECKS:
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again090 = bootstrap_database(engine)
        assert again090['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again090['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive090) == sha090 and leftover() == 0
        assert not list(backups.glob('.odin-preserved090-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved090-*'))
        timings.finish()
        print('post027-native-released090-independent-archive-frozen-stage-validated-staged-applied-handoffs-attempt-evidence-and-spoolman-preserved-no-leftovers-pass', flush=True)

    if unit == 'released104':
        # Build the 2.13.0 archive independently of the bundle that must read it.
        from core.schema import preserved104
        released104 = os.environ['POST027_RELEASED104_SOURCE']
        block = 'released104'
        timings.start(block, 'create source database')
        fresh('post027_released104').dispose()
        db104 = server + '/post027_released104'
        env104 = {**os.environ, 'DATABASE_URL': db104, 'PYTHONPATH': released104, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made104 = subprocess.run([sys.executable, '-c', RELEASED104_ARCHIVE_SOURCE, released104],
                                 cwd=root, env=env104, capture_output=True, text=True, timeout=600)
        assert made104.returncode == 0, made104.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger104 = set(json.loads(made104.stdout.strip().splitlines()[-1]))
        assert ledger104 == preserved104.ledger_ids()
        archive104 = root / 'released104.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive104), '--dbname', db104], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha104 = b._sha256(archive104)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger104 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive104, target, str(credential), root) is stage.PRESERVED104
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive104, target, maintenance, **args)
            assert metadata['sha256'] == sha104 and metadata['source_schema_version'] == 104
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive104, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha104
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha104, **args)
            assert result['status'] == 'restored' and marker() == 'source104'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger104 | set(post_ids)
            verify_released104_data(c)
            for name in RELEASED104_CHECKS:
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again104 = bootstrap_database(engine)
        assert again104['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again104['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive104) == sha104 and leftover() == 0
        assert not list(backups.glob('.odin-preserved104-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved104-*'))
        timings.finish()
        print('post027-native-released104-independent-archive-frozen-stage-validated-staged-applied-energy-orders-timelapse-library-drying-and-firmware-preserved-no-leftovers-pass', flush=True)

    if unit == 'released119':
        # Build the 2.14.0 archive independently of the bundle that must read it.
        from core.schema import preserved119
        released119 = os.environ['POST027_RELEASED119_SOURCE']
        block = 'released119'
        timings.start(block, 'create source database')
        fresh('post027_released119').dispose()
        db119 = server + '/post027_released119'
        env119 = {**os.environ, 'DATABASE_URL': db119, 'PYTHONPATH': released119, 'PYTHONDONTWRITEBYTECODE': '1'}
        timings.start(block, 'released-source bootstrap')
        made119 = subprocess.run([sys.executable, '-c', RELEASED119_ARCHIVE_SOURCE, released119],
                                 cwd=root, env=env119, capture_output=True, text=True, timeout=600)
        assert made119.returncode == 0, made119.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger119 = set(json.loads(made119.stdout.strip().splitlines()[-1]))
        assert ledger119 == preserved119.ledger_ids()
        archive119 = root / 'released119.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump', '--format=custom', '--schema', 'public', '--no-owner', '--no-privileges',
                        '--no-comments', '--file', str(archive119), '--dbname', db119], maintenance, str(credential), root)
        timings.start(block, 'hash archive')
        sha119 = b._sha256(archive119)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if ledger119 >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive119, target, str(credential), root) is stage.PRESERVED119
            before = marker()
            timings.start(block, 'validate')
            metadata = b.validate_postgres_restore(archive119, target, maintenance, **args)
            assert metadata['sha256'] == sha119 and metadata['source_schema_version'] == 119
            assert metadata['prepared_schema_version'] == current_era and marker() == before
            timings.start(block, 'stage')
            staged = b.stage_postgres_restore(archive119, target, maintenance, **args)
            assert staged['candidate_sha256'] == sha119
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=sha119, **args)
            assert result['status'] == 'restored' and marker() == 'source119'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            assert set(c.execute(text('SELECT migration_id FROM odin_schema_migrations')).scalars()) == ledger119 | set(post_ids)
            verify_released119_data(c)
            for name in RELEASED119_CHECKS:
                importlib.import_module('core.schema.migrations.'+name).validate(c)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again119 = bootstrap_database(engine)
        assert again119['applied'] == []
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint'] == again119['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive119) == sha119 and leftover() == 0
        assert not list(backups.glob('.odin-preserved119-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved119-*'))
        timings.finish()
        print('post027-native-released119-independent-archive-frozen-stage-validated-staged-applied-availability-pauses-slots-traceability-corrections-plans-ams-drop-folders-circuits-and-connection-issue-preserved-no-leftovers-pass', flush=True)

    if unit == 'released057':
        # Release 2.2.0 writes an independent archive, then exercises the frozen 057 stage.
        # Before a later migration ships, simulate a future registry only for identification;
        # all schema validation, import, bootstrap, staging and application use real sources.
        from core.schema import preserved057
        released057 = os.environ['POST027_RELEASED057_SOURCE']
        block = 'released057'
        timings.start(block, 'create source database')
        old057 = fresh('post027_released057'); old057.dispose()
        env057 = {**os.environ, 'DATABASE_URL':server+'/post027_released057', 'PYTHONPATH':released057, 'PYTHONDONTWRITEBYTECODE':'1'}
        timings.start(block, 'released-source bootstrap')
        made057 = subprocess.run([sys.executable,'-c',RELEASED057_ARCHIVE_SOURCE,released057],cwd=root,env=env057,capture_output=True,text=True,timeout=600)
        assert made057.returncode==0, made057.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger057 = json.loads(made057.stdout.strip().splitlines()[-1])
        assert set(ledger057)==set(preserved057.ledger_ids()) and 'python:057-slot-feed-policy' in ledger057
        archive057 = root/'released057.dump'
        timings.start(block, 'pg_dump')
        b._run_pg_tool(['pg_dump','--format=custom','--schema','public','--no-owner','--no-privileges','--no-comments','--file',str(archive057),'--dbname',server+'/post027_released057'],maintenance,str(credential),root)
        timings.start(block, 'hash archive')
        sha057 = b._sha256(archive057)
        timings.start(block, 'identify archive')
        routing = patch.object(stage, 'identify_contract', identify_future) if set(ledger057) >= set(post_ids) else nullcontext()
        with routing:
            assert stage.identify_contract(archive057,target,str(credential),root) is stage.PRESERVED057
            before = marker()
            timings.start(block, 'validate')
            metadata057 = b.validate_postgres_restore(archive057,target,maintenance,**args)
            assert metadata057['sha256']==sha057 and metadata057['source_schema_version']==57
            assert metadata057['prepared_schema_version']==current_era and marker()==before
            timings.start(block, 'stage')
            staged057 = b.stage_postgres_restore(archive057,target,maintenance,**args)
            assert staged057['candidate_sha256']==sha057
            timings.start(block, 'release sessions')
            release_sessions(engine)
            timings.start(block, 'apply')
            result = b.apply_pending_postgres_restore(target,maintenance,acknowledgement=sha057,**args)
            assert result['status']=='restored' and marker()=='source57'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            ids = {row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
            assert ids==set(ledger057)|set(post_ids)
            validate_filament_enum(c)
            if current_era >= 60:
                importlib.import_module('core.schema.migrations.060_print_files_stored_path_index').validate(c)
            assert c.execute(text('SELECT printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note FROM filament_slots WHERE id=990570')).one()==(990570,2,'{"id":"released057"}',True,'Reserved material')
            assert c.execute(text('SELECT slot_id,decision,spool_id FROM tray_confirmations WHERE state_id=:state'),{'state':'7'*32}).one()==(990570,'same',990570)
            assert c.execute(text('SELECT ace_status FROM printers WHERE id=990570')).scalar_one()=='ready'
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again057 = bootstrap_database(engine)
        assert again057['applied']==[]
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint']==again057['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive057)==sha057 and leftover()==0 and has_index(engine)
        assert not list(backups.glob('.odin-preserved057-*')) and not list(backups.glob('.odin-upgraded029-*'))
        assert not list(restore_artifacts.journal_dir(backups).glob('.odin-preserved057-*'))
        timings.finish()
        print('post027-native-released057-independent-archive-frozen-stage-validated-staged-applied-feed-policy-relationships-preserved-no-leftovers-pass',flush=True)

    if unit == 'released056':
        # Released 056: the decisive proof that preserved056 runs. The archive is written by
        # the released commit's own sources, independent of the bundle being proved.
        from core.schema import preserved056
        released056 = os.environ['POST027_RELEASED056_SOURCE']
        block = 'released056'
        timings.start(block, 'create source database')
        old056 = fresh('post027_released056'); old056.dispose()
        env056 = {**os.environ, 'DATABASE_URL':server+'/post027_released056', 'PYTHONPATH':released056, 'PYTHONDONTWRITEBYTECODE':'1'}
        timings.start(block, 'released-source bootstrap')
        made056 = subprocess.run([sys.executable,'-c',RELEASED056_ARCHIVE_SOURCE,released056],cwd=root,env=env056,capture_output=True,text=True,timeout=600)
        assert made056.returncode==0, made056.stderr[-4000:]
        timings.start(block, 'verify source ledger')
        ledger056 = json.loads(made056.stdout.strip().splitlines()[-1])
        assert set(ledger056)==set(preserved056.ledger_ids()) and 'python:057-slot-feed-policy' not in ledger056
        timings.finish()

        archive056 = root/'released056.dump'
        timings.start(block, 'pg_dump')
        dump_released('post027_released056', archive056)
        timings.start(block, 'hash archive')
        sha056 = b._sha256(archive056)
        timings.finish()
        print('post027-native-released056-archive-written-by-independent-source-pass',flush=True)

        def owned_files():
            return (list(backups.glob('.odin-preserved056-*')) + list(backups.glob('.odin-upgraded029-*'))
                    + list(restore_artifacts.journal_dir(backups).glob('.odin-preserved056-*')))

        timings.start(block, 'validate')
        before = marker()
        metadata056 = b.validate_postgres_restore(archive056,target,maintenance,**args)
        assert metadata056['sha256']==sha056 and metadata056['source_schema_version']==56
        assert metadata056['prepared_schema_version']==current_era and metadata056['prepared_sha256']!=sha056
        assert marker()==before and b._sha256(archive056)==sha056 and leftover()==0 and not owned_files()
        timings.finish()
        print('post027-native-released056-validated-source-era-56-prepared-current-era-target-untouched-pass',flush=True)
        timings.start(block, 'stage')
        staged056 = b.stage_postgres_restore(archive056,target,maintenance,**args)
        assert staged056['candidate_sha256']==sha056
        timings.start(block, 'release sessions')
        release_sessions(engine)
        timings.start(block, 'apply')
        result = b.apply_pending_postgres_restore(target,maintenance,acknowledgement=sha056,**args)
        assert result['status']=='restored' and marker()=='source56'
        timings.start(block, 'verify restored data')
        with engine.connect() as c:
            ids = {row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
            assert ids==set(ledger056)|set(post_ids)  # 057 and every later migration
            validate_filament_enum(c)
            if current_era >= 60:
                importlib.import_module('core.schema.migrations.060_print_files_stored_path_index').validate(c)
            assert c.execute(text('SELECT printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note FROM filament_slots WHERE id=990560')).one()==(990560,2,'{"id":"released056"}',False,None)
            assert c.execute(text('SELECT slot_id,decision,spool_id FROM tray_confirmations WHERE state_id=:state'),{'state':'7'*32}).one()==(990560,'same',990560)
            assert c.execute(text('SELECT ace_status FROM printers WHERE id=990560')).scalar_one() is None
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        again056 = bootstrap_database(engine)
        assert again056['applied']==[]
        timings.start(block, 'repeat bootstrap 2')
        assert bootstrap_database(engine)['schema_fingerprint']==again056['schema_fingerprint']
        timings.start(block, 'check leftovers')
        assert b._sha256(archive056)==sha056 and leftover()==0 and not owned_files() and has_index(engine)
        timings.finish()
        print('post027-native-released056-staged-applied-rows-relationships-057-defaults-repeat-bootstrap-no-owned-leftovers-pass',flush=True)

        # Refusals: each keeps the target untouched and is judged, never an environment failure.
        for label, tamper, expected in (
                ('checksum', "UPDATE odin_schema_migrations SET checksum=repeat('0',64) WHERE migration_id='python:056-dispatch-recovery-global'", 'Migration history mismatch: python:056-dispatch-recovery-global'),
                ('partial-ledger', "DELETE FROM odin_schema_migrations WHERE migration_id='python:040-job-foundation'", 'intermediate post-027 build'),
                ('extra-table', 'CREATE TABLE public.unqualified_extra(id integer)', ''),
                ('missing-column', 'ALTER TABLE tray_confirmations DROP COLUMN previous_spool_id', ''),
                ('future-column', 'ALTER TABLE filament_slots ADD COLUMN do_not_feed boolean', '')):
            refusal = f'released056-{label}'
            timings.start(refusal, 'prepare tampered database')
            with admin.connect() as c:
                c.exec_driver_sql('DROP DATABASE IF EXISTS post027_tamper056 WITH (FORCE)')
                c.exec_driver_sql('CREATE DATABASE post027_tamper056 TEMPLATE post027_released056')
            tampered = create_database_engine(server+'/post027_tamper056',role='restore',password_file=str(credential))
            with tampered.begin() as c:c.exec_driver_sql(tamper)
            tampered.dispose()
            path = root/('released056-'+label+'.dump')
            timings.start(refusal, 'pg_dump')
            dump_released('post027_tamper056',path)
            timings.start(refusal, 'verify refusal')
            before = marker()
            try:b.validate_postgres_restore(path,target,maintenance,**args)
            except BackupValidationError as error:
                assert not isinstance(error,b.RestoreEnvironmentError),(label,str(error))
                assert expected in str(error),(label,str(error))
            else:raise AssertionError('Tampered released056 archive admitted: '+label)
            assert marker()==before and leftover()==0 and not owned_files(),label
            path.unlink()
        timings.start(block, 'drop tampered database')
        with admin.connect() as c:c.exec_driver_sql('DROP DATABASE IF EXISTS post027_tamper056 WITH (FORCE)')
        timings.finish()
        print('post027-native-released056-checksum-ledger-and-schema-refusals-target-untouched-pass',flush=True)

    if unit == jobs.PREVIOUS:
        # The recorded previous release produced this native backup with its own
        # installed service. Restore it with candidate code, then compare the ledger
        # with the live registry; the expected destination era is never a constant.
        block = 'previous-release'
        timings.start(block, 'create target database')
        baseline_target = server + '/post027_baseline_target'
        baseline_engine = fresh('post027_baseline_target')
        timings.start(block, 'target bootstrap')
        bootstrap_database(baseline_engine)
        timings.start(block, 'hash archive')
        baseline_archive = Path('/source/baseline.dump')
        baseline_sha = b._sha256(baseline_archive)
        timings.start(block, 'validate')
        baseline_metadata = b.validate_postgres_restore(baseline_archive, baseline_target, maintenance, **args)
        baseline_era = int(os.environ['POST027_BASELINE_ERA'])
        if baseline_era == current_era:
            assert baseline_metadata['restore_validated']
        else:
            assert baseline_metadata['source_schema_version'] == baseline_era
            assert baseline_metadata['prepared_schema_version'] == current_era
        timings.start(block, 'stage')
        b.stage_postgres_restore(baseline_archive, baseline_target, maintenance, **args)
        timings.start(block, 'release sessions')
        release_sessions(baseline_engine)
        timings.start(block, 'apply')
        restored = b.apply_pending_postgres_restore(baseline_target, maintenance, acknowledgement=baseline_sha, **args)
        assert restored['status'] == 'restored'
        timings.start(block, 'verify restored data')
        with baseline_engine.connect() as c:
            assert c.execute(text("SELECT value FROM system_config WHERE key='historical_marker'")).scalar_one() == 'previous-release'
            restored_ids = {row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
            assert {migration_id for migration_id in restored_ids if migration_id.startswith('python:') and migration_id not in set(facts[27]['ledger'])} == set(post_ids)
            validate_executables(c)
        timings.start(block, 'repeat bootstrap 1')
        assert bootstrap_database(baseline_engine)['applied'] == []
        timings.start(block, 'check leftovers')
        assert leftover() == 0
        assert b._sha256(baseline_archive) == baseline_sha
        baseline_engine.dispose()
        timings.finish()
        print('post027-native-previous-release-backup-restored-current-registry-data-pass', flush=True)

    if unit is not None:
        assert leftover() == 0, unit
        # Each unit has its own backups folder, so each must show that its validators removed their working copies.
        kept = sorted(path.name for pattern in ('.odin-upgraded029-*', '.odin-preserved*-*') for path in backups.glob(pattern))
        assert not kept, f'{unit} left {kept}'
        admin.dispose()
        return

    # Each unit owns its databases on the disposable trust-authenticated server.
    # A CREATEDB role cannot drop another owner's database, even on a stale sweep.
    with admin.connect() as c:
        limit = int(c.exec_driver_sql('SHOW max_connections').scalar_one())
        for name in units:
            c.exec_driver_sql('CREATE ROLE ' + jobs.owner(name) + ' LOGIN CREATEDB')

    def environment(name, folder):
        url = make_url(raw).set(username=jobs.owner(name))
        return dict(jobs.unit_environment(folder, str(url)), POST027_FIXTURES=json.dumps(facts))

    peak = 0

    def sample():
        nonlocal peak
        with admin.connect() as c:
            peak = max(peak, c.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend'")))

    def finished(name):
        # Free space on the small PostgreSQL tmpfs before reusing this slot.
        with admin.connect() as c:
            owned = c.execute(text("SELECT datname FROM pg_database WHERE datdba = "
                                   "(SELECT oid FROM pg_roles WHERE rolname=:owner)"),
                              {'owner': jobs.owner(name)}).scalars().all()
            for database in owned:
                if database.startswith('post027_') and database != 'post027_target':
                    c.exec_driver_sql('DROP DATABASE ' + c.dialect.identifier_preparer.quote(database) + ' WITH (FORCE)')

    # Account for image pulls, baseline preparation and boot time already spent
    # under the host's alarm. Leave time to reap children and flush their logs.
    deadline = float(os.environ.get('POST027_DEADLINE', time.time() + PROOF_TIMEOUT))
    command = [sys.executable, '-u', str(Path(__file__).resolve()), '--unit']
    with jobs.run_units(root, units, command, environment, timeout=deadline - time.time() - 10,
                        sample=sample, finished=finished):
        print(f'PostgreSQL client connections sampled peak {peak} of {limit}', flush=True)
        assert leftover() == 0
        from core.schema import preserved056
        archive056 = root / 'released056' / 'released056.dump'
        # The restore marker in this target was signed by the 056 worker.
        os.environ['ODIN_AUDIT_KEY_DIR'] = str(root / 'released056' / 'audit')
        engine = create_database_engine(target, role='restore', password_file=str(credential))
        assert marker() == 'source56'
        from core.audit_integrity import verify
        from core.audit_receipts import seal
        from core.audit_heads import advance_head
        from ops.database_parity.audit_integrity_native import exercise
        exercise(engine)
        # 5. Current-schema backup -> restore round trip keeps data, including a 032 row.
        power_query = text('SELECT * FROM power_target_operations ORDER BY printer_id')
        with engine.begin() as c:
            stage_power_history(c)
            historical_power_rows(c)
            c.execute(text("""INSERT INTO power_operation_observations
                (operation_nonce,host_boot_id,first_seen_boottime_ns)
                SELECT operation_nonce,:boot,1234567890123 FROM power_target_operations
                WHERE printer_id IN (3,4)"""), dict(boot='a'*32))
            c.execute(text("""UPDATE power_target_operations SET state='complete',revision=revision+1,
                outcome='operator_attested',attested_by=3,attested_by_name='admin',
                attested_at=now(),changed_at=now(),completed_at=now(),release_pending_at=now()
                WHERE printer_id=3"""))
            assert c.scalar(text('SELECT count(*) FROM power_operation_observations')) == 1
            originals = c.execute(power_query).all()
            c.execute(text("INSERT INTO store_order_lines(owner,channel,external_order_id,external_line_id,"
                           "order_name,ordered_at,fulfilment_status,quantity,state) "
                           "VALUES(1,'shopify','order097','line097','#97',CURRENT_TIMESTAMP,'UNFULFILLED',2,'waiting')"))
            c.execute(text("INSERT INTO store_sync_state(owner,channel,failures) VALUES(1,'shopify',3)"))
            # This round trip owns its parent rows; the released archives applied above do not contain them.
            c.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'Roundtrip org',TRUE) ON CONFLICT(id) DO NOTHING"))
            c.execute(text("INSERT INTO users(id,username,password_hash,role,group_id,is_active) VALUES(3,'roundtrip-user','fixture','viewer',1,TRUE) ON CONFLICT(id) DO NOTHING"))
            c.execute(text("UPDATE system_config SET value='\"current-backup\"' WHERE key='historical_marker'"))
            c.execute(text("INSERT INTO maintenance_tasks(id,name,applies_to,applies_to_values) "
                           "VALUES(990066,'Service rails','printers','[5]')"))
            c.execute(text("INSERT INTO alert_send_claims(user_id,channel,alert_key,claimed_at) "
                           "VALUES(3,'email',:key,CURRENT_TIMESTAMP)"), {"key": "a" * 64})
            c.execute(text("UPDATE users SET mfa_last_totp_step=990065 WHERE id=3"))
            c.execute(text("INSERT INTO mfa_code_attempts(user_id,failure_times) VALUES(3,'[100,101]')"))
            c.execute(text("INSERT INTO mfa_recovery_codes(id,user_id,code_salt,code_hash,created_at,used_at) "
                           "VALUES(990063,3,:salt,:digest,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"),
                      {"salt": "0" * 32, "digest": "0" * 64})
            c.execute(text("INSERT INTO ams_telemetry(id,printer_id,ams_unit,humidity,humidity_percent,"
                           "dry_status,dry_minutes_left,dry_target_temp,dry_filament) VALUES(990062,5,0,2,38,'drying',200,65,'PETG')"))
            c.execute(text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,slot,payload) "
                           "VALUES(990089,:nonce,'tray',3,'{}')"), {"nonce": "c" * 32})
            c.execute(text("INSERT INTO print_filament_evidence(print_job_id,print_birth_nonce,kind,claim,source,spool_id,grams,used_at) VALUES(990061,'','usage',1,'backfill',990061,40,'2026-11-17 12:00:00')"))
            c.execute(text("INSERT INTO dispatch_recovery_global_history(audit_id,actor_id,actor_identity,printer_id,job_id,attempt_handle,snapshot_handle,decision,reason_category,facts) VALUES(990001,3,'roundtrip056',5,226,:attempt,:snapshot,'release','verified_terminal_reconciled',:facts)"),
                      {'attempt':'dr1.'+'a'*64, 'snapshot':'ds1.'+'b'*64, 'facts':'{"owner_org_id":null}'})
            c.execute(text("INSERT INTO " + DEFERRED + "(id,user_id,org_id,scope_key,channel,alert_type,severity,title,state) "
                           "VALUES('roundtrip032',3,1,'org:1','email','print_failed','critical','kept','pending')"))
            # Migration 033: a capture-tenancy row (with its ownership anchor) survives too.
            c.execute(text("INSERT INTO timelapse_ownership_anchors(operation_id,timelapse_id,printer_id,filename,owner_state,"
                           "ownership_source,capture_printer_shared) VALUES('roundtrip033',1,1,'roundtrip.mp4','unresolved','capture_unresolved',FALSE)"))
            c.execute(text("INSERT INTO " + TENANCY + "(operation_id,captured_single_tenant) VALUES('roundtrip033',TRUE)"))
            c.execute(text("INSERT INTO print_files(id,filename) VALUES(990100,'tool.gcode')"))
            c.execute(text("INSERT INTO library_folders(id,name,relpath,org_id,excludes) "
                           "VALUES(990100,'Tools','parts',1,'[]')"))
            c.execute(text("INSERT INTO library_folder_files(folder_id,relpath,print_file_id,size,mtime_ns) "
                           "VALUES(990100,'tool.gcode',990100,32,1799999999999999999)"))
            # Migration 099: keep the receipt, but require verification on the restored mount.
            c.execute(text("INSERT INTO timelapse_archive_copies(nonce,timelapse_id,digest,byte_count,"
                           "relative_name,phase,verified_at,original,original_changed_at) VALUES('roundtrip099',990099,:digest,123,"
                           "'2026/roundtrip.mp4','verified',CURRENT_TIMESTAMP,'removed',CURRENT_TIMESTAMP)"), {'digest': 'a'*64})
            # Migration 034: an undispatched alert outbox row (with its job) survives too.
            c.execute(text("INSERT INTO jobs(id,item_name,status) VALUES(990034,'roundtrip034','pending')"))
            c.execute(text("INSERT INTO " + OUTBOX + "(job_id,alert_kind) VALUES(990034,'queue_added')"))
            #035 immutable recipe, inspection and pending request all survive restore.
            c.execute(text("INSERT INTO production_recipes(id,owner,definition) VALUES(:id,1,'{}')"),{'id':'a'*32})
            c.execute(text("INSERT INTO production_acceptances(id,owner,job_uid,claim_token,recipe_id,request_hash,definition) VALUES(:id,1,:uid,:claim,:recipe,:hash,'{}')"),{'id':'b'*32,'uid':'u'*36,'claim':'c'*32,'recipe':'a'*32,'hash':'d'*64})
            c.execute(text("INSERT INTO production_stock_additions(id,owner,receipt_id,destination,request_body,state,attempts) VALUES(:id,1,:receipt,'{}','{}','prepared',0)"),{'id':'e'*32,'receipt':'b'*32})
            #040 Foundation rows survive the same production backup/restore path.
            c.execute(text("INSERT INTO job_summary_outbox(print_attempt_uid,attempt_birth,job_id,outcome) VALUES('roundtrip040-attempt','roundtrip040-birth',990034,'completed')"))
            c.execute(text("INSERT INTO stock_snapshots(owner_scope,owner_key,variation,location,quantity,calculated_at,read_at) VALUES('global',0,'roundtrip040','main','3',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
            c.execute(text("INSERT INTO job_timeline_events(id,job_id,print_attempt_uid,kind,occurred_at) VALUES('roundtrip040',990034,'roundtrip040-attempt','completed',CURRENT_TIMESTAMP)"))
            c.execute(text("INSERT INTO timeline_writer_state(process_id,started_at,clean_shutdown,last_drained_at) VALUES('roundtrip040',CURRENT_TIMESTAMP,1,CURRENT_TIMESTAMP)"))
            c.execute(text("INSERT INTO dispatch_attempt_receipts(claim_token,printer_id,job_id,configuration_key,prepared_power_key,observed_filename_key,stable_configuration_key,stable_key_source) VALUES(:token,1,990034,:full,:full,:full,:stable,'dispatch')"), {'token':'4'*32,'full':'4'*64,'stable':'1'*64})
            c.execute(text("INSERT INTO audit_siem_destinations(id,name,kind,endpoint,enabled,tls) VALUES('roundtrip_e1','Owned SIEM','syslog','syslog://192.0.2.10:6514',0,1)"))
            c.execute(text("INSERT INTO audit_logs(id,action) VALUES(990001,'roundtrip_e1')"))
            c.execute(text("INSERT INTO audit_siem_outbox(destination_id,audit_id,attempts) VALUES('roundtrip_e1',990001,2)"))
            # A real signed verification result: a hand-written status row is, correctly, rejected as unauthentic.
            audit_check = {**verify(c), 'checked_at': time.time()}
            assert audit_check['ok'], audit_check
            audit_status = json.dumps(seal(audit_check, c))
            c.execute(text("INSERT INTO audit_integrity_status(id,checked_at,result) VALUES(1,:t,:r)"),
                      {'t': audit_check['checked_at'], 'r': audit_status})
            c.execute(text("INSERT INTO filament_library(id,brand,name,external_id,density_g_cm3,multi_color_hexes,"
                           "multi_color_direction,spoolman_filament_id,custom_fields) VALUES(990046,'Fixture','Roundtrip',"
                           "'catalogue-roundtrip',1.24,:colors,'coaxial',990046,:fcf)"),
                      {'colors': json.dumps(['112233', '445566']), 'fcf': json.dumps({'batch': 'F-42'})})
            c.execute(text("INSERT INTO spools(id,filament_id,custom_fields) VALUES(990046,990046,:scf)"),
                      {'scf': json.dumps({'shelf': 'A1'})})
            c.execute(text("INSERT INTO custom_field_definitions(id,entity,org_id,key,label,field_type,choices,"
                           "multi_choice,sort_order) VALUES(990075,'spool',NULL,'shelf','Shelf','text',NULL,FALSE,1)"))
            c.execute(text("INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) "
                           "VALUES(990046,'ams',990070,17.5,CURRENT_TIMESTAMP)"))
            # 046 and 057: an observed, flagged slot on an ACE printer, with its confirmation.
            c.execute(text("INSERT INTO printers(id,name,ace_status,ams_reported_units) VALUES(990046,'Roundtrip',:ace,:units)"),
                      {'ace':'{"auto_refill":1}', 'units':'{"units":[0]}'})
            c.execute(text("INSERT INTO filament_slots(id,printer_id,slot_number,tray_observation,do_not_feed,do_not_feed_note) VALUES(990046,990046,990046,:state,TRUE,'Feed fault')"), {'state':'{"id":"roundtrip046"}'})
            c.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) VALUES(:state,990046,'same',990046)"), {'state':'6'*32})
            c.execute(text("INSERT INTO printers(id,name) VALUES(990070,'Retired workshop')"))
            c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,legacy_tray_id_cutoff) "
                           "VALUES(990088,990046,'running',CURRENT_TIMESTAMP,990088)"))
            c.execute(text("INSERT INTO print_jobs(id,printer_id,printer_name,deleted_printer_public,started_at,status) "
                           "VALUES(990070,990070,'Retired workshop',TRUE,CURRENT_TIMESTAMP,'completed')"))
            c.execute(text("UPDATE print_jobs SET archive_deleted_at='2027-01-03 17:00:00+00' WHERE id=990070"))
            c.execute(text("DELETE FROM printers WHERE id=990070"))
            c.execute(text("UPDATE jobs SET not_before='2027-01-03 17:30:00' WHERE id=990034"))
            c.execute(text("INSERT INTO alert_external_handoffs(id,user_id,org_id,printer_id,job_id,spool_id,"
                           "channel,alert_type,severity,title,message,source,boot_id,attempts,lease_until,admin_database_alert,operator_scoped) VALUES "
                           "('roundtrip087',3,1,990046,990034,990046,'email','bed_cooled','info','Fixture','Copy','daemon','fixture-boot',2,'2027-01-03 19:00:00+00',TRUE,TRUE)"))
            c.execute(text("INSERT INTO printer_reservations(printer_id,org_id,reserved_for_user_id,created_by,"
                           "starts_at,ends_at,note,created_at) VALUES(990046,1,3,3,'2027-01-03 17:00',"
                           "'2027-01-03 18:00','Workshop',CURRENT_TIMESTAMP)"))
            c.execute(text("UPDATE printers SET bed_clear_minutes=27, wait_for_plate_clear=TRUE WHERE id=990046"))
            c.execute(text("INSERT INTO api_tokens(id,user_id,name,token_hash,token_prefix,scopes,arrival,printer_id,cost_center_id) "
                           "VALUES (990079,3,'Queue fixture','unusable','q-fixture',:scopes,'queue',990046,NULL),"
                           "(990080,3,'Teacher fixture','unusable','e-fixture',:scopes,'education',NULL,990048)"),
                      {"scopes": json.dumps(["submit:slicer"])})
            #048 Training and completion evidence survive the canonical round trip.
            c.execute(text("INSERT INTO education_memberships(user_id,org_id) VALUES(3,1) ON CONFLICT(user_id,org_id) DO NOTHING"))
            c.execute(text("INSERT INTO education_cost_centers(id,org_id,name_key,code_key,display_name,code,state,revision,created_by) VALUES(990048,1,'training048','training048','Training048','Training048','active',1,3)"))
            c.execute(text("INSERT INTO education_trainings(id,org_id,cost_center_id,name,description,scope_kind,scope_value,quiz_json,pass_mark,instructor_required,active,revision,created_by) VALUES('roundtrip048',1,990048,'Safety','','printer_group','','[]',80,TRUE,TRUE,1,3)"))
            c.execute(text("INSERT INTO education_training_records(training_id,org_id,user_id,training_revision,instructor_id,instructor_at,completed_at) VALUES('roundtrip048',1,3,1,3,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
            from ops.database_parity.education_classes_fixtures import seed as seed_classes
            seed_classes(c)
            from ops.database_parity.education_program_fixtures import seed as seed_program
            seed_program(c)
            from ops.database_parity.education_roster_fixtures import seed as seed_roster
            seed_roster(c)
            c.execute(text("INSERT INTO traceability_records(job_id,attempt,snapshot,snapshot_sha256,captured_at,inspection_result,inspected_by) VALUES(990034,0,'{}','44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a','2026-11-05T00:00:00Z','pass',3)"))
            c.execute(text("INSERT INTO traceability_policies(owner_id,org_id,target_kind,target_key,required) VALUES(1,1,'printer_tag','roundtrip052',1)"))
            c.execute(text("INSERT INTO traceability_field_definitions VALUES(1,1,'roundtrip111','Lot','text',NULL,1,0,0)"))
            c.execute(text("INSERT INTO traceability_field_values VALUES(990034,0,1,'roundtrip111','Lot','text','AA',3,'2026-11-05T00:00:00Z')"))
            c.execute(text("INSERT INTO traceability_certificate_layouts VALUES(1,1,'[]')"))
        advance_head(audit_check)
        with engine.connect() as c:
            before_backup = verify(c)
            assert before_backup['ok'], before_backup
        backup, backup_metadata = b.create_postgres_backup(target, maintenance_url=maintenance, **args)
        with engine.begin() as c:
            c.execute(text("UPDATE system_config SET value='\"after-backup\"' WHERE key='historical_marker'"))
            c.execute(text("DELETE FROM " + DEFERRED))
            c.execute(text("DELETE FROM " + TENANCY))
            c.execute(text("DELETE FROM store_order_lines WHERE external_line_id='line097'"))
            c.execute(text("DELETE FROM store_sync_state WHERE owner=1"))
            c.execute(text("DELETE FROM library_folders WHERE id=990100"))
            c.execute(text("DELETE FROM timelapse_archive_copies WHERE nonce='roundtrip099'"))
            c.execute(text("DELETE FROM " + OUTBOX))
            for table035 in ('production_stock_additions','production_acceptances','production_recipes'):
                c.execute(text('DELETE FROM '+table035))
        current = b.validate_postgres_restore(backup, target, maintenance, **args)
        assert 'source_schema_version' not in current and current['restore_validated']
        b.stage_postgres_restore(backup, target, maintenance, **args); release_sessions(engine)
        result = b.apply_pending_postgres_restore(target, maintenance, acknowledgement=backup_metadata['sha256'], **args)
        assert result['status'] == 'restored' and marker() == 'current-backup' and has_index(engine)
        with engine.connect() as c:
            validate_executables(c)
            from core.power_target_operations import _lookup_replay, PowerFacts, PowerStorageError
            rows = c.execute(power_query).all()
            assert len(rows) == len(originals) == 6
            for old, new in zip(originals, rows):
                assert new.operation_nonce == old.operation_nonce
                if old.printer_id in (1, 2, 5):
                    assert new.state == 'complete' and new.outcome == ('on_observed' if old.printer_id == 5 else 'not_sent')
                else:
                    assert new == old
            row = rows[2]
            assert row.attested_by_name == 'admin' and row.attested_at == row.completed_at
            assert not c.scalar(text('SELECT count(*) FROM power_operation_observations'))
            try:
                _lookup_replay(c, PowerFacts(**{k: getattr(row, k) for k in PowerFacts.__dataclass_fields__}))
            except PowerStorageError as error:
                assert 'cannot be replayed' in str(error)
            else:
                raise AssertionError('Restored power command allowed replay')
            assert c.execute(text("SELECT external_order_id,quantity,state FROM store_order_lines "
                                  "WHERE external_line_id='line097'")).one() == ('order097', 2, 'waiting')
            assert c.scalar(text("SELECT failures FROM store_sync_state WHERE owner=1 AND channel='shopify'")) == 3
            assert c.execute(text("SELECT id,title FROM " + DEFERRED)).all() == [('roundtrip032', 'kept')]
            assert c.execute(text("SELECT operation_id,captured_single_tenant FROM " + TENANCY)).all() == [('roundtrip033', True)]
            assert c.execute(text("SELECT job_id,alert_kind,attempts FROM " + OUTBOX)).all() == [(990034, 'queue_added', 0)]
            assert c.execute(text("SELECT timelapse_id,digest,byte_count,relative_name,phase,verified_at IS NOT NULL,original,original_changed_at IS NOT NULL "
                                  "FROM timelapse_archive_copies WHERE nonce='roundtrip099'")).one() == (
                990099, 'a'*64, 123, '2026/roundtrip.mp4', 'claimed', True, 'removed', True)
            assert c.execute(text("SELECT f.name,f.relpath,f.org_id,f.excludes,l.relpath,l.print_file_id,l.size,l.mtime_ns "
                                  "FROM library_folders f JOIN library_folder_files l ON l.folder_id=f.id "
                                  "WHERE f.id=990100")).one() == (
                'Tools', 'parts', 1, '[]', 'tool.gcode', 990100, 32, 1799999999999999999)
            assert c.execute(text("SELECT external_id,density_g_cm3,multi_color_hexes,multi_color_direction,"
                                  "spoolman_filament_id,custom_fields FROM filament_library WHERE id=990046")).one() == (
                'catalogue-roundtrip', 1.24, ['112233', '445566'], 'coaxial', 990046, {'batch': 'F-42'})
            assert c.execute(text("SELECT not_before FROM jobs WHERE id=990034")).scalar_one().isoformat() == '2027-01-03T17:30:00'
            assert c.execute(text("SELECT arrival,printer_id,cost_center_id FROM api_tokens "
                                  "WHERE id IN (990079,990080) ORDER BY id")).all() == [
                ('queue', 990046, None), ('education', None, 990048)]
            assert c.execute(text("SELECT user_id,org_id,printer_id,job_id,spool_id,channel,alert_type,severity,"
                                  "title,message,source,boot_id,attempts,lease_until,admin_database_alert,operator_scoped FROM alert_external_handoffs WHERE id='roundtrip087'")).one() == (
                3, 1, 990046, 990034, 990046, 'email', 'bed_cooled', 'info', 'Fixture', 'Copy', 'daemon', 'fixture-boot', 2,
                datetime.fromisoformat('2027-01-03T19:00:00+00:00'), True, True)
            assert c.execute(text("SELECT org_id,reserved_for_user_id,created_by,note FROM printer_reservations "
                                  "WHERE printer_id=990046")).one() == (1, 3, 3, 'Workshop')
            assert c.execute(text("SELECT bed_clear_minutes,wait_for_plate_clear FROM printers WHERE id=990046")).one() == (27, True)
            assert c.execute(text("SELECT custom_fields FROM spools WHERE id=990046")).scalar_one() == {'shelf': 'A1'}
            assert c.execute(text("SELECT entity,org_id,key,label,field_type,multi_choice,sort_order "
                                  "FROM custom_field_definitions WHERE id=990075")).one() == (
                'spool', None, 'shelf', 'Shelf', 'text', False, 1)
            assert c.execute(text("SELECT tray_observation FROM filament_slots WHERE id=990046")).scalar_one() == '{"id":"roundtrip046"}'
            assert c.execute(text("SELECT decision,spool_id FROM tray_confirmations WHERE slot_id=990046")).one() == ('same',990046)
            assert c.execute(text("SELECT do_not_feed,do_not_feed_note FROM filament_slots WHERE id=990046")).one() == (True,'Feed fault')
            assert c.execute(text("SELECT ace_status,ams_reported_units FROM printers WHERE id=990046")).one() == (
                '{"auto_refill":1}', '{"units":[0]}')
            after_restore = verify(c)
            assert after_restore['ok'], after_restore
            assert c.execute(text("SELECT name FROM audit_siem_destinations WHERE id='roundtrip_e1'")).scalar_one() == 'Owned SIEM'
            assert c.execute(text("SELECT attempts FROM audit_siem_outbox WHERE destination_id='roundtrip_e1' AND audit_id=990001")).scalar_one() == 2
            assert c.execute(text("SELECT result FROM audit_integrity_status WHERE id=1")).scalar_one() == audit_status
            assert c.execute(text("SELECT name FROM education_trainings WHERE id='roundtrip048'")).scalar_one() == 'Safety'
            assert c.execute(text("SELECT training_revision FROM education_training_records WHERE training_id='roundtrip048'")).scalar_one() == 1
            from ops.database_parity.education_classes_fixtures import verify as verify_classes
            verify_classes(c)
            from ops.database_parity.education_program_fixtures import verify as verify_program
            verify_program(c)
            from ops.database_parity.education_roster_fixtures import verify as verify_roster
            verify_roster(c)
        print('post027-native-current-backup-restore-roundtrip-e1-pass', flush=True)
        with engine.connect() as c:
            assert c.execute(text("SELECT kind,printer_id,grams FROM spool_weight_readings WHERE spool_id=990046")).one() == ('ams', 990070, 17.5)
            restored_max = c.execute(text("SELECT MAX(id) FROM spool_weight_readings")).scalar_one()
            next_id = c.execute(text("INSERT INTO spool_weight_readings(spool_id,kind,grams,recorded_at) "
                                     "VALUES(990046,'ams',16.5,CURRENT_TIMESTAMP) RETURNING id")).scalar_one()
            assert next_id > restored_max
            assert c.execute(text("SELECT archive_deleted_at='2027-01-03 17:00:00+00' FROM print_jobs WHERE id=990070")).scalar_one()
            assert c.execute(text("SELECT printer_id,printer_name,deleted_printer_public FROM print_jobs "
                                  "WHERE id=990070")).one() == (990070, 'Retired workshop', True)
            assert c.execute(text("SELECT applies_to,applies_to_values FROM maintenance_tasks "
                                  "WHERE id=990066")).one() == ('printers', '[5]')
            assert c.execute(text("SELECT COUNT(*) FROM alert_send_claims")).scalar_one() == 0
            assert c.execute(text("SELECT mfa_last_totp_step FROM users WHERE id=3")).scalar_one() == 990065
            assert c.execute(text("SELECT failure_times FROM mfa_code_attempts WHERE user_id=3")).scalar_one() == '[100,101]'
            assert c.execute(text("SELECT user_id,code_salt,code_hash,used_at IS NOT NULL FROM mfa_recovery_codes "
                                  "WHERE id=990063")).one() == (3, "0" * 32, "0" * 64, True)
            assert c.execute(text("SELECT humidity_percent,dry_status,dry_minutes_left,dry_target_temp,dry_filament "
                                  "FROM ams_telemetry WHERE id=990062")).one() == (38,'drying',200,65,'PETG')
            assert c.execute(text("SELECT id,legacy_tray_id_cutoff FROM print_jobs WHERE id IN (990070,990088) ORDER BY id")).all() == [
                (990070, None), (990088, 990088)]
            assert c.execute(text("SELECT print_birth_nonce,kind,slot,payload FROM print_attempt_evidence "
                                  "WHERE print_job_id=990089")).one() == ("c" * 32, "tray", 3, {})
            assert c.execute(text("SELECT kind,claim,spool_id,grams FROM print_filament_evidence WHERE print_job_id=990061")).one() == ('usage',1,990061,40)
            assert c.execute(text("SELECT job_id,facts FROM dispatch_recovery_global_history WHERE actor_identity='roundtrip056'")).one() == (226, '{"owner_org_id":null}')
        print('post027-native-current-backup-restore-roundtrip-095-to-101-power-history-and-data-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-056-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-051-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-048-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-049-pass', flush=True)
        with engine.connect() as c:
            assert c.execute(text('SELECT inspection_result,inspected_by FROM traceability_records WHERE job_id=990034')).one()==('pass',3)
            assert c.execute(text("SELECT required FROM traceability_policies WHERE owner_id=1 AND target_key='roundtrip052'")).scalar_one()==1
            assert c.execute(text("SELECT label FROM traceability_field_definitions WHERE owner_id=1 AND field_key='roundtrip111'")).scalar_one() == 'Lot'
            assert c.execute(text("SELECT value,entered_by FROM traceability_field_values WHERE job_id=990034")).one() == ('AA', 3)
            assert c.execute(text("SELECT sections FROM traceability_certificate_layouts WHERE owner_id=1")).scalar_one() == '[]'
        print('post027-native-current-backup-restore-roundtrip-052-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-050-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-046-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-057-slot-flag-and-ace-status-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-data-and-032-row-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-033-capture-tenancy-row-pass', flush=True)
        with engine.connect() as c:
            for table035 in ('production_recipes','production_acceptances','production_stock_additions'):
                assert c.execute(text('SELECT COUNT(*) FROM '+table035)).scalar_one()==1
        print('post027-native-current-backup-restore-roundtrip-034-alert-outbox-row-pass', flush=True)
        print('post027-native-current-backup-restore-roundtrip-035-all-three-rows-pass',flush=True)
        with engine.connect() as c:
            assert c.execute(text("SELECT outcome FROM job_summary_outbox WHERE print_attempt_uid='roundtrip040-attempt'")).scalar_one()=='completed'
            assert c.execute(text("SELECT quantity FROM stock_snapshots WHERE variation='roundtrip040'")).scalar_one()=='3'
            assert c.execute(text("SELECT kind FROM job_timeline_events WHERE id='roundtrip040'")).scalar_one()=='completed'
            assert c.execute(text("SELECT clean_shutdown FROM timeline_writer_state WHERE process_id='roundtrip040'")).scalar_one()==1
        print('post027-native-current-backup-restore-roundtrip-040-all-four-rows-pass',flush=True)
        with engine.connect() as c:
            assert c.execute(text('SELECT stable_configuration_key,stable_key_source FROM dispatch_attempt_receipts WHERE claim_token=:token'), {'token':'4'*32}).one()==('1'*64,'dispatch')
        print('post027-native-current-backup-restore-roundtrip-043-recipe-key-pass',flush=True)


        engine.dispose()

        # 6. A database written by the published v1.9.24 image's own bootstrap (run by the
        #    host runner) upgrades in place, then backs up and restores with this source.
        released = create_database_engine(server + '/post027_released', role='restore', password_file=str(credential))
        with released.connect() as c:
            assert c.execute(text("SELECT checksum FROM odin_schema_migrations WHERE migration_id='orm-baseline:1'")).scalar_one().startswith('36d66151')
        upgraded = bootstrap_database(released); again = bootstrap_database(released)
        assert post_ids[-1] in upgraded['applied'] and again['applied'] == [] and again['schema_fingerprint'] == upgraded['schema_fingerprint']
        fresh_boot = create_database_engine(server + '/post027_fresh', role='restore', password_file=str(credential))
        def order(engine, table):
            with engine.connect() as c:
                return [r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t ORDER BY ordinal_position"), {'t': table})]
        reordered = [t for t in ('jobs', 'printers') if order(released, t) != order(fresh_boot, t) and sorted(order(released, t)) == sorted(order(fresh_boot, t))]
        assert reordered, 'v1.9.24 upgrade did not reproduce the column-order difference'
        fresh_boot.dispose()
        released_url = server + '/post027_released'
        b.validate_live_postgres_objects(released_url, password_file=str(credential))
        with released.begin() as c:c.execute(text("UPDATE system_config SET value='\"released-backup\"' WHERE key='historical_marker'"))
        backup, backup_metadata = b.create_postgres_backup(released_url, maintenance_url=maintenance, **args)
        with released.begin() as c:c.execute(text("UPDATE system_config SET value='\"after\"' WHERE key='historical_marker'"))
        b.stage_postgres_restore(backup, released_url, maintenance, **args); release_sessions(released)
        result = b.apply_pending_postgres_restore(released_url, maintenance, acknowledgement=backup_metadata['sha256'], **args)
        with released.connect() as c:
            assert result['status'] == 'restored' and c.execute(text("SELECT value FROM system_config WHERE key='historical_marker'")).scalar_one() == 'released-backup'
            validate_executables(c)
        assert has_index(released); released.dispose()
        print('post027-native-published-v1.9.24-database-upgraded-reordered-' + '-'.join(reordered) + '-backup-validated-restored-pass', flush=True)

        # 7. Apply failures: before the restore body (its rollback dump is removed), and inside
        #    it after the rollback (the archive is kept with a record and a superadmin notice).
        from contextlib import contextmanager
        from modules.system import pre026_restore_stage as stage_module
        from modules.system import routes_backup
        archive27 = Path(facts[27]['archive'])
        rollbacks = lambda: sorted(p.name for p in b.postgres_paths(root).backups.glob('rollback_*.dump'))
        b.stage_postgres_restore(archive27, target, maintenance, **args); release_sessions(engine)
        before_rollbacks = rollbacks()
        real_prepared = stage_module.prepared_archive
        @contextmanager
        def refusing_prepared(*a, **k):
            raise b.ArchiveRefused('synthetic refusal after the rollback dump')
            yield
        stage_module.prepared_archive = refusing_prepared
        try:
            try:b.apply_pending_postgres_restore(target, maintenance, acknowledgement=facts[27]['sha256'], **args)
            except b.ArchiveRefused:pass
            else:raise AssertionError('refusal did not propagate')
        finally:
            stage_module.prepared_archive = real_prepared
        assert rollbacks() == before_rollbacks and b.postgres_paths(root).manifest.exists()
        before = marker(); release_sessions(engine)  # no open target session during the apply
        try:b.apply_pending_postgres_restore(target, maintenance, acknowledgement=facts[27]['sha256'], fail_after_restore=True, **args)
        except RuntimeError as error:assert 'Injected post-restore' in str(error)
        else:raise AssertionError('post-restore failure did not fire')
        assert marker() == before and not b.postgres_paths(root).manifest.exists()
        kept = [r for r in b.quarantined_restores(root) if r['archive']]
        assert kept and 'rolled back' in kept[0]['reason'], kept
        notices = routes_backup.active_system_notices()
        assert notices and notices[0]['archive'] == kept[0]['archive'], notices
        for path in b.postgres_paths(root).backups.glob('failed_restore_*'):path.unlink()
        print('post027-native-failed-attempt-removes-its-rollback-dump-rolled-back-apply-keeps-archive-and-notice-pass', flush=True)

        # 8. Kill each real validator with an owned database and an unconfirmed intent.
        from types import SimpleNamespace
        for module, victim in ((preserved029, Path(facts[26]['archive'])), (preserved056, archive056)):
            label = module.__name__.split('.')[-1]
            processes = []
            refusal = None
            started = time.monotonic()
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, 'rb') as receipt:
                with os.fdopen(write_fd, 'wb') as writer:
                    def killing_popen(argv, **kwargs):
                        assert argv[1] == '-I' and kwargs['start_new_session'], label
                        process = subprocess.Popen(
                            [*argv[:2], '-c', KILL_AT_JOURNAL_CONFIRMATION, str(writer.fileno()), *argv[2:]],
                            pass_fds=(writer.fileno(),), **kwargs)
                        processes.append(process)
                        return process
                    with patch.object(module, 'subprocess', SimpleNamespace(Popen=killing_popen, PIPE=subprocess.PIPE)):
                        try:
                            b.validate_postgres_restore(victim, target, maintenance, **args)
                        except Exception as error:
                            # Driver errors can include connection details. Keep the type for diagnosis.
                            refusal = str(error) if isinstance(error, BackupValidationError) else type(error).__name__
                os.set_blocking(read_fd, False)
                checkpoint = (receipt.read() or b'').decode('ascii')
            elapsed = time.monotonic() - started
            exit_codes = [p.returncode for p in processes]
            killed = bool(checkpoint) and exit_codes == [-signal.SIGKILL]
            with admin.connect() as c:
                databases = c.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'odin_validate_%' ORDER BY datname")).scalars().all()
            journal = restore_artifacts.journal_dir(backups)
            entries = sorted(str(path.relative_to(journal)) for path in journal.rglob('*'))
            work = sorted(p.name for p in backups.glob('.odin-preserved*-*'))
            dumps = sorted(p.name for p in backups.glob('.odin-*.dump'))
            evidence = (f'{label} ({victim.name}) killed={killed} exit_codes={exit_codes} checkpoint={checkpoint!r} '
                        f'databases={databases} journal={entries} work={work} dumps={dumps} '
                        f'elapsed={elapsed:.3f}s refusal={refusal!r}')
            assert killed, f'Child missed the kill checkpoint: {evidence}'
            assert refusal and 'did not validate' in refusal, f'Expected kill refusal: {evidence}'
            assert not databases, f'Validation database remained: {evidence}'
            assert not entries, f'Journal remained: {evidence}'
            assert not work, f'Working directory remained: {evidence}'
            assert not dumps, f'Working dump remained: {evidence}'
        print('post027-native-killed-child-no-stage-or-validation-database-or-dump-left-pass', flush=True)

    preserved029.integrity.check_package()
    with admin.connect() as c:
        assert c.execute(text("SELECT count(*) FROM pg_database WHERE datname LIKE 'odin_validate_%'")).scalar_one() == 0
        for name in ('post027_target', 'post027_fresh', 'post027_released', 'post027_baseline'):
            c.exec_driver_sql('DROP DATABASE IF EXISTS ' + name + ' WITH (FORCE)')
        for name in units:
            c.exec_driver_sql('DROP ROLE ' + jobs.owner(name))
    admin.dispose()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--unit':
        from ops.database_parity.restore_proof_units import isolated_worker
        with isolated_worker(Path.cwd()), SubstepTimings() as timings:
            main(Path.cwd(), timings, sys.argv[2])
    else:
        with tempfile.TemporaryDirectory(prefix='post027-owned-') as folder, SubstepTimings() as timings:
            main(Path(folder), timings)
        print('post027-native-pass', flush=True)
