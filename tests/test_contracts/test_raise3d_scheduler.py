"""Automatic assignment, explicit targeting and dispatch all refuse Raise3D."""
from sqlalchemy import text

from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from modules.printers import support_levels
from modules.printers.dispatch_support import dispatch_unsupported_reason
from tests.test_contracts.test_cert_D_jobsB_scheduler import add_job, fleet, only_active, rows, run


def test_scheduler_skips_raise3d_even_with_spare_capacity(fleet):
    only_active(fleet, [11])
    fleet.execute(text("UPDATE printers SET api_type='raise3d' WHERE id=11"))
    add_job(fleet, 990)
    add_job(fleet, 991, target_filter='11')
    run(fleet)
    jobs = rows(fleet, [990, 991])
    assert jobs[990][:2] == jobs[991][:2] == ('pending', None)
    assert support_levels.dispatch_refusal(fleet, 11, 'raise3d') == support_levels.MONITOR_ONLY_REFUSAL
    assert dispatch_unsupported_reason({'api_type': ' Raise3D '}) == (
        'printer_dispatch_unsupported: ' + support_levels.MONITOR_ONLY_DETAIL)
