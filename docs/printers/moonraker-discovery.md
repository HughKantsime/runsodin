# Klipper/Moonraker network discovery

During first-time setup, sign in as an administrator and choose **Klipper** on the **Add a Printer** step. You can also choose **Klipper / Moonraker** in the add-printer dialog. Press **Find Klipper printers on the network** to search, then select a result to fill in its address.

Moonraker announces itself over mDNS (zeroconf) as `_moonraker._tcp.local` when its `[zeroconf]` section is enabled in `moonraker.conf` (it is not on by default on every install; without it, type the address instead). O.D.I.N. sends one mDNS query and listens for about three seconds. It never joins the multicast group and keeps no discovery state.

## What you see

Each result shows the printer name and its address. The address includes the port unless it is 80. When O.D.I.N. confirms the address, it also shows the Klipper state (`ready`, `startup`, `error`, `shutdown`). Printers you have already added are marked **Already added** and cannot be picked again. Only printers visible to your organisation count as already added.

**Connection not checked** means O.D.I.N. skipped the status request because the printer was already added or another device announced its address.

If the printer announces a route prefix (an extra path in its web address) and the plain HTTP check does not confirm it, or advertises HTTPS and the plain HTTP port does not answer, the result asks you to enter the address by hand. To connect, enter a host and port that serve Moonraker over plain HTTP without a prefix.

## Rules that always apply

- Only addresses on the local network (10.x, 172.16-31.x, 192.168.x) are offered. A public address in an announcement is dropped. This holds in ITAR mode too: the query and the answers stay on the LAN.
- Every address must also pass the printer destination policy (no loopback, link-local, multicast, metadata or reserved addresses, and none of O.D.I.N.'s own service ports).
- O.D.I.N. checks a printer only if it announced its own address and you have yet to add it. The check sends one `GET /printer/info` with a 2 second timeout, pinned to that address, with no redirects, proxy or credentials. If the printer requires an API key, you can still pick its address unless the result asks for manual entry.
- Discovery is for administrators with the **Add printers** permission. Scoped API tokens also need `write:printers`. It is limited to 10 scans per minute per client address, and every scan is recorded in the audit log as `printer.discovery` (counts only, no addresses).
- Received packets are parsed defensively: size, record count, name length and compression pointers are all bounded, and malformed packets are ignored.

## When nothing is found

If O.D.I.N. runs in a Docker container on the default bridge network, multicast does not reach your LAN. The list is empty and the dialog says: *Discovery needs the container on the host network or mDNS reflection.* Either run the container with host networking, or run an mDNS reflector (for example Avahi with `enable-reflector=yes`) between the networks. You can always type the printer address by hand.

Discovery uses IPv4. If the replies omit the printer's IPv4 address or service port, O.D.I.N. skips that printer. You can still enter its address by hand. A printer on another subnet is found only through a reflector.

## API

`POST /api/printers/discover/moonraker` returns:

```json
{
  "printers": [
    {"name": "Voron", "host": "voron.local", "ip": "192.168.1.50", "port": 7125,
     "address": "192.168.1.50:7125", "already_configured": false,
     "confirmed": true, "klippy_state": "ready", "hostname": "voron", "note": null}
  ],
  "reason": null
}
```

`confirmed` is `true` when O.D.I.N. confirms the plain address, `false` when it checks but cannot confirm that address, and `null` when it skips the check. A result that needs manual entry includes the explanation in `note`.
