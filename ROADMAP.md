# O.D.I.N. Feature Roadmap

Updated - see CHANGELOG for current version.

## Scheduling follow-up

- Allow separate waits between automatic starts for printers on different circuits or in selected tag groups. Circuit grouping needs a way to record which printers share a circuit.

## Prepared: Home Assistant print floor

- Day totals compare parsed timestamps across monitor formats, with regression coverage at local midnight and for UTC offsets.

## Prepared: OctoPrint Experimental support

- Local review fixes cover concurrent opt-in deletion, retrying print identity after a failed job poll, recovery while paused, and the detail-page warning and opt-in. Real-hardware verification remains pending.

## Prepared: Model library plate pictures

- Printer cards retry missing plate pictures while the background cache builds, with a bounded retry count and cancellation when the active print or display preference changes.

## Prepared: Vigil review fixes

- Fail-closed training capture for unverified job links, fresh controlled-work checks on every write, StrictMode-safe pending review, and corrected labelled-frame retention guidance.

## Prepared: License refresh

- No-entitlement replacements require verified evidence and the installed key, including within the clock allowance. A different file for the same key requires a newer issue time; one with the same issue time is installed only when it does not end later, so equal-time uploads cannot restore a canceled entitlement while a plan change on a license without a subscription still installs.

## Prepared: Education funding and program reports

- Class/program/term aggregates, CSV/PDF, scheduled email and explicit participation/concentrator marks, with small-cell suppression. The Perkins worksheet stays off until a school's reporting fields are confirmed.

## Prepared: Bambu tray, terminal evidence and pause visibility

- Explicit tray preset settings with bounded printer replies, audited failed/cancelled correction and current pause causes. Claude review and an attended idle-printer tray test remain required; X1C and H2D/AMS HT payloads are not hardware-qualified. Cancellation classification is unchanged.

## Prepared: Anycubic LAN monitoring

- Stock Kobra family LAN telemetry and ACE Pro / ACE 2 filament slots with existing spool assignment. Fixture-tested; owner live S1 acceptance and Claude review remain pending. Upload, controls, dispatch and Education support are outside this phase.

## Prepared for v2.0.4

- Explicit AMS archive reprint compatibility for single-source files with unused slicer profiles; original failed jobs remain preserved.
- Native Apple push HTTP/2 runtime dependency.

## In development: SubLab production workflow

Local Inventory writer and recovery path are implemented behind two-key activation (off by default). Searchable inspection history, receipt-bound destination checks and exact-history reconciliation are available locally. Physical qualification, live stock-write authorization and rollout remain pending.

- Local managed-material purchase/physical receiving, remembered exact pack mappings, dry-run CSV and actual assembly hardware usage. Live Amazon/email import, fractional materials and historical inventory migration remain separate.
- Local component inspection/assembly receipts, retained source/BOM identity and atomic disabled stock additions for finished products.
- Optional show-kit packing/damage, manual customer-capacity conflict checks, saved-file evidence and measured shipping quote preparation. No automatic scheduling or provider actions.
- Local paid show-order intake and guided physical handoff, with encrypted customer facts, manual receipt evidence, correction history and private commitment visibility. No payment provider integration or shipping purchase.
- Explicit active/trial/inactive assortment, separate stock triggers/batch minimums, and on-demand duplicate-aware replenishment previews.
- Read-only Square connection, catalog mapping and recorded stock checks.
- Fixed-yield recipes, explicit physical inspection and durable prepared stock additions for single-print products.
- Before rollout: real batch qualification, finishing/assembly support where needed, and separately approved live Square delivery. No automatic print starts or stock writes.

## Shipped in v2.0.0

- ~~Project ZIP v2 export/import~~ — restores archives and print files into a new importer-owned project
- ~~Atomic admin user deletion~~ — revokes every session, API token and device credential in one transaction
- ~~Estimated per-order COGS and margin~~ — plus revenue-weighted Average Margin
- ~~Chargeback grams~~ — filament grams in the chargeback report
- ~~Estimated cost in usage reports~~ — by user, printer and model
- ~~Per-print smart-plug energy~~ — energy recorded per print from the smart plug

## Shipped in v1.5.10

- ~~Moonraker print archives~~ — Moonraker monitor now creates archives on job completion (was silently skipping)
- ~~Duplicate print_jobs on reconnect~~ — both Bambu and Moonraker monitors guard against creating duplicate rows when connection drops and recovers
- ~~Filament usage tracking~~ — Bambu uses AMS remain % delta, Moonraker uses Klipper filament_used extruder data; both were previously NULL
- ~~Orphaned job recovery~~ — MQTT monitor recovers orphaned running jobs on reconnect
- ~~go2rtc monitor sync~~ — raw-SQL config sync avoids ORM session conflicts in monitor processes

## Shipped in v1.5.9

- ~~Unified filament visualization~~ — SpoolRing component used consistently across all pages
- ~~AMS auto-sync~~ — filament slot data automatically synced from MQTT telemetry to inventory
- ~~UniFi Protect camera support~~ — auto-convert rtsps:// URLs to rtspx:// for go2rtc

## Shipped in v1.5.5–v1.5.8

- ~~Session cookie auth fix~~ — httpOnly cookie works without API_KEY configured (trusted-network deployments)
- ~~go2rtc camera pipeline~~ — sync config before WebRTC signaling, on startup, and when camera_url is set; URL-encode RTSP credentials
- ~~GHCR Docker build~~ — Git LFS enabled in CI so ONNX models are included in image
- ~~AMS slot creation~~ — create missing filament slot rows during sync instead of skipping

## Shipped in v1.5.4

- ~~Timeline overlap fix~~ — prevented entries from overlapping printer name column
- ~~Sync AMS button restored~~ — button disappeared after timeline CSS fix
- ~~Printer test connection 422~~ — slot_count=0 from test connection caused PATCH failure
- ~~useWebRTC hook~~ — extracted shared hook to fix infinite retry loops across camera views

## Shipped in v1.5.3

- ~~UI redesign~~ — Complete visual overhaul (117 files). Warm industrial aesthetic, CSS custom property system, SpoolRing component, all emoji→Lucide icons, camera views redesigned, dark+light mode parity. Zero functionality changes.

## Shipped in v1.5.2

- ~~License portal integration~~ — online activate/unactivate/reactivate via runsodin.com; default LICENSE_SERVER_URL
- ~~Unactivate endpoint~~ — POST /api/license/unactivate frees grant
- ~~Reactivate endpoint~~ — POST /api/license/reactivate re-issues with current config
- ~~Unactivation request~~ — GET /api/license/unactivation-request for offline flows
- ~~Activate URL fix~~ — /api/activate → /api/v1/activate
- ~~Ed25519 public key update~~ — matches production portal signing key

## Shipped in v1.5.1

- ~~Analytics enum fixes~~ — 6 string-vs-enum comparisons causing wrong data/500s in analytics and revenue reports
- ~~FilamentType UNKNOWN~~ — enum now handles unrecognized filament types from 3MF parser without crashing
- ~~Scoped token auth fix~~ — `odin_` tokens pass through API key middleware to route-level scope enforcement
- ~~Cross-module import contract~~ — fixed allowlist patterns for alert_dispatch and archive imports
- ~~Print file null guard~~ — print_time_seconds formatting handles None values
- ~~Bed dimension persistence~~ — PATCH /api/printers now saves bed_x_mm/bed_y_mm
- ~~Test portability~~ — test infrastructure works in k8s (no docker exec dependency)

## Shipped in v1.5.0

- ~~Design system~~ — 13 UI primitives (Modal, Button, Input, Select, Textarea, Card, PageHeader, EmptyState, StatCard, StatusBadge, TabBar, SearchInput, ProgressBar) with barrel export
- ~~Printer detail page~~ — `/printers/:id` with live telemetry, job progress, history
- ~~Sidebar extraction~~ — NavItem/NavGroup/Sidebar moved from App.jsx to components/layout/Sidebar.jsx; App.jsx 500→160 lines
- ~~Modal migration~~ — 20+ modals across 13 files to shared Modal with focus traps, ARIA, mobile bottom sheet
- ~~DOM events → React Query~~ — ui-mode-changed and education-mode-changed replaced with queryClient.invalidateQueries
- ~~ProtectedRoute auth caching~~ — 5min staleTime, loading spinner, no refetch on nav
- ~~ThemeToggle → useTheme hook~~ — single source of truth for theme state
- ~~Light mode CSS refactor~~ — ~300 lines consolidated into CSS variable redefinitions
- ~~text-[9px] cleanup~~ — eliminated all instances; 17 text-[10px] bumped to text-xs
- ~~Mobile Timeline fallback~~ — chronological card list on mobile
- ~~Dashboard ErrorBoundaries~~ — 6 sections independently error-isolated with retry
- ~~Dashboard change highlighting~~ — StatCard pulse on value changes
- ~~Filter persistence~~ — URL search params on Jobs, PrintLog, Spools, Models, Alerts, Archives
- ~~Settings tab reorganization~~ — License surfaced as own tab, tab order rationalized
- ~~ModelViewer code-split~~ — React.lazy puts three.js 476KB chunk on demand
- ~~three.js update~~ — 0.128.0 → 0.176.0
- ~~Keyboard shortcut "n"~~ — context-aware New action
- ~~Logout confirmation~~ — modal dialog
- ~~Frontend test infra~~ — vitest + testing-library, 33 tests
- ~~ESLint setup~~ — flat config v9, warn-level rules
- ~~Bundle analysis~~ — npm run analyze → stats.html
- ~~Utility consolidation~~ — formatSize, formatMMSS, formatHours, isOnline shared; duplicates removed
- ~~Navigation consolidation~~ — sidebar 22→16 items, Alerts/Detections ungated, Monitor→Insights

## Shipped in v1.4.7

- ~~Archive data completeness~~ — `print_file_id`, `cost_estimate`, `plate_count` now captured on archive creation; unblocks AMS preview and 3D viewer
- ~~3D model viewer in archives~~ — interactive Three.js preview from archive detail modal via existing mesh endpoint
- ~~Cancelled print archiving~~ — JOB_CANCELLED event subscription; dedicated status instead of misreporting as "failed"
- ~~Multi-filament deduction~~ — each assigned spool deducts its sliced per-slot estimate instead of only slot 0 (a single measured total is never split across spools)
- ~~FEATURES.md corrections~~ — fixed inaccurate API paths and feature descriptions for archives

## Shipped in v1.4.6

- ~~WebRTC signaling 500 fix~~ — error handling around go2rtc proxy call; returns 502/504 instead of raw 500
- ~~WebRTC retry cap~~ — capped infinite reconnection loop at 5 attempts
- ~~Camera credential restoration~~ — go2rtc config had sanitized `***` credentials; regenerated with real decrypted values

## Shipped in v1.4.5

- ~~Alerts 500 fix~~ — `dispatch_alert()` Path B wrote uppercase enum values; ORM expects lowercase; GET /api/alerts broke on any alert row

## Shipped in v1.4.4

- ~~Circular import fix~~ — top-level cross-module imports in `mqtt_job_lifecycle.py` moved to lazy imports (broke pytest under Python 3.14)
- ~~Monitor daemon import hardening~~ — all 6 monitor daemon files now use lazy imports for `event_dispatcher` to prevent future circular import issues

## Shipped in v1.4.3

- ~~Bambu print archive fix~~ — prints from Bambu monitors now auto-archive on completion/failure (cross-process event bus gap fixed)
- ~~External notification delivery~~ — all monitor daemons now send webhooks (7 types), push, and email via upgraded Path B dispatcher; quiet hours respected
- ~~HMS-triggered job failure~~ — critical HMS codes (waste chute pile-up, spaghetti) auto-fail active jobs and create archives
- ~~Cross-module violation cleanup~~ — `_get_org_settings` replaced with registry-based OrgSettingsProvider, `calculate_job_cost` extracted to services.py, unused `compute_printer_online` deleted; KNOWN_VIOLATIONS allowlist removed
- ~~Oversized page splitting~~ — Settings (1,941→173L), Spools (1,458→386L), Printers (1,346→380L), Jobs (1,225→398L), Orders (1,098→338L); 19 extracted components/hooks
- ~~Large backend file splits~~ — event_dispatcher.py (1,041→6 files), mqtt_monitor.py (1,204→4 files), vision/monitor.py (880→4 files); 14 focused sub-modules, max 350L

## Shipped in v1.4.2

- ~~Frontend modular refactor~~ — `api.js` split into 14 domain modules + `client.js` + `index.js` (max 165L); 34 pages into 12 subdirectories; 38 components into `shared/` + 9 domain subdirectories; 113 files changed, zero functional changes

## Shipped in v1.4.1

- ~~Route sub-router decomposition~~ — 8 oversized module route files (7,450 lines total) split into 25 focused sub-router files within `routes/` packages; max file 595 lines; no URL or logic changes

## Shipped in v1.4.0

- ~~Modular architecture refactor~~ — 12 domain modules, app factory with topological module loading, InMemoryEventBus, ModuleRegistry DI container, module-owned SQL migrations, 171 contract tests with import boundary enforcement; `main.py` 524→12 lines, `entrypoint.sh` 960→347 lines

## Shipped in v1.3.76

- ~~Printer model auto-detection~~ — test-connection returns `model` field for all four protocols (Bambu MQTT printer_type, Moonraker kinematics/hostname, PrusaLink /api/version, Elegoo SDCP UDP probe); `printer_models.py` centralized mapping module; frontend auto-fills model dropdown

## Shipped in v1.3.75

- ~~Multi-plate reprint~~ — plate selector in archive reprint and model schedule modals
- ~~H2D external spools~~ — Ext-L/Ext-R parsed from the vir_slot MQTT field, displayed on printer cards
- ~~Scheduler target types~~ — specific/model/protocol targeting with filament compatibility check
- ~~Bed cooled + queue notifications~~ — BED_COOLED, QUEUE_ADDED, QUEUE_SKIPPED, QUEUE_FAILED_START alert types
- ~~Filament auto-deduction~~ — deduct from spool on print completion, sync to Spoolman
- ~~Italian locale~~ — it.json with 180 keys
- ~~Projects page~~ — UI for grouping archives into projects

## Shipped in v1.3.74

- ~~Archive depth~~ — Print log with CSV export, archive comparison, tag management (add/remove/rename/bulk), reprint with AMS mapping preview
- ~~Projects~~ — Group archives into named projects; CRUD, bulk assign, ZIP export/import
- ~~Printer controls~~ — Fan speed control (part/aux/chamber), AMS RFID re-read, AMS slot config (material/color/K-factor), plate-cleared confirmation
- ~~Batch job send~~ — Send jobs to multiple printers in one operation with queue-only mode
- ~~File duplicate detection~~ — SHA-256 hash on upload with duplicate warning
- ~~WhatsApp + Pushover notifications~~ — Two new alert providers
- ~~Low-stock spool alerts~~ — Per-spool threshold with dedicated endpoint and UI flag
- ~~Pressure advance profiles~~ — Per-spool PA profile field
- ~~Spoolman integration~~ — Spool linking via `spoolman_spool_id`
- ~~Spool CSV export~~ — Full inventory export
- ~~User theme preferences~~ — Server-side accent color and sidebar style per user

## Shipped in v1.3.70

- ~~597 HMS and print-action error codes~~ (331 HMS plus 266 print-action codes, expanded from 42), clear HMS errors from UI, skip objects mid-print, print speed mode switching (Silent / Standard / Sport / Ludicrous)
- ~~Resizable printer cards~~ (S/M/L/XL with persistent preference)
- ~~OBS streaming overlay~~ (`/overlay/:printerId` — no-auth page for OBS browser source)
- ~~Live application log viewer~~ (9 sources, level filter, search, SSE streaming)
- ~~Support bundle generator~~ (privacy-filtered diagnostic ZIP download)
- ~~Email-based user onboarding~~ (admin creates user → welcome email with random password)
- ~~Self-service password reset~~ (forgot-password flow via SMTP with 1-hour token)
- ~~Print archive~~ (auto-capture on job completion, archive browser with filters/search/detail modal)
- ~~Marketing site: Compare page, Reviews page, updated Features, updated nav~~ (runsodin.com)
- ~~Timelapse editor~~ (in-app trim, speed adjustment 0.5×–8×, download via ffmpeg)
- ~~Build plate empty detection~~ (Vigil AI — ONNX inference for empty build plate confirmation)
- ~~Slicer & printer profiles library~~ (OrcaSlicer, Bambu Studio, PrusaSlicer, Klipper; versioning with diff and rollback)
- ~~H2D dual-nozzle AMS support~~ (auto-detected machine_type, dual nozzle temps, dual AMS unit labels, nozzle-status endpoint)
- ~~Windows PowerShell installer~~ (`install.ps1` with preflight checks, interactive config, WINDOWS_INSTALL.md)
- ~~Documentation wiki~~ (Docusaurus 3 at docs.runsodin.com — 19 pages covering install, config, features, API, troubleshooting)

## Shipped in v1.2.0

- ~~Fleet Failure Analytics Dashboard~~
- ~~Printer Tags/Groups for Fleet Organization~~
- ~~Audit Log Viewer Page~~
- ~~PWA Manifest for Mobile Install~~
- ~~Estimated vs Actual Print Time Tracking~~
- ~~Filament Drying Log~~
- ~~Print Profiles / Presets~~
- ~~Timelapse Generation from Camera Streams~~

## Shipped in v1.3.65

- ~~Path traversal sweep~~ — `realpath()` boundary checks on timelapse serve/delete, vision training export, and model revision revert; 100 MB limit on revision and backup uploads; 500 MB limit on ONNX uploads; trigger scan on backup restore; `label_class` allowlist validation

## Shipped in v1.3.64

- ~~Frontend security hardening~~ — Three.js bundled from npm (no CDN), CSP connect-src wildcards removed, OIDC dead code replaced with working oidc_code exchange, OIDC errors URL-encoded, Google Fonts CDN removed from Branding page

## Shipped in v1.3.62

- ~~Credential encryption at rest~~ — SMTP password, MQTT republish password encrypted with Fernet; camera_url no longer persists plaintext RTSP credentials; user-supplied camera URLs with embedded credentials encrypted on write

## Shipped in v1.3.61

- ~~Auth coverage sweep~~ — all endpoints from authorization audit now require `require_role()` (analytics, jobs, system, cameras, auth); OIDC defaults hardened; license server IP hardcoded removed

## Shipped in v1.3.x

- ~~MFA / Two-Factor Authentication~~
- ~~Scoped API Tokens (Per-User)~~
- ~~Session Management & Token Revocation~~
- ~~Print Quotas~~
- ~~Organizations & Multi-Tenancy~~
- ~~Cost Chargebacks & Department Billing~~
- ~~IP Allowlisting~~
- ~~GDPR Data Export & Right to Erasure~~
- ~~File / Model Versioning~~
- ~~WCAG 2.1 Accessibility~~ *(initial pass — landmarks, ARIA labels, dialog roles, skip-to-content)*
- ~~Bulk Operations UI~~ *(Jobs multi-select with cancel/priority/reschedule/delete)*
- ~~Backup Restore via UI~~
- ~~Broadened Data Retention Policies~~
- ~~Scheduled Reports~~
- ~~Curl-pipe-bash installer with preflight checks~~
- ~~Self-updating updater with version diffing and rollback~~
- ~~Installer test suite (43 unit/static checks plus 17 Docker integration checks)~~
- ~~Job matching improvements (time-window strategy, stale cleanup, deadlock/race fixes)~~
- ~~Auto-create jobs on Bambu print completion~~
- ~~Setup endpoint hardening (500 error fix)~~
- ~~Usage reports added to Pro tier~~
- ~~PRINTER_ERROR alert type~~
- ~~Rate limiter fix: only count failed logins toward IP limit~~
- ~~RBAC test expectations aligned with backend (printer create → operator, order update → admin)~~
- ~~Rate limit test isolation (throwaway usernames + backend restart between sessions)~~
- ~~Proactive stale schedule cleanup (fleet-wide, every scheduler run)~~
- ~~Settings/Audit frontend route RBAC guard~~
- ~~create_model field persistence fix (quantity_per_bed, units_per_bed, etc.)~~
- ~~Test suite: 13 failures resolved, test cheating eliminated (1022 passing, 0 xpassed)~~
- ~~Local dev/test/release pipeline (Makefile, deploy_local.sh, no sandbox required)~~
- ~~Cross-platform bump-version.sh (macOS BSD sed compatibility)~~
- ~~Setup endpoint locking after admin creation (SB-3 SSRF fix)~~
- ~~Login page 401 redirect loop fix~~
- ~~License feature gating: tier definition fallback for post-issuance features~~
- ~~Console error cleanup (dead /api/settings fetch, orgId type guard, alert enum mismatch)~~
- ~~Model versioning revert, job-level revision tracking, revision picker in job form~~
- ~~Bulk operations on Printers and Spools pages~~
- ~~Report runner daemon (scheduled report execution + quiet hours digest)~~
- ~~Org resource scoping (org_id filtering on list endpoints, shared printer flag, org switcher)~~
- ~~Installation-bound license activation (install ID, online/offline activation, binding validation)~~
- ~~Hardcoded credentials removed, test env sanitized for public repo~~
- ~~Timeline click-to-inspect with detail drawer (scheduled job details + MQTT job details)~~
- ~~CameraModal live print context (info bar in large mode, full sidebar in fullscreen)~~
- ~~Shared PrinterPanels component (extracted from CameraDetail for reuse)~~
- ~~Toast notification system (react-hot-toast, replacing all alert/confirm calls)~~
- ~~React Error Boundary + 404 page~~
- ~~ConfirmModal + shared utilities (ONLINE_THRESHOLD_MS, getShortName, formatDuration)~~
- ~~Dashboard clickable printer cards with status badges, clickable stat cards, TV Mode button~~
- ~~Timeline touch support, auto-scroll to now, refetch interval~~
- ~~Models search, category count badges, schedule enhancements~~
- ~~Upload progress indicator~~
- ~~Jobs form improvements (quantity, printer in create modal), confirmation dialogs on all actions~~
- ~~Settings Access tab accordion, Pro tab visibility for Community, save scope clarity~~
- ~~Admin user search/filter, AuditLogs user column + search + readable details~~
- ~~Analytics date range selector, Utilization time range fix~~
- ~~Order cancellation, shipping modal, search, date column, line item editing~~
- ~~Spool search, action labels, DryingModal bug fix, error handling~~
- ~~Detection bulk review + inline actions~~
- ~~Camera retry/reconnect, snapshot, PiP button, Control Room CSS fix~~
- ~~Timelapse bulk delete~~
- ~~Modal accessibility (Escape, backdrop click) across ~15 modals~~
- ~~Login UX (OIDC loading, MFA auto-submit, SSO divider), Setup password strength checklist~~
- ~~Backend router split: main.py (11,550 lines) → 13 router modules + deps.py~~
- ~~JWT secret hardening (fail-fast on missing env var)~~
- ~~CORS hardening (explicit method/header lists)~~
- ~~GTM plan, Terms of Service, Privacy Policy, Vigil AI disclaimer~~
- ~~API versioning: /api/v1/ prefix with backwards-compatible /api/ mount~~
- ~~CSP + security headers middleware (report-only)~~
- ~~Alembic migration framework with initial schema (27 tables, SQLite batch mode)~~
- ~~Vision endpoints: raw sqlite3 → SQLAlchemy (VisionDetection, VisionSettings, VisionModel)~~
- ~~Bulk CSV user import (POST /api/v1/users/import)~~
- ~~Education mode toggle (hides commerce UI)~~
- ~~Dead code removal: adapters.py, printer_adapter.py, stale migrations, systemd services~~
- ~~Branding cleanup: "PrintFarm Scheduler" → "O.D.I.N." across 12 files~~
- ~~UI industrial polish: status dots, card borders, table striping, theme tokens~~
- ~~Marketing site: Features page, Install page, updated navigation~~
- ~~Implicit org scoping: get_org_scope/check_org_access helpers, list/detail endpoint filtering~~
- ~~Upgrade UX: UpgradeBanner, UpgradeModal, Settings tier card with limit detection~~
- ~~FERPA/COPPA/VPAT guidance documents (VPAT 2.5 accessibility template)~~
- ~~README rewrite: badges, features, comparison table, install guide~~
- ~~Cloudflare Pages deploy config for runsodin.com~~
- ~~True light mode: 150+ CSS overrides, all 15 brand variables, status color remapping, card shadows~~
- ~~BrandingContext specificity fix: inline styles no longer clobber html.light CSS overrides~~
- ~~Theme toggle reactivity via MutationObserver~~
- ~~Theme-aware Recharts: CSS variables for chart grid/axis/tooltip across Analytics, EnergyWidget, AmsEnvironmentChart, PrinterTelemetryChart~~
- ~~Phase 0 supervisor STARTING race condition fix (retry up to 15s before failing)~~
- ~~Legal/compliance audit remediation: self-hosted fonts (GDPR), CORS hardening, MFA encryption guard, periodic session cleanup, error sanitization, alt text fixes, cache versioning, referrer policy, GDPR data export/erase UI, license type display, third-party notices~~
- ~~LICENSE file version reference fix (v0.17.0 → v1.0.0)~~
- ~~Code smell remediation: fix spoolman_spool_id attribute, audit_logs table name, bulk add_tag JSON logic, encrypt plug_auth_token, deduplicate quota helpers, normalize datetime.now(timezone.utc) across 12 files, replace deprecated utcnow(), remove dead code (verify_api_key, init_db), StaticPool→NullPool, bare except→except Exception (25 sites)~~
- ~~Frontend API consolidation: all pages migrated to centralized fetchAPI (Settings, Spools, Printers, Analytics, Orders, App.jsx), removed 6 local API layers (~200 lines), fixed auth header bugs, deduplicated getShortName, replaced alert/confirm with toast/ConfirmModal, SW cache cleanup~~
- ~~Printer dispatch: FTPS+MQTT for Bambu, HTTP upload+start for Moonraker/Klipper and PrusaLink; .3mf files stored on upload; manual Dispatch button on scheduled jobs with bed-clear confirmation; AUTO_DISPATCH env var for auto-send on IDLE transition~~
- ~~Security hardening pass (v1.3.57): api_key stripped from API responses, camera URL credential sanitization, auth added to live-status/tags/camera endpoints, last-admin protection, SSRF blocklist, XXE prevention (defusedxml), ZIP bomb protection, path traversal fix on revision upload, HSTS header, error message sanitization~~
- ~~Security hardening pass (v1.3.58): JWT 256-bit entropy, numeric field bounds (slot_count/quantity/priority/units_per_bed), camera URL scheme+SSRF+metachar validation, webhook SSRF validation, audit logs on login+password-change, GDPR export completeness (api_tokens, quota_usage)~~
- ~~Security hardening pass (v1.3.59): httpOnly session cookie auth (XSS protection), go2rtc HLS/API bound to 127.0.0.1 (network isolation), container non-root user via supervisord user=odin, global rate limiting via slowapi (10/min auth, 30/min upload), API token scope enforcement (read/write/admin scopes)~~

---

## Backlog — Deepen Existing Implementations

### ~~1. Organizations — Remaining Gaps~~ ✅ Shipped
Org-level settings shipped in v1.3.45: `settings_json` column on groups, GET/PUT endpoints, default filament applied on job creation, org quiet hours, org webhook dispatch, branding overlay, OrgManager settings panel UI.

---

### ~~2. Scheduled Reports — Email Delivery~~ ✅ Shipped
SMTP email delivery with HTML body implemented in `report_runner.py`.

---

### ~~5. Bulk Operations — Printers & Spools~~ ✅ Shipped
Checkbox selection + bulk action toolbars on both Printers and Spools pages.

---

## ~~Backlog — Small Fixes~~ (all shipped)

### ~~6. Fix Frontend Password Validation Mismatch~~ ✅ Shipped
Setup.jsx now enforces 8-char + uppercase + lowercase + digit with live strength checklist.

---

### ~~3. Dispatch Compatibility Guardrails~~ ✅ Shipped
Metadata extraction from gcode/3mf at upload time; `print_files.bed_x_mm/y_mm/compatible_api_types`; `printers.bed_x_mm/y_mm` config; API type + bed size guards in `dispatch_job()`; Models page compatibility badges; job modal inline bed mismatch warning. Shipped v1.3.56.

---

## Next Up

- Enterprise: audit integrity and SIEM streaming; see [operations guide](docs/AUDIT_INTEGRITY.md).

## Parked (needs more design)

### Roster sync (disabled until configured by the school)

Google Classroom OAuth and Canvas LTI 1.3/NRPS import into classes via required preview. Settings, imported-identity sign-in, audit and GDPR are implemented. School credentials are required; see [Roster sync and classroom sign-in](docs/EDUCATION_ROSTER_SYNC.md).
