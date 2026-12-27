"""Capture the real printer HTTP/WebSocket producer shapes consumed by the group A UI cert tests.

Producers: legacy Bambu monitor fed captured A1/H2D MQTT frames, Moonraker /
PrusaLink / Elegoo monitors fed protocol-accurate transport payloads, then
the real printer routers. Wall-clock timestamps are normalized to a fixed
base so the fixture is reproducible; every other value is as produced.

The spool-tray-identity spec clears stale RFID bindings after captured tray
swaps. PrintersCertA certifies the resulting unbound preset labels and warnings.
"""
import json
import os
from pathlib import Path

from sqlalchemy import text
from tests.test_telemetry.test_bundled_hms import lists

from tests.test_contracts.test_cert_A_harness import (  # noqa: F401
    ACCESS, SERIAL, broker_socket, cert_client, fernet_env, load_frames, replay, review_db, wire_monitor,
)
from tests.test_contracts.test_cert_A_protocols import (  # noqa: F401
    elegoo, moonraker, proto, prusalink, sdcp_frame,
)

FIXTURE = Path(__file__).resolve().parents[2] / "frontend/src/test-fixtures/cert-A-printers-wire.json"
BASE = "2026-10-14 12:00:00"
VOLATILE = {"last_seen", "loaded_at", "recorded_at", "occurred_at", "time", "installed_at", "removed_at", "created_at",
            "updated_at", "lights_toggled_at", "last_error_at", "nozzle_1_temp_observed_at", "nozzle_1_target_observed_at", "observed_at"}


def normalize(value, counter):
    # Observation ids are random, but their presence, shape and reuse are a
    # consumer contract. Canonicalize identities without dropping the field.
    if len(counter) == 1:
        counter.append({})
    if isinstance(value, dict) and value.get("telemetry_at"):
        value = {**value, "telemetry_at": BASE.replace(" ", "T") + "Z"}
    if isinstance(value, dict) and value.get("feeding_observed_at"):
        value = {**value, "feeding_observed_at": BASE.replace(" ", "T") + "Z"}
    if isinstance(value, dict) and value.get('observed_state') is not None:
        state = value['observed_state']
        assert len(state) == 32 and all(c in '0123456789abcdef' for c in state)
        identities = counter[1]
        value = {**value, 'observed_state': identities.setdefault(state, f'{len(identities) + 1:032x}')}
    if isinstance(value, dict):
        return {k: ((BASE.replace(" ", "T") if k in ("last_seen", "observed_at") else stamp(counter)) if k in VOLATILE and v
                    else normalize(v, counter)) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v, counter) for v in value]
    if isinstance(value, str) and value.startswith("gAAAA"):
        return "<fernet-ciphertext as returned by the API>"  # random IV per run
    return value


def differences(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b)) for d in differences(a.get(k), b.get(k), f"{path}.{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{path}[{i}]")]
    return [] if a == b else [(path, a, b)]


def stamp(counter):
    from datetime import datetime, timedelta
    counter[0] += 1
    return (datetime.fromisoformat(BASE) - timedelta(seconds=60 * (100 - counter[0]))).strftime("%Y-%m-%dT%H:%M:%S")


def test_capture_cert_A_printer_wire(cert_client, wire_monitor, proto, moonraker, prusalink, elegoo, review_db, lists):
    # Pin the offline catalog so a release data refresh cannot change this wire fixture.
    client = cert_client
    roles = client.roles
    monitor, sock, clock, events = wire_monitor
    # Bambu A1: captured frames through the active print (progress, speed, AMS, lights).
    frames = load_frames("bambu-a1-happy-path")
    start = next(i for i, (_, p) in enumerate(frames) if p.get("print", {}).get("gcode_state") == "RUNNING")
    replay(sock, clock, frames[: start + 600])
    # H2D HMS codes captured from a real failure, delivered to the same printer.
    hms = [p for _, p in load_frames("bambu-h2d-failure") if p.get("print", {}).get("hms")][0]
    clock[0] += 11
    sock.deliver({"print": {"hms": hms["print"]["hms"], "gcode_state": "RUNNING"}})
    # AMS 1 environment from a captured X1C report (AMS Lite on the A1 has no sensors).
    x1c = load_frames("bambu-x1c-ams-swap")[0][1]
    clock[0] += 301
    sock.deliver({"print": {"ams": x1c["print"]["ams"], "gcode_state": "RUNNING"}})
    import core.crypto as crypto
    review_db.execute(text("UPDATE printers SET tags='[\"farm-a\"]',model='A1',api_key=:k WHERE id=301"),
                      {"k": crypto.encrypt(f"{SERIAL}|{ACCESS}")})
    review_db.execute(text("UPDATE printers SET tags='[\"klipper\"]', nickname='Voron Workshop' WHERE id=401"))
    review_db.commit()
    # Other protocols: one printing observation each.
    moonraker.poll()
    prusalink.run(1)
    elegoo.push(sdcp_frame(print_status=8))
    nozzle = client.post("/printers/301/nozzle", headers=roles["operator"],
                         json={"nozzle_type": "hardened_steel", "nozzle_diameter": 0.4, "notes": ""})
    assert nozzle.status_code == 200, nozzle.text
    review_db.execute(text("UPDATE nozzle_lifecycle SET print_hours_accumulated=12.5,print_count=3 WHERE printer_id=301"))
    review_db.commit()

    from core import ws_hub
    from core.printer_live_values import LIVE_FIELDS
    watermark = ws_hub.current_event_id()
    for pid in (301, 401, 402, 403):
        stream = events if pid == 301 else proto.events
        latest = next(p for kind, p in reversed(stream) if kind == "printer_telemetry" and p["printer_id"] == pid)
        ws_hub.push_event("printer_telemetry", latest)
    frames, _ = ws_hub.read_events_since(watermark)
    snapshots = {f["data"]["printer_id"]: f["data"] for f in frames if f["type"] == "printer_telemetry"}

    printers = client.get("/printers", headers=roles["operator"])
    assert printers.status_code == 200, printers.text
    listed = {p["id"]: p for p in printers.json() if p["id"] in (301, 401, 402, 403)}
    assert set(listed) == {301, 401, 402, 403}
    omitted = {301: set(), 401: {"speed_level"}, 402: {"speed_level", "current_layer", "total_layers"},
               403: {"speed_level"}}
    for pid, row in listed.items():
        assert LIVE_FIELDS.keys() - snapshots[pid].keys() == omitted[pid]
        assert row["telemetry_at"] == snapshots[pid]["telemetry_at"]
        for key, field in LIVE_FIELDS.items():
            assert row[field] == snapshots[pid].get(key)
    assert snapshots[401]["speed_percent"] == snapshots[402]["speed_percent"] == snapshots[403]["speed_percent"] == 100
    assert listed[402]["layer_num"] is None and listed[402]["total_layer_num"] is None
    wire = {
        "scope": "Owned real-router responses after real monitor ingestion of captured Bambu A1/H2D MQTT frames "
                 "and protocol-accurate Moonraker/PrusaLink/SDCP payloads. Timestamps normalized: last_seen = "
                 f"{BASE} UTC (just reported), others whole minutes before it.",
        "printers": [listed[i] for i in (301, 401, 402, 403)],
        "telemetry_301": client.get("/printers/301/telemetry?hours=24", headers=roles["viewer"]).json(),
        "hms_301": client.get("/printers/301/hms-history?days=30", headers=roles["viewer"]).json(),
        "ams_environment_301": client.get("/printers/301/ams/environment?hours=24", headers=roles["viewer"]).json(),
        "nozzle_301": client.get("/printers/301/nozzle", headers=roles["viewer"]).json(),
        "nozzle_history_301": client.get("/printers/301/nozzle/history", headers=roles["viewer"]).json(),
        "ws_301": snapshots[301],
        "ws_other": {str(pid): snapshots[pid] for pid in (401, 402, 403)},
    }
    assert wire["telemetry_301"] and wire["hms_301"]["total"] == 5 and wire["ams_environment_301"]["units"]
    assert wire["ws_301"]["progress"] is not None and wire["ws_301"]["speed_percent"] is not None
    counter = [0]
    fixture = normalize(json.loads(json.dumps(wire)), counter)
    if FIXTURE.exists() and os.environ.get("CAPTURE") != "1":
        expected = json.loads(FIXTURE.read_text())
        # A missing optional count must not add even a null field to legacy slot payloads.
        for old, current in zip(expected['printers'], fixture['printers'], strict=True):
            assert json.dumps(old['filament_slots'], sort_keys=True) == json.dumps(current['filament_slots'], sort_keys=True)
        changed = differences(expected, fixture)
        assert not changed, f"Producer contract changed; reconcile the consumer explicitly: {changed[:10]}"
    else:
        assert os.environ.get("CAPTURE") == "1", f"{FIXTURE.name} is missing; capture it with CAPTURE=1"
        FIXTURE.write_text(json.dumps(fixture, indent=2) + "\n")
