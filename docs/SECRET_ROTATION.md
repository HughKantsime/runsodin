# Secret Rotation Guide — O.D.I.N.

How to rotate authentication, encryption, and audit signing keys in a deployed ODIN instance.

## When to Rotate

- Suspected compromise of encryption key or JWT secret
- Personnel with key access leaves the team
- Routine rotation (recommended: annually)

## Prerequisites

- SSH/shell access to the ODIN host
- Docker CLI available
- Downtime window (rotation requires a container restart)

---

## 1. Rotate JWT_SECRET_KEY

When ODIN starts with a new signing key, people must sign in again in browsers and apps, including on phones.

```bash
# 1. Stop the container
docker compose down

# 2. Generate a new JWT secret
NEW_JWT=$(python3 -c "import secrets; print(secrets.token_bytes(32).hex())")

# 3. Write it to the persistent data volume
echo "$NEW_JWT" > /path/to/odin-data/.jwt_secret
chmod 600 /path/to/odin-data/.jwt_secret

# 4. Start the container — it reads the new key on boot
docker compose up -d
```

**Impact**

Old WebSocket and controlled-log stream tokens stop working. Anyone partway through an MFA challenge, MFA setup, or OIDC sign-in must start sign-in again. When ODIN detects the key change, it also clears saved phone sign-ins. ODIN starts tracking the key the first time a version with this check starts, so a key changed during that same upgrade restart does not clear them.

Other credentials have their own controls.

- **Personal API tokens**, including agent and camera-only overlay tokens, keep working. Revoke the token under **Account → API Tokens**.
- **The legacy global API key** still works. To retire it, replace or remove the configured `API_KEY` and recreate the container. If you supply the key through `API_KEY_FILE`, update that source.
- **Unused password-reset links** work until they expire. Completing a password reset cancels the account’s other reset links.
- **Authenticator apps and unused recovery codes** still work. Under **Account → Two-Factor Authentication**, disable MFA and set it up again to replace the authenticator, or choose **Regenerate recovery codes** to replace just the codes.
- **Education roster receipts.** Restart a sign-in still waiting for Google or Canvas to respond. An unused code already returned to the same browser or an unexpired import preview can still work. Choose **Save roster settings** for that provider to cancel its outstanding receipts.
- **Square and Google Classroom** keep their stored access credentials. Choose **Disconnect locally** in Square or **Disconnect** in Google Classroom to remove ODIN’s stored tokens.
- **Notification webhook URLs and provider tokens** still work. Delete the provider’s entry under **Webhooks** to stop ODIN from using it.
- **Push registrations** stay active. Under **Notifications**, choose **Disable Push** to unsubscribe from browser push. To remove a native device registration, use `DELETE /api/v1/push/register/{device_id}` for that account. For Web Push signing keys, see section 2a.

---

## 2. Rotate ENCRYPTION_KEY

The encryption key (Fernet) protects sensitive fields in the database:
- MFA TOTP secrets (`users.mfa_secret`)
- OIDC client secrets (`oidc_config.client_secret_encrypted`)
- SMTP passwords and Microsoft 365 mail client secrets (`smtp_config.password` or `smtp_config.client_secret`)
- OIDC access tokens
- The Web Push (VAPID) private key (`system_config['vapid_keys'].private_key`)

Rotating requires re-encrypting all encrypted fields with the new key.

```bash
# 1. Stop the container
docker compose down

# 2. Save the old key (you'll need it for re-encryption)
OLD_KEY=$(cat /path/to/odin-data/.encryption_key)

# 3. Generate a new encryption key
NEW_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")

# 4. Run the re-encryption script
docker compose run --rm \
  -e OLD_ENCRYPTION_KEY="$OLD_KEY" \
  -e ENCRYPTION_KEY="$NEW_KEY" \
  odin python3 -c "
from cryptography.fernet import Fernet
import sqlite3, os

old_fernet = Fernet(os.environ['OLD_ENCRYPTION_KEY'].encode())
new_fernet = Fernet(os.environ['ENCRYPTION_KEY'].encode())

db = sqlite3.connect('/data/odin.db')

# Re-encrypt MFA secrets
rows = db.execute('SELECT id, mfa_secret FROM users WHERE mfa_secret IS NOT NULL').fetchall()
for uid, encrypted in rows:
    if encrypted and encrypted.startswith('gAAAAA'):
        plaintext = old_fernet.decrypt(encrypted.encode()).decode()
        new_encrypted = new_fernet.encrypt(plaintext.encode()).decode()
        db.execute('UPDATE users SET mfa_secret = ? WHERE id = ?', (new_encrypted, uid))

# Re-encrypt OIDC client secrets
rows = db.execute('SELECT id, client_secret_encrypted FROM oidc_config WHERE client_secret_encrypted IS NOT NULL').fetchall()
for oid, encrypted in rows:
    if encrypted and encrypted.startswith('gAAAAA'):
        plaintext = old_fernet.decrypt(encrypted.encode()).decode()
        new_encrypted = new_fernet.encrypt(plaintext.encode()).decode()
        db.execute('UPDATE oidc_config SET client_secret_encrypted = ? WHERE id = ?', (new_encrypted, oid))

db.commit()
db.close()
print('Re-encryption complete.')
"

# 5. Write the new key
echo "$NEW_KEY" > /path/to/odin-data/.encryption_key
chmod 600 /path/to/odin-data/.encryption_key

# 6. Start the container
docker compose up -d
```

**Impact:** Brief downtime during re-encryption. No data loss. All encrypted fields are migrated to the new key.

---

## 2a. Web Push (VAPID) keys

Precedence: an explicit `VAPID_PRIVATE_KEY` environment variable (raw base64url P-256
key or PEM; optional `VAPID_PUBLIC_KEY` when the public half cannot be derived) wins
for both the key served to browsers and push signing. Without it, ODIN uses the pair
stored in `system_config['vapid_keys']` (private half encrypted with `ENCRYPTION_KEY`),
generating one on first use.

Rotate the stored pair as a superadmin: Settings → Notifications → **Rotate push keys**
(`POST /api/push/vapid-key/rotate`). Every push subscription is deleted; each browser
re-registers automatically on its next visit while notification permission is granted.
Rotation is refused (409) while `VAPID_PRIVATE_KEY` is set — change the environment
value instead and restart (existing subscriptions then stop working until browsers
re-register). If `ENCRYPTION_KEY` is rotated without re-encrypting the stored VAPID
private key, push stays disabled (logged) until a superadmin rotates the push keys.

---

## 3. Verify After Rotation

```bash
# Check container is healthy
docker compose ps

# Check logs for startup errors
docker compose logs --tail=20

# Test login (JWT rotation invalidates sessions)
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin&password=yourpassword"

# If MFA is enabled, verify TOTP still works after encryption key rotation
```

---

## File Locations

| Secret | Env Var | Persistent File | Generated By |
|--------|---------|-----------------|--------------|
| JWT signing key | `JWT_SECRET_KEY` | `/data/.jwt_secret` | `docker/entrypoint.sh` |
| Encryption key | `ENCRYPTION_KEY` | `/data/.encryption_key` | `docker/entrypoint.sh` |
| Installation ID | — | `/data/.odin-install-id` | `docker/entrypoint.sh` |

All files are created with `chmod 600` (owner read/write only).

## Audit integrity HMAC keyring

Audit receipts/checkpoints use a dedicated `.audit-hmac-keys.json` (mode 0600)
under `LICENSE_DIR` (default `/data`) or `ODIN_AUDIT_KEY_DIR`. It is never stored
in SQLite and is independent of `JWT_SECRET_KEY`. Rotating JWT credentials does
not invalidate audit evidence. Every receipt, checkpoint and saved status names
its `key_id`. Do not remove retired keys while their evidence remains retained.

To rotate the audit key inside the backend environment, run:

```sh
docker exec -u odin -w /app/backend odin python -c 'from core.audit_keys import rotate; rotate()'
```

The operation atomically adds a new active key, preserving old keys for verification.
It refuses unless the effective process user owns the key directory, before taking a lock or writing files. Do not run it as root. It does not print key material. All API workers must share this persistent directory.
ODIN native backups capture a private audit-key companion; download the bundle with audit keys or preserve that companion alongside the database. Also include the keyring in the data-volume backup along with
`.audit-signed-head.json`; keep these files restricted and restore both from a
consistent installation backup. The signed head detects database-only rollback
and chain replacement. Restoring an older database against a newer head correctly
reports attention; investigate and preserve the evidence. Daily checks continue saving signed heads marked after the observed break, preserving head history. An interactive superadmin can then use Settings → Audit integrity → Accept restore baseline with a reason. Acceptance is audited and refuses row/checkpoint corruption.
A database-only backup cannot recover audit HMAC verification keys. Loss of the
keyring reports audit_key_missing, distinct from tampering, and blocks new sealing and signed exports. ODIN never creates a replacement keyring over sealed evidence. Recover the original keyring; do not claim continuity after key loss.
