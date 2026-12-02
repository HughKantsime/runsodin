"""A simulated restart uses the fixture's clock regardless of module import time."""
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_contracts.test_economic_creator_wiring import creators
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_restart_ask_operator import case, start


@pytest.mark.parametrize('hours', [-3, 3], ids=['past', 'future'])
def test_restart_question_uses_fixture_clock(case, monkeypatch, hours):
    from modules.printers.monitors import mqtt_printer

    skewed_start = datetime.now(timezone.utc) + timedelta(hours=hours)
    monkeypatch.setattr(mqtt_printer, 'MONITOR_STARTED_AT', skewed_start)
    start(case)

    question = case.question()
    assert question is not None
    assert question['state'] == 'pending'
    assert question['print_job_id'] == 241
    assert question['monitor_started_at'] != skewed_start.isoformat()
