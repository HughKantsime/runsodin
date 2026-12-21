import hashlib
import json

import pytest

from modules.printers.monitors.mqtt_telemetry import STAGE_MAP, resolve_stage_label


@pytest.mark.parametrize('state, fallback', [
    ('RUNNING', 'Printing'),
    ('PREPARE', 'Preparing'),
    ('PAUSE', 'Paused'),
    ('IDLE', None),
    ('FINISH', None),
    ('FAILED', None),
    (None, None),
])
@pytest.mark.parametrize('code, label', [
    (0, None),
    (255, None),
    (-1, None),
    (2, 'Heatbed preheating'),
    (9, 'Scanning bed surface'),
    (10, 'Inspecting first layer'),
    (11, 'Identifying build plate'),
    (12, 'Calibrating Micro Lidar'),
    (13, 'Homing toolhead'),
    (14, 'Cleaning nozzle tip'),
    (29, 'Cooling chamber'),
    (47, 'Auto bed leveling (phase 1)'),
    (74, 'Checking heatbed surface for objects'),
    (82, 'Heatbed stabilizing'),
    (99, 'Stage 99'),
    (200, 'Stage 200'),
])
def test_bambu_stage_label(code, label, state, fallback):
    expected = 'Idle' if fallback is None else label or fallback
    assert resolve_stage_label(code, state) == expected


def test_bambu_stage_map_labels():
    for code, label in STAGE_MAP.items():
        assert isinstance(label, str) and label.strip()
        assert not label.startswith('Paused: ')
        if code in (0, -1, 255):
            assert label == 'Idle'
        else:
            assert label not in ('Idle', 'Offline')
    assert max(len(label) for label in STAGE_MAP.values()) <= 40


def test_bambu_stage_map_is_the_checked_table():
    # The table was checked code by code against Bambu Studio's get_stage_string on 2026-12-21.
    # A swap of two names passes every other test here; change this pin only with the maker's table open.
    table = json.dumps(sorted(STAGE_MAP.items())).encode()
    assert len(STAGE_MAP) == 81
    assert hashlib.sha256(table).hexdigest() == '35e22a1056916e67279964f495ed22a1ad4ef0f594d0a139f75cb5fc16d7adb5'
