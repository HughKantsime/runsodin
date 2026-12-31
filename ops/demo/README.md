# `demo.subsystem.app` — App Review and EDU sandbox

Per ODIN-128 / ODIN-125 plan v2 (ratified by Hugh 2026-04-30, Option 1 +
reuse-existing-replayer amendment).

This stack is **isolated** from production ODIN. Its base profile supports an
App Review reviewer; the EDU overlay adds administrator, teacher, and student
personas under a real signed Education license. Neither profile exposes real
customer data, homelab IPs, or printer credentials.

## Architecture (no greenfield — wiring only)

```
                    ┌────────────────────────────┐
                    │  demo.subsystem.app (TLS)  │  ← Caddy / Cloudflare
                    └─────────────┬──────────────┘
                                  │  127.0.0.1:8000
                  ┌───────────────┴───────────────┐
                  │  odin (compose service `odin`)│  ← reuses prod image
                  │   ENV: ODIN_DEMO_MODE=1       │
                  │        ODIN_BAMBU_BROKER_URL=mqtt://mosquitto:1883
                  └───────────────┬───────────────┘
                                  │ MQTT subscribe
                                  │ device/00M09D4B1600284/report
                  ┌───────────────┴───────────────┐
                  │  mosquitto (compose service)  │  ← eclipse-mosquitto:2.0
                  └───────────────┬───────────────┘
                                  │ MQTT publish
                  ┌───────────────┴───────────────┐
                  │  publisher (compose service)  │  ← ops/demo/demo_publisher.py
                  │  loops bambu-x1c-ams-swap.demo.jsonl  │
                  └───────────────────────────────┘
```

The publisher reuses `publish_fixture` from
`backend/modules/printers/telemetry/live_replay.py` — the same code path
exercised by integration tests. **No new state-machine code; no new
telemetry-handling code.**

## Deliverables (ODIN-128 status)

| # | Deliverable                                          | Status                                                                   |
|---|------------------------------------------------------|--------------------------------------------------------------------------|
| 1 | `demo.subsystem.app` DNS / TLS / perimeter routing   | **Hugh** — Cloudflare DNS + cert + Caddy/Traefik proxy on chosen host    |
| 2 | Isolated FastAPI / Postgres / mosquitto stack        | `ops/demo/docker-compose.demo.yml`                                       |
| 3 | `ams-swap-loop` scenario shim                        | `demo_scenarios/ams-swap-loop/scenario.yaml` + `loop:true` in `demo.py`  |
| 4 | Identity-scrub audit on chosen fixture               | `ops/demo/scrub_fixture.py`; scrubbed → `bambu-x1c-ams-swap.demo.jsonl`  |
| 5 | Reviewer account `appreview@demo.subsystem.app`      | Caller-managed secret + `make demo-write-credentials`                    |
| 6 | EDU administrator/teacher/student personas           | `docker-compose.edu.yml` + idempotent startup seeder                     |
| 7 | Signed Education license, mounted read-only          | `demo-edu-up` / `demo-k8s-license`; supplied out of band                 |
| 8 | Nightly reset cron                                   | Wipes mutable data; preserves secrets and external license               |
| 9 | Health probe + ntfy alerting                         | `ops/demo/health_probe.py` plus publisher heartbeat probes               |
| 10 | Hand verified URL + creds back to ODIN Lead         | Separate, explicitly approved deployment gate                            |

## Identity-scrub audit (ODIN-128 deliverable 4)

The committed source fixture
`tests/fixtures/telemetry/bambu-x1c-ams-swap.jsonl` has its identity
synthesized for the printer serial (`00M09D4B1600284` is not a real
Bambu SN) but **does** contain a real homelab LAN IP and one real
customer print-job filename. `ops/demo/scrub_fixture.py` rewrites those
into `bambu-x1c-ams-swap.demo.jsonl` (committed, used by this demo).

Audit run on the source fixture (54 events):

| Field / pattern                   | Source value                                          | Replaced with                  |
|-----------------------------------|--------------------------------------------------------|--------------------------------|
| `print.ipcam.rtsp_url`            | `rtsps://192.168.72.210:322/streaming/live/1`         | `rtsps://192.168.1.42:322/...` |
| `print.ip` (Bambu LE uint32)      | `3527977152` (= `192.168.72.210`)                     | `704751808` (= `192.168.1.42`) |
| `print.subtask_name`              | `cabinet_lock_v3.1`                                    | `demo_widget_v1`               |
| `print.upgrade_state.sn` / topic  | `00M09D4B1600284`                                      | unchanged (already synthetic)  |

Negative checks (no matches in source, no scrub needed):

- emails (`/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/`) — none
- JWTs (`/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/`) — none
- MAC addresses — none
- payload keys checked: `wifi_signal, ssid, lan_ip, ip_address, user, username, owner, operator, nickname, token, access_token, auth_token, bearer, session_id, email, phone, mac_address, cloud_token, secret, password, lat, latitude, lon, longitude, host, hostname, fqdn` — only `wifi_signal: -66dBm` matched, which is signal strength (non-identifying).

Re-run audit any time:

```sh
python ops/demo/scrub_fixture.py --audit-only           # source
python ops/demo/scrub_fixture.py --write                # rewrite scrub
```

## Operating

```sh
cd ops/demo
cp env.example .env             # then edit secrets — never share with prod
make -f Makefile.demo demo-build
make -f Makefile.demo demo-up
make -f Makefile.demo demo-probe
```

### EDU profile

Populate the EDU variables shown in `env.example`, including an absolute path
to a normally signed, unexpired Education license. Start the base demo once
first so `/data/.odin-install-id` exists, issue the license for that exact ID,
then run:

```sh
make -f ops/demo/Makefile.demo demo-edu-up \
  ODIN_DEMO_LICENSE_FILE=/secure/path/odin.license
```

The target verifies the signature, expiry, Education tier, and binding against
the target sandbox installation ID before changing the stack. The overlay
mounts the license at `/data/odin.license` read-only,
sets `ODIN_LICENSE_READ_ONLY=1`, and seeds these mappings after all database
migrations succeed:

| Sandbox persona | Existing ODIN role |
|---|---|
| Administrator | `admin` |
| Teacher | `operator` |
| Student | `viewer` |
| Optional App Review account | `viewer` |

Credentials stay in the caller's environment or secret store. The seeder is
idempotent and never prints passwords. No license-signing private key belongs
on the demo host.

### Nightly reset (cron 03:00 UTC)

```cron
0 3 * * * cd /opt/odin-demo && /usr/bin/make -f ops/demo/Makefile.demo demo-reset >> /var/log/odin-demo-reset.log 2>&1
```

`demo-reset` uses the caller-supplied `ODIN_DEMO_REVIEWER_PASSWORD`; it no
longer creates or prints a plaintext password. `demo-edu-reset` performs all
license and environment preflight checks before wiping anything, then:

1. Stops the isolated demo services.
2. Wipes `./odin-demo-data/` and `./heartbeat/` only.
3. Preserves the externally stored signed license, credentials,
   `.odin-install-id`, and `.odin-device.key` identity files.
4. Restarts ODIN; its post-migration hook reseeds all configured personas.

Credential distribution remains a separate operator action through the
approved secret channel (see ODIN-125).

### Health probe

`ops/demo/health_probe.py` checks:

1. `GET <base-url>/login` returns HTTP 200.
2. mosquitto port reachable.
3. Publisher heartbeat younger than `--max-stale-sec`.

Kubernetes also runs heartbeat-only startup, readiness, and liveness probes
inside the publisher container. Those probes do not depend on public DNS, the
HTTP API, or MQTT reachability.

Wire into ntfy by piping JSON output through `ops/demo/probe_ntfy.sh`
(operator-supplied; not committed). Probe is **only paged during App
Review windows** — the pager filter lives outside this script.

## Hard requirements (ITAR/CMMC, non-negotiable)

- Zero real customer data — see scrub above.
- Zero real homelab IPs — scrubbed.
- Zero real printer credentials — anonymous mosquitto, no Bambu cloud token in env.
- No shared persistence with prod ODIN — separate compose project, separate volume.
- No GHCR / ASC / prod-X-API-Key — `ops/demo/.env` must be a fresh keypair.
- No inbound MQTT from real printers — mosquitto is on the `demo` bridge network only.
- `noindex` — `robots.txt` in this directory must be served at the demo origin root.
- Not read-only — a signed-in reviewer can change what their role allows. `ODIN_DEMO_MODE=1` is set but
  the backend does not read it. The nightly reset undoes changes where it is scheduled.

## Hugh-handoff checklist (deliverable 1)

Cannot be done from this seat without account access:

- [ ] Cloudflare DNS: `demo.subsystem.app` → host IP (and AAAA if v6).
- [ ] TLS cert (Cloudflare Universal SSL or `caddy` automatic-HTTPS).
- [ ] Hosting decision: M4 separate compose project (preferred per
      issue) or ≤US$10/mo VPS — see "Hosting variants" below.
- [ ] Perimeter proxy: `ops/demo/Caddyfile` is staged. Once a host is
      named, ODIN Lead can run it (host-installed Caddy on M4, or a
      sidecar container on a VPS).
- [ ] First deploy: `cp env.example .env; edit; make demo-up`.

When DNS resolves and `make demo-probe-public` is green, deliver credentials
through the approved secret channel. Do not paste them into issue comments or
commit them to this repository.

## Hosting variants

Both are supported by the same `docker-compose.demo.yml` and the same
`Caddyfile`. Differences are which host runs Caddy and which `.env`
overrides ship.

### Variant A — M4 separate compose project (preferred)

Pros: shares the existing Watchtower-pull lane, no new spend, no new
host posture decisions.

Cons: prod ODIN already binds host ports `8000` and `8555` on the M4.
Demo MUST override with `ODIN_DEMO_HTTP_PORT` and `ODIN_DEMO_WEBRTC_PORT`
in `ops/demo/.env` to avoid collision. Recommended:

```env
ODIN_DEMO_HTTP_PORT=8001
ODIN_DEMO_WEBRTC_PORT=8556
```

Caddy install on the M4:

```sh
brew install caddy
sudo mkdir -p /opt/odin-demo /var/log/caddy
sudo cp ops/demo/Caddyfile /opt/odin-demo/Caddyfile
sudo cp ops/demo/robots.txt /opt/odin-demo/robots.txt
sudo ODIN_DEMO_HTTP_PORT=8001 caddy run --config /opt/odin-demo/Caddyfile --adapter caddyfile
```

(Wrap in launchd for restart-on-boot once the dry-run is green.)

### Variant B — ≤US$10/mo VPS

Pros: clean blast-radius isolation, simpler firewall story.

Cons: small monthly spend, one more host to keep patched.

Default ports are fine; no `.env` overrides needed. Caddy can run as a
sidecar container alongside the demo stack:

```yaml
# Add to docker-compose.demo.yml on the VPS only
caddy:
  image: caddy:2-alpine
  ports: ["80:80", "443:443"]
  volumes:
    - ../../ops/demo/Caddyfile:/etc/caddy/Caddyfile:ro
    - ../../ops/demo/robots.txt:/opt/odin-demo/robots.txt:ro
    - ./caddy-data:/data
    - ./caddy-config:/config
  environment:
    - ODIN_DEMO_HTTP_PORT=8000
    - ODIN_DEMO_ROOT=/opt/odin-demo
```

Don't commit that block to the shared compose — only the VPS host runs
Caddy as a container. The committed compose stays minimal so the M4
path doesn't accidentally start a port-80 binder.

### TLS strategy (both variants)

Caddy issues real certs via ACME (HTTP-01 / TLS-ALPN) by default. The
Caddyfile's ACME email defaults to `hugh@subsystem.app`; override via
`CADDY_ACME_EMAIL` in the host env if needed.

If Cloudflare's orange-cloud (proxied) mode is enabled and you want to
keep it that way without exposing 80/443 directly, switch to a DNS-01
ACME flow — that variant is not committed yet; ask if needed.
