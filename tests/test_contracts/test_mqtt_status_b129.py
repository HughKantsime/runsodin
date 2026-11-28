"""B129 part 1: attention-only status updates do not discard pending AMS reports."""
import sqlite3
import threading
from contextlib import contextmanager
from types import SimpleNamespace

from modules.printers.monitors.mqtt_status import handle_status


def _setup_db():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE printers ("
        "id INTEGER PRIMARY KEY, lights_toggled_at TEXT, model TEXT, machine_type TEXT, "
        "last_seen TEXT, bed_temp REAL, bed_target_temp REAL, nozzle_temp REAL, nozzle_target_temp REAL, "
        "gcode_state TEXT, print_stage TEXT, nozzle_type TEXT, fan_speed INTEGER, "
        "installed_nozzles TEXT, slot_count INTEGER, hms_errors TEXT, lights_on INTEGER)"
    )
    conn.execute("CREATE TABLE system_config (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO printers(id, model, machine_type, slot_count) VALUES(1, NULL, NULL, 9)")
    conn.commit()
    return conn


def test_attention_only_update_keeps_pending_ams_until_regular_heartbeat():
    conn = _setup_db()
    now = [2000.0]
    resets = []

    @contextmanager
    def get_db():
        yield conn

    runtime = SimpleNamespace(
        time=SimpleNamespace(time=lambda: now[0]),
        get_db=get_db,
        sql=SimpleNamespace(now=lambda: "CURRENT_TIMESTAMP", now_offset=lambda _o: "CURRENT_TIMESTAMP"),
        log=SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        finite_nozzle_measurement=lambda _v: None,
        h2d_extruder_temperatures=lambda _r: {},
        parse_bambu_speed=lambda _r: {"speed_level": None, "speed_percent": None},
        resolve_stage_label=lambda _s, _g: None,
        parse_lights=lambda _l: None,
        mqtt_republish=None,
        parse_ams_env=lambda *a, **k: [],
        parse_h2d_nozzles=lambda _s: None,
        parse_h2d_external_spools=lambda _s: None,
        ws_push=lambda *a, **k: None,
        json=__import__("json"),
        AMS_SYNC_MAX_ATTEMPTS=3,
        AMS_SYNC_RETRY_BASE_SECONDS=60,
        AMS_SYNC_RETRY_MAX_SECONDS=300,
    )

    pending_report = [{"id": "32", "tray": []}]
    monitor = SimpleNamespace(
        printer_id=1,
        name="RackPrinter",
        _lock=threading.RLock(),
        _connection_retired=False,
        _connection_generation=1,
        _state={},
        _state_retained=False,
        _current_job_id=None,
        _pending_running_state=None,
        _last_gcode_state=None,
        _pending_hms_terminal=None,
        _status_received=threading.Event(),
        _transport_offline=False,
        _last_heartbeat=1999.0,  # 1s ago -> regular_heartbeat_due is False
        _heartbeat_attention=(False, None),
        _rack_rows_stored=True,
        _identified_h3c=False,
        _stored_models=(None, None),
        _pending_ams_report=pending_report,
        _on_state_change=lambda *a, **k: None,
        _reconcile_running_rows=lambda: None,
        _camera_discovered=True,
        _last_progress_update=2000.0,
        _last_spool_check=2000.0,
    )

    def reset_pending():
        resets.append(now[0])
        monitor._pending_ams_report = None

    monitor._reset_pending_ams = reset_pending

    # Attention-only update: FAILED triggers heartbeat_due while regular_heartbeat_due is False.
    status = SimpleNamespace(raw_data={"print": {"gcode_state": "FAILED"}}, mqtt_retained=False, report_age_seconds=0)
    handle_status(monitor, status, 1, runtime)
    assert monitor._pending_ams_report is pending_report
    assert resets == []

    # Regular heartbeat (>= 10s later) runs the unidentified-rack discard branch.
    now[0] = 2015.0
    handle_status(monitor, status, 1, runtime)
    assert monitor._pending_ams_report is None
    assert resets == [2015.0]
