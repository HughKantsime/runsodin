import pytest

from modules.printers.monitors.mqtt_telemetry import resolve_stage_label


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
    (14, 'Printing'),
    (2, 'Heatbed preheating'),
    (99, 'Stage 99'),
])
def test_bambu_stage_label(code, label, state, fallback):
    expected = 'Idle' if fallback is None else label or fallback
    assert resolve_stage_label(code, state) == expected
