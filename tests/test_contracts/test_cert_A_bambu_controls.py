"""Group A: Bambu printer controls end-to-end to the MQTT wire.

Real FastAPI routers, real auth (JWT role users), real bootstrapped schema,
real Fernet decrypt, real route helpers, real tray reply sessions and the legacy BambuPrinter adapter
(the shipped default, ODIN_TELEMETRY_V2=0). Only paho's Client object is
replaced, recording exactly what would be written to the printer's broker.
"""
import json

import pytest
from sqlalchemy import text

from tests.test_contracts.test_controlled_postgres import native_pg  # noqa: F401
from tests.test_contracts.test_cert_A_harness import (  # noqa: F401
    ACCESS, SERIAL, broker_socket, cert_app, cert_client, commands, fernet_env, review_db, wire_monitor,
)

REQUEST_TOPIC = f"device/{SERIAL}/request"
PUSHALL = (REQUEST_TOPIC, {'pushing': {'sequence_id': '0', 'command': 'pushall'}})


def gcode_state(db, printer_id=301):
    db.expire_all()
    return db.execute(text("SELECT gcode_state FROM printers WHERE id=:id"), {"id": printer_id}).scalar_one()


CONTROL_CASES = [
    ("clear-errors", None, {"print": {"sequence_id": "0", "command": "clean_print_error"}}),
    ("pause", None, {"print": {"sequence_id": "0", "command": "pause"}}),
    ("resume", None, {"print": {"sequence_id": "0", "command": "resume"}}),
    ("stop", None, {"print": {"sequence_id": "0", "command": "stop"}}),
    ("speed", {"speed": 4}, {"print": {"sequence_id": "0", "command": "print_speed", "param": "4"}}),
    ("fan", {"fan": "part_cooling", "speed": 255},
     {"print": {"sequence_id": "0", "command": "gcode_line", "param": "M106 P1 S255"}}),
    ("fan", {"fan": "auxiliary", "speed": 0},
     {"print": {"sequence_id": "0", "command": "gcode_line", "param": "M106 P2 S0"}}),
    ("fan", {"fan": "chamber", "speed": 128},
     {"print": {"sequence_id": "0", "command": "gcode_line", "param": "M106 P3 S128"}}),
    ("ams/refresh", None, {"print": {"sequence_id": "1", "command": "ams_get_rfid", "ams_id": 0, "slot_id": 1}}),
]


@pytest.mark.parametrize("role", ["operator", "admin"])
@pytest.mark.parametrize("endpoint,body,wire", CONTROL_CASES)
def test_operator_and_admin_controls_reach_bambu_mqtt_wire(cert_app, broker_socket, review_db, role, endpoint, body, wire, request, monkeypatch):
    if endpoint == "ams/refresh":
        request.getfixturevalue("tray_broker")
        monkeypatch.setattr("modules.printers.telemetry.bambu.tray_setting.secrets.randbelow", lambda _: 0)
        idle_slots(review_db, [2])
    response = cert_app.post(f"/printers/301/{endpoint}", headers=cert_app.roles[role], json=body)
    assert response.status_code == 200, response.text
    assert response.json()["success"] is True
    assert commands() == [(REQUEST_TOPIC, wire)]
    if endpoint == "ams/refresh":
        assert refresh_audit(review_db) == [("printer.ams_reread_requested", {
            "_writer": "system", "actor_token_id": None, "slots": [{"slot_number": 2, "result": "accepted", "reason": None}]})]
    sock = broker_socket.instances[0]
    # Connection contract: printer LAN broker, MQTT over TLS 8883, MQTT v3.1.1,
    # username bblp + access code decrypted from the Fernet-encrypted credential.
    import paho.mqtt.client as paho
    assert sock.endpoint == ("192.0.2.31", 8883, 60)
    assert sock.protocol == paho.MQTTv311
    assert sock.tls
    if endpoint == "ams/refresh":
        assert not sock.tls.check_hostname
    else:
        assert sock.tls_insecure is True
    assert sock.credentials == ("bblp", ACCESS)
    assert sock.subscriptions == [f"device/{SERIAL}/report"]
    assert sock.disconnected and sock.loop_stopped


@pytest.mark.parametrize("endpoint,body,_wire", CONTROL_CASES)
def test_viewer_cannot_command_and_nothing_reaches_wire(cert_app, broker_socket, review_db, endpoint, body, _wire):
    response = cert_app.post(f"/printers/301/{endpoint}", headers=cert_app.roles["viewer"], json=body)
    assert response.status_code == 403
    assert broker_socket.instances == []
    assert gcode_state(review_db) == "RUNNING"


@pytest.mark.parametrize("endpoint,state", [("pause", "PAUSED"), ("resume", "RUNNING"), ("stop", "IDLE")])
def test_pause_resume_stop_persist_state_after_wire_ack(cert_app, broker_socket, review_db, endpoint, state):
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED' WHERE id=301")) if endpoint == "resume" else None
    review_db.commit()
    assert cert_app.post(f"/printers/301/{endpoint}", headers=cert_app.roles["operator"]).status_code == 200
    assert gcode_state(review_db) == state


@pytest.mark.parametrize("endpoint,body", [(c[0], c[1]) for c in CONTROL_CASES])
def test_broker_refusal_returns_503_without_state_change(cert_app, broker_socket, review_db, endpoint, body):
    initial_state = "IDLE" if endpoint == "ams/refresh" else "RUNNING"
    review_db.execute(text("UPDATE printers SET gcode_state=:state, last_seen=CURRENT_TIMESTAMP WHERE id=301"), {"state": initial_state})
    review_db.commit()
    if endpoint == "ams/refresh":
        idle_slots(review_db, [1])
    broker_socket.refuse = True
    response = cert_app.post(f"/printers/301/{endpoint}", headers=cert_app.roles["operator"], json=body)
    assert response.status_code == 503
    assert commands() == []
    assert gcode_state(review_db) == initial_state
    if endpoint == "ams/refresh":
        assert response.json()["slots"] == [dict(slot_number=1, result="no_answer", reason="The printer did not answer.")]
        assert refresh_audit(review_db) == [("printer.ams_reread_failed", {
            "_writer": "system", "actor_token_id": None, "slots": response.json()["slots"], "reason": response.json()["message"]})]


def idle_slots(db, numbers):
    db.execute(text("UPDATE printers SET gcode_state='IDLE', last_seen=CURRENT_TIMESTAMP WHERE id=301"))
    db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(301,:n,'PLA')"),
               [{"n": n} for n in numbers])
    db.commit()


def refresh_audit(db):
    rows = db.execute(text("SELECT action, details FROM audit_logs WHERE entity_type='printer' "
                           "AND entity_id=301 AND action LIKE 'printer.ams_reread_%'"))
    return [(action, json.loads(details)) for action, details in rows]


PRINT_ACTIVE = "Wait until the print has finished."
IDLE_UNKNOWN = "ODIN cannot confirm this printer is idle. Try again when it is connected."


@pytest.mark.parametrize("state,heartbeat,job_status,reason", [
    *[(state, "fresh", None, PRINT_ACTIVE) for state in ("RUNNING", "PRINTING", "PAUSE", "PAUSED")],
    *[(state, "fresh", None, IDLE_UNKNOWN) for state in ("PREPARE", "SLICING", "UNKNOWN", "", None)],
    ("IDLE", "stale", None, IDLE_UNKNOWN),
    ("IDLE", "missing", None, IDLE_UNKNOWN),
    ("IDLE", "future", None, IDLE_UNKNOWN),
    ("IDLE", "fresh", "printing", PRINT_ACTIVE),
    ("IDLE", "fresh", "paused", PRINT_ACTIVE),
])
def test_ams_refresh_requires_confirmed_idle(cert_app, broker_socket, review_db, state, heartbeat, job_status, reason):
    from datetime import datetime, timedelta, timezone
    idle_slots(review_db, [1])
    now = datetime.now(timezone.utc)
    seen = {"fresh": now, "stale": now - timedelta(seconds=90), "future": now + timedelta(minutes=5), "missing": None}
    review_db.execute(text("UPDATE printers SET gcode_state=:state, last_seen=:seen WHERE id=301"),
                      {"state": state, "seen": seen[heartbeat]})
    if job_status:
        review_db.execute(text("INSERT INTO jobs(item_name, printer_id, status) VALUES ('AMS guard', 301, :status)"),
                          {"status": job_status})
    review_db.commit()
    response = cert_app.post("/printers/301/ams/refresh", headers=cert_app.roles["operator"])
    assert response.status_code == 409
    assert response.json()["detail"] == reason
    assert broker_socket.instances == []
    assert refresh_audit(review_db) == [("printer.ams_reread_refused", {
        "_writer": "system", "actor_token_id": None, "reason": reason, "slots": [dict(slot_number=1, result="refused", reason=reason)]})]


@pytest.mark.parametrize("state", ["IDLE", "FINISH", "FINISHED", "STANDBY", "COMPLETE"])
def test_ams_refresh_accepts_fresh_idle_states(cert_app, tray_broker, review_db, state):
    idle_slots(review_db, [1])
    review_db.execute(text("UPDATE printers SET gcode_state=:state, last_seen=CURRENT_TIMESTAMP WHERE id=301"),
                      {"state": state})
    review_db.execute(text("INSERT INTO jobs(item_name, printer_id, status) VALUES "
                           "('Finished here', 301, 'completed'), ('Printing elsewhere', 302, 'printing')"))
    review_db.commit()
    response = cert_app.post("/printers/301/ams/refresh", headers=cert_app.roles["operator"])
    assert response.status_code == 200
    assert len(commands()) == 1
    assert refresh_audit(review_db) == [("printer.ams_reread_requested", {
        "_writer": "system", "actor_token_id": None, "slots": [dict(slot_number=1, result="accepted", reason=None)]})]


@pytest.mark.parametrize("endpoint,body", [
    ("speed", {"speed": 2}),
    ("fan", {"fan": "chamber", "speed": 10}), ("ams/refresh", None), ("lights", None),
])
def test_bambu_only_controls_reject_non_bambu_printers(cert_app, broker_socket, endpoint, body):
    response = cert_app.post(f"/printers/302/{endpoint}", headers=cert_app.roles["operator"], json=body)
    assert response.status_code == 400
    assert broker_socket.instances == []


@pytest.mark.parametrize("body", [{"speed": 25}, {"speed": 100}, {"speed": 200}, {"speed": 0}, {"speed": 5}])
def test_speed_accepts_only_four_bambu_modes_not_percentages(cert_app, broker_socket, body):
    """Claim says 25%-200%; the API accepts only mode levels 1-4."""
    response = cert_app.post("/printers/301/speed", headers=cert_app.roles["operator"], json=body)
    assert response.status_code == 422
    assert broker_socket.instances == []


@pytest.mark.parametrize("level,name", [(1, "Silent"), (2, "Standard"), (3, "Sport"), (4, "Ludicrous")])
def test_speed_modes_map_to_bambu_print_speed_param(cert_app, broker_socket, level, name):
    response = cert_app.post("/printers/301/speed", headers=cert_app.roles["operator"], json={"speed": level})
    assert response.status_code == 200 and response.json()["message"] == f"Speed set to {name}"
    assert commands() == [(REQUEST_TOPIC, {"print": {"sequence_id": "0", "command": "print_speed", "param": str(level)}})]


@pytest.mark.parametrize("body", [{"fan": "chamber", "speed": 256}, {"fan": "chamber", "speed": -1},
                                  {"fan": "nozzle", "speed": 10}])
def test_fan_bounds_0_to_255_and_three_named_fans(cert_app, broker_socket, body):
    assert cert_app.post("/printers/301/fan", headers=cert_app.roles["operator"], json=body).status_code == 422
    assert broker_socket.instances == []


TRAY_SETTINGS = {
    "preset_id": "GFG02", "material": "PETG", "color": "#ff5500",
    "nozzle_temp_min": 230, "nozzle_temp_max": 260,
}


@pytest.fixture
def tray_broker(broker_socket, monkeypatch):
    """The real tray adapter requires SUBACK and a matching printer reply."""
    subscribe = broker_socket.subscribe
    publish = broker_socket.publish

    def subscribed(sock, topic, qos=0):
        result = subscribe(sock, topic, qos)
        sock.on_subscribe(sock, None, result[1], [0])
        return result

    def replied(sock, *args, **kwargs):
        result = publish(sock, *args, **kwargs)
        if sock.published[-1] == PUSHALL:
            sock.deliver({'print': {'gcode_state': 'IDLE'}})
        packet = sock.published[-1][1].get('print', {})
        if packet.get('command') in ('ams_filament_setting', 'ams_get_rfid'):
            sock.deliver({'print': {**packet, 'result': 'success', 'reason': None}})
        return result

    monkeypatch.setattr(broker_socket, 'subscribe', subscribed)
    monkeypatch.setattr(broker_socket, 'publish', replied)
    return broker_socket


def test_ams_slot_configuration_sends_ams_filament_setting(cert_app, tray_broker):
    response = cert_app.put("/printers/301/ams/1/slots/2", headers=cert_app.roles["operator"],
                            json=TRAY_SETTINGS)
    assert response.status_code == 200, response.text
    assert tray_broker.instances[0].published == [(REQUEST_TOPIC, {"print": {
        "sequence_id": "0", "command": "ams_filament_setting", "ams_id": 1, "tray_id": 2,
        "tray_info_idx": "GFG02", "tray_color": "FF5500FF", "nozzle_temp_min": 230, "nozzle_temp_max": 260,
        "tray_type": "PETG", "setting_id": ""}})]
    assert "k" not in commands()[0][1]["print"]


def test_ams_slot_configuration_with_spool_updates_inventory_slot(cert_app, tray_broker, review_db):
    review_db.execute(text("INSERT INTO spools(id,filament_id,org_id,status) SELECT 41,id,1,'active' FROM filament_library LIMIT 1"))
    if review_db.execute(text("SELECT COUNT(*) FROM spools WHERE id=41")).scalar_one() == 0:
        review_db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(41,'Cert','Cert PETG','PETG')"))
        review_db.execute(text("INSERT INTO spools(id,filament_id,org_id,status) VALUES(41,41,1,'active')"))
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(301,6,'PLA')"))
    review_db.commit()
    response = cert_app.put("/printers/301/ams/1/slots/1", headers=cert_app.roles["admin"],
                            json={**TRAY_SETTINGS, "color": "#00FF00", "spool_id": 41})
    assert response.status_code == 200, response.text
    review_db.expire_all()
    row = review_db.execute(text("SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE printer_id=301 AND slot_number=6")).one()
    assert (str(row[0]).split(".")[-1].upper(), row[1], row[2]) == ("PETG", "#00FF00", 41)
    assert commands()[0][1]["print"]["tray_id"] == 1
    assert "k" not in commands()[0][1]["print"]


@pytest.mark.parametrize("invalid", [{"color": "red"}, {"nozzle_temp_min": -1},
                                     {"material": ""}, {"preset_id": "bad preset"},
                                     {"nozzle_temp_min": 261}])
def test_ams_slot_configuration_rejects_invalid_values_before_wire(cert_app, broker_socket, invalid):
    assert cert_app.put("/printers/301/ams/0/slots/0", headers=cert_app.roles["operator"],
                        json={**TRAY_SETTINGS, **invalid}).status_code == 422
    assert broker_socket.instances == []


@pytest.mark.parametrize("ams_id,slot_id", [(4, 0), (0, 4)])
def test_ams_slot_configuration_rejects_out_of_range_slot(cert_app, broker_socket, ams_id, slot_id):
    assert cert_app.put(f"/printers/301/ams/{ams_id}/slots/{slot_id}", headers=cert_app.roles["operator"],
                        json=TRAY_SETTINGS).status_code == 400
    assert broker_socket.instances == []


def test_ams_slot_configuration_requires_operator(cert_app, broker_socket):
    assert cert_app.put("/printers/301/ams/0/slots/0", headers=cert_app.roles["viewer"],
                        json=TRAY_SETTINGS).status_code == 403
    assert broker_socket.instances == []


@pytest.mark.parametrize("role", ["operator", "admin"])
def test_light_toggle_sends_chamber_ledctrl_and_flips_state(cert_app, broker_socket, review_db, role, monkeypatch):
    from threading import Lock
    from types import SimpleNamespace
    import time
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers import monitor_commands
    # The monitor owns the one permitted MQTT connection. Any extra session fails.
    transport = BambuPrinter(ip='192.0.2.31', serial=SERIAL, access_code=ACCESS)
    assert transport.connect()
    monitor = SimpleNamespace(_lock=Lock(), _bambu=transport, serial=SERIAL)
    import paho.mqtt.client as paho
    def no_extra_connection(*args, **kwargs):
        pytest.fail('Light command opened a second MQTT connection')
    monkeypatch.setattr(paho, 'Client', no_extra_connection)
    monkeypatch.setattr(monitor_commands, 'request_command', lambda pid, action, **kw:
        monitor_commands.execute({301: monitor}, dict(printer_id=pid, action=action,
            deadline=time.monotonic()+3, **kw)))
    review_db.execute(text("UPDATE printers SET lights_on=0 WHERE id=301"))
    review_db.commit()
    first = cert_app.post("/printers/301/lights", headers=cert_app.roles[role])
    assert first.status_code == 200 and first.json()["lights_on"] is True
    second = cert_app.post("/printers/301/lights", headers=cert_app.roles[role])
    assert second.status_code == 200 and second.json()["lights_on"] is False
    assert [body for _, body in commands()] == [
        {"system": {"sequence_id": "0", "command": "ledctrl", "led_node": "chamber_light", "led_mode": "on"}},
        {"system": {"sequence_id": "0", "command": "ledctrl", "led_node": "chamber_light", "led_mode": "off"}},
    ]
    assert len(broker_socket.instances) == 1
    transport.disconnect()
    review_db.expire_all()
    row = review_db.execute(text("SELECT lights_on,lights_toggled_at FROM printers WHERE id=301")).one()
    assert row[0] in (0, False) and row[1] is not None


def test_light_toggle_viewer_forbidden(cert_app, broker_socket):
    assert cert_app.post("/printers/301/lights", headers=cert_app.roles["viewer"]).status_code == 403
    assert broker_socket.instances == []


def test_foreign_org_printer_is_invisible_to_controls(cert_app, broker_socket, review_db):
    review_db.execute(text("UPDATE printers SET org_id=2 WHERE id=301"))
    review_db.commit()
    for endpoint, body, _ in CONTROL_CASES:
        assert cert_app.post(f"/printers/301/{endpoint}", headers=cert_app.roles["operator"], json=body).status_code == 404
    assert broker_socket.instances == []


@pytest.mark.parametrize('role', ['viewer','operator','admin'])
def test_skip_uses_only_monitor_client(cert_app, broker_socket, monkeypatch, role):
    import time
    from modules.printers import monitor_commands, print_objects
    from tests.test_contracts.test_monitor_command_channel import monitor
    mon, sent = monitor()
    monkeypatch.setattr(print_objects,'running_print_objects',lambda *a:dict(supported=True,
        print=dict(print_job_id=991,job_id=501),source='bambu_3mf',
        objects=[dict(id=str(i),state='printing',skippable=True) for i in (15,79,300)]))
    monkeypatch.setattr(monitor_commands,'request_command',lambda pid,action,**kw:
        monitor_commands.execute({301:mon},dict(printer_id=pid,action=action,deadline=time.monotonic()+3,**kw)))
    response=cert_app.post('/printers/301/skip-objects',headers=cert_app.roles[role],json=dict(print_job_id=991,object_ids=['15',79]))
    assert response.status_code==(403 if role=='viewer' else 200)
    assert broker_socket.instances==[]
    if role!='viewer':
        import json
        assert len(sent)==1
        assert json.loads(sent[0][0][1])=={'print':{'sequence_id':'0','command':'skip_objects','obj_list':[15,79]}}


def test_non_bambu_skip_is_structured_refusal(cert_app,broker_socket,review_db):
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(913,302,'running',CURRENT_TIMESTAMP)"))
    review_db.commit()
    response=cert_app.post('/printers/302/skip-objects',headers=cert_app.roles['operator'],json=dict(print_job_id=913,object_ids=[15]))
    assert response.status_code==409 and response.json()['error']['code']=='printer_type_unsupported'
    assert broker_socket.instances==[]


@pytest.mark.parametrize("printer_id,stored,reachable,foreign", [
    (301, True, True, False), (301, True, False, False),
    (302, True, True, False), (302, False, True, False), (301, True, True, True),
])
def test_clear_stored_error(cert_app, broker_socket, review_db, printer_id, stored, reachable, foreign):
    params = {"pid": printer_id}
    if stored:
        review_db.execute(text("UPDATE printers SET last_error_code='FAULT',last_error_message='Old message',"
                               "last_error_at='2026-01-01' WHERE id=:pid"), params)
    if foreign:
        review_db.execute(text("UPDATE printers SET org_id=2 WHERE id=:pid"), params)
    review_db.commit()
    query = text("SELECT last_error_code,last_error_message,last_error_at FROM printers WHERE id=:pid")
    before = review_db.execute(query, params).one()
    broker_socket.refuse = not reachable
    response = cert_app.post(f"/printers/{printer_id}/clear-errors", headers=cert_app.roles["operator"])
    assert response.status_code == (404 if foreign else 503 if not reachable else 200)
    after = review_db.execute(query, params).one()
    audit = review_db.execute(text("SELECT details FROM audit_logs WHERE action='printer.errors_cleared' "
                                   "AND entity_id=:pid"), params).scalars().all()
    if foreign or not reachable:
        assert after == before and audit == [] and commands() == []
        if not reachable:
            assert "stored error" in response.json()["detail"].lower()
        return
    assert after == (None, None, None)
    body = response.json()
    assert body["success"] and body["message"]
    assert body["stored_error_cleared"] is stored
    assert body["command_sent"] is (printer_id == 301)
    assert len(commands()) == int(body["command_sent"])
    assert [json.loads(row) for row in audit] == [{"error_code": before[0], "_writer": "system"}]


def test_fresh_repeat_hms_restores_cleared_error(cert_client, wire_monitor, review_db, monkeypatch):
    from core.db_utils import _CursorAdapter, _ConnectionAdapter
    from modules.notifications import error_handling
    from modules.printers import routes_controls
    from modules.printers.adapters import bambu
    from modules.printers.monitors import mqtt_printer
    monkeypatch.setattr(bambu, "time", mqtt_printer.time)
    monkeypatch.setattr(routes_controls, "_bambu_command_direct", lambda *_: True)
    alerts = []
    monkeypatch.setattr(error_handling, "dispatch_alert", lambda **kw: alerts.append(kw))
    _, sock, _, _ = wire_monitor
    packet = {"print": {"gcode_state": "IDLE", "hms": [{"attr": 0x03003100, "code": 0x00010001}]}}
    query = text("SELECT last_error_code,last_error_message FROM printers WHERE id=301")
    sock.deliver(packet)
    before = review_db.execute(query).one()
    assert before[0] == "03003100_00010001" and before[1]
    assert cert_client.post("/printers/301/clear-errors", headers=cert_client.roles["operator"]).status_code == 200
    assert review_db.execute(query).one() == (None, None)
    sock.deliver(packet, retain=True)
    assert review_db.execute(query).one() == (None, None)
    sock.deliver(packet)
    assert review_db.execute(query).one() == before
    assert len(alerts) == 1
    assert review_db.execute(text("SELECT count(*) FROM hms_error_history WHERE printer_id=301 AND code=:code"),
                             {"code": before[0]}).scalar_one() == 1

    # A second fresh packet between heartbeats needs no write transaction.
    statements = []
    execute = _CursorAdapter.execute
    commit = _ConnectionAdapter.commit

    def record_execute(cursor, statement, parameters=None):
        statements.append(statement.split()[0].upper())
        return execute(cursor, statement, parameters)

    def record_commit(connection):
        statements.append('COMMIT')
        return commit(connection)

    monkeypatch.setattr(_CursorAdapter, 'execute', record_execute)
    monkeypatch.setattr(_ConnectionAdapter, 'commit', record_commit)
    sock.deliver(packet)
    assert 'SELECT' in statements
    assert set(statements).isdisjoint({'BEGIN', 'INSERT', 'UPDATE', 'DELETE', 'COMMIT'})


def test_clear_preserves_fault_reported_during_command(cert_app, review_db, monkeypatch):
    from modules.printers import routes_controls
    review_db.execute(text("UPDATE printers SET last_error_code='FIRST' WHERE id=301"))
    review_db.commit()

    def report_new_fault(printer, command):
        review_db.execute(text("UPDATE printers SET last_error_code='SECOND' WHERE id=301"))
        review_db.commit()
        return True

    monkeypatch.setattr(routes_controls, "_bambu_command_direct", report_new_fault)
    response = cert_app.post("/printers/301/clear-errors", headers=cert_app.roles["operator"])
    assert response.status_code == 409
    assert review_db.execute(text("SELECT last_error_code FROM printers WHERE id=301")).scalar_one() == 'SECOND'
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='printer.errors_cleared'")).scalar_one() == 0


@pytest.mark.parametrize('body,addresses', [
    (None, [(unit, tray) for unit in range(2) for tray in range(4)] + [(128, 0)]),
    ({}, [(unit, tray) for unit in range(2) for tray in range(4)] + [(128, 0)]),
    ({'slot_number': 7}, [(1, 2)]),
    ({'slot_number': 17}, [(128, 0)]),
])
def test_tag_read_wire(cert_app, tray_broker, review_db, body, addresses):
    idle_slots(review_db, [17, *range(8, 0, -1)])
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'], json=body)
    assert response.status_code == 200 and response.json()['success']
    assert len(tray_broker.instances) == 1
    sock = tray_broker.instances[0]
    assert sock.disconnected and sock.loop_stopped
    ids = [data['print']['sequence_id'] for _, data in sock.published[1:]]
    assert len(set(ids)) == len(addresses)
    assert sock.published == [PUSHALL] + [(REQUEST_TOPIC, {'print': dict(command='ams_get_rfid', sequence_id=seq,
                                                           ams_id=unit, slot_id=slot)})
                              for seq, (unit, slot) in zip(ids, addresses)]
    expected = [body['slot_number']] if body else [*range(1, 9), 17]
    assert response.json()['slots'] == [dict(slot_number=n, result='accepted', reason=None) for n in expected]
    assert refresh_audit(review_db)[0][1]['slots'] == response.json()['slots']


@pytest.mark.parametrize('body,code', [
    ({'slot_number': True}, 422), ({'slot_number': '2'}, 422), ({'slot_number': 2.0}, 422),
    ({'slot_number': None}, 422), ({'slot': 2}, 422), ({'slot_number': 1}, 404),
])
def test_tag_read_only_known_slot_numbers(cert_app, broker_socket, review_db, body, code):
    idle_slots(review_db, [2])
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'], json=body)
    assert response.status_code == code
    assert not broker_socket.instances


@pytest.mark.parametrize('model', ['H3C', 'P3C'])
def test_no_tag_read_on_rack(cert_app, broker_socket, review_db, model):
    review_db.execute(text("UPDATE printers SET model=:model, machine_type=:model WHERE id=301"), {'model': model})
    idle_slots(review_db, [1])
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'])
    assert response.status_code == 409 and 'rack' in response.json()['detail']
    assert not broker_socket.instances


@pytest.mark.parametrize('when', ['before', 'recheck'])
@pytest.mark.parametrize('case', ['flag', 'nozzles', 'H3C-host', 'H3C-serial', 'P3C-host', 'P3C-serial'])
def test_tag_read_refuses_stored_rack_identity(cert_app, tray_broker, review_db, monkeypatch, when, case):
    from core import crypto
    from modules.printers.models import Printer

    idle_slots(review_db, [1])

    def identify():
        if case == 'flag':
            # This is a derived printer attribute, not a column.
            monkeypatch.setattr(Printer, 'unidentified_rack', True, raising=False)
            return
        with review_db.get_bind().begin() as conn:
            if case == 'nozzles':
                conn.execute(text("UPDATE printers SET model=NULL, machine_type=NULL, installed_nozzles=:rows "
                                  "WHERE id=301"), {'rows': json.dumps([{'id': n} for n in (16, 17, 18)])})
                return
            model, match = case.split('-')
            host = '192.0.2.31' if match == 'host' else '192.0.2.33'
            serial = SERIAL if match == 'serial' else 'OTHER'
            conn.execute(text("UPDATE printers SET api_type='bambu', model=:model, api_host=:host, api_key=:key "
                              "WHERE id=302"), dict(model=model, host=host, key=crypto.encrypt(f'{serial}|other')))

    if when == 'before':
        identify()
    else:
        publish = tray_broker.publish

        def change_during_status(sock, *args):
            result = publish(sock, *args)
            if sock.published[-1] == PUSHALL:
                identify()
            return result

        monkeypatch.setattr(tray_broker, 'publish', change_during_status)
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'])
    assert response.status_code == 409
    assert response.json()['detail'] == 'ODIN cannot read spool tags on a rack printer.'
    assert refresh_audit(review_db) == [('printer.ams_reread_refused', {
        '_writer': 'system', 'actor_token_id': None, 'reason': response.json()['detail'],
        'slots': [dict(slot_number=1, result='refused', reason=response.json()['detail'])]})]
    if when == 'before':
        assert not tray_broker.instances
    else:
        assert [sock.published for sock in tray_broker.instances] == [[PUSHALL]]


@pytest.mark.parametrize('change', ['state', 'job', 'report'])
def test_tag_read_rechecks_after_connect(cert_app, tray_broker, review_db, monkeypatch, change):
    idle_slots(review_db, [1, 2])
    subscribe = tray_broker.subscribe

    def start_print(sock, *args):
        result = subscribe(sock, *args)
        if change == 'report':
            sock.deliver({'print': {'gcode_state': 'RUNNING'}})
        else:
            with review_db.get_bind().begin() as conn:
                conn.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=301" if change == 'state' else
                                  "INSERT INTO jobs(item_name,printer_id,status) VALUES ('Started',301,'printing')"))
        return result

    monkeypatch.setattr(tray_broker, 'subscribe', start_print)
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'])
    assert response.status_code == 409 and not commands()
    assert [slot['result'] for slot in response.json()['slots']] == ['refused', 'refused']
    assert refresh_audit(review_db)[0][0] == 'printer.ams_reread_refused'


@pytest.mark.parametrize('case', ['refused', 'partial', 'starts_printing'])
def test_tag_read_results_and_no_tag_writes(cert_app, tray_broker, review_db, monkeypatch, case):
    idle_slots(review_db, [1, 2])
    publish = tray_broker.publish
    deliver = tray_broker.deliver

    def answer(sock, payload):
        packet = payload['print']
        if 'gcode_state' in packet:
            return deliver(sock, payload)
        if case == 'refused' or packet['slot_id'] == 1:
            packet.update(result='fail', reason='private tag value')
        packet.update(tag_uid='private tag value', tray_type='ABS')
        deliver(sock, payload)

    def send(sock, *args):
        result = publish(sock, *args)
        if case == 'starts_printing' and sock.published[-1] != PUSHALL:
            deliver(sock, {'print': {'gcode_state': 'RUNNING'}})
            deliver(sock, {'print': {'gcode_state': 'IDLE'}})
        return result

    monkeypatch.setattr(tray_broker, 'deliver', answer)
    monkeypatch.setattr(tray_broker, 'publish', send)
    response = cert_app.post('/printers/301/ams/refresh', headers=cert_app.roles['operator'])
    assert response.status_code == (409 if case == 'refused' else 200)
    assert response.json()['success'] is False
    assert len(commands()) == (1 if case == 'starts_printing' else 2)
    assert [slot['result'] for slot in response.json()['slots']] == [
        'refused' if case == 'refused' else 'accepted', 'refused']
    audit = refresh_audit(review_db)
    assert audit[0][1]['slots'] == response.json()['slots']
    assert 'private tag value' not in str(audit) + response.text
    assert review_db.execute(text("SELECT filament_type, tray_observation, assigned_spool_id "
                                  "FROM filament_slots WHERE printer_id=301")).all() == [('PLA', None, None)] * 2


@pytest.mark.parametrize('dialect', ['sqlite', 'postgres'])
def test_tag_io_outside_transactions(request, dialect, tray_broker, monkeypatch, fernet_env):
    from contextlib import nullcontext
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from core import crypto
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.printers import routes_ams_env
    from tests.test_contracts.test_education_review_workflow import review_session

    source = (nullcontext(request.getfixturevalue('review_db')) if dialect == 'sqlite'
              else review_session(request.getfixturevalue('native_pg')))
    with source as db:
        db.execute(text("UPDATE printers SET api_host='192.0.2.31', api_key=:key, shared=FALSE, "
                        "gcode_state='IDLE', last_seen=CURRENT_TIMESTAMP WHERE id=10"),
                   {'key': crypto.encrypt(f'{SERIAL}|{ACCESS}')})
        db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(10,2,'PLA')"))
        db.commit()
        engine = db.get_bind()

        def database():
            with Session(engine) as session:
                yield session

        app = FastAPI()
        app.include_router(routes_ams_env.router)
        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_user] = lambda: dict(id=3, role='admin', group_id=1)
        active = set()
        event.listen(engine, 'begin', active.add)
        event.listen(engine, 'commit', active.discard)
        event.listen(engine, 'rollback', active.discard)
        observed = []

        def record(method):
            original = getattr(tray_broker, method)

            def wrapper(sock, *args, **kwargs):
                observed.append((method, len(active)))
                return original(sock, *args, **kwargs)
            monkeypatch.setattr(tray_broker, method, wrapper)

        for method in ('connect', 'subscribe', 'publish', 'disconnect'):
            record(method)
        response = TestClient(app).post('/printers/10/ams/refresh')
        assert response.status_code == 200 and response.json()['success']
        assert observed == [(method, 0) for method in ('connect', 'subscribe', 'publish', 'publish', 'publish', 'disconnect')]


def test_only_currently_known_ams_units_are_addressed(cert_app, tray_broker, review_db):
    review_db.execute(text("UPDATE printers SET ams_reported_units=:report WHERE id=301"),
                      {'report': json.dumps({'units': [128]})})
    idle_slots(review_db, [1, 17])
    headers = cert_app.roles['operator']
    assert cert_app.post('/printers/301/ams/refresh', headers=headers, json={'slot_number': 1}).status_code == 404
    response = cert_app.post('/printers/301/ams/refresh', headers=headers)
    assert response.status_code == 200
    assert response.json()['slots'] == [dict(slot_number=17, result='accepted', reason=None)]
    assert len(commands()) == 1
