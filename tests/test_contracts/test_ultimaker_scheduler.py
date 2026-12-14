"""The scheduler only books connected printer types that can receive jobs."""
import json
import pytest
from modules.printers.dispatch_support import DISPATCH_API_TYPES, automatic_dispatch_unsupported_reason, dispatch_type_refusal, dispatch_unsupported_reason
from modules.printers import support_levels
from modules.printers.support_levels import MONITOR_ONLY_DETAIL, SUPPORTED, SUPPORT_TABLE, support_level
from tests.test_contracts.test_cert_D_jobsB_scheduler import fleet, add_job, only_active, rows, run
from tests.test_contracts.test_job_waiting_reason import reasons, JOBS_ONLY
from sqlalchemy import text
from sqlalchemy.orm import Session
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_product_bom_integrity import bom_client
from tests.test_contracts.test_order_production_behavior import production_order


def _assigned(db, order_id):
    with Session(db.get_bind()) as fresh:
        return {r[0] for r in fresh.execute(text(
            'SELECT printer_id FROM jobs WHERE order_item_id IN (SELECT id FROM order_items WHERE order_id=:o) '
            'AND printer_id IS NOT NULL'), {'o': order_id})}


def _run(db):
    from modules.jobs.scheduler import run_scheduler
    with Session(db.get_bind()) as session:
        run_scheduler(session)
        session.commit()


@pytest.mark.parametrize('api_type', ['ultimaker', 'elegoo_cc2'])
def test_no_dispatch_printer_gets_no_scheduled_work_even_with_opt_in(production_order, review_db, api_type):
    from modules.printers import support_levels
    from modules.printers.models import Printer
    client, identity, order_id = production_order
    # Only printer 10 has the colour the model needs, and it is an Ultimaker (Experimental, monitoring only).
    review_db.execute(text("UPDATE models SET color_requirements=:c WHERE id=101"), {'c': json.dumps({'1': {'color': 'red'}})})
    review_db.execute(text("UPDATE filament_slots SET color='white' WHERE printer_id=9"))
    review_db.execute(text("UPDATE filament_slots SET color='red' WHERE printer_id=10"))
    review_db.execute(text("UPDATE printers SET api_type=:kind WHERE id=10"), {'kind': api_type})
    review_db.commit()
    assert client.post(f'/orders/{order_id}/schedule').status_code == 200
    _run(review_db)
    assert 10 not in _assigned(review_db, order_id)

    # Even the separate sending opt-in must never grant automatic dispatch.
    with Session(review_db.get_bind()) as session:
        support_levels.set_experimental_enabled(session, session.get(Printer, 10), True, 3, send_jobs=api_type == 'elegoo_cc2')
        session.commit()
    review_db.execute(text("UPDATE jobs SET printer_id=NULL, status='pending', scheduled_start=NULL, scheduled_end=NULL, match_score=NULL "
                           "WHERE order_item_id IN (SELECT id FROM order_items WHERE order_id=:o)"), {'o': order_id})
    review_db.commit()
    _run(review_db)
    assert 10 not in _assigned(review_db, order_id)


def test_anycubic_lan_is_supported_but_cannot_receive_jobs():
    assert support_level('anycubic_lan') == SUPPORTED
    assert dispatch_unsupported_reason({'api_type': 'anycubic_lan'}) == 'printer_dispatch_unsupported: ' + MONITOR_ONLY_DETAIL


def test_cc2_supports_manual_dispatch_only():
    assert dispatch_type_refusal('elegoo_cc2') is None
    assert dispatch_unsupported_reason({'api_type': 'elegoo_cc2'}) is None
    assert 'only accepts jobs you send yourself' in automatic_dispatch_unsupported_reason({'api_type': 'elegoo_cc2'})


@pytest.mark.parametrize('api_type', sorted(SUPPORT_TABLE.keys() - DISPATCH_API_TYPES))
@pytest.mark.parametrize('moonraker_available', [False, True])
def test_jobs_wait_for_a_printer_that_can_receive_them(fleet, api_type, moonraker_available):
    from core.base import AlertType
    from modules.notifications.models import AlertPreference
    only_active(fleet, [11, 12] if moonraker_available else [11])
    fleet.execute(text('UPDATE printers SET api_type=:kind WHERE id=11'), {'kind': api_type})
    fleet.add(AlertPreference(user_id=1, alert_type=AlertType.QUEUE_SKIPPED, in_app=True))
    add_job(fleet, 990)
    add_job(fleet, 991, target_filter='11')
    run(fleet)
    jobs = rows(fleet, [990, 991])
    assert jobs[991][:2] == ('pending', None)
    waiting = reasons(fleet)
    assert waiting[991]['code'] == 'no_printer_can_run_it'
    assert waiting[991]['detail'] == dispatch_type_refusal(api_type).partition(': ')[2]
    assert reasons(fleet, JOBS_ONLY)[991] == {'code': 'no_printer_can_run_it'}
    if moonraker_available:
        assert jobs[990][:2] == ('scheduled', 12)
    else:
        assert jobs[990][:2] == ('pending', None)
        assert waiting[990]['code'] == 'no_printer_can_run_it'
        alert = fleet.execute(text("SELECT metadata_json FROM alerts WHERE job_id=990 "
                                  "AND alert_type='queue_skipped' AND user_id=1")).scalar_one()
        assert json.loads(alert)['reason'] == 'no_active_printers'


@pytest.mark.parametrize('api_type', sorted(kind for kind, caps in support_levels.GATED_CAPABILITIES.items()
                                            if support_levels.DISPATCH in caps))
@pytest.mark.parametrize('moonraker_available', [False, True])
def test_scheduler_respects_job_sending_opt_in(fleet, api_type, moonraker_available):
    from modules.printers.models import Printer
    only_active(fleet, [11, 12] if moonraker_available else [11])
    printer = fleet.get(Printer, 11)
    printer.api_type = api_type
    add_job(fleet, 990)
    add_job(fleet, 991, target_filter='11')
    add_job(fleet, 992, printer=11)
    run(fleet)
    jobs = rows(fleet, [990, 991, 992])
    assert jobs[990][:2] == (('scheduled', 12) if moonraker_available else ('pending', None))
    assert jobs[991][:2] == ('pending', None)
    assert jobs[992][:2] == ('pending', 11)
    waiting = reasons(fleet)
    assert waiting[992] == waiting[991] == {
        'code': 'no_printer_can_run_it',
        'detail': support_levels.experimental_capability_message(api_type, support_levels.DISPATCH),
    }
    assert reasons(fleet, JOBS_ONLY)[991] == {'code': 'no_printer_can_run_it'}
    support_levels.set_experimental_enabled(fleet, printer, True, 1)
    fleet.commit()
    assert reasons(fleet)[991] is None
    run(fleet)
    assert rows(fleet, [991])[991][:2] == ('scheduled', 11)


def test_manual_printer_remains_bookable(fleet):
    only_active(fleet, [11])
    fleet.execute(text('UPDATE printers SET api_type=NULL WHERE id=11'))
    add_job(fleet, 991, target_filter='11')
    run(fleet)
    assert rows(fleet, [991])[991][:2] == ('scheduled', 11)
