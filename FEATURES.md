# O.D.I.N. — Complete Feature Set

> **Version:** See CHANGELOG | **Last updated:** See CHANGELOG
> **This document catalogs every feature in O.D.I.N. with implementation details and version introduced.**

---

## 1. Printer Monitoring & Control

### 1.1 Real-Time Telemetry
- Live nozzle temperature, bed temperature, fan speed via MQTT/WebSocket/REST polling
- Telemetry snapshots stored every 60 seconds during active prints (90-day retention)
- Telemetry timeseries chart on printer detail panel
- Fan speed extraction from MQTT heartbeat (Bambu, gear 0-15), REST poll (Moonraker 0-100%, PrusaLink RPM), SDCP status (Elegoo 0-100%)
- Telemetry integrations: Bambu MQTT, Moonraker REST, PrusaLink REST, Elegoo SDCP, and Anycubic LAN; available fields and units vary by printer and protocol

### 1.2 Printer Status Tracking
- Real-time state detection: Idle, Printing, Paused, Error, Offline
- Live heartbeat system with 90-second threshold for online/offline determination
- Offline detection for all protocols (MQTT disconnect/120 s staleness for Bambu, REST poll failure for Moonraker, failed REST polls for PrusaLink, 60 s status timeout for Elegoo; connection/query failure or 90 s without fresh lifecycle information for Anycubic LAN)
- Progress percentage and ETA displayed on printer cards and job views

### 1.3 HMS Error System (Bambu)
- Bambu error descriptions come from the model’s bundled English table, then Bambu’s general table. Health codes link to troubleshooting for the printer’s model.
- Clear stored printer errors — `POST /api/printers/{id}/clear-errors` clears the saved error and returns `stored_error_cleared` and `command_sent`. On Bambu printers it also sends the clear command. If delivery fails, ODIN keeps the saved error (operator/admin).
- HMS error history logging on change detection (90-day retention)
- HMS history panel on printer cards with toggle button
- Alerts dispatched on HMS errors

### 1.4 AMS Integration (Bambu)
- RFID spool detection — automatic filament type and color identification
- Tagged rolls can show the printer’s own count of grams remaining and the age of the reading beside ODIN’s balance. The printer counts filament fed through the tray without weighing the roll.
- AMS slot display with loaded filament colors and material types
- AMS humidity and temperature monitoring (5-minute capture interval, 90-day retention; charts show up to 7 days)
- Start or stop filament drying in a Bambu AMS 2 Pro or AMS HT from printer details. Starting is off by default. This is Experimental and we have not tried it on a real printer yet.
- When a Bambu AMS reports drying, printer cards and details show the time left, target temperature and filament when available. They also show preparation, cooling, stopping and faults. We have not seen it on a drying AMS yet.
- AMS environment chart (Recharts) on printer detail panel
- **H2D dual-nozzle support** — auto-detected via `machine_type` column; dual nozzle temps (L/R), dual AMS unit labels, H2D badge on printer cards, `GET /api/printers/{id}/nozzle-status` endpoint
- **H2D external spools** — Ext-L / Ext-R spool positions parsed from the `vir_slot` MQTT field; material, color, and remaining percentage displayed on printer cards
- **Read AMS spool tags again** — On an idle Bambu printer, choose **Read tag again** for one slot on the printer details page or **Read all tags again** on the Printers page. Spool details update when the printer reports back. Requires permission to edit printers. Rack printers are excluded. We have not tried this on a real printer yet.
- **AMS slot configuration** — set material type, color hex, and K-factor per slot via MQTT `ams_filament_setting` command
- **AMS auto-sync** — filament slot data (material, color, remaining %) automatically synced from MQTT telemetry to inventory; creates missing slot rows on first detection (v1.5.9)
- **SpoolRing visualization** — SVG circular arc indicator for filament visualization across all pages (color, material, fill level); dashed ring for empty, amber warning below 15% (v1.5.3+)

### 1.5 Printer Controls
- **Emergency Stop** — controls in the main authenticated layout list active prints; permitted operators/admins can request pause, resume, or stop on Bambu, Moonraker, PrusaLink, and Elegoo SDCP printers, with confirmation before stop. OctoPrint pause and stop also work; resume requires the per-printer Experimental opt-in. Anycubic LAN, Ultimaker and Raise3D are monitoring only
- **Pause / Resume** — operator/admin controls for Bambu, Moonraker, PrusaLink, Elegoo SDCP and OctoPrint printers; OctoPrint resume requires the per-printer Experimental opt-in
- **Light Toggle** — chamber light on/off for Bambu printers with cooldown (operator/admin)
- **Smart Plug Control** — on/off/status for configured smart plugs (operator/admin)
- **Skip Objects** — exclude specific objects mid-print for Bambu printers via `POST /api/printers/{id}/skip-objects` (operator/admin)
- **Speed Adjustment** — switch print speed mode mid-print (Silent / Standard / Sport / Ludicrous) for Bambu printers via `POST /api/printers/{id}/speed` (operator/admin)
- Speed slider with percentage display on printer cards during active prints
- **Fan Speed Control** — set part cooling, auxiliary, and chamber fan speeds (0–255) for Bambu printers via `POST /api/printers/{id}/fan` (operator/admin)
- **AMS tag reads by API** — `POST /api/printers/{id}/ams/refresh` reads all known slots. Send `{"slot_number": 2}` to request just slot 2. The API previously asked the printer to unload filament by mistake. It now sends `ams_get_rfid` and reports whether the printer accepted, refused or did not answer for each slot.
- **AMS Slot Configuration** — set material, color, and K-factor per AMS slot via `PUT /api/printers/{id}/ams/{ams_id}/slots/{slot_id}` (operator/admin)
- **Plate Cleared Confirmation** — With automatic dispatch on, confirming the cleared bed releases the next queued job on printers set to wait. Otherwise it records the cleared bed. Operators and admins can confirm with `POST /api/printers/{id}/plate-cleared`. On supported printers, “Bed clear, start next” starts the suggested job after confirmation.

### 1.6 Smart Plug Integration
- Supported plug types: Tasmota (HTTP), MQTT, Home Assistant (REST API)
- Per-printer plug configuration in printer settings panel
- Auto power-on before job, auto power-off after completion with configurable cooldown
- Energy consumption tracking per job (kWh + cost)

### 1.7 Nozzle Lifecycle Tracking
- Track nozzle installs and retirements with timestamps
- Accumulated print hours per nozzle
- Nozzle status card on printer detail panel
- API endpoints to install, retire, and list nozzles (current + history)

### 1.8 Printer Management UI
- Administrators with the Add printers permission can find Klipper printers on the local network using mDNS.
- Search, filter, and sort toolbar on Printers page (v1.1.0)
- Printer tags for categorization (v1.2.0)
- Printer card data panels with dedicated toolbar row: AMS / Telemetry / Nozzle / HMS toggle buttons
- Panels render inline within their card
- Camera URL field for P1S/A1 vision AI support (v1.1.0)
- Timelapse enable/disable toggle per printer (v1.2.0)
- Resizable printer cards — S/M/L/XL sizes with persistent preference (localStorage)

---

## 2. Camera System

Optional [Tailscale remote access](docs/REMOTE_ACCESS.md) provides private HTTPS, a
WebRTC TCP path and authenticated snapshot fallback; Settings shows the remote URL
and browser reachability check. Cellular and native-device validation is owner-run.

### 2.1 Camera Feeds
- RTSP cameras stream through go2rtc over WebRTC. On non-Bambu printers, you can also enter an HTTP or HTTPS address for an MJPEG stream on a separate camera. ODIN relays the JPEG images directly to go2rtc for viewing and Vigil AI. The camera configuration O.D.I.N. writes uses host ICE candidates with no public STUN/TURN, including in ITAR mode (a relay you run as a separate container loads what you give it)
- Camera grid page with all active feeds
- Per-camera enable/disable toggle

### 2.2 Camera Auto-Discovery
- Bambu X1C/X1E/H2D: camera auto-configured (RTSPS on port 322 from the printer's access code) when MQTT reports the camera
- Moonraker/Klipper: webcam URL from Moonraker config
- PrusaLink: snapshot endpoint probed on connect
- Elegoo: MJPEG stream probed on port 8080
- MJPEG→WebRTC transcoding fix (ffmpeg:#video=h264 prefix for go2rtc)

### 2.3 Control Room Mode
- Full-screen multi-camera grid (press F on Cameras page)
- Exit with Escape

### 2.4 Picture-in-Picture
- Pop out any camera from the Cameras grid into a draggable floating mini-player (two size presets)
- Persists while navigating to other pages

### 2.5 Camera Detail View (v1.1.3)
- Dedicated route: `/cameras/:id`
- Large WebRTC stream (~70% width) with printer data panels alongside
- Panels: status/temps/fan, filament slots with remaining weight, active job with progress bar + ETA
- AI indicator badge if vision is enabled
- Fullscreen button (native browser fullscreen)
- Back breadcrumb to Cameras grid
- Mobile: stacks vertically

### 2.6 TV Dashboard (v1.1.3)
- Dedicated route: `/tv` — full-viewport, no sidebar
- Opens in new tab from Cameras page
- Header: app branding, printing count, live clock + date
- Responsive grid of printer cards with WebRTC camera thumbnails, status, job progress + ETA
- Auto-pagination every 30 seconds for farms with more than 12 printers (12 per page), with page dots
- Stats bar with count of unread print-failure, Spool Low and overdue-maintenance alerts
- Exit with Escape or X button

### 2.7 Timelapse Management (v1.2.0)
- The timelapse list shows a picture from near the end of each recording. ODIN adds pictures to older recordings in the background, including recordings stored only in a connected archive.
- Optional [timelapse archive](docs/BACKUP_RESTORE_RUNBOOK.md#timelapse-archive) in Settings → System. ODIN verifies each copy by size and SHA-256. **Remove the original after copying** is a separate setting and is off by default. After at least 24 hours and a second check, the archive holds the only copy. Play or download it there and bring it back in the background to edit. Back up the archive folder yourself. Database backups do not include videos.
- Supervisord daemon (`timelapse_capture.py`) polls go2rtc every 30 seconds
- Captures JPEG frames for printers with `timelapse_enabled=True` while printing
- Stitches frames to MP4 via ffmpeg when print completes
- API: paginated list with printer/status filters, serve MP4 (supports `?token=` for `<video>` elements), delete (admin-only)
- Gallery page with grid view, inline video player, printer/status filters, pagination, download + delete actions
- Nav item with Film icon under Cameras
- **Timelapse editor** — in-app trim (start/end), speed adjustment (0.5×–8×), download via ffmpeg; editor modal with video player, range sliders, and speed presets

### 2.8 OBS Streaming Overlay
- Dedicated route: `/overlay/:printerId` — no authentication required (for OBS browser source)
- Full-screen dark overlay with camera feed (left 70%) and status panel (right 30%)
- Displays: printer name, job name, progress bar, layer count, ETA, nozzle/bed temps
- Auto-polls `/api/overlay/{printerId}` every 5 seconds
- Query params: `?camera=false` (hide camera), `?theme=dark|light`
- Copy-overlay-URL button on printer cards for quick OBS setup

---

## 2b. Print Archive

### 2b.1 Auto-Capture
- Automatically archives terminal physical print attempts (success, failure, or cancellation); completing a queue job without a recorded physical attempt does not create an archive
- Subscribes to JOB_COMPLETED, JOB_FAILED, and JOB_CANCELLED events via the event bus
- Captures: job name, printer, status, start/end time, duration, filament used, cost estimate, thumbnail, file path, print file ID, plate count, user attribution
- Multi-filament consumption deduction: per-material evidence drives assigned-spool deductions; ambiguous total-only measurements remain unresolved

### 2b.2 Archive Browser
- **Settle filament** walks through the last 30 days of unresolved prints, oldest first. Check each slot’s amount and source and the total deduction per spool, then settle one print, record no deduction or skip it.
- Archive list, detail, comparison and print-log responses include `materials` (material and known grams), `material` for a single material, and `material_source` (spool, file, job or null). The CSV includes materials and their source. Spool and file evidence is read when the archive is opened, so library edits can affect older entries.
- Clients can group loaded archive rows by material and show an unknown group for an empty list.
- Dedicated `/archives` page with table view (thumbnail, name, printer, status badge, duration, filament, date)
- Filters: text search, printer dropdown, status dropdown
- Pagination (50 per page)
- Detail modal with full metadata, editable notes field (operator+), and delete action (admin-only)
- API: `GET /api/archives` (paginated, filterable), `GET /api/archives/{id}`, `PATCH /api/archives/{id}`, `DELETE /api/archives/{id}`

### 2b.3 Print Log
- The print records API reports how many seconds ODIN saw a print paused and when a current pause began. Incomplete records show no value.
- Chronological table view of all archived prints with pagination and filters
- CSV export of filtered print log data
- API: `GET /api/archives/log` (paginated, filterable), `GET /api/archives/log/export` (CSV download)

### 2b.4 Archive Comparison
- Side-by-side comparison of any two archive entries (printer, status, duration, filament usage, cost, timestamps)
- Highlights differing fields in the comparison table
- API: `GET /api/archives/compare?a={id}&b={id}`

### 2b.5 Tag Management
- Set tags on archive entries (operator+)
- Filter archives by tag in the browser
- Tags stored as comma-separated, deduplicated, trimmed strings
- API: `PATCH /api/archives/{id}/tags`

### 2b.6 Reprint from Archive
- Eligible archives can be reprinted with AMS filament mapping preview when source files and models remain available, authorized and unchanged; Education submissions must follow their approval workflow
- **Multi-plate support** — plate selector when reprinting multi-plate 3MF files
- Creates a new pending job with original model and printer assignment
- API: `POST /api/archives/{id}/reprint`, `GET /api/archives/{id}/ams-preview`

### 2b.7 3D Model Viewer
- Interactive Three.js 3D model preview from archive detail (when print file is available)
- Custom orbit controls: left-click rotate, right-click pan, scroll zoom, touch support
- Wireframe toggle, zoom controls, reset view
- Fetches mesh geometry from stored .3mf files via `GET /api/print-files/{id}/mesh`
- Also available on the Models page for model library entries

### 2b.8 Projects
- Group related archive entries into named projects for organization
- Full CRUD: create, rename, delete projects
- Bulk assign archives to projects
- ZIP export of project data; ZIP import to restore projects
- API: `GET /api/projects`, `POST /api/projects`, `GET/PUT/DELETE /api/projects/{id}`, `POST /api/projects/{id}/archives`, `GET /api/projects/{id}/export`, `POST /api/projects/import`

---

## 3. Vigil AI — Print Failure Detection

### 3.1 Detection Engine
- Supervised daemon (`modules/vision/monitor.py`, run as `python3 -m modules.vision.monitor`) managed by supervisord
- ONNX model inference for four failure types: spaghetti, first layer defects, detachment, build plate empty. The spaghetti model is bundled and registered automatically on first boot (once; deleting it keeps it deleted). It is Obico's published model, licensed separately under AGPL-3.0, see `backend/vision_models_default/NOTICE.txt`. First-layer and detachment detection need an uploaded, activated model; build-plate-empty has a built-in image check that is off by default and runs only while the printer is idle
- Per-printer monitoring threads that capture frames from go2rtc camera streams
- Confidence filtering with configurable thresholds per detection type
- Non-maximum suppression (NMS) for deduplication
- Confirmation buffer to reduce false positives — spaghetti, detachment and plate-empty alerts need 2 of the last 3 frames above threshold; first-layer alerts fire on a single frame (time-critical); 60 s per-type alert cooldown
- Auto-pause capability: automatically pauses prints when failures are confirmed

### 3.2 Detection Management
- Detections page with grid/list view of all detected failures
- Filter by printer, detection type, and review status (pending/confirmed/dismissed/auto_paused)
- Frame viewer showing captured image with detection overlay
- Review workflow: confirm, dismiss, or label detections for training data
- Printer-reported failures: when a Bambu printer reports a problem (spaghetti, first-layer defects, nozzle clumping, air printing, a shifted print, a full waste chute), ODIN raises an alert and lists it under Detections. ODIN does not pause the print itself.

### 3.3 Vigil API
- `GET /api/vision/detections` lists detections; `PATCH /api/vision/detections/{id}` reviews one
- `GET/PATCH /api/printers/{id}/vision` — per-printer vision settings (enable/disable, sensitivity)
- `GET/PATCH /api/vision/settings` — global vision configuration
- `GET/POST /api/vision/models` — manage ONNX model files (upload new, activate)
- `GET /api/vision/stats` — detection counts by type, status and printer plus confirmed-review rate over a configurable window (default 7 days, max 90)
- Training data endpoints: export labeled frames, label detections for model retraining

### 3.4 Storage
- Detection frames stored at `/data/vision_frames/{printer_id}/`
- ONNX models stored at `/data/vision_models/`
- Default models copied from `backend/vision_models_default/` on first boot
- Models tracked via Git LFS (files >100 MB)

---

## 4. Job Management

### 4.1 Job Lifecycle
- Job details and the start and send dialogs show how the last 3 to 10 prints of the same file turned out if any failed or stopped. Only prints you can see count.
- States: Submitted (awaiting approval), Rejected (declined during review), Pending, Scheduled (assigned a printer and time), Printing, Paused, Completed, Failed, Cancelled
- With approval mode: Submitted → Pending (on approval) → Printing → Completed/Failed; rejected submissions become Rejected
- Rejected jobs can be resubmitted by the original submitter

### 4.2 Scheduling

- **Planned maintenance windows** (Pro, Education and Enterprise) let admins block a printer for up to 14 days from its page or the Timeline. The planner works around maintenance. A print cannot start if it would overlap maintenance, and a print already running keeps going.
- **Power circuits** (Pro, Education and Enterprise) let an administrator set a shared limit in watts and each printer’s draw. The planner and automatic starts wait for room on the circuit. ODIN adds up the watts you enter. It does not measure the circuit and is not a breaker.
- **Available hours per printer** (Pro, Education and Enterprise) let admins set a weekly schedule on each printer’s page and allow prints to finish after hours. The Timeline shades unavailable times. You can still start prints by hand.
- **Start planned jobs on printers that are already idle** is off by default in Settings → General. Turn on automatic sending and set the printer to wait for a clear plate. Someone must have confirmed the plate was clear in the last 12 hours, and ODIN must have watched the printer continuously with no prints since. ODIN checks again after uploading the file. This includes OctoPrint when job sending is enabled and PrusaLink when the printer offers the newer file interface.
- **Plan with real print times** (Pro, Education and Enterprise) adjusts planned end times using each printer’s last 30 usable prints. Each printer needs 8 finished single-copy prints with an estimate of 10 minutes or more first. The setting starts off. Printer details show how actual times compare with estimates even when it is off.
- Set the earliest start or a finish time for a job, and choose how long each printer needs for bed clearing.
- Smart scheduler with color-match scoring to minimize filament swaps
- **Target type filtering** — jobs can target a specific printer, any printer matching a machine model, or any printer using a protocol (specific/model/protocol)
- Time-window job matching strategy — evaluates printer availability windows, not single-point checks (v1.3.13)
- Stale schedule cleanup — reactive per-printer cleanup on print start (v1.3.13), proactive fleet-wide cleanup on every scheduler run (v1.3.18)
- Auto-create jobs on Bambu print completion for reprint tracking (v1.3.10)
- Upload → Model Library → Schedule → Jobs workflow pipeline
- Quick Print button on upload success screen — creates pending job immediately (v1.0.26)
- Quick-schedule presets for common configurations (v1.2.0)
- Due dates with overdue/due-soon badges and five priority levels (1 Highest – 5 Lowest) shown as color-coded P1–P5 badges; the API also accepts named levels urgent/high/normal/low
- **Filament compatibility check** — `GET /api/jobs/{job_id}/filament-check` validates printer's loaded filament against job requirements

### 4.3 Queue Management
- Drag-and-drop queue reorder within a priority level (operator/admin)
- Four tabs: All Jobs, Awaiting Approval, Order Jobs, Ad-hoc
- At-risk job warnings — overdue jobs show red tint background (v1.0.26)
- Job edit modal for inline editing (v1.1.0)
- Bulk operations with multi-select checkboxes: cancel, priority change, reschedule, delete (v1.3.0)

### 4.4 Print Again
- Eligible jobs can be repeated when their source files and models remain available and authorized; Education submissions must follow their approval workflow
- Creates new pending job with same model and printer assignment

### 4.10 Batch Send
- Send the same job to multiple printers in one operation
- Queue-only mode stages jobs without auto-dispatch
- API: `POST /api/jobs/batch` with printer_ids list, optional model_id, priority, filament requirements

### 4.5 Failure Logging
- Failure reason dropdown (nozzle clog, adhesion failure, filament tangle, etc.) + free-text notes
- Mark a stopped print as failed afterwards, with a reason, so failure counts and success rates reflect what happened. It can be undone, and recorded filament and cost are not changed.
- Failure analytics (v1.2.0) — success/failure counts and failure rates by printer (ranked, with MTBF), model and filament type, top failure reasons, and HMS error frequency

### 4.6 Job Approval Workflow (Education, Enterprise)
- "Job Approval Workflow" toggle in Settings → General (admin-only, Education or Enterprise license)
- Viewers (students) submit jobs → Submitted status
- Awaiting Approval tab with badge count visible to operators/admins
- Approve/Reject buttons with notification dispatch
- Rejected jobs: student can edit and Resubmit
- Operators/admins bypass approval — their jobs go directly to Pending
- Targeted approval alerts routed to group owner (v1.1.0)

### 4.11 Education Cost-Center Workflow (Education)
- Requires an Education or Enterprise license that includes the Education workflow entitlement (`education_workflows`); without it the Education capabilities report no access
- Tenant admins create cost centers (for example a class or club), grant users the student and/or manager role on each, and entitle active, non-shared printers of their organization; every change is revisioned, audited and safe to replay
- Students submit a sliced Bambu `.3mf` (with a printable `Metadata/plate_1.gcode`) to a cost center where they hold a student grant; uploads are streamed against a storage reserve, and students see only their own submissions
- Managers (teachers and staff) see the submission queue only for the cost centers they manage and preview compatibility against an entitled printer: printer API type, bed size (either orientation), nozzle diameter, loaded materials and, when the file names one, the printer model; missing or unrecognized evidence fails closed
- Managers approve a submission to an entitled, compatible printer (optionally with an explicit AMS tray mapping from a current AMS report and plate) or reject it with a recorded reason; dispatch re-checks the entitlement, the pinned file and the printer's current materials before any printer command
- Google Classroom import (optional): an admin authorizes read-only course and roster access (PKCE; no coursework, grades or roster writes), previews a course's teachers and students with the change against the mapped cost center, and explicitly imports them — teachers get manager grants, students get student grants and new accounts are viewers; a later import revokes grants of removed members, and disconnecting removes the stored Google tokens but keeps imported users, cost centers, grants and submissions

### 4.7 Per-Job Time Tracking (v1.2.0)
- Actual print duration tracked alongside slicer estimate
- Time data visible on job detail and available in exports

### 4.8 Timeline View
- Gantt-style view of jobs across all printers
- Time on horizontal axis for fleet utilization visualization
- Printer reservations (Education, Enterprise): reserve a printer on the Timeline for a person, an organisation or as a block for all jobs, for up to 14 days. During a reservation the printer takes only the holder's jobs; other jobs are planned before or after it, and a print already running is never stopped. Reservations on one printer cannot overlap.

### 4.9 Recently Completed
- Grid showing last 8 completed/failed prints with thumbnails, print times, outcomes

---

## 5. Model Library

### 5.1 Upload & Metadata

- Connect a slicer from Account and send sliced files to the library, print queue, or teacher review using a personal slicer key.
- Plates shows slice facts for sliced 3MF and plain G-code, including BGCODE with a readable header. ODIN checks the first and last 64 KiB of verified G-code for the slicer, print time, layer height, filament type, color and weight in grams. It uses the total estimated time when available and leaves weight unknown when Cura gives only a length.
- New G-code models use the slicer's print time for planning and the first filament's material when available. For older files, a platform administrator can choose **Read slice facts for older files** in Settings → System. This fills missing estimates and skips G-code files with unfinished jobs. Run it again after those jobs finish.
- The Plates view lists the latest 20 visible completed jobs explicitly linked to a file. Print again uses the original job’s file, printer, plate and filament mapping. It checks the file against its recorded fingerprint when one exists.
- .3mf file upload with automatic metadata extraction: print time estimate, filament usage (grams per material), target printer model, thumbnail
- Object checklist — individual objects in the build plate with checkboxes
- Wipe tower auto-unchecked
- `quantity_per_bed` calculated from checked objects and persisted
- **Multi-plate scheduling** — plate selector in schedule modal for multi-plate 3MF files; `plate_count` exposed in variants endpoint

### 5.2 Library Management
- Search by name or material
- When exactly one library file matches a print started at the printer by name, the job shows that file and explains that ODIN did not see the file that printed.
- Favorites (star frequently-used models)
- Stat cards: total models, total print hours, most-printed
- Schedule a job, edit metadata, delete from any model

### 5.3 Model Versioning (v1.3.0)
- Revision history panel per model (accessible via History button on model cards)
- Upload new .3mf revisions with changelog notes
- Browse revision history with version numbers, dates, and uploader

### 5.4 File Duplicate Detection
- SHA-256 hash computed on file upload for all .3mf, .gcode and .bgcode files
- Duplicate warning returned in upload response when hash matches existing file
- API response includes existing file ID and name for reference

---

## 5b. Slicer & Printer Profiles

### 5b.1 Profile Library
- Upload, tag, version, and share slicer and printer configuration profiles; apply Klipper command profiles (temperature, speed, macros) live to Moonraker printers across your farm
- Supported formats: `.json` (OrcaSlicer, Bambu Studio), `.ini` (PrusaSlicer), `.cfg` (Klipper)
- Categorized by type: printer, filament, process (slicer profiles); temperature, speed, macro_set, custom (Klipper profiles)
- Search and filter by printer model, slicer, material, tags

### 5b.2 Profile Versioning
- Revision history with diff viewing and rollback
- Upload new revisions with changelog notes
- API: `GET/POST /api/profiles`, `GET/PUT/DELETE /api/profiles/{id}`, `POST /api/profiles/{id}/revisions`, `POST /api/profiles/{id}/revert/{revision}`

---

## 6. Filament & Spool Inventory

### 6.1 Spool Management
- Search spools and filaments by words or colour. Filter and group stock, move rolls between storage locations, and export filtered lists as CSV or JSON. Inventory changes refresh the web view, and monitoring includes spool weights and low-stock totals.
- Administrators can load the SpoolmanDB catalogue so you can search for a filament and add it to your library.
- Slot pickers show matching sealed stock and its storage location first. A new Bambu tag with an unknown colour name can match sealed stock by its exact colour value.
- Mark a full, unused shelf spool as sealed. A new Bambu tag can take that record when the product matches and a measuring printer reports at least 90% remaining.
- For a lower or unavailable reading, the opened roll gets its own record. Review possible sealed matches and opened duplicates on the spool card or in its details. You can also undo a mistaken sealed match before the spool has recorded use. [Matching Bambu rolls](docs/features/rfid-spool-matching.md)
- Track material type, color, brand, batch, starting weight, current weight remaining, cost per gram, status (active/empty/archived)
- Stat cards: total spools, total weight remaining, low-stock warnings
- Create/edit/delete spools (operator/admin)
- Six more Bambu materials are recognised (ASA-CF, ASA Aero, PET-CF, PPA-CF, PPS-CF, TPU for AMS). On Bambu AMS printers and the Kobra S1, a print that needs one starts only when the slot reports exactly that material.
- Filament library entries can record density, diameter, default net and empty-spool weights, nozzle/bed/chamber/drying temperatures, drying time, article number, finish, pattern, translucent/glow flags, and multi-colour layouts; new spools inherit a filament's default weights when not specified.
- Manual spool usage can be recorded by filament length (converting to grams from the filament's density and diameter), and spools report remaining and used length alongside weight when those specs are set.
- Administrators can define custom fields (text, numbers, ranges, dates, booleans, and single or multi-choice lists) on spools and filaments, set values in spool and filament forms, filter lists by them, and include them in spool CSV exports.
- Scan an OpenPrintTag with a reader or compatible phone, review its filament details, and create a linked spool (Experimental).
- Spools can be linked to up to 10 non-Bambu hardware tag UIDs (NFC/RFID/barcode) for lookup, filtering, phone Web NFC scanning, and inbound tag-reader scans using a dedicated `write:tag_scan` API token scope.

### 6.2 QR Label System
- Unique QR code per spool
- Print individual labels or batch labels using built-in sizes or saved designs with text, QR codes, color swatches and lines.
- Scan via camera (HTTPS required), USB barcode scanner, or manual entry
- Scanning opens dialog to associate spool with printer + AMS slot

### 6.3 Pressure Advance Profiles
- Per-spool PA profile field for storing calibrated pressure advance values
- PA profile displayed in spool list and detail views

### 6.4 Low-Stock Alerts
- Configurable low-stock threshold per spool (default: 50g)
- `GET /api/spools/low-stock` returns all active spools below their threshold
- `is_low_stock` flag included in spool list responses for UI badge display

### 6.5 CSV Export
- Export full spool inventory as CSV via `GET /api/spools/export`
- Includes ID, brand, name, material, color, initial/remaining weight, % remaining, status, vendor, price, storage location, notes and PA profile

### 6.6 Spoolman Integration
- Preview and import matching custom field values on new spools and filaments from Spoolman.
- `spoolman_spool_id` field for linking O.D.I.N. spools to external Spoolman instance
- Import spools and filaments from a linked Spoolman instance with a preview step, selective import, snapshot verification, and automatic reporting of print usage without overwriting existing ODIN records
- Browse external spools on demand. Both manual and printer-observed job completion report print usage via `PUT /api/v1/spool/{id}/use`
- **Auto-deduction** — filament consumption auto-deducted from the assigned spool on print completion; consumption_json stored in the archive; pushed back to Spoolman when the spool is linked (failures are logged; manual-completion failures are appended to job notes, while printer-observed delivery outcomes are retained in the filament-delivery outbox)
- **Filament usage tracking** — Bambu uses the change in percentage remaining and the starting weight of each roll, only when readings cover every slot the print used. For a successful single-material print, ODIN records the sliced weight and its material cost if the AMS reading is above zero and differs from the sliced weight by at most 2% of the roll’s starting weight (20 g on a 1 kg roll). The archive shows both amounts. Spool balances still follow the AMS. If the percentage stays the same, the sliced weight remains an estimate. Larger differences and failed or cancelled prints keep the measured amount. Moonraker converts extruded length to grams. Completed multi-slot prints use the sliced amount for each spool. Large differences between a slot’s AMS reading and its sliced amount need review before deduction.

### 6.7 Filament Drying Log (v1.2.0)
- Log drying sessions per spool: start time, duration, temperature
- Track filament condition over time

### 6.4 Pricing Configuration
- Per-material cost rates (cost per gram for PLA, PETG, ASA, etc.)
- Feeds into cost calculator and order P&L calculations
- Admin-only pricing configuration saved from Tools → Calculator (`PUT /api/pricing-config`)

---

## 7. Consumables (v1.0.33)

### 7.1 Consumable Inventory
- Non-printed supplies: screws, magnets, rubber feet, packaging, labels, glue, etc.
- Full CRUD page with stock levels, low-stock alerts, search/filter
- Product BOM includes consumables alongside printed components
- Auto-deduct consumable stock when orders are scheduled
- Consumable costs included in COGS calculation

---

## 8. Products & BOM

### 8.1 Product Catalog
- Name, SKU, sale price, description
- Stat cards on Products page
- Create/edit/delete (operator/admin; delete admin-only)

### 8.2 Bill of Materials
- Two component types: Printed (models from library) and Consumables
- Quantity per product for each component
- COGS auto-calculated from filament usage + consumable costs

### 8.3 Print Next (Pro, Education, Enterprise)
- Set a reorder point and target for each product, and ODIN ranks what to print next from your live Square stock and open orders. "Queue N plates" creates held jobs from the product's recipe. Nothing is queued automatically and Square is never written.

---

## 9. Orders & Fulfillment

### 9.1 Order Management
- Platform source (Etsy, Amazon, wholesale, direct)
- Customer name, order reference, line items referencing Products
- Order edit modal for inline editing (v1.1.0)
- Stat cards: total orders, revenue, pending orders, average margin

### 9.2 Order Lifecycle
- Pending → In Progress (Schedule Jobs) → Fulfilled (all jobs complete) → Shipped (with tracking number)
- "Schedule Jobs" auto-generates jobs from the BOM and deducts consumable stock; running the scheduler then assigns them to printers with color-match scoring

### 9.3 Per-Order P&L
- Revenue: order total entered per order; each line item shows its sale price × quantity subtotal
- Estimated COGS: each BOM model's cost per item (the entered cost, or one derived from its filament usage when none is entered) plus consumable cost, for all BOM components and line items
- Estimated profit and margin (revenue minus estimated BOM COGS and recorded fees) calculated per order

### 9.4 PDF Invoice Export (v1.0.26)
- Branded PDF invoices via `GET /api/orders/{id}/invoice.pdf` using fpdf2
- Admins can set a tax name and rate in Settings → General to show the tax already included in each invoice total.
- Integrates branding system: logo, primary color, app name and footer text
- Download Invoice button on order detail modal

### 9.5 Shipping
- Mark Shipped with tracking number (operator/admin)

---

## 10. Analytics & Reporting

### 10.1 Analytics Dashboard
- Stat cards: revenue (with completed-job count), pipeline, average $/hour and print hours, plus total cost and net margin when cost data exists (estimated values for the selected time range)
- Cost/revenue time-series bar chart
- Model rankings by job count
- Fleet overview

### 10.2 Cost Calculator
- Included in Community and every paid tier, together with pricing configuration
- Detailed per-model cost breakdown: material, labor, electricity, depreciation, packaging, overhead, failure buffer
- Configurable markup (the percentage added on top of cost), with the resulting margin of the price shown beside it and an equivalent target-margin entry
- Optional selling fees (a percentage of the price and a fixed amount per sale) and per-plate handling time
- Per-unit and bulk quantity pricing calculations
- Dedicated Calculator page

### 10.3 Printer Utilization Report
- Fleet summary: average utilization, total print hours, busiest printer
- Per-printer breakdown: utilization percentage, total hours, job count
- Chart and table views
- CSV export

### 10.4 Energy Tracking
- Energy totals come from Tasmota over HTTP, a Home Assistant sensor or an MQTT energy topic reporting Tasmota (`ENERGY.Total` in kWh), Zigbee2MQTT (`energy` in kWh), Shelly Gen2 or later (`aenergy.total` in Wh) or a bare number in kWh.
- Per-job energy consumption (kWh) and cost from smart plug data
- EnergyWidget in Analytics dashboard with consumption trends

### 10.5 Failure Analytics (v1.2.0)
- Failure analytics chart success and failure per printer and the top failure reasons, and show per-model and per-filament failure rates on the Analytics page.
- Built on failure logging data

### 10.6 CSV Exports
- CSV exports require `csv_export` (Pro, Education or Enterprise): jobs, models, spools and filament usage (operator and above); audit logs additionally require `audit_export` and platform superadmin authority
- Jobs, models, spools and filament-usage CSVs in Settings → System → Data Export; audit-log CSV on the Audit Log page

### 10.7 Cost Chargebacks
- Auto-links `charged_to_user_id` on job creation
- Chargeback report with date filters and per-user breakdown (jobs, hours, grams, cost)
- Report UI in Settings → System tab

### 10.8 Usage Reports
- Per-user job metrics: job count, hours, cost, accuracy
- Configurable time window (7–90 days)
- Aggregates stats by printer and model
- Gated by Pro license tier (added in v1.3.16)

### 10.9 Scheduled Reports (v1.3.19 delivery)
- CRUD for report schedule records: name, type, frequency (daily/weekly/monthly), recipients
- Supported types: fleet utilization, job summary, filament consumption, failure analysis, chargeback summary
- Toggle active/inactive, manage recipients
- Report schedule management UI in Settings → System tab
- Report runner daemon (`report_runner.py`) — executes scheduled reports and delivers via SMTP with HTML body (v1.3.19)
- "Run Now" button for on-demand report generation with immediate email delivery (v1.3.47)
- Quiet hours can defer email, push and webhooks until the end of a farm or organization window. The optional digest summarizes deferred alerts. Administrators can let critical alerts through immediately, and in-app alerts remain available.

### 10.10 Actual Cost per Print
- Every finished print shows what it really cost next to its estimate, and the total says "at least" when something was not recorded. Pro adds a Cost per print table by model or product with CSV export.

---

## 11. Multi-User & Access Control

### 11.1 Authentication
- httpOnly session cookie auth (XSS-resistant) — JWT stored in a `SameSite=Strict` cookie, marked `Secure` on HTTPS; Bearer token and X-API-Key fallbacks preserved for API clients (v1.3.59)
- OIDC/SSO via Microsoft Entra ID, Google Workspace or a generic OIDC provider, with auto-user provisioning (viewer by default); Google sign-in requires a verified email and a signed hosted-domain claim within the configured allowed domains; redirect_uri pinned to OIDC_REDIRECT_URI when set — otherwise it is derived from the request Host, so set OIDC_REDIRECT_URI or TRUSTED_HOSTS to prevent Host-header injection (v1.3.67)
- In single sign-on settings, add group rules in priority order. The first exact, case-sensitive match sets a new user's viewer or operator role and, when organizations are available, can select an organization. Microsoft Entra needs the groups claim enabled and uses group IDs. You can restrict sign-in to listed groups and update roles at sign-in for linked accounts without a local password, two-step verification or school-managed access. Existing users stay in their organization and follow the first matching rule for that organization or any organization. They keep their role if all matches point elsewhere. A known list with no match means viewer when role updates are on. Missing group information never lowers a role and blocks sign-in only when listed groups are required. Administrators are exempt. Restricting sign-in needs at least one rule. With no rules, roles are not updated.
- Unified JWT signing for local auth and OIDC
- WebSocket tokens scoped to WebSocket connections only — cannot be replayed against REST endpoints (v1.3.63)
- **Email-based user onboarding** — admin creates user with "Send welcome email" option; system generates random password and sends invite email via configured SMTP
- **Self-service password reset** — forgot-password link on login page sends a 1-hour reset token via email; `password_reset_tokens` table with single-use enforcement
- **Admin password reset email** — platform superadmins can request resets across organizations; organization admins can reset users in their authorized organization. The target account must be active and have an email address
- `GET /auth/capabilities` — public endpoint returning `{smtp_enabled}` for frontend feature gating

### 11.2 TOTP MFA (v1.3.0)
- QR code setup flow via MFASetup component
- 6-digit TOTP challenge on login
- Platform superadmins can reset (force-disable) MFA across organizations; organization admins can reset MFA within their authorized organization

### 11.3 RBAC (Role-Based Access Control)
- Three roles: admin, operator, viewer
- Non-public routes require authentication, with authorization enforced by route policy. An RBAC matrix and separate route census tests check coverage
- Viewer: read permitted resources and submit jobs by default (jobs wait for approval when approval mode is on; otherwise they join the queue)
- Operator: day-to-day production (create/edit jobs, spools, models, products and maintenance; create, schedule and ship orders — order edits are admin-only)
- Platform superadmins manage global settings and users across organizations; organization admins are restricted to their authorized organization
- Permission matrix (Settings → Access → Permissions, Pro): the server enforces every action key on every API route that performs that action, and every page key on its web page route (RoleGate) and on the page-only API reads (Timeline, Analytics, Education reports); a change applies on the next request. The platform superadmin is never locked out, and routes outside the matrix (account self-service, user and organization administration, platform settings) keep their fixed role check
- Default matrix reproduces the role defaults above: viewers submit jobs and resubmit their own rejected jobs; operators run production; adding or deleting printers, deleting models, editing orders and deleting products are admin-only

### 11.4 User Groups (v1.1.0)
- Group management UI for organizing users
- Group owner concept for targeted approval alert routing

### 11.5 Organizations (v1.3.0)
- Create organizations to group users and assign printers; models and spools created by members belong to their organization
- Member management (add/remove users) and printer assignment within organizations
- Organization management UI in Settings → Access tab

### 11.6 Scoped API Tokens (v1.3.0)
- `odin_` prefixed tokens with granular per-route scopes
- Scopes: read:printers, write:jobs, etc.
- APITokenManager component to create, list and revoke tokens

### 11.7 Session Management (v1.3.0)
- JWT `jti` tracking for session identification
- Active sessions list with device info
- Revoke individual sessions or all sessions
- Token blacklist for immediate invalidation

### 11.8 Print Quotas (v1.3.0)
- Per-user limits: jobs, grams, hours
- Configurable period: daily, weekly, monthly, semester
- Enforced at job creation
- QuotaManager component for configuration

In Quotas & Restrictions, administrators can set a monthly budget for an organisation or for prints without an organisation. Queued prints reserve their estimated cost. Choose Warn or Block to control what happens when a print would exceed the budget. Prints with no estimated cost (for example from an uploaded file) are not counted and are never blocked.

---

## 12. Security

### 12.1 Authentication Security
- Rate limiting: 10 failed login attempts per 5-minute window per IP, persisted in the database (successful logins don't count — v1.3.17); per-route slowapi limits per client IP: 10 req/min on login, MFA verify and WebSocket-token, 5 req/min on forgot/reset password, 30 req/min on print-file upload (v1.3.59)
- Account lockout: 5 failed attempts within a rolling 15-minute window lock the account until fewer than 5 failures remain in that window (persisted in the database; survives restarts)
- Password complexity: minimum 8 characters, uppercase + lowercase + number
- Login attempt audit trail with IP addresses; password change audit events (v1.3.58)
- Setup/complete endpoint hardened against 500 errors after wizard completion (v1.3.15)
- Pages with permission-matrix keys use `RoleGate`; other authenticated pages retain their existing access controls
- Password change revokes all other sessions: changing your own password keeps the session you changed it from; an admin changing another user's password, or a reset link, revokes all of that user's sessions (v1.3.66)
- MFA pending token blacklisted immediately after use — prevents session duplication (v1.3.63)

### 12.2 IP Allowlisting (v1.3.0)
- CIDR-based middleware enforcement
- Lock-out protection (can't lock yourself out)
- IPAllowlistSettings component
- Policy cached per API worker for 2 s (`ODIN_IP_ALLOWLIST_CACHE_SECONDS`, 0–30; 0 disables): a change applies at once on the worker that saved it and within that bound on the others; an unreadable policy denies requests

### 12.3 Data Protection
- Fernet encryption at rest for: printer API keys, SMTP passwords, Microsoft 365 mail client secrets, MQTT republish passwords, HTTP(S) camera addresses and RTSP(S) camera URLs with recognized embedded credential formats, webhook URLs (Discord/Slack/Telegram/ntfy), org webhook settings, and the access token held behind single-use 2-minute OIDC exchange codes (v1.3.62–v1.3.67)
- Ed25519 license key signing (production keys deployed, dev bypass removed)
- SQL injection prevention: parameterized queries + column whitelist on user updates
- Gitleaks pre-commit hook + gitleaks secret scan (redacted, fail-closed) in the Trusted Validation release gate
- Bambu camera RTSP credentials never persisted to DB — generated on demand from the encrypted printer access code (v1.3.62); ODIN encrypts all manually entered HTTP(S) camera addresses and RTSP(S) addresses with recognized credentials
- Printer API keys, smart-plug tokens, SMTP/MQTT passwords, Microsoft 365 mail client secrets and the OIDC client secret are never returned by the API (v1.3.57); webhook URLs are returned decrypted to admins for editing. New API-token secrets are returned once at creation; subsequent token listings omit them

### 12.4 GDPR data rights (export and anonymization) (v1.3.0)
- JSON export includes supported user records and file metadata; each audit-history selection is limited to 1,000 entries
- Erasure anonymizes supported identifiers while retaining operational records; personal information may remain in retained text and excluded copies

### 12.5 Data Retention Policies (v1.3.0)
- Configurable TTL per data type (completed jobs, audit logs, alert history), applied manually or with optional nightly cleanup around 3 am farm time. Timelapse TTL is stored but not yet applied
- Manual cleanup trigger
- DataRetentionSettings component

### 12.6 Auth Bypass Prevention
- `/label` endpoints: API-key perimeter exemption matches only paths ending in the `/label` or `/labels/batch` segment (not substrings such as `/relabel` or `/labelx`); exempted routes still enforce route-level authentication
- Branding: only GET unauthenticated; PUT/POST/DELETE require admin
- Setup endpoints: permanently locked after setup completion

### 12.7 WCAG 2.1 Accessibility (v1.3.0)
- Skip-to-content link
- Landmark roles on major page sections
- `aria-label` on 50+ icon-only buttons
- The shared Modal and additional local dialogs provide dialog roles and modal accessibility attributes
- Form label associations
- Table scope="col" headers on the Jobs and Chargeback tables
- Progressbar roles on progress indicators

---

## 13. Notifications

See [Alert settings](docs/features/alerts.md) for thresholds, delivery channels and quiet hours.

### 13.1 Channels
- **Browser Push** — standard Web Push with locally generated VAPID keys (no third-party push account or API key); delivery goes through each browser vendor's push service
- **Email** — On Pro, Education and Enterprise, choose username and password or Microsoft 365 app sign-in under Settings → Notifications. New settings check the mail server's TLS certificate by default. Existing settings stay unchanged and show a notice if the check is off. Send Test Email checks whether the server accepts the message and explains failures. [Microsoft 365 setup](docs/MICROSOFT_365_MAIL.md) · [Password sign-in and certificates](docs/MICROSOFT_365_MAIL.md#password-sign-in-and-certificates)
- **Webhooks** — Pro, Education and Enterprise support Discord, Slack, ntfy, Telegram, Pushover, WhatsApp and generic JSON. The event filter lists every alert type.
- **ntfy** — lightweight push via HTTP POST
- **Telegram** — Bot API integration
- **WhatsApp** — Meta Business API integration with phone_number_id, recipient, and bearer token
- **Pushover** — Native Pushover API with priority mapping (critical → priority 1, others → priority 0)

### 13.2 Quiet Hours
- Platform administrators can set farm alert hours and the digest in Settings. An enabled organization window takes precedence. Hours use UTC until the administrator confirms local time.
- External notifications wait during the window. “Critical alerts ignore quiet hours” sends critical alerts immediately and omits them from the digest. The switch defaults to off.
- In-app alerts still saved to the database so nothing is lost
- When the window ends, an automated digest is delivered: per-user via email + browser push (respecting each user's alert_preferences), per-org via a combined webhook dispatch
- Idempotent via UNIQUE `quiet_hours_digest_sends(user_id, scope_key, window_ended_at)` (per-user email/push) and UNIQUE `quiet_hours_org_digest_sends(scope_key, window_ended_at)` (per-org webhook) — sibling workers and daemon restarts can't produce duplicate sends (v1.8.5)

### 13.3 In-App Alerts
- Users receive a low-filament alert when a spool loaded on a printer drops below their threshold (100 g by default). Webhooks and MQTT use the lowest threshold in scope. Print usage, AMS measurements, weighing and balance corrections all count.
- Alert bell icon with unread count in header
- Printer details show the last firmware version the printer reported, the date ODIN first saw it if a previous version is on record, and any update the printer reports. ODIN keeps the latest 20 versions per printer without making extra requests.
- One offline alert covers at least three printers with the same connection type in one organization when at least half of those seen in the last day stop answering within 30 minutes. It includes any firmware changes seen in the past week. Shared printers and printers with restricted access keep individual alerts.
- Platform administrators can set the printer offline alert delay in Settings > Notifications (2–60 minutes, default 5). For a silent printer, the 90-second heartbeat expiry plus the default delay means an alert about 6½ minutes after last contact. An explicit disconnect can start the delay sooner.
- Print started is off by default. ODIN can alert you when it sees a print begin, including prints started at the printer.
- Bed cooled alerts include Klipper printers that report bed temperature.
- Alert types: print_started, print_complete, print_failed, print_paused, print_cancelled, printer_error (v1.3.15), printer_offline, spool_low, maintenance_overdue, job_submitted, job_approved, job_rejected, spaghetti_detected, first_layer_issue, detachment_detected, bed_cooled, queue_added, queue_skipped, queue_failed_start, audit_integrity
- Filterable Alerts page
- Mark individual alerts as read
- Delete alerts (operator/admin)
- Targeted approval alerts routed to group owners (v1.1.0)

---

## 14. Integrations

### 14.1 MQTT Republish (Enterprise)
- Forward printer events to configurable external MQTT broker
- Topics: {prefix}/<printer>/status (live printer telemetry), {prefix}/<printer>/job (print started/completed/failed) and {prefix}/alerts (alerts that have at least one in-app recipient, e.g. printer/HMS errors, print failures, queue skipped/failed-start and opted-in queue-added)
- Use with Home Assistant, Node-RED, Ignition

### 14.2 Prometheus Metrics
- `/api/v1/metrics` endpoint (alias `/api/metrics`) in Prometheus text format; scrape with an API token that has `read:analytics`
- Printer telemetry (nozzle/bed temperature, print progress, lifetime hours and prints), fleet online/printing/idle/error counts, job/queue/order/spool counts, unread alerts, and system health (database up, build version, process uptime)
- Grafana-ready

### 14.3 WebSocket
- `/ws` endpoint for real-time push to frontend
- Pushes live printer telemetry, job and alert events to the frontend, supplementing periodic polling (pages keep refetch intervals as fallback; printer detail refreshes by 5 s polling)

### 14.4 REST API Documentation
- Swagger UI at `/api/docs` works without internet access. The old `/api/redoc` link opens the same page.

### 14.5 Spoolman
- Link O.D.I.N. spools to external Spoolman instance via `spoolman_spool_id`
- Preview Spoolman inventory and import selected spools and their filaments. Linked spools report print consumption on job completion via `PUT /api/v1/spool/{id}/use`
- SSRF-safe dispatch via a dedicated DNS-pinned Spoolman client (`_post_spoolman_usage`: user-configured Spoolman URL resolved and validated, metadata/link-local destinations refused, no redirects or proxies, public destinations blocked in ITAR mode)
- Spoolman delivery failures are logged. Manual-completion failures are appended to job notes; printer-observed delivery outcomes are retained in the filament-delivery outbox

### 14.6 Home Assistant Integration (0.3.0)
- A Spools loaded sensor for each printer, Last print finished and Plate cleared times, a Next job sensor that says what is queued and whether it is ready, and a printer no longer shows "error" after its print completed.

---

## 15. White-Label Branding

### 15.1 Branding Customization
- Custom application name and subtitle
- Primary and accent color customization
- Logo upload
- 64 font choices across display (28), body (24) and monospace (12) selectors (44 distinct typefaces plus system defaults; Inter, Space Grotesk, JetBrains Mono, IBM Plex Mono and IBM Plex Sans are bundled, others use locally installed fonts)
- Branding applied across the UI and PDF invoices (app name, primary color, footer, PNG/JPEG/WebP logo)
- CSS custom properties approach

---

## 16. UX & Interface

### 16.1 Themes
- Light/dark mode toggle (sun/moon icon in header)
- Persisted to localStorage
- **User theme preferences** — accent color and sidebar style stored server-side per user via `GET/PUT /api/auth/me/theme`
- Theme settings persist across devices via user account (not just localStorage)

### 16.2 Navigation
- Sidebar grouped as Print, Farm, Materials, History and Insights (History and Insights fold, remembered per browser), with waiting-job and unread-alert counts; the audit log is reached from Settings > System; collapses to hamburger on mobile
- Fleet status on the sidebar Printers row (printers online; counts by state on hover and for screen readers)
- Global search (Cmd+K or /) with result highlighting across printers, jobs, models, spools, orders, products

### 16.3 Keyboard Shortcuts
- `?` — help modal
- `/` — focus search
- `N` — new item (context-dependent)
- `G then D/J/P` — navigate to Dashboard/Jobs/Printers
- `F` — Control Room mode (Cameras page)
- `Escape` — close modal/exit mode

### 16.4 PWA
- Progressive Web App with manifest and service worker
- Add-to-homescreen, standalone mode
- Installable web app (v1.2.0)

### 16.5 Internationalization
- Multi-language: EN, DE, JA, ES, IT (8434 keys covering the menu, phone header, printer cards and layouts, printer details, printer setup, maintenance, visits, cameras, Models, Profiles, Projects, Print Archive, filament settlement, Timelapses (recording, editing and archive settings), Jobs (including scheduling, approvals, print starts, completion and traceability), Orders (including products, costs, payments, shipping and store connections), Calculator, Upload, Dashboard, Alerts, global search, keyboard shortcuts, first setup, sign-in, password reset, account security, API tokens, slicer connections, Consumables, the energy widget, TV dashboard, streaming overlay, Analytics, Cost per print, Print Log, printer utilization, Education classes, submissions, training and reports, Vision detections, training photos and settings, push notification errors, Spools (inventory, tags and scanning, filament library, demand, Spoolman and label design and printing), Settings (General, Notifications, security, organizations, quotas, audit logs, retention, System, backups, integrations, reports, budgets and licenses), Permissions, Branding and user administration)

### 16.6 Dashboard Layout
- Responsive printer card grid that adapts to the screen width
- Maintenance alerts widget with progress bars and overdue badges

### 16.7 Settings Consolidation
- 10 tabs in Advanced view; 9 in Simple view (Vigil AI is hidden)
- Simple/Advanced view toggle
- Sub-sections: General, Filaments, Notifications, Access, Integrations, Vigil AI (Advanced only), Branding, License, System, Logs
- Farm time zone: set it once in Settings > General so "Completed today", daily totals and Home Assistant's day follow your clock instead of UTC. Quiet hours can use it too.

### 16.8 Live Application Log Viewer
- Real-time log viewer in Settings → Logs tab (admin-only)
- Log sources: backend, MQTT monitor, Moonraker, PrusaLink, Elegoo, Anycubic LAN, go2rtc, supervisord, timelapse, vision, report runner
- Level filter buttons (ERROR, WARNING, INFO, DEBUG)
- Text search with keyword highlighting
- SSE streaming mode for live tail (`GET /api/admin/logs/stream`)
- Static log fetch with pagination (`GET /api/admin/logs`)

### 16.9 Support Bundle Generator
- One-click diagnostic ZIP download from Settings → System tab (admin-only)
- Bundle contents: system_info.json, connectivity.json, settings_safe.json, recent_errors.txt, db_health.json, bundle_metadata.json
- Privacy filtering redacts recognized credential and address patterns; review custom URLs and support-bundle text before sharing
- `GET /api/admin/support-bundle` returns ZIP as streaming download

---

## 17. Maintenance

### 17.1 Maintenance Tracking
- Maintenance task templates with intervals in print hours, calendar days, completed prints, or grams of filament. The first interval reached makes service due. Tasks can apply to all printers, chosen printers, or chosen models. [Maintenance guide](docs/features/maintenance.md)
- Logging a service resets that task’s intervals and the printer’s care counters. Count and filament tasks show completed prints or grams since service against the interval. Hour and calendar intervals also show the next due print-hour reading or date.
- Dashboard widget shows overdue and nearly-due tasks
- Care counters: total print hours and prints, plus prints and hours since last maintenance

---

## 18. Backup & Restore

### 18.1 Database Backups
- Create point-in-time database snapshots (admin-only)
- Download backup files
- Backup restore via UI (v1.3.0) — upload a SQLite .db backup through the restore panel; it is validated and staged with an automatic pre-restore safety backup, then applied offline on the next restart (PostgreSQL deployments use pg_dump .dump archives)
- Uses SQLite `VACUUM INTO` (not file copy) during WAL mode, so a backup holds only live data
- Automatic daily verified backups on SQLite, keeping 7 daily and 4 weekly; never made from a database that fails its integrity check
- Scheduled read-only integrity checks on SQLite: a failure raises a critical alert and shows on `/health`, and ODIN never repairs the database itself

---

## 19. Audit & Compliance

### 19.1 Audit Log
- Searchable `audit_logs` history of audited password and SSO sign-in outcomes, print-file uploads, model/mesh and backup/timelapse downloads, project/profile/training-data and CSV exports, print submission and dispatch, and administrative changes.
- Request events record the user and peer IP when available. OIDC success identifies the user by entity ID and details username; CSV identity columns are populated without assigning a password/JWT authentication kind. Failed sign-ins do not identify a verified user. Erased actors and older or unbound events can be unknown.
- Live camera starts (WebRTC, MJPEG, snapshots and OBS) and timelapse playback are audited at most once per user/resource/transport every 15 minutes across workers; MJPEG renews its audit window during streaming. Required audit failures refuse media or end an established stream. Automatic dispatch identifies the scheduler and submitting/approving user IDs when known.
- Audit log viewer (platform superadmin only)
- CSV export with filters (v1.0.26; Enterprise license), capped at 5,000 entries with truncation headers and a notice to narrow dates.
- Audit log introduced in v1.2.0

### 19.2 Bulk Operations (v1.3.0)
- Jobs: multi-select checkboxes with bulk cancel, priority change, reschedule, delete
- Printers: bulk enable, disable, add tag (API-level)

---

## 20. License System

### 20.1 License Tiers
- Community (free, 5 printers, 1 user; browser push notifications, cost calculator and pricing configuration included)
- Pro (Community features + unlimited printers/users, orders, analytics, CSV exports, SSO, usage reports and the option to prioritize prints that finish during attended hours)
- Education (Pro features + job approval + user groups + quotas; unlimited printers and users)
- Enterprise (Education features + tamper-evident audit log with SIEM streaming and CSV export, part traceability with certificates of conformance, controlled-part handling, and MQTT event republishing; unlimited printers and users; up to 3 Instances per licensed Site: production plus staging, test or disaster recovery). MFA, IP allowlist and GDPR export are included in every tier, including Community. Organization management requires the Education/Enterprise `user_groups` entitlement.

### 20.2 License Enforcement
- Ed25519 signed license files, verified locally (no phone home)
- Air-gap friendly — works without network after activation, and activation itself can be done offline through another internet-connected device
- Offline clock rollback detection: 24-hour skew tolerance, process monotonic time and durable file/database checkpoints; see [limits and recovery](docs/LICENSE_ENFORCEMENT.md)
- Expiry refreshes frontend capabilities at the deadline, on window focus and after feature-denial responses
- Printer/user creation services enforce capacity for API, setup, SSO and roster/CSV import entry points
- SSO login, callback and exchange require a current entitlement; local password/MFA login remains available for recovery
- Frontend gating via ProGate component + LicenseContext
- License upload via Settings UI (admin-only)
- Online activation/unactivation/reactivation via license portal
- Offline activation via JSON file exchange for air-gapped deployments
- Grant system — each key has N concurrent activation slots
- BSL 1.1 license — converts to Apache 2.0 on the Change Date (2029-02-07) or four years after a version's first public release, whichever comes first

### 20.3 License Portal (runsodin.com)
- Integrated into marketing site as Vercel serverless functions (Neon Postgres)
- Online activation: POST key + installation_id → signed license file
- Online unactivation: frees grant for use on another server
- Reactivation: re-issues license with updated tier/feature config
- Offline activation/unactivation via JSON file upload portal
- License verification/heartbeat endpoint (updates last_seen_at)
- Admin portal: CRUD license keys, view activations, force-unactivate, activity log
- ODIN-XXXX-XXXX-XXXX key format (31-character uppercase charset that excludes the look-alikes 0/O and 1/I/L)
- Ed25519 signing compatible with ODIN's embedded verifier
- Default LICENSE_SERVER_URL=https://runsodin.com (configurable)

### 20.4 Pro Trial
- 14-day Pro trial: one per installation and per email; data is kept when it ends

---

## 21. Supported Printer Protocols

### 21.1 Bambu MQTT
- Printers: X1C, A1, P1S, H2D
- Rack positions show the material and colour the printer reports for an external feed.
- Sending a job to an externally fed H3C rack position is Experimental. The start command was read from a Bambu Studio send to position 8 on a real H3C; no job sent from ODIN to such a position has been printed yet. Filament used from an externally fed position is recorded without a spool.
- After ODIN sends a job to an H3C, it checks that the printer feeds from a position the job was sent to and raises one critical alert for the job if it does not (Experimental). The check does not stop the print.
- Bambu Lab H3C job sending and print controls are Supported. Job sending, resume and stop were verified on a real Bambu Lab H3C. Multi-tool jobs were verified with up to five tools.
- Main monitoring and dispatch clients use MQTT 3.1.1 over TLS on port 8883; the legacy Bambu integration/test client uses MQTT 5
- Receives: temps, progress, state, AMS RFID, HMS errors, camera URL, fan speed
- Credentials: serial + access code, Fernet-encrypted at rest

### 21.2 Moonraker REST
- Printers: Klipper printers running Moonraker (for example Voron, QIDI, Sovol). Kobra S1 job sending through Moonraker is Experimental and off unless the server operator sets `ODIN_KOBRA_S1_SENDING=1`; it requires attended explicit dispatch and bed-clear confirmation. Kobra 3 remains refused for job sending
- Connection: REST API polling (every 3 s)
- Receives: temps, progress, state, layers, fan speed, webcam URL

### 21.3 PrusaLink REST
- Printers: MK4/S, MK3.9, MK3.5, MINI+, XL, CORE One
- Connection: REST polling
- Receives: temps, progress, state, camera snapshot, fan speed (v1.1.4)
- Error recording to HMS error history (v1.1.4)
- Offline detection after 5 consecutive poll failures (v1.1.4)

### 21.4 Elegoo SDCP
- Printers: SDCP printers such as the Centauri Carbon
- Connection: SDCP WebSocket protocol
- Monitoring plus pause, resume, speed and stop; job sending is Experimental and requires a platform administrator's per-printer opt-in (not verified on real hardware)
- Receives: temps, progress, state, fan speed (v1.1.4), enclosure temperature (v1.1.4)
- Print failure detection on state transition (v1.1.4)
- Offline detection after 60-second timeout (v1.1.4)

### 21.5 Anycubic LAN mode
- Printers: Kobra S1, Kobra 3
- Monitoring only; no job sending

### 21.6 OctoPrint (Experimental)
- Built from public REST API documentation; not verified on real hardware
- Monitoring, pause and stop work; job sending and other controls require a platform administrator's per-printer opt-in

### 21.7 Ultimaker (Experimental, monitoring only)
- Built from public local REST API documentation; not verified on real hardware
- Monitoring only; no job sending or controls, including pause and stop

---

### 21.8 Elegoo Centauri Carbon 2 (Experimental)

Monitor prints, temperatures and Canvas slots over LAN Only. The camera uses the printer’s local stream. A platform administrator can enable pause, resume and stop per printer. Start jobs on the printer or in ElegooSlicer. Hardware verification is pending. [Setup guide](docs/printers/elegoo-cc2.md)

### 21.9 Raise3D (Experimental, monitoring only)

Monitor printer status, temperatures and print progress over the local Remote Access API. ODIN cannot send jobs or control the printer. Built from two open-source clients and not yet tested on real hardware. [Setup guide](docs/printers/raise3d.md)

## 22. Deployment

### 22.1 Docker
- Single container with supervisord managing the backend, printer monitors and support processes (backend, mqtt_monitor, moonraker_monitor, prusalink_monitor, octoprint_monitor, ultimaker_monitor, raise3d_monitor, elegoo_monitor, anycubic_lan_monitor, go2rtc, vision_monitor, timelapse_capture, report_runner, db_guardian)
- Container runs as non-root `odin` user (v1.3.59)
- `docker compose up` deployment
- Volume mount for persistent data (database, backups, uploads, logs, secrets, timelapses)
- Auto-generated secrets on first run
- Onboarding wizard on first launch (6 steps: Welcome → Create Admin and farm name → Pick a Tier → Add Printer → Network → Ready); the farm name sets the app name on Pro and above
- Setup endpoints permanently locked after completion

### 22.2 GHCR Distribution
- Images published to `ghcr.io/hughkantsime/odin`
- Version-tagged (e.g., `v1.3.0`)
- CI/CD via GitHub Actions: manually dispatched trusted validation, image publication and promotion workflows

### 22.4 Installer & Updater (v1.3.16)
- `install.sh` — curl-pipe-bash first-time installer with preflight checks (Docker, compose, ports), interactive config, image pull, health wait
- `update.sh` — self-updating updater with version diffing, `--force` flag, rollback instructions
- Optional update check (since 2.6.0): off unless an administrator turns it on in Settings. When on, the server asks GitHub for the release list automatically at most once a day and shows a notice when a newer version exists. It stays off in ITAR mode and when `ODIN_UPDATE_CHECK=off`. Nothing is installed automatically.
- Non-TTY mode for automated/scripted installs (detects pipe, skips interactive prompts)
- Security hardening: no `eval`, `.env` permissions locked to 0600, SIGINT traps for clean abort
- Test suite (`tests/test_installer.sh`) — 43 unit/static checks plus 17 Docker integration checks of install and update, with isolated end-to-end installer tests in `tests/test_release_control/`

### 22.5 Windows Installer
- PowerShell one-liner: `irm https://raw.githubusercontent.com/HughKantsime/runsodin/master/install/install.ps1 | iex`
- Preflight checks: Windows version, Docker Desktop, WSL2 backend, disk space, port availability
- Interactive config: host IP detection, timezone, compose download, env generation
- Health check with automatic browser open on success
- Step-by-step WINDOWS_INSTALL.md guide with prerequisites, manual steps, troubleshooting

### 22.6 Documentation Wiki
- Docusaurus 3 site at `docs.runsodin.com`
- Documentation pages covering introduction, getting started, configuration, security, features, companion apps, integrations, API reference and troubleshooting
- Dark mode default with ODIN brand colors
- Documentation link in Settings page

### 22.3 Database Migrations
- Idempotent, checksummed schema migrations (including legacy column additions) run by `entrypoint.sh` on every container start
- Tables: api_tokens, active_sessions, token_blacklist, quota_usage, model_revisions, report_schedules, timelapses (v1.2.0–v1.3.0)
- Columns: MFA fields on users, quota fields on users, chargeback columns on jobs, org columns on groups/printers/models/spools, timelapse_enabled on printers

---

### Display currency

Administrators choose a display currency in Settings → General. Signed-in clients read `currency` and `currency_basis` from `GET /api/config` (also `/api/v1/config`). The setting belongs to the caller’s organization, or to the installation for a caller without an organization. Unset values are null. Clients show plain numbers when unset and use any currency recorded on a transaction. The setting labels amounts without conversion. Older estimates were calculated from the price settings in effect at the time.

## 23. Native Apps

iOS and macOS are distinctively different by design, not two flavors of
the same "companion" app. iOS + iPadOS is a mobile-first companion for
fleet monitoring and on-the-go control. macOS is a desktop client that
mirrors the web dashboard's layout and adds menu-bar / keyboard-shortcut
conveniences a browser tab can't provide.

### 23.1 iOS / iPadOS — Mobile companion
- Platform — iPhone + iPad, SwiftUI, requires iOS 17+
- Widgets — 5 widgets: small / medium / large fleet (extra-large on iPad), Lock Screen inline / rectangular / circular, StandBy (small)
- Live Activities — iOS 17+ with Dynamic Island; tracks progress, ETA, bed/nozzle temps, layer count; state-aware glyphs (printing / paused / completed / failed); explicit push-token failure surfacing
- iPadOS — split-view layout with sidebar navigation
- Kiosk / Always-On mode (iPad) — multi-camera full-screen grid, brightness dimming, inactivity auto-dim, idle-timer disable
- Scope by design: no file upload, no vision-detection review, no timelapse playback, no login-as-SSO-user — those live on the web dashboard where they belong

### 23.2 macOS — Desktop client
- Platform — native Mac target (separate bundle ID), requires macOS 14+
- 3-column NavigationSplitView — sidebar + content + detail, mirrors the web dashboard layout
- Menu-bar presence — fleet-status glyph + popover with printer list and quick actions without opening the main window
- Launch at login — SMAppService registration
- App menu shortcuts — ⌘R refresh fleet, ⌘⇧P pause all printers, ⌘⇧E emergency stop
- "Open Web UI" menu item — one-click jump to the web dashboard for vision-detection review, timelapse playback, and file upload
- Settings window — native macOS ⌘, keyboard shortcut + dedicated Settings scene
- Toggle between Dock app and menu-bar-only mode via `appMode` preference

### 23.3 Shared by both native platforms
- Multi-instance — save multiple ODIN servers and choose one at sign-in; switching servers signs out of the current one
- Fleet view — live printer status, progress, temperatures, filters (Printing / Idle / Error / Offline)
- Printer detail — AMS slots, pause/resume, lights, speed/fan control, cancel job, HMS errors
- Queue — Active / Pending Approval / Pending / Scheduled / Completed sections; approve, reject, cancel, reprint
- Spools — list with color swatches, assign to printer, mark empty
- Cameras — live WebRTC feed via the server's go2rtc, shown inline on iOS, iPadOS and macOS
- Alerts — severity grouping (Critical / Warning / Info), dismiss, mark read
- Biometric unlock — Face ID / Touch ID gating refresh-token reads (macOS uses LAContext equivalently)
- Offline cache — SwiftData keeps the last fetched fleet state visible on network drop
- WebSocket live updates — printer state pushed to the UI without polling; HTTP polling fallback on connection failure

### 23.4 Web dashboard is home base for
- Vigil vision-detection review and training feedback
- Timelapse playback and editing
- Print-file upload
- Microsoft Entra ID and Google Workspace SSO login
- TOTP MFA enrollment

The macOS app exposes an "Open Web UI" menu item for these; the iOS
apps link out when relevant. visionOS is not currently shipped.

---

## Feature Introduction Timeline

| Version | Date | Features Added |
|---|---|---|
| v0.1.0–v0.6.0 | 2026-01-27–30 | Core: dashboard, printers, jobs, models, spools, .3mf upload |
| v0.7.0–v0.9.x | 2026-01-30–02-02 | Auth, JWT, cameras, RBAC, branding, mobile responsive |
| v0.11.0 | 2026-02-02 | Maintenance, permissions matrix, workflow pipeline |
| v0.13.0–v0.14.0 | 2026-02-03 | Pricing, analytics, CSV export, orders, products, BOM |
| v0.15.0 | 2026-02-04 | Dashboard progress bars, MQTT job auto-linking, search, favorites |
| v0.16.0 | 2026-02-01 | Moonraker/Klipper integration, QR scanner |
| v0.17.0 | 2026-02-03 | Universal printer abstraction, alerts, SSO, Control Room, push, webhooks, email, e-stop |
| v0.18.0 | 2026-02-05 | License gating, MQTT republish, Prometheus, WebSocket, i18n, PWA, smart plugs, keyboard shortcuts, quiet hours, HMS decoder, drag-drop queue, failure logging |
| v0.19.0 | 2026-02-07 | Analytics redesign, utilization report, light mode, PrusaLink/Elegoo adapters, stat cards, PiP, due dates, priorities |
| v1.0.0 | 2026-02-09 | Security audit (53 findings), RBAC on all 164 endpoints, Ed25519 production keys |
| v1.0.26 | 2026-02-10 | PDF invoices, at-risk warnings, audit export, Quick Print, gitleaks, 35 unit tests |
| v1.0.33 | 2026-02-10 | Consumables, telemetry snapshots, fan speed, HMS history, nozzle lifecycle |
| v1.0.32 | 2026-02-10 | Camera auto-discovery for all printer types |
| v1.1.0 | 2026-02-11 | User groups, 64 web fonts, printer toolbar, job/order edit modals, Settings consolidation, dashboard layout, targeted approvals |
| v1.1.3 | 2026-02-11 | Camera Detail View, TV Dashboard |
| v1.1.4 | 2026-02-11 | Elegoo + PrusaLink telemetry parity (fan, snapshots, pruning, offline detection) |
| v1.2.0 | 2026-02-12 | Timelapse management, audit log, PWA install, per-job time tracking, failure analytics, printer tags, filament drying log, quick-schedule presets |
| v1.3.0 | 2026-02-12 | TOTP MFA, scoped API tokens, session management, IP allowlist, organizations, print quotas, cost chargebacks, GDPR, data retention, scheduled reports (definitions), bulk operations, backup restore UI, model versioning, WCAG 2.1, Vigil AI failure detection |
| v1.3.1–1.3.4 | 2026-02-12 | Bugfixes: vision_monitor crash-loop prevention, numpy<2 pin for ONNX compatibility, SQLAlchemy connection pool leak in middleware, "Vision AI" → "Vigil AI" rename |
| v1.3.5–1.3.9 | 2026-02-12 | Printer controls routing, unique MQTT client_id, camera auto-discovery revert, Bambu pause/resume, print_jobs schema migration |
| v1.3.10–1.3.12 | 2026-02-12 | Alert dispatch fixes, auto-create jobs on Bambu print completion, timezone fixes, auto-job field defaults |
| v1.3.13–1.3.14 | 2026-02-12 | Time-window job matching, stale schedule cleanup, deadlock/race condition/timezone fixes |
| v1.3.15 | 2026-02-13 | Sandbox test config |
| v1.3.16 | 2026-02-13 | Curl-pipe-bash installer, self-updating updater, installer test suite (59 tests), setup endpoint hardening, usage reports added to Pro tier, PRINTER_ERROR alert type, uppercase status enum consistency |
| v1.3.17 | 2026-02-13 | Rate limiter fix (only count failed logins), RBAC test alignment, test suite hardening |
| v1.3.18 | 2026-02-13 | Proactive stale schedule cleanup, Settings/Audit RBAC route guard, create_model field fix, 13 test failures resolved, test cheating eliminated (1022 passing) |
| v1.3.19–1.3.22 | 2026-02-13 | Model versioning revert, revision picker in job form, bulk ops on Printers/Spools, report runner daemon (scheduled email delivery), org resource scoping, hardcoded credentials removed from test env |
| v1.3.23–1.3.24 | 2026-02-13 | Local dev/test pipeline (Makefile, deploy_local.sh, macOS compat), login redirect loop fix, setup endpoint post-admin locking, license feature gating fix, Timeline click-to-inspect drawer, CameraModal live print context |
| v1.3.25 | 2026-02-13 | Toast notification system, React Error Boundary, ConfirmModal, 404 page, Dashboard clickable cards, Timeline touch/auto-scroll, Models search, upload progress bar, Settings Access accordion, admin user search, AuditLogs user column, Analytics date range, Order/Spool/Camera UX improvements, modal accessibility (~15 modals) |
| v1.3.26 | 2026-02-14 | Backend router split: main.py (11,550 lines) → 13 router modules + deps.py; CORS hardening; JWT secret fail-fast; Legal docs (ToS, Privacy Policy, Vigil disclaimer) |
| v1.3.27 | 2026-02-14 | API versioning (/api/v1/ with /api/ backwards compat), CSP + security headers, Alembic migrations (27 tables), bulk CSV user import, education mode toggle, marketing site pages, Vision SQLAlchemy unification, UI industrial polish, "O.D.I.N." branding across 12 files |
| v1.3.28 | 2026-02-14 | Implicit org scoping (get_org_scope helpers), UpgradeBanner/UpgradeModal, FERPA/COPPA/VPAT guidance documents, README rewrite with badges and comparison table |
| v1.3.29–1.3.32 | 2026-02-15–16 | True light mode (150+ CSS overrides, all 15 brand variables), theme-aware Recharts, BrandingContext specificity fix, MutationObserver theme toggle reactivity |
| v1.3.33–1.3.36 | 2026-02-16 | Printer command allowlist, monitor DB centralization, legal/compliance audit remediation (self-hosted fonts, MFA encryption guard, periodic session cleanup, error sanitization, GDPR export/erase UI), code smell remediation (25 bare excepts, deprecated utcnow(), dead code), frontend API consolidation (6 local API layers removed) |
| v1.3.37–1.3.44 | 2026-02-16–17 | Doc updates, datetime mismatch fixes, Analytics styling, standardized page headers (23 pages), setup wizard fixes, JWT library migration (python-jose → PyJWT, unmaintained → maintained) |
| v1.3.45–1.3.46 | 2026-02-17–18 | Org-level settings (quiet hours, default filament, webhook, branding overlay), installation-bound license activation (Ed25519 binding, offline activation), pricing finalized ($15/mo Pro), marketing site → Vercel |
| v1.3.47–1.3.50 | 2026-02-20 | Scheduled Reports "Run Now" button (on-demand email delivery), WCAG improvements (aria-busy, sr-only live region), RBAC test suite: all 839 tests passing, browser notifications (native OS push, no external service), bugfixes (route ordering 422, scheduler timezone, spool weigh 500, macOS EDEADLK) |
| v1.3.51–1.3.55 | 2026-02-20–21 | Internal stabilization and test hardening |
| v1.3.56 | 2026-02-21 | Dispatch compatibility guardrails: bed dimension + API type guards at dispatch time; metadata extraction from gcode/3mf at upload; printer bed config fields; Models page compatibility badges; gcode/bgcode file support |
| v1.3.57 | 2026-02-21 | Security hardening: api_key stripped from printer responses, camera URL credential sanitization in API, missing auth guards added, last-admin delete protection, SSRF blocklist, XXE prevention (defusedxml), ZIP bomb protection (100 MB upload / 500 MB decompressed), path traversal fix on revision upload, HSTS header, error message sanitization |
| v1.3.58 | 2026-02-21 | Security hardening: JWT 256-bit entropy, numeric field bounds validation (Pydantic), camera URL scheme/SSRF/metachar validation, webhook SSRF validation, audit events for login + password change, GDPR export completeness (api_tokens, quota_usage) |
| v1.3.59 | 2026-02-21 | Security hardening: httpOnly session cookie auth (XSS protection), go2rtc HLS/API bound to 127.0.0.1 (network isolation), container non-root user (odin), global rate limiting via slowapi (10/min auth, 30/min upload), API token scope enforcement (read/write/admin), WebSocket auth tokens |
| v1.3.61 | 2026-02-21 | Auth coverage sweep: require_role() on all previously unguarded endpoints; Groups IDOR fix; OIDC default role changed viewer (was operator), auto_create_users default false; metrics endpoint auth; education usage report scoped to caller's group |
| v1.3.62 | 2026-02-21 | Credential encryption: SMTP password, MQTT republish password, user-supplied camera URLs encrypted with Fernet at rest; Bambu RTSP credentials no longer persisted to DB |
| v1.3.63 | 2026-02-21 | WebSocket token REST rejection (ws-token cannot replay against REST), MFA pending token blacklisted on use, revoke_all_sessions cookie-auth fix |
| v1.3.64 | 2026-02-21 | Frontend security: Three.js bundled from npm (no CDN), CSP connect-src wildcards removed, OIDC code exchange fixed (frontend now handles ?oidc_code= param), Google Fonts CDN removed from Branding page |
| v1.3.65 | 2026-02-21 | Path traversal fixes on timelapse serve/delete, vision training export, model revision revert; 100 MB limit on revision/backup uploads; 500 MB ONNX upload limit; backup trigger scan; label_class allowlist |
| v1.3.66–1.3.67 | 2026-02-21 | OIDC login fix (httpOnly cookie on code exchange), logout blacklists Bearer JWT, password change revokes all sessions, Bambu SSRF check, stored_path removed from print-file responses; OIDC redirect_uri pinning, oidc_auth_codes Fernet-encrypted, org webhook_url encrypted, onnxruntime 1.20.1 (CVE-2024-25960), Docker base image digest pinning, go2rtc binary SHA256 verification, VITE_API_KEY footgun removed, webhook URL encryption, API_KEY startup warning |
| v1.3.68 | 2026-02-21 | Spool label endpoint auth fix, GET /config accessible to viewer (non-sensitive fields only), package-lock.json sync |
| v1.3.69 | 2026-02-23 | RBAC matrix: ~120 routes added (1507 total tests, all passing), CI security pipeline (gitleaks + bandit + pip-audit + npm audit), invoice PDF crash fix (em dash in fpdf), retention cleanup 500 fix |
| v1.3.70 | 2026-02-24 | Competitive parity (HMS expansion, skip objects, speed adjust, resizable cards, OBS overlay, log viewer, support bundle, email onboarding, password reset, print archive); platform expansion (timelapse editor, build plate detection, slicer profiles, H2D dual-nozzle AMS, Windows installer, docs wiki) |
| v1.3.74 | 2026-02-25 | Feature depth track: archive depth (print log, comparison, tags, reprint, projects), printer controls (fan speed, AMS RFID refresh, AMS slot config, plate-cleared), batch job send, file duplicate detection, WhatsApp + Pushover notifications, low-stock spool alerts, PA profiles, Spoolman link, CSV spool export, user theme preferences |
| v1.3.75 | 2026-02-25 | Multi-plate reprint, H2D external spools, scheduler target types, bed cooled + queue notifications, filament auto-deduction, Italian locale, Projects page |
| v1.3.76 | 2026-02-25 | Printer model auto-detection for all 4 protocols |
| v1.4.0 | 2026-02-26 | Modular architecture: 12 domain modules, app factory, InMemoryEventBus, ModuleRegistry DI, module-owned migrations, 171 contract tests |
| v1.4.1–v1.4.3 | 2026-02-26–27 | Route sub-router decomposition, frontend modular refactor (api/ + pages/ + components/ reorganization), cross-module violation cleanup, oversized file splitting |
| v1.4.4–v1.4.7 | 2026-02-27–28 | Circular import fixes, alerts 500 fix, WebRTC signaling fixes, archive data completeness, 3D model viewer in archives, cancelled print archiving, multi-filament deduction |
| v1.5.0 | 2026-03-03 | Design system (13 UI primitives), printer detail page, sidebar extraction, modal migration, filter persistence, frontend test infra, ESLint, bundle analysis, utility consolidation |
| v1.5.1–v1.5.2 | 2026-03-04 | Analytics enum fixes, scoped token auth, license portal integration (activate/unactivate/reactivate), Ed25519 key update |
| v1.5.3 | 2026-03-05 | Complete UI redesign (117 files): industrial aesthetic, CSS custom property system, SpoolRing component, all emoji→Lucide icons, camera views redesigned |
| v1.5.4–v1.5.8 | 2026-03-11–12 | Timeline overlap fix, session cookie auth fix, go2rtc camera pipeline (sync on startup/connect/signaling), AMS slot creation, GHCR Git LFS |
| v1.5.9 | 2026-03-12 | Unified filament visualization (SpoolRing everywhere), AMS auto-sync from MQTT telemetry, UniFi Protect camera support |
| v1.5.10 | 2026-03-17 | Monitor reliability: Moonraker archives, duplicate job guards, filament usage tracking (Bambu AMS % delta + Moonraker Klipper extruder), orphaned job recovery |
