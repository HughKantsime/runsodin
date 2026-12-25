"""Jobs routes package — assembles all sub-routers."""

from fastapi import APIRouter
from modules.jobs.recent_terminal import router as recent_terminal_router
from .jobs_bulk_creation import router as jobs_bulk_creation_router
from .jobs_crud import router as jobs_crud_router
from .jobs_lifecycle import router as jobs_lifecycle_router
from .jobs_agent import router as jobs_agent_router
from .presets import router as presets_router

from .serial_sequences import router as serial_sequences_router
from .traceability import router as traceability_router
from .traceability_fields import router as traceability_fields_router

router = APIRouter()
router.include_router(serial_sequences_router)
router.include_router(traceability_router)
router.include_router(traceability_fields_router)
router.include_router(recent_terminal_router)
# Register static bulk creation paths before the /jobs/{job_id} routes.
router.include_router(jobs_bulk_creation_router)
router.include_router(jobs_crud_router)
router.include_router(jobs_lifecycle_router)
# jobs_agent: agent-surface retrofits (cancel/approve/reject) — split out
# from jobs_lifecycle in v1.9.0 Phase 2 to stay under the 700-line cap.
router.include_router(jobs_agent_router)
router.include_router(presets_router)

from .dispatch_status import router as dispatch_status_router
router.include_router(dispatch_status_router)

from modules.jobs.no_start import router as no_start_router
router.include_router(no_start_router)

from .cost import router as cost_router
router.include_router(cost_router)

from .cheapest_start import router as cheapest_start_router
router.include_router(cheapest_start_router)

from modules.jobs.outcome_correction import router as outcome_correction_router
router.include_router(outcome_correction_router)

from .print_failure import router as print_failure_router
router.include_router(print_failure_router)
