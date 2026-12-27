# API tokens

## Job details

`GET /api/jobs/{job_id}` includes `name_match` when exactly one available library file matched a print started at the printer by name. ODIN did not see the file that printed. A match contains `file_id`, `file_name`, `model_id` and `model_name`. Both model fields can be `null`.

The value is `null` if there was no match, the file is no longer available or you cannot view it. A token needs `read:models` access to see the match. Job lists omit this field.

## Print records

With `read:jobs`, you can read `GET /api/print-jobs`, `GET /api/print-jobs/{job_id}` and `GET /api/print-jobs/unlinked`. Each visible print record includes two fields for pauses. The elapsed time in `duration_minutes` on the list and detail routes still includes pauses.

- `paused_seconds` counts whole seconds ODIN saw the print paused. For a finished print, this includes any pause that lasted until the print ended. Zero means ODIN saw no completed pause.
- `paused_since` is the UTC date and time a current pause began, or `null` when there is no open pause. For a running print, add the time since `paused_since` to `paused_seconds` to include the current pause.

Both fields are `null` for older prints, unverified times, or when ODIN did not see the print start. They are also `null` if ODIN detects that the printer monitor restarted or a log write failed during the print. ODIN checks observations up to two minutes after the print ends for signs of either problem. A failed log write is detected when the next observation is logged, so a running print can show a value that later becomes `null`.

Both fields are also `null` if ODIN's offline check found the printer offline while the print was in progress. ODIN checks every 30 seconds and treats a printer as offline if it reports a disconnect or sends no reading for about 90 seconds. ODIN can miss a loss of contact that lasts less than about two minutes or begins and ends while the ODIN web service is down. A pause that starts and ends during a missed outage is not counted.

ODIN applies observations as they arrive, so the last pause can still change the total in the first moments after a print ends.

## Printer feeding status

`GET /api/printers` and `GET /api/printers/{id}` include the following fields with `read:printers` access. ODIN reports the feeding slot only when the printer reports it.

- `feeding_slot` is the slot number, starting at 1, or `null` when ODIN shows no slot.
- `feeding_state` is `ams_slot` when ODIN shows a reported feeding slot. Bambu printers can also report `external_spool` for the external spool or `none` for no tray loaded. The state is `unknown` when there is no current report. On the P3C, the state is `unsupported` because ODIN does not show the feeding slot for this model.
- `feeding_observed_at` is the UTC time ODIN received the report, or `null` for `unknown` or `unsupported`. A Bambu printer may send the slot only when it changes. The time stays the same while the connection remains active and the printer sends other readings.

Recorded A1, X1C and H2D reports include the tray reading. On the P1S, we have seen the reading in a full report at connection time. We have yet to verify it during a print.

## Printer controls

A token with `write:printers` can request a pause, resume, or stop if its owner has permission to edit the printer. Broad `write` includes these controls. Pause and resume also accept `agent:write` or `admin`. Printer safety checks still apply. If an open fault blocks a resume request, a person must review the printer and resume the print from the ODIN web app.

## Square setup

Square setup permission (`write:square_setup`) is off by default. Upgrading ODIN grants it to nobody. A signed-in administrator can create a named personal token in Account → API Tokens, then choose **Grant Square setup** on that token's list entry and confirm. Only the owner can grant it, and only on an unexpired token. **Revoke Square setup** removes this permission immediately for subsequent requests and keeps the token's other permissions. Both changes are audited with the administrator and token identity. Tokens cannot grant or revoke this permission themselves.

In Account → API Tokens, administrators can also see and revoke Square setup grants for other users in their organization. Platform administrators can do this across organizations. The API includes these grants when a signed-in administrator requests `GET /api/tokens?managed_square_setup=true`. Demoting, deactivating or deleting a user removes the grant from every token and records each removal. Restoring administrator access requires a new grant.

To grant or use Square setup, the token's owner must be an administrator and have the **Manage Square** permission (`products.square_manage`). This does not give operators administrator access. Broad `write`, `admin`, `agent:write` and `write:production` scopes do not include Square setup. Camera-only tokens cannot receive it. The existing Products license requirement applies; this permission cannot be granted or used while Education mode is enabled. Revocation remains available.

Use the token in the `X-API-Key` header. This permission allows exactly these two operations (also available under `/api/v1`):

- `PUT /api/products/{product_id}/square`: map a product that has no Square mapping. Repeating the same variation and location returns success without changing anything. Changing an existing mapping requires a signed-in administrator (409 otherwise).
- `PUT /api/products/{product_id}/square/baseline`: record a first stock baseline in ODIN. Changing an existing baseline requires a signed-in administrator (409 otherwise). ODIN reads the live Square count and refuses a quantity that differs, an unavailable or untracked count, or a read blocked by ITAR mode. Nothing is changed on refusal.

For a token baseline, `at` must be no more than 15 minutes old and no more than 60 seconds in the future (422 otherwise). Times that cannot be represented in UTC are refused for both tokens and signed-in sessions.

Every token call must include `approval_note`, 1–500 characters, naming who approved, where and when. For example: `"Approved by the inventory owner in work order 123 on 2026-11-16"`. The approval note is a record, not a verification. ODIN does not check the approval. The note is stored exactly as sent, including surrounding whitespace. Notes containing a NUL, no visible characters, or text the credential redactor would change are refused (422). The audit row records the note, API-token authentication, token ID, token name and token owner's user ID. Signed-in session calls do not need the note.

Neither route writes to Square. Mapping reads Square to validate the location and stock tracking. Token baseline recording reads Square to check stock tracking and the live count. Signed-in baseline recording makes no Square request and still permits replacing a baseline, retaining its previous value in the audit row; there is no true undo. Unknown additions block a baseline change. Prepared additions remain pending and need a signed-in administrator's review before sending against the new baseline. Stale connection revisions are refused. ITAR restrictions on Square reads remain in effect.

Connecting, replacing or disconnecting Square credentials, changing the stock-write activation switch, removing a mapping and reviewing an addition's baseline still require a signed-in administrator. This permission grants no access to users, billing, authentication or stock sending. Tokens need separate existing read permissions to look up products or Square connection revisions. Delegated setup calls use the existing rate limiter, with a separate allowance of 30 requests per minute per token per route.

Delegated mapping audits include the location, variation, item and variation names, and a previous mapping of none. Grant and revoke audits include the scope lists before and after; unchanged grants and revocations add no audit row. ODIN checks the token and its owner again after the Square read, before saving, so a revocation during that read stops the change.

Refused setup requests from an authenticated token record the token ID, product ID and reason in the audit log. Repeated refusals for the same token, product and reason are recorded at most once per minute.

Without permission to read Square connection status, the reply includes the new or current revision and only the requested product's mapping IDs and stock tracking result. Repeating the same mapping skips the Square read, so the tracking result is unknown (`null`). A baseline reply includes its count, time and version. Sessions and tokens that can read the connection still receive the full reply.

## Power circuits

On Pro, Education and Enterprise, ODIN adds up the watts you enter. It does not measure the circuit and is not a breaker.

- `GET /api/power-circuits` requires `read:printers`. Each circuit shows its full current load and only the printers you can see.
- `POST /api/power-circuits` creates a circuit.
- `PUT /api/power-circuits/{circuit_id}` replaces the circuit name, limit and entire printer list.
- `DELETE /api/power-circuits/{circuit_id}` removes the circuit and leaves its printers in ODIN.

Writes require `write:printers` and an administrator account. With organizations, only the platform administrator can make changes. For POST and PUT, send `name`, `limit_watts` and a `printers` array with `printer_id` and `print_watts` for each printer.
