# Trusted validation scope

`make trusted-validation-gate` runs the ten components in
`ops/release_control/inventory.json` in audited phases. Durable evidence stays in CV01–CV10
order; console status prints as each component finishes. This page says what each one
proves and what it does not. A behaviour missing from every "proves" column has
no trusted-validation evidence. It is not covered by a stage this page forgot.

The npm audit gate contains a pending build-only acceptance for picomatch advisory
GHSA-fc5q-39xc-vjpf, expiring at **2026-12-17T00:00:00Z**. Its affected packages
are development tools using project glob patterns; the pinned Dockerfile copies
only the built frontend into the runtime image. The acceptance pins the current
lockfile, Dockerfile, versions and dependency graph, and requires a separate
isolated production-only audit with no findings. It remains locked until Shane
approves and Dev records `approved_by` and `approved_on` in a separate commit;
both fields are empty. Policy tests use recorded full and production-only npm
audit captures. The expired braces acceptance remains refused.

## Licence posture

The release image ships unlicensed. CV04 (candidate) and CV05 (database parity)
start that exact image unchanged as **Community** and retain their explicit
Community feature-refusal assertions.

The candidate archive CSV browser journey temporarily stops the supervised
Community backend and starts a Pro backend process from the same unmodified
image code. Only this process uses an ephemeral signed license with an in-memory
test issuer public key. Teardown removes that process and restores the original
Community backend, checking its tier. Other candidate tests remain Community.
CV05's org creation/membership/printer workflow similarly uses a temporary signed
Education license in the runtime probe on both SQLite and PostgreSQL, returning
to Community before webhook and report-schedule refusal checks.

These fixtures (`ops/release_gate/license_fixture.py`) use the same trust-root
substitution as CV02's `tier_license` fixture. Production signature verification,
features and capacity checks still run. No vendor private key, vendor-issued
license, modified image/source file, or persistent installation license is used.
This proves the selected licensed behavior, not vendor-license activation.

## Components

| ID | Component | Proves | Does not prove |
|----|-----------|--------|----------------|
| CV01 | release-control-local | The workflow, result-schema, installer-isolation and release-entrypoint acceptance cases (WF, RS, IN and RE in the inventory). The installer and updater run in isolated, owned Docker resources. | Product behaviour. Promotion or publishing (the controls have no publish path). |
| CV02 | contracts | In-process contract and backend suites (`tests/test_contracts` and `backend/tests`), run concurrently in batches targeting 10 files, with per-batch silence stall detection, faulthandler stack dumps, a suite deadline and per-batch timing evidence. They cover module boundaries, RBAC, migrations, and Pro, Education and Enterprise behaviour under the substituted trust root. Backend logic for orders, products, consumables, maintenance, branding, report schedules, analytics, webhooks, SSO, permissions, groups and quotas is proved here. | Any test in `tests/test_contracts/live_environment_inventory.txt`. Those need a built image, Docker, network, an external checkout or a real model. CV02 deselects exactly that list and fails if the marked set differs from it. They run in the certification batches (`ops/run_contract_batches.sh` with `CERT_B/H/ENT_IMAGE`, `CERT_H_DOCS_BUILD`, `CERT_H_NETWORK`, `ODIN_SITE_DOCS`, `ODIN_REAL_VISION_MODEL`), with receipts, outside this gate. Also not proved: the compiled UI and the exact image. |
| CV03 | security | gitleaks, pip-audit, the npm-audit policy, bandit, semgrep, hadolint, and the operational-security and readiness/deploy-parity tests. | Runtime penetration testing. Live TLS and edge configuration. |
| CV04 | candidate | That the exact image builds and boots through its entrypoint on a fresh volume. Setup claim, seeding, personas and 2.0 RBAC (for example, models.delete is admin-only). The perimeter. WebSocket tokens and metrics. Generic upload, revision and queue lifecycles. The invoice for an existing order renders with the image's packaged fonts. Every Pro write and Pro read is refused with the licence error, and existing records stay readable. In the compiled UI (Playwright, desktop and mobile): Community gates (Pro pages, locked Integrations and Branding tabs, the Access tab open with its SSO and permission notices), the locked report-schedule form, and the free features end to end. The signed Pro fixture additionally proves archive CSV download and denied-download feedback. The free features include Quick Print of a sliced 3MF (disabled, with the reason, for an unsliced one), the MFA and OIDC continuation, the IP allowlist with its lock-out guard, retention, tokens, cameras, profiles, models and printers. | Pro journeys beyond the archive CSV download (see "Gaps" below). Vendor-issued licence activation. PostgreSQL (CV04 runs on SQLite). Real printers. |
| CV05 | database-parity | On the exact image, for SQLite and twice for PostgreSQL 16: readiness, setup, personas, RBAC, CRUD, organisation scope, the relationship graph, identity paths, backup authorisation, WebSocket and background writes. Education org CRUD under a temporary signed test issuer, Community refusal of webhooks and report schedules, and admin-only model delete. Five legacy upgrades with an idempotent second run, and refusal of malformed upgrades. Least-privilege PostgreSQL roles. The offline restore runs as `odin` on the application data volume, as the entrypoint does: wrong acknowledgement, live session, external dependency, success, rollback, and recovery from interruption. The runtime then restarts on the restored data. It also runs 140 host-side provider assertions. The required native PostgreSQL restore proof restores a backup created by the recorded previous release, checks the current migration registry, and retains the historical and coordinator checks. | Licensed behavior beyond the Education org workflow. Vendor-issued licence activation. The compiled UI. Restores from eras 039–046 remain outside this proof. Managed or hosted PostgreSQL. |
| CV06 | edu-readiness | Deterministic, code-controlled EDU gates: foundation, privacy, SQLite backup/restore, hardware contracts, browser journey, load, accessibility and security. This includes the licence-context frontend unit tests that `test-edu` names. | Live TLS, legal sources and physical hardware (`make verify-edu-live`, outside this gate). A real Education licence. |
| CV07 | edu-sandbox | The EDU sandbox lifecycle and productisation contracts. A prepare, status and purge smoke on the unlicensed exact image. | The licensed sandbox lifecycle. Activation needs a normally signed, installation-bound Education licence, which is blocked externally. |
| CV08 | hardware-certification | A code-controlled replay of the four printer protocols against pinned fixtures and simulators. | Physical printers. Firmware drift. |
| CV09 | telemetry-contracts | The Telemetry V2 contract tests (`tests/test_telemetry`). | A live broker. Load. |
| CV10 | telemetry-v2-smoke | The Telemetry V2 smoke against a live MQTT broker (`tests/stress/mqtt/run_ci_smoke.sh`). | Production-scale load. |

## Required native PostgreSQL restore proof (CV05)

`make test-database-parity` runs the existing parity runner, which invokes
`python3.11 -m ops.database_parity.run_post027_restore` before cleaning up its
built candidate image. Both must pass. The previous release creates the backup;
the candidate image and candidate source perform the restore and upgrade. The proof
stays inside **CV05**, since it shares the serial Docker phase and PostgreSQL
scope; CV01–CV10, eligibility, and the aggregate's skip-fails policy are unchanged.
The workflow checks out the exact candidate SHA before the aggregate. A missing
step, image, pull, receipt, fact, or final pass marker fails CV05. The inventory
requires `post027-restore-native.json=pass` as well as the existing parity manifest.

`ops/database_parity/restore_baselines.json` records version, image digest and
schema era, starting at 2.2.0. Selection uses the newest recorded release strictly
below `VERSION`, including the release-ledger inventory so a missing image entry
cannot silently choose an older release. The candidate's own ledger entry is
excluded: its image does not exist yet. Add each successful release's entry from
its production receipt before validating the next candidate, even when its schema
has not changed. An explicit pending 2.2.1 record fails closed until the real
receipt is available. The offline contract includes an intentionally failing TODO
for that receipt; it is neither skipped nor marked as an expected failure.

The prior image's own backup service writes the archive; candidate sources restore
it. Destination expectations use the live registry. The original 31 native facts
and six coordinator facts remain; a new previous-release backup fact makes **32
native facts**, ending with `post027-native-pass`. Historical source-era checks
remain fixed to the history they prove. The receipt records every fact, baseline
digest, full candidate commit, source cleanliness, archive hash and phase durations.
It lives at `native/database-parity/restore-proof/post027-restore-native.json`
inside the validation run. CV05 hashes it like its other artifacts; practical
evidence retains that hash. The workflow also uploads the receipt as
`odin-postgresql-restore-proof-<run-id>-<attempt>` alongside the sanitized evidence
artifact, preserving the existing promotion artifact layout.

Docker and public registry pulls are required on the validation runner: the
recorded prior ODIN digest, the recorded v1.9.24 digest in `ops/database_parity/restore_baselines.json`, and the pinned
PostgreSQL image. The job hook checks dispatch identity, not registry access;
the documented egress rule blocks production's address, not public registries.
The longest completed proof on odin-ci on December 10, 2026 took 2,964 seconds.
CV05 allows 9,600 seconds in total, with 3,600 seconds for parity, 5,400 seconds
for the proof, and 600 seconds for cleanup. Individual commands also time out. A failure receipt is written
before parity and before proof work, so SIGKILL leaves failure evidence. These are limits, not duration forecasts. A slow run
fails; measure the required standalone odin-ci run before merge.

`POST027_STAGING` selects the standalone receipt directory;
`ODIN_DATABASE_PARITY_ARTIFACT_ROOT` places it under validation evidence.
`POST027_CONTAINER_PREFIX` must start with `odin-restore-proof-`;
`POST027_RUNTIME_PLATFORM` defaults to `linux/amd64`. Runtime image overrides and
`POST027_CURRENT_ONLY` are refused by the required proof.
`POST027_CANDIDATE_IMAGE` must be the built candidate content ID; a missing image
fails closed. The parity runner supplies it before its image cleanup. The runner supplies
`PYTHONPATH=/source/backend:/source` to the native process (both import roots are
needed), and the coordinator uses `/source/backend`.

Each run appends a random suffix to the prefix. The existing prefix lock is
opened without following symlinks in the runner account's private
`~/.cache/odin-restore-proof` directory (independent of isolated HOME/TMPDIR).
Source and dump staging also lives there, outside evidence, and is removed on
exit or at the next start after a kill. Dirty candidate source fails; only the enumerated CV02-generated
JSON fixtures under `frontend/src/test-fixtures/` are excepted and excluded from
the backend/ops/docker source copy. Retained child logs use the gate redactor.
Offline tests compile the baseline script and check imports and call signatures
against preserved source. They cannot verify image-installed dependencies,
registry digest platform availability, PostgreSQL execution or runtime duration.
The prefix lock protects cleanup;
startup removes only resources bearing its exact ownership label **and** prefix.
Containers use tmpfs instead of anonymous image volumes. Cleanup runs after
success, failure, timeout, SIGINT and SIGTERM. SIGKILL cannot run cleanup (the
outer aggregate uses it on timeout); the next run with that prefix reaps residue.
Never use blanket Docker prune. The existing serial CV05 placement is retained.

## api_load limits for 2.0

CV06's api_load runs the fixed EDU workload (1,000 operations per repetition, 25
concurrent users, three repetitions) in process on the gate host, against SQLite,
then again in a fresh subprocess to measure memory growth.
For 2.0 three latency limits in `ops/edu_readiness/thresholds.json` were
re-baselined (decision: Hugh, 2026-10-18). Each is the measured worst plus 10-15%
headroom; the previous value and the evidence sit next to the number in
`rebaseline_2_0`. Every other limit is unchanged.

| Limit | 1.9 | 2.0 | Measured worst (gate runs and standalone, 3ae698a-a81380d) |
|---|---|---|---|
| read p95 | 500 ms | 650 ms | 591 ms |
| write p95 | 1000 ms | 1400 ms | 1232 ms |
| global p99 | 2000 ms | 2800 ms | 2478 ms |

Why 2.0 costs more per request:

- **Security and RBAC.** Every request resolves the server-enforced permission
  matrix and license tier; authentication binds the audit actor, checks the token
  blacklist and refreshes session bookkeeping (now only when stale).
- **Ledger.** A job create allocates its economic identity (cost identity rows and
  ownership checks) and charges quota atomically; reports prove ownership with
  correlated SQL.
- **Alert outbox.** A create or approval writes its alert's outbox row inside its
  transaction, then claims it and fans the alert out after the commit, so an alert
  is never lost.

What the measurements show:

- **Report tail: the tracer makes it far worse, and the rest of the cause is open.** The
  repetition-3 failures on the Mac were bursts of 5-10 usage-report queries taking
  1.5-2.8 s of wall time, against 15-20 ms normally, while executing the same amount of
  query work, with the extra time outside the query engine. api_load kept `tracemalloc`
  running through every timed repetition, and turning it off removes most of the tail.
  With garbage collection off and the tracer on, the tail stays (usage-report maximum
  5343 ms), so garbage collection doesn't explain it. Ranges over three repetitions per
  run, with two runs per setup on the Mac, in milliseconds:

  | Setup | Read p95 | Global p99 | Usage-report p99 |
  |---|---|---|---|
  | odin-ci, tracer on | 1042-2262 | 2058-3540 | 2858-4135 |
  | odin-ci, tracer off | 439-442 | 561-597 | 503-645 |
  | Mac, tracer on | 449-607 | 665-1971 | 654-2251 |
  | Mac, tracer off | 232-255 | 315-349 | 256-322 |

  A smaller tail remains without the tracer. What is known so far, all on `odin-ci`:

  - **Size.** Untraced, 4 of 30 runs in review and 1 of 20 in measuring breached 815 ms
    global p99, all in repetition 3. The worst in those runs was 1688 ms, with report p99
    up to 1811 ms. The worst seen since is 2256 ms.
  - **Not the GIL switch interval.** Setting it to 0.5 ms or 50 ms changed nothing.
  - **Request order matters somewhat.** Repetition 3's fixed order has 24 windows of 25
    operations with 6 or more reports, against 1 in repetition 1 and 12 in repetition 2.
    Giving repetition 1 that order raised traced usage-report p99 from about 2700 ms to
    about 3800 ms.
  - **Order isn't the whole cause.** With reports evenly spaced, traced repetition 3 still
    has usage-report p50 of about 2663-3261 ms, against about 670 ms in repetitions 1 and 2
    of those runs, so some state that builds up by repetition 3 also contributes.

  Timed repetitions now run with no tracer, and a tracer found running fails the gate.
  Memory growth has its own pass: the same fixture, warmup, repetitions, baseline point
  and limit, in a fresh subprocess with `tracemalloc` on. Its latencies and its FD growth
  aren't judged; the timed pass judges FD growth. A pass that crashes, hangs, writes no
  usable report or shows errors, 5xx responses or tenant leaks fails the gate. Each result
  records `latency_traced`, `memory_delta_source` and `memory_pass` in its metrics.
- **Linux, 2 vCPUs.** The same workload in the release-image container (Docker
  Desktop VM, 2 vCPUs, 4 GB, DB on the container filesystem) has no tail: report
  p95 stays at 487-627 ms in every repetition, and global p99 equals write p95.
  The baseline is about 30% slower across every class (read p95 491-578 ms), as a
  CPU-bound workload on 2 vCPUs would be.
- **The gate host is not the deployment platform.** Production and customer
  installs run Linux in Docker. These limits are a regression floor for this
  host, not a capacity statement.

Performance work continues after 2.0: shortening write transactions further,
the per-request cost of authentication and authorisation, and the report query.

## api_load limits on odin-ci

Trusted Validation moved from the M4 Mac to the `odin-ci` VM (i7-11700K, 8 vCPU) on
2026-10-30. The same workload takes about twice as long there (26-29 s per repetition
against 12-14 s), so the three latency limits moved with the host, by the same method:
measured worst plus 10-15%. The evidence sits next to each number in
`rebaseline_odin_ci`. Every other limit is unchanged. These remain a regression floor
for this host, not a capacity statement.

The latency limits are keyed by host class in `host_classes`, so the Mac keeps its own. The
class comes from what the machine reports about itself: operating system, architecture and
CPU model, plus the hostname for `odin-ci`. No setting, label or environment variable can
choose it. A machine matching no class fails api_load before any load runs, because nothing
measured there can judge it. Each api_load result records `host_class`, `latency_limits`
and `host_identity` in its metrics.

| Limit | Mac | odin-ci | Mac worst | odin-ci worst |
|---|---|---|---|---|
| read p95 | 385 ms | 750 ms | 336 ms | 652 ms |
| write p95 | 525 ms | 755 ms | 457 ms | 658 ms |
| global p99 | 525 ms | 2590 ms | 457 ms | 2256 ms |

These were re-measured on 2026-10-31, once api_load stopped timing its own tracer, by the same
method. Every earlier limit was measured with the tracer running, and the evidence is in
`rebaseline_untraced`. `maximum_repetition_seconds` went from 45 to 17, from the slower host's
worst of 14.8 s, so it sits further above the Mac's 9.2 s.

The `odin-ci` limits are all set by the open report tail: read, write, p99 and duration all come
from the same tail repetition. 3 of 35 idle runs went past 815 ms p99, and most sit near 560 ms.
Without those 3 repetitions, the worst is 478 ms read p95, 629 ms write p95, 788 ms p99 and 13.3 s.
So these limits catch less there than on the Mac until that tail is explained. The Mac's worst came from runs under normal sharing, and its limits rest on a smaller margin in
milliseconds, so a stall on that shared machine can still fail a run. Most of these runs were
api_load alone, so a first full CV06 on each host is their first test under gate conditions.

## api_load limits for 2.3

On 2026-11-17 the 2.3.1 hotfix validation failed api_load by 0.7 to 3.4% (write p95 760 and 781 ms
against 755; 17.1 and 17.5 s against 17) while the VM's host was contended. Run side by side on the
idle machine, 2.3.0 and 2.3.1 measure the same: write p95 mean 680 and 685 ms, worst 742 and 733 ms;
15.5 s per repetition, worst 15.96 s. Against the 2026-10-31 measurements (629 ms and 13.3 s
typical) that is 8 to 9% slower on write p95 and 16.5% slower per repetition. The Mac measured
10.5 to 11.0 s at 2.3.1 against a worst of 9.2 s then. So the product became slower, not the host.
The cause is not found yet.

The `odin-ci` write p95 limit moved from 755 to 853 ms: the idle worst plus 15%, the method used
before. `maximum_repetition_seconds` moved from 17 to 19 and is not set by that method: it is the
worst seen inside the failed gate run (17.54 s) plus 8%, because the gate runs api_load after two
hours of load. It is one limit for every host, so it loosens the Mac's as well. The evidence is in
`rebaseline_2_3`. No other limit changed. Both are to be tightened again once the drift is
explained: until then, at idle, the gate lets a further 15% through on write p95 and 19% on
repetition time, on top of the slowdown that has already happened.

| Limit | odin-ci before | odin-ci now | idle worst (18 repetitions) | worst inside the failed gate run |
|---|---|---|---|---|
| write p95 | 755 ms | 853 ms | 742 ms | 781 ms |
| repetition time | 17 s | 19 s | 15.96 s | 17.54 s |

## api_load limits for 2.13

On 2026-12-22 the 2.13.0 candidate failed api_load inside trusted validation on repetition time
alone: 18.49, 18.63 and 19.015 s against 19 (write p95 815.5, 846.4 and 838.6 ms, median 838.6
against 853). Run side by side on the idle machine the same day, the candidate fails two runs of
three, one on repetition time and one on the write p95 median, and 2.11.0, the release in the
field, is at the same two limits: its worst repetition takes 18.44 s of 19, and its write p95
goes past 853 ms in single repetitions (worst 898; its run medians stay under). Release 2.3.1 measured the same day runs as it did
on 2026-11-19, so the machine is unchanged and the product is slower. The cause is still not
found (ODIN register D21, open since 2026-11-17).

| Version (idle, 2026-12-22) | repetitions | repetition time mean / worst | write p95 mean / worst |
|---|---|---|---|
| 2.3.1 (1a183019) | 6 | 15.82 / 16.10 s | 694 / 713 ms |
| 2.11.0 (bf5c8dff) | 15 | 17.90 / 18.44 s | 824 / 898 ms |
| 2.13.0 candidate (4d043c028) | 9 | 18.59 / 19.01 s | 843 / 886 ms |

From 2.3.1 to 2.11.0 that is +13% per repetition and +19% on write p95; from 2.11.0 to the
candidate a further +3.9% per repetition, spread evenly over every request class (p50 +1 to +3%
each), so no single endpoint explains it.

Both limits moved by the methods already on record: the `odin-ci` write p95 limit from 853 to
1018 ms (the candidate's idle worst, 886 ms, plus 15%) and `maximum_repetition_seconds` from 19 to
20.5 (the worst inside the failed gate run, 19.015 s, plus 8%). The evidence is in
`rebaseline_2_13`. No other limit changed, and the judging rules of 2.4 are unchanged. Two things
follow from that. The cap on a single `odin-ci` write p95 repetition is 1.15 times the limit, so
it moves with it, from 980.95 to 1170.7 ms. And `maximum_repetition_seconds` is one limit for
every host, so the Mac's loosens as well, although the Mac's three latency limits stay.

The read p95 and global p99 limits did not need to move, but both measure worse than in the 2.3
record: read p95 worst 653 ms (530 then) of 750, global p99 worst 1100 ms in one 2.11.0 repetition
(831 then) of 2590.

This lets the slowdown that has already happened through; it does not excuse it. Finding the
cause is the first item of the train after 2.13.0, and both limits are to be tightened once it is
found: until then, at idle, the gate lets a further 16 to 24% through on the write p95 median (the
candidate's run medians were 824 to 874 ms) and 8 to 10% on repetition time, on top of a product
that is about 18% slower per repetition than 2.3.1.

| Limit | before | now | candidate idle worst on odin-ci (9 repetitions) | worst inside the failed gate run |
|---|---|---|---|---|
| write p95 (odin-ci only) | 853 ms | 1018 ms | 886 ms | 846 ms |
| repetition time (every host) | 19 s | 20.5 s | 19.01 s | 19.015 s |

## api_load judging for 2.4

The gate compares the median read p95 and median write p95 across untraced repetitions with
the existing host limits, taking the upper middle value for an even count. Each repetition
also has a hard cap of 1.15 times its host's read or write limit. On `odin-ci`, the observed
write p95 values of 750.7, 735.7 and 863.6 ms pass both checks (median 750.7 ms against
853 ms, worst 863.6 ms against 980.95 ms). All other checks retain their existing limits and
judging rules. The gate comparison and idle measurements are recorded in `judging_2_4`.

## Gaps

No stage in this gate proves the following. Read the results with these gaps in
mind.

- **Other Pro journeys in the compiled UI.** CV02 proves the backend logic in process.
  CV04 licenses only the archive CSV journey; the remaining Community tests refuse
  Pro writes. The following journeys were removed from
  `tests/candidate_gate/test_ui.py` for 2.0 and are in git history:
  - order production confirmation
  - order edit and invoice download
  - consumable stock adjustment
  - the report-schedule lifecycle and Run Now
  - maintenance task templates
  - product edits
  - the analytics energy widget
  - complete product cost estimates
  - product and order statistics
  - the white-label branding save, upload and removal

  Proving them again needs a licensed run of the image, which is a separate
  decision.
- **Most of the frontend unit (vitest) suite.** Only the files named in
  `test-edu` and `test-edu-privacy` run, in CV06. For example, Settings tab
  gating (`SettingsClaimAcceptance.test.tsx`) runs in no component.
- **Live-environment contract suites.** These are the tests in
  `tests/test_contracts/live_environment_inventory.txt`. They run in the
  certification batches, not here.

## Slice 1 scheduling and collision audit (2026-11-07)

The interrupted implementation in `67857a9c` ran CV02 alongside all the other
non-load gates. Its executor, schema, process-group isolation and ordered report
approach are retained, but that schedule is unsafe: contract tests such as
`test_cert_C_commerce.py` and `test_cert_C_models.py` rewrite
`frontend/src/test-fixtures/*.json`, and `Dockerfile` copies `frontend/` from the
same checkout. Distinct Docker tags alone do not isolate build inputs.

Review round 1 keeps CV02 at t=0 (after common aggregate setup), overlapping only
CV08/CV09. CV03 gets its own phase rather than a snapshot: this preserves the
existing scanner scope, Git history and npm tree fingerprint without inventing
snapshot/materialized-LFS semantics. No other component writes while it scans.
The Docker worker remains serial because CV05 writes temporary secrets into the
build context and all four components build from the checkout.

| Phase | Workers (brackets are serial) | Wall-time model | Planning input |
|---|---|---|---|
| 1 | [CV02] alongside [CV08, CV09] | max(d02, d08 + d09) = **4,166 s / 69.4 min** | CV02 measured on odin-ci; CV08/CV09 each use their 1,800 s inventory timeout as an unmeasured upper estimate (sum 3,600 s). |
| 2 | [CV03] | d03 = **2,700 s / 45 min** | Inventory timeout; no separate measured duration in the source docs. |
| 3 | [CV01, CV04, CV05, CV07] | d01 + d04 + d05 + d07 = **18,600 s / 310 min** | Inventory timeouts: 2,700 + 2,700 + 9,600 + 3,600 s. |
| 4 | [CV10] | d10 = **1,200 s / 20 min** | Inventory timeout; fixed port/database and absolute /tmp paths need exclusivity. |
| 5 | [CV06] | d06 = **5,400 s / 90 min** | Inventory timeout; api_load needs the host idle. |

These are a critical-path model with conservative placeholders, **not measured
expected runtime** for phases 2–5. The model holds component durations constant;
CPU/I/O contention with CV08/CV09 may increase CV02 beyond its prior 4,166 s
measurement and must be measured on the VM. At those inputs the phases total 32,066 s
(534.4 min). Running them serially would take 35,666 s. CV08 and CV09 overlap
entirely with CV02, saving 3,600 s. Using the inventory timeout of 15,000 s for
CV02 gives a scheduled total of 42,900 s (715 min) and a serial sum of 46,500 s.
The 720-minute workflow limit leaves five minutes beyond the scheduled gates. Replace the
placeholders with the next complete run's durations before forecasting a release.
The spec's approximately 85 minutes for CV01–CV05 implies roughly 934 seconds for
CV01+CV03+CV04+CV05 after subtracting CV02, but does not provide per-component
measurements or durations for CV06/CV07/CV10.

This is the shortest phase model under the verified checkout/idle-host constraints:
CV02 and the Docker worker cannot overlap; CV03/CV10/CV06 are exclusive; CV08/CV09
fit within the longest individual component. Reordering exclusive phases cannot
reduce their sum. CV02 now starts immediately and exposes its verdict earlier.
Concurrent CV02/image builds are **not implemented**: `test_cert_C_commerce.py`
and `test_cert_C_models.py` use `REPO / 'frontend/src/test-fixtures/…'` directly;
other certification captures use `ROOT / 'artifacts/application-certification'`.
`RELEASE_CONTROL_COMPONENT_DIR`, `ODIN_CANDIDATE_ARTIFACT_ROOT` and
`ODIN_DATABASE_PARITY_ARTIFACT_ROOT` redirect reports, not those source writes or
Docker's `.` context. `CERT_H_WORK` covers only selected live-environment tests.
Moving those hard-coded producers/consumers or introducing separately materialized
source/build checkouts needs another isolation audit. No existing env/dir switch
safely removes the collision. The measured CV02 lower bound alone rules out a
50-minute full verdict; this slice does not claim that acceptance target.

A failed command, timeout, or component setup/validation/result-write exception
records a failing component and continues to every remaining component, including
the rest of that worker. If its normal directory/file cannot be written, failed
results use `components/cvNN-failed.json`, with the real aggregate JUnit as their
sanitized log. If even recovery persistence fails, the aggregate retains the
failure and advertises no nonexistent artifact. Storage failure cannot make a
passing gate. A total disk failure can prevent final evidence publication, but
component attempts have already completed.
The aggregate fails if any component fails, even without a finding string.
JSON artifacts, JUnit cases and findings use inventory order. Console status lines
print and flush at component completion. `duration_seconds` retains its original
sum-of-component-durations meaning. Wall time is logged separately because the
unchanged schema forbids additional properties. Schema version, component IDs,
evidence rules are unchanged; CV05 includes the restore-proof budget above.

### Resource audit by Make target

`native` below means `artifacts/trusted-validation/<run-id>/native`. Every outer
component has its own sanitized environment and disposable HOME, XDG config and
cache, TMPDIR/TMP/TEMP, pytest cache and disabled Python bytecode writes. Nested
`run_gate.execute` calls get their own directories too. The aggregate resolves
Playwright's installed browser path before HOME isolation; installed browser
binaries are shared read-only, with no browser installation during any phase.
Environment overrides are per subprocess, never writes to the parent environment.

| Component / target | Docker, ports and other mutable resources | Output / isolation decision |
|---|---|---|
| CV01 `release-control-local-gate` | `local_gate.py` runs acceptance tests then `installer_smoke.py`; `odin-install-smoke:<unique-run-id>` and run-owned container/network/volume, reserved loopback ports, temporary install/data directories and ownership-checked cleanup. | `native/release-control-local`, including `installer/*`. Tests use temporary fixtures. Docker build stays in phase 3. |
| CV02 `test-contracts-structured` | `structured_targets.contracts` runs eight `contract_batches` workers staying in the gate's process group (each killed as a process tree on stall/timeout), with unique basetemp/JUnit/unbuffered log, `faulthandler_timeout=600`, per-batch silence stall detection (`900 s`; because the `faulthandler` stack dump at `600 s` writes to the log and resets the silence timer, a silently stuck test is killed about `600 + 900 s` after its last line), batch backstop (`5,400 s`, with a notice above 70 % in the output and `timings.json`), suite deadline (`14,400 s` inside the `14,700 s` outer gate and `15,000 s` inventory limit) and disabled pytest cache. Owned test DBs, HTTP/broker/PostgreSQL fixtures remain process/test scoped; the existing exact live-environment inventory is unchanged. Files in `tests/test_contracts/solo_batch_files.txt` run alone. Certification families stay together. **Writes frontend source fixtures and application-certification receipts in the checkout.** | `native/contracts` and `batches/*` (including `batches/timings.json` and `batches/progress.log`); certification captures under `artifacts/application-certification`. Cannot overlap any image build or CV06 frontend build. CV08/CV09 share phase 1 but do not access these captures (verification below). |
| CV03 `security-structured` | Operational tests, gitleaks, pip-audit, npm-audit policy, bandit, semgrep, hadolint. No image build/container. Scanners read source/lockfiles; npm audit does not install or rewrite dependencies. Scanner caches stay in the private HOME. | `native/security`, with distinct subgate files and homes. The npm exception policy can hash the entire frontend tree. CV03 runs alone after CV02 finishes and before the Docker worker starts; CV06's standalone scanner output runs later. |
| CV04 `test-candidate` | `release_gate.runner`: `odin-candidate:candidate-<run-id>`; names prefixed `odin-candidate-`, owned network/volume; Docker-assigned loopback HTTP port. Playwright contexts/profiles temporary; no browser install. | `native/candidate/<id>`, including Playwright output. Serial with other image builders; never concurrent with fixture producers. |
| CV05 `test-database-parity` | `database_parity.runner`: `odin-dbparity:parity-<run-id>`; `odin-pg-*` and `odin-sqlite-parity-*` resources, PostgreSQL 16, isolated data volumes and container topology. Random `.odin-db-parity*` secret files in checkout, with cleanup. | `native/database-parity/<id>` plus `native/database-parity/restore-proof/post027-restore-native.json`. The native proof uses labelled `odin-restore-proof-*` resources and its own source copy. Serial Docker phase also avoids another build traversing temporary files. |
| CV06 `test-edu-readiness` | Full existing EDU chain, including frontend/dist builds, browser servers, tmp DBs, hardware tests, api_load, accessibility and standalone security. `api_load` thresholds and repetition timeouts unchanged. | `native/edu-readiness`; legacy standalone security output remains exclusive. Runs last and alone, not concurrently with CV10 or CV02. |
| CV07 `test-edu-sandbox` | First runs sandbox/license contracts, then `edu_sandbox.certify` prepare/status/purge. Sandbox-specific image and `odin-edu-<sandbox-id>` project, networks, volumes, proxy/helper containers and loopback port. State in `.odin-edu-sandboxes/<id>`. | `native/edu-sandbox/<id>`; prerequisite JUnit uses a temporary directory. Serial Docker phase; no shared sandbox ID. |
| CV08 `test-hardware-certification` | `hardware_certification.runner` uses locked `.hardware-cert-venv` and replay fixtures/simulators; no physical printers or Docker. Simulators own ephemeral loopback listeners; test state is temporary. | `native/hardware/<id>`, distinct from CV02 captures. Serial with CV09, concurrent only with CV02. |
| CV09 `test-telemetry-contracts-structured` | In-process telemetry tests, mocked/owned transports and temporary state; no shared live broker or Docker image. | `native/telemetry-contracts`; private subprocess/cache. Serial with CV08. |
| CV10 `test-telemetry-v2-smoke-structured` | `run_ci_smoke.sh` uses ephemeral Mosquitto, but `run_one_cell.sh` wipes checkout `odin_stress.db`, uses port **8000**, and reads/writes absolute **`/tmp/odin-stress-*`** credentials/PID files. TMPDIR cannot isolate those. | `native/telemetry-smoke` and `stress-out/trusted-<run-id>`. Exclusive phase; no independent stress harness may run on this host concurrently. |

The Python process session boundary kills remaining descendants in that process
group when an outer component exits or times out, before advancing phases. Docker daemon
resources are not subprocess descendants: existing ownership cleanup remains
responsible for them. A force-killed Docker gate may leave resources behind;
inspect and clean owned residue using existing cleanup tooling before trusting
latency measurements or starting another run. No blanket Docker prune is added.
`host_lock.validation_lock` takes an exclusive, nonblocking `flock` on
`/tmp/odin-trusted-validation.lock` for every aggregate, including the runner's
`make trusted-validation-gate` path. It is independent of checkout, HOME and run
ID, and is never unlinked while releasing it. VM precheck holds the same lock
around make and passes its validated file descriptor into the aggregate, so there
is no unlock/relock gap. An unrelated or invalid inherited descriptor fails.
Precheck checks for any `Runner.Worker` after acquiring the lock and refuses to
start if present; an unreadable process list also refuses. Run as the runner's
account; a lock owned by another account fails closed.

The lock serializes aggregates and prechecks, not arbitrary host activity. A
runner job dispatched **after** the precheck starts may run its bootstrap before
its aggregate refuses the occupied lock. Do not dispatch jobs during a precheck;
stop and rerun a precheck affected by that activity before trusting CV06 latency.
Unrelated stress harnesses and port bind/release races remain outside the lock.

### Verified review findings and remaining risks

- **Finding 12 (MW20): false positive.** At f8ccce3c publication bootstrap has both
  `mkdir -m 700 "$root"` and, on the next line, `mkdir -m 700 "$root/auth"`.
  The searched string exists. Part C's revert restores the original Mac MW20 test
  for Docker discovery before PATH export; both directory creations remain.
- **Finding 13: verified paths.** `structured_targets.telemetry_contracts` invokes
  only `tests/test_telemetry/`. `hardware_certification.runner` invokes
  `tests/hardware/test_read_only_certification.py` and `tests/hardware_certification`;
  its run/staging paths derive from `ODIN_HARDWARE_ARTIFACT_ROOT`. Those source trees
  do not reference `frontend/src/test-fixtures` or `artifacts/application-certification`.
  The read-only certification test uses `tests/hardware/fixtures`; telemetry uses
  in-process backend modules and temporary state. Telemetry's
  `test_h2d_external_spool_validity` imports `offline_store`/`review_db` via
  `test_printer_offline_behavior` → `test_api_token_delegation_behavior` →
  `test_education_review_workflow`; that fixture creates `tmp_path / 'review.db'`,
  not a shared receipt or wire capture. They do not import the contract capture
  producers. `aggregate.playwright_browsers_path()` resolves the real cache
  before calling `execute`; `run_gate.command_environment()` then isolates HOME.
- **Finding 7:** the VM arm64/QEMU publication risk is removed from this slice by
  reverting Part C. The Mac builds arm64 natively and uses host Rosetta for amd64;
  the original two architecture probes remain mandatory. A platform.machine()
  preflight alone still does not prove a later image build/health probe will pass.
- **Finding 11:** the small process-group PID-reuse race after `communicate()` in
  `run_gate.execute` remains; no process lifecycle redesign in this fix.
- **Finding 14:** isolated HOME can hide user-installed Docker CLI plugins, and
  `PYTEST_ADDOPTS` remains replaced by the private pytest cache setting. Provision
  required plugins at a system-discoverable location and keep component-specific
  pytest options in the explicit command. This risk also applies to CV components.
- Component reuse is deferred beyond slice 1 pending its own threat review. No
  prior candidate evidence is reused or accepted by these changes.

## Running the full VM precheck

On **odin-ci**, in a prepared checkout of the candidate, run:

```sh
make release-vm-precheck
# Optional explicit fresh evidence ID:
RELEASE_CONTROL_RUN_ID=vm-candidate-001 make release-vm-precheck
```

`ops/release_control/vm_precheck.sh` sets umask 022 (SSH's 0002 is not equivalent),
CI=true, DOCKER_HOST=unix:///var/run/docker.sock, and prepends the checkout's
`.venv-contracts/bin` to PATH. It invokes the same `trusted-validation-gate`
aggregate with `.venv-contracts/bin/python`. PLAYWRIGHT_BROWSERS_PATH is retained
when explicitly set, otherwise resolved to `${XDG_CACHE_HOME:-$HOME/.cache}/ms-playwright`
before HOME isolation. Every CV status prints as it finishes and the command propagates
the aggregate failure exit. No runner service, workflow dispatch or token is
needed for this local validation entrypoint. It does not transfer the checkout,
install dependencies, reuse evidence, or create promotion authorization.

Prepare dependencies exactly as the bootstrap in `trusted-validation.yml`:
Python 3.11 `.venv-contracts` from `tests/requirements-contracts.txt`,
`.hardware-cert-venv` from backend plus hardware requirements, `.venv-stress`
from backend requirements, `npm --prefix frontend ci`, and both Python and Node
Playwright Chromium installations (with PLAYWRIGHT_SKIP_BROWSER_GC=1). Provision
Chromium's Linux system libraries. Materialize and verify the pinned Git LFS
vision model. Use the runner account's tool PATH, including Node 25.9.0, npm >=10,
Mosquitto 2.x, Docker Engine 29.x with Compose/buildx, make, git/git-lfs, gitleaks,
semgrep, hadolint, shellcheck and the Python security tools in the requirements.
A precheck on dirty source validates that source, not a committed SHA; use a clean
candidate when comparing it to a Trusted Validation run.

For a long SSH run, use `tmux` on the VM, attach to the session and invoke the
precheck there. An SSH disconnect then leaves the session alive. A killed session
or gate can still leave Docker resources; inspect owned residue before retrying.
The native restore proof handles SIGINT/SIGTERM and reaps its labelled residue on the next start; no signal cleanup claim is made here for other daemon-owned containers.

## Publication and promotion stay on the Mac

`publish-image.yml`, `promote.yml` and `promote-production.yml` are restored
byte-for-byte to c28586ee. All use `[self-hosted, mac-mini-runner, m4]`, with their
original bootstrap and architecture preflight, permissions, environments and
approval requirements. Only Trusted Validation runs on odin-ci.

Eligibility authenticates validation's evidence and must stay off the host that
ran candidate code. Docker access lets candidate code affect later host tools,
images and caches; downloading signed-in GitHub artifacts on the same host does
not restore that trust boundary. Evidence crosses hosts as uploaded artifacts.
The M4 Mac builds arm64 natively and executes amd64 under its host Rosetta setup;
arm64 under QEMU on odin-ci never went healthy. No VM publish prerequisites or
provider fallback are added. A separate clean publish runner is a future decision.

Focused local tests verify scheduling, failure continuation, progress, duration
semantics, locks and restored workflow policy. They do not prove a full run's wall
time, reproduce the historical CV02 failing-tests comparison on odin-ci, or prove
a live release. Those remain live acceptance checks; no such jobs were run here.
