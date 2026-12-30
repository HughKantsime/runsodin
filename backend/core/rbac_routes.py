"""O.D.I.N. — which API routes each Settings > Permissions key governs.

This module is the source of truth for server-side enforcement of the role
permission matrix (core.rbac_policy). Every action key maps to the routes that
perform that action; each of those routes declares
``core.rbac.require_action(<key>)``, and every page key that has page-only
read endpoints maps to them (``core.rbac.require_page(<page>)``).
tests/test_contracts/test_rbac_matrix_enforcement.py checks the map against
the live route table: every key is mapped, every mapped route carries its
dependency, and every write route under /api is either mapped or listed in
WRITE_EXEMPTIONS with a reason.

Rules the dependencies apply (core.rbac):
* the caller's role must be listed for the key in the effective matrix
  (stored overrides on top of the defaults), read on every request;
* the platform superadmin (admin with no organization) always passes, so the
  install owner cannot be locked out;
* API tokens are checked against the owning user's role, and their scopes
  still apply;
* background jobs, monitors and the CLI have no request principal and are
  not affected.

Paths are the /api paths; the /api/v1 aliases share the same route handlers.
"""

# Slicer clients authenticate in the handler so refusals stay readable in the slicer.
SLICER_ROUTES = (("GET", "/slicer/api/version"), ("POST", "/slicer/api/files/local"))

# Documentation has the API perimeter check and no role requirement.
API_DOCS_ROUTES = (("GET", "/api/docs"), ("GET", "/api/v1/docs"),
                   ("GET", "/api/redoc"), ("GET", "/api/v1/redoc"))

ACTION_ROUTES: dict[str, list[tuple[str, str]]] = {
    "education.training_read": [("GET", "/api/education/cost-centers/{center_id}/trainings"), ("GET", "/api/education/trainings/{training_id}/records")],
    "education.training_take": [("POST", "/api/education/trainings/{training_id}/quiz")],
    "education.training_manage": [("POST", "/api/education/cost-centers/{center_id}/trainings"), ("PUT", "/api/education/trainings/{training_id}"), ("POST", "/api/education/trainings/{training_id}/students/{user_id}/signoff"), ("POST", "/api/education/trainings/{training_id}/students/{user_id}/revoke")],
    "education.classes_read": [('GET', '/api/education/program-reports/options'), ('GET', '/api/education/program-reports'), ('GET', '/api/education/classes'), ('GET', '/api/education/classes/portfolio'), ('GET', '/api/education/classes/portfolio/{submission_id}/thumbnail'), ('GET', '/api/education/classes/{class_id}/roster'), ('GET', '/api/education/classes/{class_id}/assignments'), ('GET', '/api/education/classes/assignments/{assignment_id}/submissions')],
    "education.classes_manage": [('GET', '/api/education/program-reports/classes/{class_id}'), ('PUT', '/api/education/program-reports/classes/{class_id}/marks/{user_id}'), ('PUT', '/api/education/program-reports/classes/{class_id}/instructor-hours'), ('POST', '/api/education/classes'), ('PUT', '/api/education/classes/{class_id}'), ('POST', '/api/education/classes/{class_id}/assignments'), ('PUT', '/api/education/classes/{class_id}/assignments/{assignment_id}')],
    "education.roster_manage": [("GET", "/api/education/roster"), ("PUT", "/api/education/roster"),
        ("POST", "/api/education/roster/{connection_id}/connect"), ("GET", "/api/education/roster/{connection_id}/courses"),
        ("POST", "/api/education/roster/{connection_id}/preview"), ("POST", "/api/education/roster/{connection_id}/import"),
        ("POST", "/api/education/roster/{connection_id}/tombstones/clear")],
    "education.classes_submit": [('POST', '/api/education/classes/assignments/{assignment_id}/submissions')],
    "education.classes_assess": [('PUT', '/api/education/classes/assignments/{assignment_id}/submissions/{submission_id}')],

    "jobs.traceability": [("GET", "/api/orders/packing-reference"), ("POST", "/api/serials/{serial}/pack"), ("DELETE", "/api/serials/{serial}/pack"), ("GET", "/api/serials/labels/designs"), ("GET", "/api/serials/labels/render"), ("GET", "/api/jobs/{job_id}/serials"), ("GET", "/api/serials/{serial}"), ("GET", "/api/jobs/{job_id}/traceability"), ("GET", "/api/jobs/{job_id}/certificate"), ("GET", "/api/jobs/{job_id}/certificate.sig"), ("GET", "/api/jobs/traceability/export")],
    "jobs.inspect": [("PUT", "/api/jobs/{job_id}/inspection"), ("PUT", "/api/jobs/{job_id}/traceability/fields")],
    "jobs.traceability_fields": [("GET", "/api/jobs/traceability/fields"), ("PUT", "/api/jobs/traceability/fields")],
    "jobs.deliver": [("POST", "/api/jobs/{job_id}/deliver")],
    "jobs.inspection_policy": [("POST", "/api/serials/labels/designs"), ("PUT", "/api/serials/labels/designs/{design_id}"), ("DELETE", "/api/serials/labels/designs/{design_id}"), ("POST", "/api/serials/labels/preview"), ("GET", "/api/serial-sequences"), ("POST", "/api/serial-sequences"), ("PUT", "/api/serial-sequences/{sequence_id}"), ("POST", "/api/serial-sequences/preview"), ("GET", "/api/jobs/traceability/policies"), ("PUT", "/api/jobs/traceability/policies")],
    "printers.answer_restart_question": [("POST", "/api/printers/{printer_id}/dispatch-recovery/restart-question")],
    "printers.power_attest": [("POST", "/api/printers/{printer_id}/plug/blockers/{operation}/attest")],
    "printers.dispatch_recovery": [("POST", "/api/printers/{printer_id}/dispatch-recovery/" + action) for action in ("hold", "reconcile-retain", "release")],
    "users.restore_superadmin": [("POST", "/api/users/{user_id}/restore-superadmin")],
    "education.reorder": [("PATCH", "/api/education/queues/jobs/{printer_id}/order")],
    "products.square_manage": [
        ("PUT", "/api/products/square/activation"),
        ("PUT", "/api/products/{product_id}/square/baseline"),
        ("POST", "/api/products/batches/additions/{addition_id}/baseline-review"),
        ("PUT", "/api/products/square"),
        ("DELETE", "/api/products/square"),
        ("PUT", "/api/products/{product_id}/square"),
        ("DELETE", "/api/products/{product_id}/square"),
    ],
    "products.square_send": [
        ("POST", "/api/products/batches/additions/{addition_id}/send"),
    ],
    "products.square_settle": [
        ("POST", "/api/products/batches/additions/{addition_id}/settle"),
    ],
    "products.recipes": [
        ("POST", "/api/products/production/recipes"),
        ("POST", "/api/products/production/outside-prints/{print_job_id}/qualify-and-bind"),
    ],
    "products.outside_prints": [("POST", "/api/products/production/outside-prints/{print_job_id}/bind")],
    "products.inspections": [
        ("POST", "/api/products/production/inspections"),
        ("POST", "/api/products/production/additions/{addition_id}/check"),
    ],
    "products.operations": [
        ("PUT", "/api/products/production/operations/kit"),
        ("PUT", "/api/products/production/operations/events"),
        ("PUT", "/api/products/production/operations/events/{event_id}/packing/{item_id}"),
        ("PUT", "/api/products/production/operations/capacity"),
    ],
    "products.materials_manage": [
        ("POST", "/api/consumables/purchases/materials"),
        ("POST", "/api/consumables/purchases/adopt"),
        ("POST", "/api/consumables/purchases/mappings"),
    ],
    "products.materials_preview": [
        ("POST", "/api/consumables/purchases/preview"),
        ("POST", "/api/consumables/purchases/email/preview"),
    ],
    "products.materials_receive": [
        ("POST", "/api/consumables/purchases/lines"),
        ("POST", "/api/consumables/purchases/receipts"),
    ],
    "products.finishing": [
        ("POST", "/api/products/production/components"),
        ("POST", "/api/products/production/finishing"),
    ],
    "products.assortment": [
        ("PUT", "/api/products/production/assortment/{product_id}"),
    ],
    "products.assortment_preview": [
        ("POST", "/api/products/production/assortment/{product_id}/preview"),
        ("GET", "/api/production/replenishment"),
        ("POST", "/api/production/replenishment/queue"),
    ],
    "settings.edit": [
        ("PUT", "/api/config/pause-reminders"),
        ("DELETE", "/api/education/term-retention/{term_id}"),
        ("GET", "/api/education/term-retention"),
        ("POST", "/api/education/term-retention"),
        ("GET", "/api/education/term-retention/{term_id}/dry-run"),
        ("POST", "/api/education/term-retention/{term_id}/purge"),
        ("POST", "/api/education/term-retention/{term_id}/anonymize"),
        ("POST", "/api/education/term-retention/erasures/{user_id}/resume"),
        ("POST", "/api/backups/{filename}/acknowledge"),
        ("POST", "/api/admin/support-bundle/acknowledge"),
        ("POST", "/api/controlled-parts/audiences"),
        ("PUT", "/api/controlled-parts/audiences/{audience_id}"),
        ("DELETE", "/api/controlled-parts/audiences/{audience_id}"),
        ("PUT", "/api/config/require-job-approval"),
        ("PUT", "/api/config/require-mfa"),
        ("PUT", "/api/settings/energy-rate"),
        ("PUT", "/api/settings/energy-tariff"),
        ("PUT", "/api/pricing-config"),
        ("PUT", "/api/orders/finance-settings"),
        ("PUT", "/api/orders/invoice-tax"),
        ("POST", "/api/setup/network"),
        ("PATCH", "/api/printers/{printer_id}/vision"),
    ],
    "jobs.submit": [
        ("POST", "/api/jobs"),
        ("POST", "/api/models/{model_id}/schedule"),
    ],
    "jobs.create": [
        ("POST", "/api/jobs/batch"),
        ("POST", "/api/jobs/bulk"),
        ("POST", "/api/jobs/{job_id}/repeat"),
        ("POST", "/api/presets"),
        ("POST", "/api/presets/{preset_id}/schedule"),
        ("POST", "/api/scheduler/run"),
        ("POST", "/api/prints"),
        ("POST", "/api/archives/{archive_id}/reprint"),
    ],
    "jobs.edit": [("POST", "/api/controlled-parts/retention/acknowledge"), ("PUT", "/api/controlled-parts/jobs/{identifier}"),
        ("PATCH", "/api/jobs/{job_id}"),
        ("POST", "/api/jobs/bulk-update"),
        ("PATCH", "/api/jobs/reorder"),
        ("PATCH", "/api/jobs/{job_id}/failure"),
        ("POST", "/api/jobs/{job_id}/link-print"),
        ("POST", "/api/jobs/{job_id}/reset"),
        ("POST", "/api/jobs/{job_id}/outcome"),
        ("POST", "/api/print-jobs/{print_id}/outcome"),
        ("POST", "/api/print-jobs/{print_id}/mark-failed"),
        ("POST", "/api/print-jobs/{print_id}/undo-failure"),
    ],
    "jobs.cancel": [("POST", "/api/jobs/{job_id}/cancel"), ("POST", "/api/jobs/{job_id}/dispatch-attempts/no-start")],
    "jobs.delete": [
        ("DELETE", "/api/jobs/{job_id}"),
        ("DELETE", "/api/presets/{preset_id}"),
    ],
    "jobs.start": [
        ("POST", "/api/jobs/{job_id}/start"),
        ("POST", "/api/jobs/{job_id}/dispatch"),
        ("POST", "/api/printers/{printer_id}/start-next"),
    ],
    "jobs.complete": [
        ("POST", "/api/jobs/{job_id}/complete"),
        ("POST", "/api/jobs/{job_id}/fail"),
    ],
    "jobs.approve": [("POST", "/api/jobs/{job_id}/approve")],
    "jobs.reject": [("POST", "/api/jobs/{job_id}/reject")],
    "jobs.resubmit": [("POST", "/api/jobs/{job_id}/resubmit")],
    "printers.add": [("POST", "/api/printers"), ("POST", "/api/printers/discover/moonraker")],
    "printers.edit": [
        ("PATCH", "/api/printers/{printer_id}"),
        ("POST", "/api/printers/test-connection"),
        ("POST", "/api/printers/{printer_id}/camera/rediscover"),
        ("POST", "/api/bambu/test-connection"),
        ("PATCH", "/api/cameras/{printer_id}/toggle"),
        ("POST", "/api/printers/{printer_id}/clear-errors"),
        ("POST", "/api/printers/{printer_id}/fan"),
        ("POST", "/api/printers/{printer_id}/lights"),
        ("POST", "/api/printers/{printer_id}/pause"),
        ("POST", "/api/printers/{printer_id}/resume"),
        ("POST", "/api/printers/{printer_id}/stop"),
        ("POST", "/api/printers/{printer_id}/speed"),
        ("POST", "/api/printers/{printer_id}/skip-objects"),
        ("POST", "/api/profiles/{profile_id}/apply"),
        ("POST", "/api/printers/{printer_id}/plate-cleared"),
        ("POST", "/api/printers/{printer_id}/ams/refresh"),
        ("POST", "/api/printers/{printer_id}/ams/{unit}/drying/start"),
        ("POST", "/api/printers/{printer_id}/ams/{unit}/drying/stop"),
        ("PUT", "/api/printers/{printer_id}/ams/{ams_id}/slots/{slot_id}"),
        ("POST", "/api/printers/{printer_id}/nozzle"),
        ("PATCH", "/api/printers/{printer_id}/nozzle/{nozzle_id}/retire"),
        ("POST", "/api/printers/{printer_id}/sync-ams"),
        ("POST", "/api/printers/{printer_id}/bambu/sync-ams"),
        ("PUT", "/api/printers/{printer_id}/plug"),
        ("POST", "/api/printers/{printer_id}/plug/test"),
        ("DELETE", "/api/printers/{printer_id}/plug"),
    ],
    "printers.delete": [("DELETE", "/api/printers/{printer_id}")],
    "printers.slots": [
        ("PATCH", "/api/printers/{printer_id}/slots/{slot_number}"),
        ("GET", "/api/printers/{printer_id}/slots/{slot_number}/sealed-matches"),
        ("GET", "/api/printers/{printer_id}/slots/{slot_number}/uncharged-prints"),
        ("POST", "/api/printers/{printer_id}/slots/{slot_number}/assign"),
        ("POST", "/api/printers/{printer_id}/slots/{slot_number}/confirm"),
        ("POST", "/api/printers/{printer_id}/slots/{slot_number}/confirm-identity"),
        ("PATCH", "/api/printers/{printer_id}/slots/{slot_number}/manual-assign"),
        ("POST", "/api/filament-slots"),
    ],
    "printers.reorder": [("POST", "/api/printers/reorder")],
    "printers.plug": [
        ("POST", "/api/printers/{printer_id}/plug/on"),
        ("POST", "/api/printers/{printer_id}/plug/off"),
        ("POST", "/api/printers/{printer_id}/plug/toggle"),
    ],
    "models.create": [
        ("POST", "/api/models"),
        ("POST", "/api/models/{model_id}/revisions"),
    ],
    "models.edit": [("PUT", "/api/controlled-parts/files/{identifier}"),
        ("PATCH", "/api/print-files/{file_id}/name"),
        ("POST", "/api/models/{model_id}/hide"),
        ("PATCH", "/api/models/{model_id}"),
        ("POST", "/api/models/{model_id}/revisions/{rev_number}/revert"),
    ],
    "models.delete": [
        ("DELETE", "/api/models/{model_id}"),
        ("DELETE", "/api/models/{model_id}/variants/{variant_id}"),
    ],
    "archives.correct_filament": [
        ("GET", "/api/archives/{archive_id}/filament-correction"),
        ("POST", "/api/archives/{archive_id}/correct-filament"),
        ("POST", "/api/archives/{archive_id}/undo-filament-correction"),
    ],
    "plate_plans.manage": [
        ("GET", "/api/print-files/{file_id}/footprints"),
        ("POST", "/api/plate-plans"),
        ("GET", "/api/plate-plans"),
        ("GET", "/api/plate-plans/{plan_id}"),
        ("PUT", "/api/plate-plans/{plan_id}"),
        ("DELETE", "/api/plate-plans/{plan_id}"),
        ("GET", "/api/plate-plans/{plan_id}/plan.json"),
        ("GET", "/api/plate-plans/{plan_id}/plates/{n}/project.3mf"),
        ("POST", "/api/plate-plans/{plan_id}/plates/{n}/sliced"),
        ("DELETE", "/api/plate-plans/{plan_id}/plates/{n}/sliced"),
    ],
    "archives.settle_filament": [
        ("POST", "/api/archives/{archive_id}/settle-filament"),
        ("POST", "/api/archives/{archive_id}/accept-filament-shortfall"),
        ("GET", "/api/archives/{archive_id}/filament-shortfall-options"),
        ("POST", "/api/archives/{archive_id}/move-filament-shortfall"),
    ],
    "spools.edit": [
        ("PUT", "/api/spools/locations/order"),
        ("POST", "/api/spools/locations/rename"),
        ("POST", "/api/spools/rfid-onboarding/{spool_id}/merge"),
        ("POST", "/api/spools/rfid-onboarding/{spool_id}/undo-binding"),
        ("POST", "/api/spools/receive"),
        ("POST", "/api/spools/{spool_id}/seal"),
        ("DELETE", "/api/spools/{spool_id}/seal"),
        ("POST", "/api/spools/receive/bulk"),
        ("PUT", "/api/spools/reorder-policy"),
        ("POST", "/api/spools"),
        ("POST", "/api/spools/bulk-update"),
        ("POST", "/api/spools/scan-assign"),
        ("PATCH", "/api/spools/{spool_id}"),
        ("POST", "/api/spools/{spool_id}/dry"),
        ("POST", "/api/spools/{spool_id}/load"),
        ("POST", "/api/spools/{spool_id}/unload"),
        ("PATCH", "/api/spools/{spool_id}/use"),
        ("POST", "/api/spools/{spool_id}/use"),
        ("POST", "/api/spools/{spool_id}/weigh"),
        ("POST", "/api/filaments"),
        ("POST", "/api/filaments/import-bambu"),
        ("POST", "/api/filaments/open-catalogue/upload"),
        ("POST", "/api/filaments/open-catalogue/fetch"),
        ("DELETE", "/api/filaments/open-catalogue"),
        ("GET", "/api/filaments/open-catalogue/search"),
        ("POST", "/api/filaments/open-catalogue/add"),
        ("POST", "/api/printers/{printer_id}/slots/{slot_number}/catalogue"),
        ("PATCH", "/api/filaments/{filament_id}"),
        ("DELETE", "/api/filaments/{filament_id}"),
        ("POST", "/api/spoolman/sync"),
        ("POST", "/api/spoolman/import/preview"),
        ("POST", "/api/spoolman/import"),
        ("POST", "/api/spools/labels/designs"),
        ("PUT", "/api/spools/labels/designs/{design_id}"),
        ("DELETE", "/api/spools/labels/designs/{design_id}"),
        ("POST", "/api/spools/labels/preview"),
        ("POST", "/api/custom-fields"),
        ("PUT", "/api/custom-fields/order"),
        ("PATCH", "/api/custom-fields/{field_id}"),
        ("DELETE", "/api/custom-fields/{field_id}"),
        ("POST", "/api/spools/{spool_id}/tags"),
        ("DELETE", "/api/spools/{spool_id}/tags/{uid}"),
        ("POST", "/api/tags/scan"),
        ("POST", "/api/tags/create-from-scan"),
        ("GET", "/api/tags/last-scan"),
    ],
    "spools.delete": [("DELETE", "/api/spools/{spool_id}")],
    "timeline.move": [("PATCH", "/api/jobs/{job_id}/move")],
    "models.plates": [("GET", "/api/models/{model_id}/plates")],
    "upload.upload": [
        ("POST", "/api/print-files/upload"), ("GET", "/api/library/folders"),
        ("GET", "/api/library/folders/{folder_id}/browse"), ("POST", "/api/library/folders/{folder_id}/files"),
    ],
    "upload.schedule": [("POST", "/api/print-files/{file_id}/schedule")],
    "upload.delete": [("DELETE", "/api/print-files/{file_id}")],
    "maintenance.log": [("POST", "/api/maintenance/logs")],
    "maintenance.tasks": [
        ("POST", "/api/maintenance/tasks"),
        ("PATCH", "/api/maintenance/tasks/{task_id}"),
    ],
    "orders.shopify_manage": [
        ("PUT", "/api/store-orders/shopify/connection"),
        ("DELETE", "/api/store-orders/shopify/connection"),
        ("PUT", "/api/store-orders/shopify/mapping"),
        ("DELETE", "/api/store-orders/shopify/mapping"),
    ],
    "orders.create": [
        ("POST", "/api/store-orders/shopify/import"),
        ("POST", "/api/orders"),
        ("POST", "/api/orders/{order_id}/items"),
        ("POST", "/api/orders/{order_id}/schedule"),
        ("POST", "/api/orders/{order_id}/queue-owed"),
    ],
    "orders.edit": [
        ("PUT", "/api/orders/{order_id}/show-fulfillment"),
        ("PUT", "/api/orders/{order_id}/show-fulfillment/shipping"),
        ("PATCH", "/api/orders/{order_id}"),
        ("PATCH", "/api/orders/{order_id}/items/{item_id}"),
    ],
    "orders.delete": [
        ("DELETE", "/api/orders/{order_id}"),
        ("DELETE", "/api/orders/{order_id}/items/{item_id}"),
    ],
    "orders.ship": [
        ("POST", "/api/serials/{serial}/pack"), ("DELETE", "/api/serials/{serial}/pack"),
        ("POST", "/api/orders/{order_id}/show-fulfillment/dispatch"),
        ("PATCH", "/api/orders/{order_id}/ship"),
        ("POST", "/api/orders/{order_id}/items/{item_id}/confirm-production"),
    ],
    "products.create": [
        ("POST", "/api/products"),
        ("POST", "/api/products/{product_id}/components"),
        ("POST", "/api/products/{product_id}/consumables"),
        ("POST", "/api/consumables"),
    ],
    "products.edit": [
        ("PATCH", "/api/products/{product_id}"),
        ("DELETE", "/api/products/{product_id}/components/{component_id}"),
        ("DELETE", "/api/products/{product_id}/consumables/{consumable_link_id}"),
        ("PATCH", "/api/consumables/{consumable_id}"),
        ("POST", "/api/consumables/{consumable_id}/adjust"),
    ],
    "products.delete": [
        ("DELETE", "/api/products/{product_id}"),
        ("DELETE", "/api/consumables/{consumable_id}"),
    ],
    "alerts.read": [
        ("PATCH", "/api/alerts/{alert_id}/read"),
        ("POST", "/api/alerts/mark-all-read"),
        ("PATCH", "/api/alerts/{alert_id}/dismiss"),
    ],
}

# PATCH /api/jobs/{job_id}: callers without jobs.edit but with jobs.resubmit may
# only correct their own rejected submission (the handler enforces the limit).
ACTION_FALLBACKS: dict[tuple[str, str], str] = {
    ("PATCH", "/api/jobs/{job_id}"): "jobs.resubmit",
}

# Fixed-role reads with side effects, deliberately not delegable via the matrix.
ROLE_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/store-orders/shopify/status"): "viewer",
    ("GET", "/api/store-orders/shopify/lines"): "viewer",
    ("GET", "/api/orders/packing-reference"): "viewer",
    ("GET", "/api/orders/invoice-tax"): "admin",
    ("GET", "/api/orders/{order_id}/tag"): "viewer",
    ("GET", "/api/orders/{order_id}/owed"): "viewer",
    ("GET", "/api/spools/labels/designs"): "viewer",
    ("GET", "/api/spools/labels/render"): "viewer",
    ("GET", "/api/spoolman/deliveries"): "viewer",
    ("GET", "/api/spoolman/deliveries/{spool_id}"): "viewer",
    ("GET", "/api/spools/groups"): "viewer",
    ("GET", "/api/spools/{spool_id}/history"): "viewer",
    ("GET", "/api/spools/locations"): "viewer",
    ("GET", "/api/alert-preferences/first-layer-support"): "viewer",
    ("GET", "/api/inventory/search"): "viewer",
    ("GET", "/api/visits/next"): "viewer",
    ("GET", "/api/archives/settlement-queue"): "viewer",
    ("GET", "/api/timelapses/{timelapse_id}/poster"): "viewer",
    ("HEAD", "/api/timelapses/{timelapse_id}/poster"): "viewer",
    ("GET", "/api/settings/energy-tariff"): "viewer",
    ("GET", "/api/jobs/{job_id}/cheapest-start"): "viewer",
    ("GET", "/api/filaments/export"): "viewer",
    ("GET", "/api/export/maintenance-logs"): "operator",
    ("GET", "/api/system/license-server-status"): "admin",
}

# Server read endpoints that exist only to feed one page.
PAGE_ROUTES: dict[str, list[tuple[str, str]]] = {
    "timeline": [("GET", "/api/timeline")],
    "analytics": [
        ("GET", "/api/analytics"),
        ("GET", "/api/analytics/failures"),
        ("GET", "/api/analytics/time-accuracy"),
    ],
    "education_reports": [("GET", "/api/education/usage-report")],
}

# Settings sections enforce admin or superadmin reads. User administration reads
# require admin. GET /api/audit-logs, /api/audit-logs/verify,
# /api/export/audit-logs/jsonl and /api/settings/siem require platform superadmin.
# The Branding page redirects to Settings. GET /api/branding is public for login and invoices.
LOCKED_PAGES = {
    "settings": "Only administrators can open Settings",
    "admin": "Only administrators can open user administration",
    "audit": "Only platform administrators can open the audit log",
    "branding": "Only administrators can open Branding in Settings",
}

# Page keys whose data comes only from shared endpoints (used by other pages,
# the header, the sidebar or the native apps). Those endpoints stay governed by
# their action/role checks; the page key is enforced by the frontend RoleGate.
PAGE_SHARED: dict[str, str] = {
    "dashboard": "GET /api/stats, /api/jobs and /api/printers also feed the sidebar, Timeline and native apps",
    "jobs": "GET /api/jobs also feeds the dashboard, Timeline and native apps",
    "printers": "GET /api/printers also feeds every page that picks a printer",
    "models": "GET /api/models also feeds Upload, scheduling and orders",
    "spools": "GET /api/spools also feeds printer slot assignment. GET /api/filaments/open-catalogue serves Settings and inventory with viewer access.",
    # GET /api/cameras/{printer_id}/snapshot and /mjpeg share viewer + read:printers
    # checks with /stream and /health. These reads have no separate ACTION_ROUTES permission.
    "cameras": "Camera endpoints, including GET /api/cameras/{printer_id}/health, also feed printer cards and the TV dashboard",
    "calculator": "GET /api/pricing-config and model cost also feed models and orders",
    "upload": "the page only writes (upload.upload / upload.schedule / upload.delete)",
    "maintenance": "GET /api/maintenance/status also feeds the dashboard widget",
    **LOCKED_PAGES,
    "education": "Education reads are governed by Education workflow principals",
    "orders": "GET /api/orders also feeds global search and products",
    "products": "GET /api/products also feeds orders and global search",
    "alerts": "GET /api/alerts also feeds the header alert bell on every page",
}

_SUPERADMIN = "platform superadmin only (stricter than any matrix key)"
_SELF = "self-service on the caller's own account, credentials or devices"
_PUBLIC = "public or setup-flow route (no matrix role applies)"
_EDU = "Education workflow: governed by cost-center grants (Education principals)"
_ADMIN = "user and organization administration: admin role, no matrix key"

WRITE_EXEMPTIONS: dict[tuple[str, str], str] = {
    ("GET", "/api/printers/{printer_id}/plug/mqtt-energy"): "Viewers can read MQTT energy reports for visible printers",
    ("GET", "/api/printers/{printer_id}/plug/blockers"): "Viewer reads visible smart plug blocks",
    ("GET", "/api/printers/{printer_id}/plug/blockers/{operation}/plug-state"): "Interactive administrators only",
    ("GET", "/api/printers/reservations"): "Viewer reads visible printer calendars",
    ("POST", "/api/printers/{printer_id}/reservations"): "Operator reserves for self or own organisation; administrators may choose a holder",
    ("DELETE", "/api/printers/reservations/{reservation_id}"): "Reservation creator or administrator",
    ("GET", "/api/budgets/current"): "Viewer reads their own monthly budget",
    ("POST", "/api/system/diagnostics"): "Admin diagnostics read; install-wide logs additionally require interactive superadmin and controlled acknowledgement.",
    ("GET", "/api/power-circuits"): "Viewers see accessible printers and the total circuit load",
    ("POST", "/api/power-circuits"): "Platform administrators create circuits",
    ("PUT", "/api/power-circuits/{circuit_id}"): "Platform administrators edit circuits",
    ("DELETE", "/api/power-circuits/{circuit_id}"): "Platform administrators delete circuits",
    ("GET", "/api/printers/{printer_id}/availability"): "Viewers can read hours for visible printers",
    ("PUT", "/api/printers/{printer_id}/availability"): "Only administrators can set hours for their printers",
    ("PUT", "/api/printers/{printer_id}/maintenance-state"): "Safety hold administration is fixed admin-only, with write:printers scope and owner check; not delegable via the permissions matrix.",
    ("POST", "/api/spoolman/deliveries/{spool_id}/{delivery_id}"): "admin role; audited resolution can repeat a filament deduction",
    ("POST", "/api/inventory/conflicts/resolve"): "admin role; audited explicit inventory conflict resolution is stricter than spools.edit",
    # Platform administration (superadmin)
    **{(m, p): _SUPERADMIN for m, p in [
        ("GET", "/api/spoolman/deliveries/unassigned"), ("POST", "/api/spoolman/deliveries/unassigned/{delivery_id}"),
        ("GET", "/api/webhooks/network-setting"), ("PUT", "/api/webhooks/network-setting"),
        ("GET", "/api/webhooks/photo-setting"), ("PUT", "/api/webhooks/photo-setting"),
        ("GET", "/api/admin/budgets/unscoped"), ("PUT", "/api/admin/budgets/unscoped"),
        ("GET", "/api/automation/settings"), ("PUT", "/api/automation/settings"),
        ("POST", "/api/settings/siem/{destination_id}/acknowledge"),
        ("POST", "/api/export/audit-logs/jsonl/acknowledge"),
        ("POST", "/api/audit-logs/accept-restore-baseline"),
        ("POST", "/api/audit-logs/initialize-keyring"),
        ("PUT", "/api/settings/siem/{destination_id}"), ("DELETE", "/api/settings/siem/{destination_id}"),
        ("PUT", "/api/admin/oidc"), ("POST", "/api/admin/retention/cleanup"),
        ("POST", "/api/archives/reconcile-ownership"),
        ("POST", "/api/print-files/plates/backfill"),
        ("POST", "/api/timelapses/confirm-folder"),
        ("POST", "/api/timelapses/recheck-facts"),  # re-admit timelapses after a restart, by content digest
        ("POST", "/api/backups"), ("POST", "/api/backups/restore"), ("DELETE", "/api/backups/{filename}"),
        ("POST", "/api/backups/{filename}/stage"),
        ("PUT", "/api/branding"), ("POST", "/api/branding/favicon"), ("DELETE", "/api/branding/favicon"),
        ("POST", "/api/branding/logo"), ("DELETE", "/api/branding/logo"),
        ("POST", "/api/config/attended-hours/visits"), ("POST", "/api/config/attended-hours/visits/remove"),
        ("POST", "/api/config/attended-hours/absences"), ("POST", "/api/config/attended-hours/absences/remove"),
        ("PUT", "/api/config"), ("PUT", "/api/config/ip-allowlist"), ("PUT", "/api/config/mqtt-republish"),
        ("GET", "/api/config/timelapse-frames"), ("PUT", "/api/config/timelapse-frames"),
        ("GET", "/api/config/timelapse-frames/storage"),
        ("POST", "/api/library/folders"), ("PATCH", "/api/library/folders/{folder_id}"),
        ("DELETE", "/api/library/folders/{folder_id}"),
        ("GET", "/api/config/timelapse-archive/unlisted"),
        ("GET", "/api/config/timelapse-archive"), ("PUT", "/api/config/timelapse-archive"),
        ("PUT", "/api/config/filament-check"),  # pre-dispatch filament check mode and margin, audited
        ("POST", "/api/config/mqtt-republish/test"), ("PUT", "/api/config/quiet-hours"), ("PUT", "/api/config/retention"),
        ("PUT", "/api/config/temperature-alerts"), ("PUT", "/api/config/printer-offline"),
        ("POST", "/api/groups"), ("DELETE", "/api/groups/{group_id}"),
        ("DELETE", "/api/license"), ("POST", "/api/license/activate"), ("POST", "/api/license/activation-request"),
        ("POST", "/api/license/reactivate"), ("POST", "/api/license/unactivate"),
        ("POST", "/api/license/unactivation-request"), ("POST", "/api/license/upload"),
        ("POST", "/api/license/trial-request"),  # device-signed Pro trial request (cert-trial2)
        ("PUT", "/api/license/selection"),  # superadmin-only license seat selection (B1), interactive session
        ("POST", "/api/orgs"), ("DELETE", "/api/orgs/{org_id}"), ("POST", "/api/orgs/{org_id}/printers"),
        ("PUT", "/api/permissions"), ("POST", "/api/permissions/reset"),
        ("PUT", "/api/printers/{printer_id}/experimental-actions"),  # per-printer opt-in for Experimental printer types
        ("POST", "/api/push/vapid-key/rotate"),
        ("POST", "/api/report-schedules"), ("DELETE", "/api/report-schedules/{schedule_id}"),
        ("PATCH", "/api/report-schedules/{schedule_id}"), ("POST", "/api/report-schedules/{schedule_id}/run"),
        ("PUT", "/api/settings/education-mode"), ("PUT", "/api/settings/language"),
        ("POST", "/api/setup/complete"), ("POST", "/api/setup/printer"),
        ("PUT", "/api/smtp-config"),
        ("POST", "/api/admin/logs"), ("POST", "/api/admin/logs/stream-token"),
        ("POST", "/api/system/troubleshooting/printer"), ("POST", "/api/system/troubleshooting/report"),
        ("POST", "/api/system/troubleshooting/server"),
        ("PUT", "/api/system/updates"), ("POST", "/api/system/updates/check"),
        ("POST", "/api/system/notices/{kind}/dismiss"),  # license expiry / Pro trial notices (cert-trial)
        ("POST", "/api/vision/models"), ("DELETE", "/api/vision/models/{model_id}"),
        ("PATCH", "/api/vision/models/{model_id}/activate"), ("PATCH", "/api/vision/settings"),
        ("POST", "/api/webhooks"), ("PATCH", "/api/webhooks/{webhook_id}"), ("DELETE", "/api/webhooks/{webhook_id}"),
        ("POST", "/api/webhooks/{webhook_id}/test"),
    ]},
    # Own account, credentials and devices
    **{(m, p): _SELF for m, p in [
        ("PUT", "/api/alert-preferences"),
        ("POST", "/api/auth/biometric-refresh"), ("POST", "/api/auth/biometric-token"), ("DELETE", "/api/auth/biometric-token"),
        ("POST", "/api/auth/logout"), ("POST", "/api/auth/me/password"), ("PUT", "/api/auth/me/theme"),
        ("DELETE", "/api/auth/mfa"), ("POST", "/api/auth/mfa/confirm"), ("POST", "/api/auth/mfa/enrollment/cancel"),
        ("POST", "/api/auth/mfa/enrollment/confirm"), ("POST", "/api/auth/mfa/enrollment/setup"),
        ("POST", "/api/auth/mfa/recovery-codes"), ("POST", "/api/auth/mfa/setup"), ("POST", "/api/auth/ws-token"),
        ("POST", "/api/push/live-activity"), ("PUT", "/api/push/preferences"), ("POST", "/api/push/register"),
        ("DELETE", "/api/push/register/{device_id}"), ("POST", "/api/push/subscribe"), ("DELETE", "/api/push/subscribe"),
        ("DELETE", "/api/sessions"), ("DELETE", "/api/sessions/{session_id}"),
        ("POST", "/api/tokens"), ("DELETE", "/api/tokens/{token_id}"),
        ("PUT", "/api/tokens/{token_id}/square-setup"), ("PUT", "/api/tokens/{token_id}/drop-folder"),
        ("POST", "/api/cameras/{printer_id}/webrtc"),
    ]},
    # Public, login and setup flows
    **{(m, p): _PUBLIC for m, p in [
        ("POST", "/api/display/session"),
        ("POST", "/api/auth/forgot-password"), ("POST", "/api/auth/login"), ("POST", "/api/auth/mfa/verify"),
        ("POST", "/api/auth/classroom/{connection_id}/login"),
        ("POST", "/api/auth/classroom/{connection_id}/launch"),
        ("POST", "/api/auth/classroom/{connection_id}/exchange"),
        ("POST", "/api/auth/oidc/exchange"), ("POST", "/api/auth/reset-password"),
        ("POST", "/api/setup/admin"), ("POST", "/api/setup/test-printer"),
    ]},
    # User, group and organization administration
    **{(m, p): _ADMIN for m, p in [
        ("GET", "/api/automation/events"), ("GET", "/api/automation/hooks"), ("POST", "/api/automation/hooks"),
        ("GET", "/api/automation/hooks/{hook_id}"), ("PATCH", "/api/automation/hooks/{hook_id}"),
        ("DELETE", "/api/automation/hooks/{hook_id}"), ("POST", "/api/automation/hooks/{hook_id}/test"),
        ("GET", "/api/automation/hooks/{hook_id}/deliveries"), ("GET", "/api/automation/samples/{event}"),
        ("POST", "/api/push/test"),
        ("PUT", "/api/admin/quotas/{user_id}"), ("DELETE", "/api/admin/sessions/{session_id}"),
        ("DELETE", "/api/admin/users/{user_id}/mfa"),
        ("PATCH", "/api/groups/{group_id}"),
        ("PATCH", "/api/orgs/{org_id}"), ("POST", "/api/orgs/{org_id}/members"), ("PUT", "/api/orgs/{org_id}/settings"),
        ("POST", "/api/users"), ("POST", "/api/users/import"), ("PATCH", "/api/users/{user_id}"),
        ("DELETE", "/api/users/{user_id}"), ("DELETE", "/api/users/{user_id}/erase"),
        ("POST", "/api/users/{user_id}/reset-password-email"),
    ]},
    # Admin-floor routes whose nearest key's default is looser: the stricter route check applies.
    ("POST", "/api/printers/bulk-update"): "admin role (stricter than printers.edit, which operators hold by default)",
    ("DELETE", "/api/archives/{archive_id}"): "admin role; archives have no matrix key",
    ("DELETE", "/api/projects/{project_id}"): "admin role; projects have no matrix key",
    ("GET", "/api/timelapses/leftovers"): "admin role; timelapses have no matrix key",
    ("DELETE", "/api/timelapses/{timelapse_id}"): "admin role; timelapses have no matrix key",
    ("POST", "/api/tags/rename"): "admin role; tags have no matrix key",
    ("DELETE", "/api/tags/{tag}"): "admin role; tags have no matrix key",
    ("POST", "/api/alerts/test-email"): "admin role and Pro email_notifications; no matrix key",
    ("DELETE", "/api/maintenance/tasks/{task_id}"): "admin role (stricter than maintenance.tasks, which operators hold by default)",
    ("POST", "/api/maintenance/seed-defaults"): "admin role (stricter than maintenance.tasks, which operators hold by default)",
    ("DELETE", "/api/maintenance/logs/{log_id}"): "admin role (stricter than maintenance.log, which operators hold by default)",
    ("POST", "/api/vision/training-data/{detection_id}/annotation-v2"): "admin role; Vigil AI training data has no matrix key",
    ("POST", "/api/vision/training-data/{detection_id}/label"): "admin role; Vigil AI training data has no matrix key",
    # Operator-floor routes with no matrix key
    ("DELETE", "/api/alerts/{alert_id}"): "operator role; deleting alerts has no matrix key (alerts.read covers read/dismiss)",
    ("PATCH", "/api/archives/{archive_id}"): "operator role; archives have no matrix key",
    ("PATCH", "/api/archives/{archive_id}/tags"): "operator role; archives have no matrix key",
    ("POST", "/api/profiles"): "operator role; slicer/printer profiles have no matrix key",
    ("POST", "/api/profiles/import"): "operator role; slicer/printer profiles have no matrix key",
    ("PUT", "/api/profiles/{profile_id}"): "operator role; slicer/printer profiles have no matrix key",
    ("DELETE", "/api/profiles/{profile_id}"): "operator role; slicer/printer profiles have no matrix key",
    ("POST", "/api/profiles/{profile_id}/revert/{revision_number}"): "operator role; slicer/printer profiles have no matrix key",
    ("POST", "/api/profiles/{profile_id}/revisions"): "operator role; slicer/printer profiles have no matrix key",
    ("POST", "/api/projects"): "operator role; projects have no matrix key",
    ("POST", "/api/projects/import"): "operator role; projects have no matrix key",
    ("PUT", "/api/projects/{project_id}"): "operator role; projects have no matrix key",
    ("POST", "/api/projects/{project_id}/archives"): "operator role; projects have no matrix key",
    ("POST", "/api/timelapses/{timelapse_id}/retry-video"): "operator role; timelapses have no matrix key",
    ("POST", "/api/timelapses/{timelapse_id}/restore"): "operator role; timelapses have no matrix key",
    ("POST", "/api/timelapses/{timelapse_id}/speed"): "operator role; timelapses have no matrix key",
    ("POST", "/api/timelapses/{timelapse_id}/trim"): "operator role; timelapses have no matrix key",
    ("PATCH", "/api/vision/detections/{detection_id}"): "operator role; Vigil AI detection review has no matrix key",
    ("POST", "/api/vision/detections/{detection_id}/dismiss-and-resume"): "operator role; Vigil AI detection review has no matrix key",
}

# Every /api/education/* write is an Education workflow route.
WRITE_EXEMPT_PREFIXES: dict[str, str] = {"/api/education/": _EDU}



def write_exemption(method: str, path: str):
    """Documented reason a write route has no matrix key, or None."""
    if (method, path) in WRITE_EXEMPTIONS:
        return WRITE_EXEMPTIONS[(method, path)]
    for prefix, reason in WRITE_EXEMPT_PREFIXES.items():
        # A workflow can acquire an explicit matrix key without inheriting
        # the broad historical Education exemption. Explicit exemptions above
        # remain visible to the shadowing contract.
        if path.startswith(prefix) and not any((method, path) in routes for routes in ACTION_ROUTES.values()):
            return reason
    return None
