# ODIN farm events for Zapier

**New Farm Event** starts a Zap when the event you select occurs. The event picker reads the available events from your farm. Each item includes the ODIN event ID and the printer and job details when available.

This private development package is unpublished. Compatibility and delivery to a real Zap still need verification.

## Connect a farm

Automation hooks are available on Pro, Education and Enterprise. Zapier runs in the cloud and must be able to reach your ODIN installation at a public HTTPS address. Enter that address, with or without the final `/api`, when connecting ODIN.

Use an administrator account for the organization whose events you want. A platform administrator's hook receives events across the installation. The token needs the `read` scope to list events and samples and the `write` scope to create and delete hooks. In **Account → API Tokens → New Token**, **Full Admin** (`admin`) grants both scopes and broader access. Tokens created through the API can request just `read` and `write`.

Choose **New Farm Event**, connect the account, and pick one event per Zap. Turning the Zap on registers a hook named **Zapier** in ODIN. Turning it off removes that hook.

## Delivery and retries

The trigger checks ODIN's HMAC-SHA256 signature over the timestamp, a period and the exact request body. It accepts timestamps within five minutes of its clock. Missing, invalid or expired signatures produce no trigger items.

ODIN makes up to five delivery attempts, waiting 1, 5, 30 and 120 minutes between attempts. A retry keeps the original event ID. The trigger returns that ID so Zapier can recognize repeats. ODIN removes the hook if the destination returns HTTP 410.

## Private development

Run `node --test` in this directory for the offline checks. To upload a private development version with approval, use Zapier's Platform CLI in a development checkout. Sign in with `zapier login`, register a private integration with `zapier register` (or use `zapier link` for an existing integration), install the package dependency, run `zapier validate`, then run `zapier push`. Keep the generated `.zapierapprc` in that checkout. Verify delivery with a private test Zap before considering publication.
