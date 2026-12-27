# Read-only external filament display

Odin can display tool-to-spool mappings maintained by an external service using
the Filament Ledger display-feed contract. This is useful when an existing
inventory or accounting service owns the assignments. It does not transfer
assignment or consumption ownership to Odin.

The integration is disabled by default. No database migration is required.
Configure the following environment variables on the Odin server:

```yaml
environment:
  FILAMENT_LEDGER_URL: http://filament-ledger:8080
  FILAMENT_LEDGER_PRINTERS: '{"1":"example-printer"}'
```

An omitted or blank `FILAMENT_LEDGER_PRINTERS` disables the integration.
Malformed nonblank JSON is rejected at startup.

The JSON object maps an Odin printer ID to an external printer key. Bind printers
explicitly; Odin does not guess from names or change physical tool assignments.
The source must be reachable from the Odin container. Deploy it on a trusted
private network. No browser-to-provider connection or new public route is needed.
Authenticated printer reads retain their role and organization checks.

Linked printer cards show tool labels, mapped spool names, original materials,
colors when known, and remaining percentages only when both weights are known
and initial weight is positive. The card identifies the source as read only.
A mapping is an inventory assignment, not proof that the physical filament is
loaded. Manage assignments in the external service's own interface.

`loaded_colors` is empty for linked printer responses, including during outages,
so stale local slot labels are not presented alongside the external display.

External spool IDs are returned as `external_spool_id`, never as Odin local spool
IDs. User requests for slot edits, spool load/unload/assignment/confirmation, QR assignment, manual slot
assignment, slot-count changes and filament sync are rejected with HTTP 409 for
linked printers. This includes AMS sync and every hardware slot configuration
route (Odin's AMS sync and Bambu sync/configuration endpoints); they all return
HTTP 409 without contacting the printer. Moving a local spool out of a linked
printer is also rejected. Unlinked printers keep their existing workflows. Printer
controls and Odin's other integrations remain independent; this display adapter
never writes assignments, weights, or printer settings.

Hardware telemetry still reconciles departures from Odin's local slot inventory.
An explicitly empty Moonraker gate or Anycubic slot can clear an old local spool
assignment and update observed material/color without hitting the request-only
ownership refusal. This internal path retains organization checks and audit
records; it does not update the external service or deduct filament weight.

The contribution also tightens two access checks for every printer, including
unlinked printers: confirming a slot on an inaccessible organization's printer
returns HTTP 404, and unloading a spool checks access to its recorded location
printer as well as printers linked through slots.

## Bambu filament measurements

For a print with one mapped spool, Odin uses the filament amount measured by
the AMS when it has one, including for failed or cancelled prints. This also
works on installations without organizations when both the printer and spool
have no organization.

The AMS reports remaining filament in whole percent, and only for spools it can
read. Measured usage therefore moves in steps of one percent of the spool's
initial weight: 10 g on a 1 kg spool. If the percentage does not change, there
is no measurement. A completed print then uses the sliced weight when available;
a failed or cancelled print stays unaccounted because its used amount is unknown.
Previously archived prints keep their existing accounting state.

## External filament accounting

Set `EXTERNAL_FILAMENT_ACCOUNTING_PRINTERS` to a JSON list of positive Odin
printer IDs. It defaults to `[]` and is independent of the display bindings.
Omitting this setting preserves Odin's existing automatic accounting. In the
split `docker-compose.enterprise.yml` deployment, set the same value in both
the `api` and `monitors` environment maps. Job completion runs in `api`; monitor
accounting and archive creation run in `monitors`. Each API and printer monitor
process logs its effective delegated printer IDs at startup, including an empty
list. Compare these lists when checking a split deployment.

```yaml
services:
  api:
    environment:
      EXTERNAL_FILAMENT_ACCOUNTING_PRINTERS: '[9]'
  monitors:
    environment:
      EXTERNAL_FILAMENT_ACCOUNTING_PRINTERS: '[9]'
```

Change the list only while the affected printers are idle. Odin reads the policy
when accounting runs. Adding a printer during a print skips its full consumption,
even if Odin tracked the print from its start. Removing a printer during a print
deducts the full consumption and queues a Spoolman delivery for any linked spool.
That can double count consumption if the external service also records the print.

For listed printers, Odin skips automatic stock deductions from Moonraker,
operator job completion and archive accounting. Their local spool weights stop
decrementing, and skipped consumption creates no new Spoolman delivery. Existing
queued deliveries remain unchanged. Jobs and archives still complete normally.
Previously unaccounted archives use state `externally_managed` with reason
`external_accounting`; that
state does not confirm the external service recorded the print. Existing Odin
deductions retain their accounted or reconciliation status. Odin does not
automatically reprocess existing archives when the setting changes. An explicit
later accounting invocation can deduct consumption because the skipped attempt
created no deduction claim.

Quota charges, financial valuation from Odin's local start snapshot and AMS
measurements continue for listed printers. Manual consumption adjustments and
weighing keep their existing behavior and access restrictions. A physical print's
recorded printer determines its policy even if the scheduled job was reassigned.
At operator completion, a reset starts a new attempt. If current-attempt history
is ambiguous across delegated printers, or a local print is now assigned to a
delegated printer, Odin skips the automatic deduction rather than charging the
newly assigned printer's spools. Malformed lists fail server startup.

## Provider contract

Odin calls only `GET <FILAMENT_LEDGER_URL>/api/filament-display`. A compatible
provider returns this minimal JSON structure:

```json
{
  "printers": [{
    "key": "example-printer",
    "tools": [{
      "tool_index": 0,
      "display_name": "Tool 1",
      "spool_id": 42,
      "spool_status": "mapped",
      "spool": {
        "id": 42,
        "material": "PLA+",
        "name": "Blue matte",
        "brand": "Example brand",
        "color_hex": "3366AA",
        "remaining_weight_g": 750,
        "initial_weight_g": 1000
      }
    }]
  }]
}
```

Tool indexes are zero based and unique within each printer. Odin presents index
0 as slot 1. Spool identities must agree between `spool_id` and `spool.id`.
Material, name, brand, color and weights may be null when unknown. Colors use
six RGB hex digits, optionally prefixed with `#`; weights must be finite numbers.
Original material labels are preserved in `material_type` even when they do not
match Odin's local material enum.

Each printer supports at most 64 tools with unique indexes from 0 through 255.
Integer spool IDs must fit in a signed 64-bit integer.
Printer keys, string spool IDs, tool display names, spool names and brands are
limited to 256 Unicode characters each. Material labels allow 1024 characters.
These text fields must encode as valid UTF-8; escaped lone surrogates are invalid.
Missing, non-string or blank tool display names use `Tool N`. Valid Unicode labels are
preserved without truncation. A snapshot that exceeds a limit or contains invalid
text is rejected in full and produces the same generic unavailable warning as
other provider failures. The existing 512 KiB response limit also applies.

For an unmapped tool, set `spool_id: null`, `spool_status: "unmapped"`, and
`spool: null`. If a mapping exists but its inventory details cannot be read,
retain `spool_id`, set `spool_status: "unavailable"`, and `spool: null`.
Odin distinguishes these states instead of claiming an empty or full spool.

Serve a cached display snapshot with bounded inventory reads. A display request
should not wait for hardware probes. Odin stops waiting for a refresh after two
seconds, including time spent on DNS resolution, connect, headers and the response
body, and caps the response at 512 KiB. A late worker cannot publish its result.
A trickling response can keep that worker occupied longer; only one transport
worker is allowed, so refreshes remain unavailable until it exits. A read that
finds the cache expired starts one background refresh; printer reads always
serve the last completed snapshot (or
`unavailable` when none exists) instead of waiting for it. The 15-second
cache/backoff starts when the refresh finishes, not when it began. Redirects
and inherited HTTP proxies are disabled. HTTP(S) requests honor the current
device destination policy and ITAR restriction. HTTP(S) connections are
DNS-pinned even outside ITAR mode. Loopback, link-local, metadata and ODIN
service endpoints are blocked for HTTP(S); use a private service hostname or
LAN address. Missing printers, malformed
payloads, oversized responses, timeouts and provider outages produce a visible
warning while preserving the printer list. The adapter does not expose provider
error bodies.

## Local Unix socket transport

Set `FILAMENT_LEDGER_URL=unix:///absolute/path/feed.sock` to read the feed
from a local Unix socket. Odin sends only `GET /api/filament-display` over HTTP
on that socket, with no TCP or DNS fallback. It disables environment proxies
and redirects. The same refresh deadline, 512 KiB response limit, cache and
ownership rules apply.

The Unix transport does not use the HTTP device destination policy or ITAR
network checks. The HTTP exclusions for loopback, link-local, metadata and Odin
service endpoints do not apply to this local socket. Access depends on filesystem
permissions and the trusted provider. The provider must accept `Host: localhost`.

Use a literal absolute socket path. Authorities, query strings, fragments,
percent escapes, whitespace, backslashes, empty path segments and `.` or `..`
segments are rejected. Odin also refuses symlinks, targets that are not sockets,
and socket directories with the Unix other-write bit set. Group write is allowed for
shared-group deployments, so every member with write access must be trusted.
Anyone who can write to the socket directory can replace the socket; only the
provider should have write access to that directory.

Keep the socket directory outside `/data`, and do not give the provider access
to Odin's data volume. Mount the socket directory read-only into Odin. In
`docker-compose.enterprise.yml`, only the `api` container needs this mount.
Odin runs as UID 10001 and needs directory search permission and permission to
connect to the socket. Grant socket access through its owner or a shared group,
without making the directory writable by Odin. A read-only mount prevents
filesystem changes but does not restrict requests over the socket. The trusted
provider should expose only the read-only display route.

## Verification

Backend checks use the shared contract database fixture and a synthetic provider;
no running printer, inventory service, network egress or login is required:

```sh
python -m pytest \
  tests/test_contracts/test_filament_ledger_display.py \
  tests/test_contracts/test_filament_ledger_feed_validation.py \
  --confcutdir=tests/test_contracts
```

Run the card regressions and production build from `frontend/`:

```sh
npm ci
npm test -- src/components/printers/LedgerDisplay.test.tsx
npm run build
```

The display contract covers explicit bindings, tool numbering, original labels,
unknown amounts, cached reads, outages, the whole-refresh deadline, response-size
cap, single-refresh concurrency, expiry measured from completion, organization
scope, unchanged database rows, blocked local edits and cross-printer moves, the
inventory/printers contract boundary, destination-policy rejection,
organization-safe errors and normal behavior for unlinked printers. The feed
validation contract covers UTF-8 and text-length limits, tool bounds, valid Unicode
boundaries, optional display-name fallback and actual route response serialization.

The display response is never written back to the ORM. ODIN's stored slot
inventory, telemetry observations, consumption accounting and dispatch decisions
remain independent of this feed. In 2.x, organization and shared-printer visibility
are applied before enrichment; external IDs are exposed only through those
authorized printer responses.

## Archive settlement and causes

[Settle filament](settle-filament.md) describes the operator workflow. Local settlement is refused for printers whose filament data is owned by the external display. The ledger's new `settlement` source writes `auto:settlement: archive <id>` usage and retains a physical-print claim even for zero additional deduction. Migration 061 stores this evidence independently of jobs, spools and archives, so their deletion or a changed job link cannot permit a second deduction. Job-only completion retains its attempt claim until a print can be linked and its usage reviewed. Manual rows remain manual; only explicitly counted rows reduce a settlement's new deduction. The archive records entered `grams_used` separately from `deducted_now_g`, actor IDs, time and counted row IDs.

| Cause | Next step |
| --- | --- |
| No spool was bound | Bind spools and settle the print |
| Spool changed without confirmation | Confirm it on Printers; ODIN retries accounting |
| Unknown spool balance | Weigh the spool or settle its use |
| Incomplete print without an amount | Settle with the grams used |
| Printer-started print without an ODIN job | Settle the print when ownership rules allow |
| Conflicting job, file or organization records | Administrator review |
| ODIN did not see the whole print | Settle with the grams used |
| Another deduction already exists | Keep the existing deduction |
| Inventory shortfall | Choose the roll that took over or keep the print as recorded |
| Other missing attribution | Settle the print |

**Another roll took over** moves the missing grams to a roll you choose. ODIN suggests rolls whose AMS reading fell on this printer during the print. Check which roll actually fed the printer before confirming. The first roll keeps its balance, and the print total stays the same. If the next roll also ran out, move the remaining grams again. Once all the missing grams are accounted for, you can correct either amount. There is no undo for a move.

**Keep as recorded** closes the review without changing any spool balance, recorded filament use or cost. You can still choose **Another roll took over** later. You cannot lower either amount while the print still has missing grams.

The complete reason vocabulary and customer text live in `modules/archives/accounting_causes.py`; a source census covers accounting and project-import reasons. Archive list and detail include the cause. `GET /archives/accounting-summary?days=30` uses the same archive and Education audience as the archive list. Preview and settlement are `/archives/{id}/filament-settlement` and `/archives/{id}/settle-filament`; the write requires `archives.settle_filament` and `write:spools`.
