# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 2.x     | ✅ Active (latest release) |
| < 2.0   | ❌ No     |

## Reporting a Vulnerability

If you discover a security vulnerability in O.D.I.N., **please report it responsibly**.

### How to report

Email **security@runsodin.com** with:

1. Description of the vulnerability
2. Steps to reproduce
3. Affected version(s)
4. Impact assessment (what an attacker could do)
5. Any suggested fix (optional but appreciated)

### What to expect

- **Acknowledgment** within 48 hours
- **Assessment** within 7 days
- **Fix or mitigation** within 30 days for critical/high severity
- **Credit** in the changelog and release notes (unless you prefer anonymity)

### Please do NOT

- Open a public GitHub issue for security vulnerabilities
- Share vulnerability details publicly before a fix is available
- Access, modify, or delete data belonging to other users during testing

## Security Architecture

O.D.I.N. is designed for self-hosted, air-gapped environments. Key security features:

### Authentication & Authorization
- httpOnly session cookie auth (XSS-resistant); Bearer token and X-API-Key fallbacks for API clients
- Non-public routes require authentication, with authorization enforced by route policy. An RBAC matrix and separate route census tests check coverage
- OIDC/SSO support for enterprise identity providers (redirect_uri pinning, secure code exchange)
- Login limits count 10 failures per IP within five minutes; individual routes also have per-IP request limits
- Accounts are blocked while at least five failures remain in the rolling 15-minute window
- Password complexity enforcement (8+ chars, upper + lower + number)
- Password change immediately revokes every other session; the session that made the change stays signed in
- MFA (TOTP) pending tokens blacklisted on use — prevents session duplication
- Scoped API tokens (read/write/admin scopes) with per-route enforcement
- Container runs as non-root `odin` user; go2rtc HLS/API bound to 127.0.0.1 (no direct external access)

### Data Protection
- Fernet encryption at rest for: printer API keys, SMTP passwords, Microsoft 365 mail client secrets, MQTT republish passwords, camera URLs with recognized embedded credential formats, Discord/Slack/Telegram/ntfy webhook URLs, org-level webhook settings, and the access token held behind single-use OIDC exchange codes
- Automatically derived Bambu RTSP credentials are not separately persisted; manually supplied camera URLs with recognized credential formats are stored encrypted
- API keys stripped from all printer API responses
- Auto-generated secrets on first run (no hardcoded defaults in production); API_KEY startup warning if unset
- No vendor telemetry or vendor usage analytics. O.D.I.N. includes local operational analytics and third-party integration libraries, but no advertising or tracking SDKs. A default installation contacts nothing outside your network by itself. License actions an administrator runs contact runsodin.com. An administrator can also request a cached license-server reachability check through `GET /api/system/license-server-status`. The web app does not call it and no background task schedules it. The check sends no installation data; the portal sees the connecting IP address. Online activation sends the license key, installation ID and public device key. Starting a trial sends the installation ID, public device key and administrator-entered email address. Re-checking sends the license key, installation ID and current expiry when present, plus the public device key for device-bound paid licenses; moving a key sends the license key and installation ID. Requests also carry authentication proofs and protocol fields. Activation and move request files additionally contain the server's hostname, O.D.I.N. version and generation timestamp. The private device key is never transmitted. The portal sees the connecting IP address. These actions do not send print, job, user or student records. Activation, starting a trial and moving a key can be done without a connection from O.D.I.N., using another computer to contact the portal; re-checking requires a connection from O.D.I.N.
- Push notifications, if a user turns them on, pass the notification text through the browser vendor's push service, or through Apple's push service where the server operator has set that up. Integrations an administrator connects (email, notification services such as webhooks, Discord, Slack, ntfy, Telegram, Pushover and WhatsApp, single sign-on, class roster import, Square, Spoolman, MQTT, SIEM streaming, and smart-plug control through Home Assistant, Tasmota or MQTT) contact the service they are pointed at.
- Your browser loads the API documentation directly from your ODIN server without contacting outside sites.
- [Microsoft 365 mail](docs/MICROSOFT_365_MAIL.md) uses `login.microsoftonline.com` over HTTPS and `smtp.office365.com` on port 587 with verified TLS. It is unavailable in ITAR mode.
- With `ODIN_ITAR_MODE=1`, O.D.I.N.'s own processes refuse connections to public addresses (release 2.2.1). It refuses to start if a configured outbound destination (license server, Spoolman, webhooks, SMTP, MQTT republish, an enabled SSO discovery URL) resolves to a public address, checks every outbound request again at run time, and does not contact printers, cameras or smart plugs outside the local network. A camera relay run as a separate container is outside this and is yours to restrict; the limits are listed in [docs/ITAR_MODE.md](docs/ITAR_MODE.md). Square is turned off entirely. Sign-in can use a private identity provider; public identity-provider hosts require `ODIN_ITAR_ALLOWED_IDP_HOSTS` and HTTPS on port 443. Browser and mobile push are turned off.
- SQLite database with WAL mode by default; PostgreSQL is also supported
- Docker base images pinned to SHA256 digests; go2rtc binary SHA256-verified at build time

### Network Security
- Printer communication uses the configured device addresses; configure private destinations and network controls for LAN-only operation
- No cloud service is needed to run O.D.I.N., and it makes no background calls to the vendor (no heartbeat, no update check)
- An installed license is verified locally (Ed25519 signature validation) with no network call. Activating a key contacts runsodin.com unless you activate by file
- Camera streams are proxied through go2rtc; recognized camera URL credentials are masked in API responses. Review custom URLs and support-bundle text before sharing

### Audit Trail
- `audit_logs` records audited password and SSO sign-in outcomes, print-file uploads, designated downloads and exports, print submission and dispatch, and audited administrative changes with timestamps. This is not a record of every request or every administrative action.
- Request-bound events include user identity and peer IP when available; OIDC success uses the user entity ID and details username, also projected into CSV identity columns without a password/JWT auth kind. Failed sign-ins, erased actors, historical rows and unbound processes may lack user identity. Camera starts (including OBS), snapshot reads and timelapse playback use a database-serialized 15-minute window per user/resource/transport; MJPEG renews during streaming.
- Media views fail with 503 if a due audit cannot commit; established MJPEG streams stop on renewal failure. Automatic dispatch records the scheduler trigger and submitting/approving user IDs when available. Audited downloads fail with 503 before sending payloads if their audit row cannot commit. Background dispatch records request intent before staging and acceptance in the accepted claim transaction; a recording failure after hardware acceptance requires reconciliation.
- Searchable audit log viewer (platform superadmin only); Enterprise CSV export reports truncation at 5,000 rows.

## Security Audit History

| Date | Version | Findings | Resolved |
|------|---------|----------|----------|
| 2026-02-09 | v1.0.0 | 53 findings (7 ship-blocking, 5 high, 12 medium, 8 low) | All 53 resolved |
| 2026-02-21 | v1.3.57–1.3.59 | Exposure audit: api_key in responses, camera URL credential leak, SSRF, XXE, ZIP bomb, missing auth guards, JWT entropy, numeric field injection, httpOnly cookie migration, go2rtc network isolation, non-root container, rate limiting | All resolved |
| 2026-02-21 | v1.3.61–1.3.67 | Authorization sweep: ~30 endpoints missing require_role(), 2 IDOR bugs (users export, groups detail), credential plaintext at rest (SMTP/MQTT/webhook/OIDC), OIDC redirect injection, frontend supply chain (CDN Three.js, VITE_API_KEY footgun), 8 path traversal issues, Docker supply chain | All resolved |
| 2026-02-23 | v1.3.69 | RBAC matrix coverage: ~120 routes with undocumented auth expectations; 5 incorrect auth expectations (including IDOR cases); CI pipeline gaps | All resolved |

### Ship-blocking fixes in v1.0.0
- RBAC enforcement on all mutating API endpoints
- JWT secret unification (OIDC + local auth)
- Setup endpoints locked after completion (SSRF prevention)
- Auth bypass fixes on label and branding endpoints
- SQL injection prevention via column whitelist on user updates
- Admin-only access on audit logs and backup downloads

## Hardening Recommendations

For production deployments:

1. **Use a reverse proxy** (Nginx, Caddy, Traefik) with TLS termination
2. **Set strong environment variables** — don't rely on auto-generated defaults for high-security environments
3. **Restrict network access** — O.D.I.N. only needs to reach your printers on the local network
4. **Back up regularly** — use the built-in backup feature in Settings → Data
5. **Keep updated** — `docker compose pull && docker compose up -d`
6. **Review audit logs** — check Settings → Audit Logs periodically

## Scope

This security policy covers the O.D.I.N. application code in this repository. It does not cover:

- Third-party dependencies (report those to their maintainers)
- Your network infrastructure or reverse proxy configuration
- Printer firmware vulnerabilities
- The go2rtc binary (report to [AlexxIT/go2rtc](https://github.com/AlexxIT/go2rtc))
