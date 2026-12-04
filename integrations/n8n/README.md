# ODIN Trigger for n8n

Start a workflow when ODIN sends a farm event. Choose events from your installation's list. Each delivery produces one item with the original event, title, message, severity, time and organization. The item also has `printer_id`, `printer_name`, `job_id`, `job_name` and `job_status`. A missing value is `null`.

Not published to npm. This package is not yet verified against a live n8n.

## Load the node in self-hosted n8n

1. Build from this directory in a development environment with TypeScript 5.7 or newer, Node.js type declarations and the `n8n-workflow` peer from your n8n installation available to TypeScript. Run `npm run build`. The compiled node, credentials, icon and helpers are in `dist/`.
2. Under the n8n service user's custom nodes directory (normally `~/.n8n/custom`), create an `odin` subdirectory and copy the **contents** of `dist/` into it, preserving the folders. For Docker, use the custom directory in n8n's persistent volume. Restart n8n and look for **ODIN Trigger** in the node picker.
3. Give n8n a webhook address that ODIN can reach. If n8n is on your private network, ask your ODIN platform administrator to enable **Allow automation hooks to send to private network addresses** under **Settings → Automation hooks**.

## Connect ODIN

Automation hooks are available on Pro, Education and Enterprise. Use an ODIN administrator for the organization whose events you want. A platform administrator's subscription receives events across the installation.

1. In ODIN, go to **Account → API Tokens → New Token**. Name the token, choose **Full Admin**, select **Create Token**, and copy the token when it appears. The hook routes require the administrator role and the generic `read` scope for lookups and `write` for creating and deleting hooks. For a token created through the API, request both `read` and `write`. The account screen offers **Full Admin** (`admin`), which grants both and also grants broader access.
2. Add **ODIN Trigger** to your workflow and create an **ODIN API** credential. Enter your ODIN address (with or without `/api`) and the token. Saving the credential checks the connection with `GET /api/auth/me`.
3. Select one or more **Events**, optionally give the hook a name, then activate the workflow. ODIN lists the subscription under **Automation hooks**. Use its test delivery to exercise the workflow.

## Delivery and retries

ODIN signs each delivery with HMAC-SHA256 over the timestamp, a period and the exact request body. n8n checks the signature and accepts timestamps within five minutes of its clock. Keep both hosts' clocks in sync. An invalid signature returns HTTP 401. Each subscription has a unique callback address. A delivery to a retired registration on the same trigger returns HTTP 410, which tells ODIN to remove that hook.

An unknown registration returns HTTP 503 so ODIN can retry.

ODIN makes up to five attempts, waiting 1, 5, 30 and 120 minutes between attempts. A workflow can receive the same event more than once. Use the item's `id` to recognize repeats before taking an action that should happen only once.

Run the package tests with `node --test` from this directory using Node.js 25. The tests use built-in modules and make no network requests.

## Known limits

If you copy a workflow together with its static data, the copy shares the original workflow’s hook registration until re-activation. Re-activate both workflows so each has its own registration.

Moving a credential to another farm or organization can leave a hook behind. This can also happen if ODIN refuses to delete the hook. A disabled orphan stays in ODIN until you delete it under **Settings → Automation hooks**. An enabled orphan removes itself on its next delivery when the node recognizes its retired registration and answers HTTP 410. The node remembers the last 20 retired registrations.
