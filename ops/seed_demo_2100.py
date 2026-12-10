#!/usr/bin/env python3
"""Demo scenario for the 2.10.0 feature screens (filament demand, orders owed, budgets).

Seeds a fresh, bootstrapped installation through the application's own HTTP API,
signed in as the first admin it creates. Every name is invented: neutral products,
no people or businesses from real life, no licensed characters.

Two steps have no HTTP API and use the application's own code instead:
- the queue-shortage alert is raised by the same check the API process runs
  every few minutes (modules.inventory.demand_alerts.check_demand);
- filament use is recorded through the API, then dated back over the last
  three weeks so the Demand view has a usage rate (the API records use "now").

Use:
    seed(client, username, password, session_factory=SessionLocal)
where ``client`` is an httpx-compatible client for the installation (FastAPI's
TestClient over core.app.create_app() in-process). Paid screens need an
Enterprise licence on the installation; this file never creates one.
"""
from __future__ import annotations

import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

ORG_NAME = "Design Studio"
ORG_BUDGET = 60
PRINTERS = [  # name, model; documentation addresses (RFC 5737), never contacted
    ("Bay 1", "Voron 2.4"), ("Bay 2", "Voron 2.4"), ("Bay 3", "Prusa MK4"), ("Bay 4", "Prusa MK4"),
]
FILAMENTS = [  # brand, name, material, color name, hex, cost per gram
    ("Generic", "PLA", "PLA", "Black", "1A1A1A", 0.022),
    ("Generic", "PLA", "PLA", "White", "F5F5F5", 0.022),
    ("Generic", "PLA", "PLA", "Orange", "EA580C", 0.024),
    ("Generic", "PETG", "PETG", "Grey", "6B7280", 0.026),
    ("Generic", "PETG", "PETG", "Black", "1A1A1A", 0.026),
]
SPOOLS = [  # filament index, grams remaining per roll
    (0, 640), (0, 410), (1, 980), (1, 1000), (1, 1000), (2, 300), (3, 220), (4, 1000), (4, 1000), (4, 760),
]
USAGE_DAYS = 21  # part-used rolls were used evenly over the last three weeks
USAGE_NOTE = "Demo farm daily use"
MODELS = [  # name, filament index, grams per plate, pieces per plate, hours, cost per item
    ("Shelf bracket", 3, 152, 4, 3.0, 0.95),
    ("Cable clip", 0, 72, 12, 1.2, 0.12),
    ("Desk planter", 1, 118, 1, 4.5, 2.60),
    ("Drawer handle", 0, 96, 6, 2.0, 0.40),
    ("Phone stand", 2, 84, 2, 2.4, 1.10),
    ("Hinge cover", 4, 60, 6, 1.5, 0.30),
]
PRODUCTS = [  # name, sku, price, [(model index, pieces per unit)]
    ("Shelf bracket pair", "SBP-02", 9.50, [(0, 2)]),
    ("Cable clip pack", "CCP-12", 6.00, [(1, 12)]),
    ("Desk planter", "DPL-01", 14.00, [(2, 1)]),
    ("Drawer handle set", "DHS-04", 11.00, [(3, 4)]),
]
ORDERS = [  # number, customer, [(product index, quantity)]
    ("2101", "Riverside Makerspace", [(0, 12), (3, 6)]),
    ("2102", "Hillcrest Home Goods", [(1, 8), (2, 3)]),
]
SERIAL_PREFIX = "DS"


class SeedError(RuntimeError):
    pass


class Api:
    """Thin wrapper: every call must succeed; a 5xx is reported with its path."""

    def __init__(self, client, token=None):
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.server_errors = []

    def call(self, method, path, expect=(200, 201), **kwargs):
        response = self.client.request(method, "/api" + path, headers=self.headers, **kwargs)
        if response.status_code >= 500:
            self.server_errors.append(f"{method} /api{path} -> {response.status_code}")
        if response.status_code not in expect:
            raise SeedError(f"{method} /api{path} -> {response.status_code}: {response.text[:400]}")
        return response.json() if response.content and "json" in response.headers.get("content-type", "") else None

    get = lambda self, path, **kw: self.call("GET", path, **kw)
    post = lambda self, path, **kw: self.call("POST", path, **kw)
    put = lambda self, path, **kw: self.call("PUT", path, **kw)
    patch = lambda self, path, **kw: self.call("PATCH", path, **kw)


def _login(client, username, password):
    response = client.post("/api/auth/login", data={"username": username, "password": password})
    if response.status_code != 200:
        raise SeedError(f"sign-in for {username} -> {response.status_code}")
    # Each identity is carried by its bearer token only; drop the session cookie.
    client.cookies.clear()
    return response.json()["access_token"]


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat()


def _date_usage(session_factory, usage, now):
    """Date each recorded use back to its day. No API sets the time of a use."""
    from sqlalchemy import text
    with session_factory() as db:
        rows = db.execute(text("SELECT id, spool_id FROM spool_usage WHERE notes LIKE :note ORDER BY id"),
                          {"note": "%" + USAGE_NOTE}).all()
        if [r.spool_id for r in rows] != [spool for spool, _ in usage]:
            raise SeedError("Recorded filament use does not match the uses this seed made.")
        for row, (_, days_ago) in zip(rows, usage):
            when = (now - timedelta(days=days_ago, hours=-2)).replace(tzinfo=None)
            db.execute(text("UPDATE spool_usage SET used_at=:at WHERE id=:id"), {"at": when, "id": row.id})
        db.commit()


def seed(client, username, password, *, session_factory):
    now = datetime.now(timezone.utc)
    setup = client.post("/api/setup/admin", json={"username": username, "password": password,
                                                  "email": "admin@example.test", "site_name": "Demo Print Farm"})
    if setup.status_code != 200:
        raise SeedError(f"POST /api/setup/admin -> {setup.status_code}: {setup.text[:300]}")
    api = Api(client, _login(client, username, password))
    api.post("/setup/complete")
    api.put("/orders/finance-settings", params={"global_scope": "true"}, json={"currency": "USD"})
    manifest = {"printers": [], "spools": [], "models": [], "products": [], "orders": [], "jobs": []}

    # Organisation with a monthly budget, and one member who submits its prints.
    org = api.post("/orgs", json={"name": ORG_NAME, "description": "Product design team"})["id"]
    api.put(f"/orgs/{org}/settings", json={"budget_amount": ORG_BUDGET, "budget_mode": "warn"})
    member_password = secrets.token_urlsafe(18) + "aA1!"
    api.post("/users", json={"username": "studio-lead", "email": "studio@example.test",
                             "password": member_password, "role": "operator", "group_id": org})
    member_id = next(u["id"] for u in api.get("/users") if u["username"] == "studio-lead")
    member_api = Api(client, _login(client, "studio-lead", member_password))
    del member_password
    manifest["org"] = {"id": org, "name": ORG_NAME, "member_id": member_id}

    for index, (name, model) in enumerate(PRINTERS):
        printer = api.post("/printers", json={"name": name, "model": model, "api_type": "moonraker",
                                               "api_host": f"192.0.2.{10 + index}", "slot_count": 1})
        manifest["printers"].append(printer["id"])

    filament_ids = []
    for brand, name, material, color, rgb, cost in FILAMENTS:
        row = api.post("/filaments", json={"brand": brand, "name": f"{name} {color}", "material": material,
                                           "color_hex": rgb, "cost_per_gram": cost})
        filament_ids.append(row["id"])
    usage = []  # (spool_id, days ago); the API records each use at the current time
    for filament, grams in SPOOLS:
        _, _, _, color, rgb, cost = FILAMENTS[filament]
        spool = api.post("/spools", json={"filament_id": filament_ids[filament], "color_name": color,
                                          "color_hex": rgb, "initial_weight_g": 1000.0,
                                          "price": round(cost * 1000, 2), "vendor": "Generic"})
        manifest["spools"].append(spool["id"])
        # A part-used roll: its use spread evenly over the last USAGE_DAYS days.
        used = 1000 - grams
        for day in range(USAGE_DAYS if used else 0):
            share = used // USAGE_DAYS + (1 if day < used % USAGE_DAYS else 0)
            if share:
                api.post(f"/spools/{spool['id']}/use", json={"weight_used_g": float(share),
                                                             "notes": USAGE_NOTE})
                usage.append((spool["id"], USAGE_DAYS - day))
    _date_usage(session_factory, usage, now)

    model_ids = []
    for name, filament, grams, per_plate, hours, cost in MODELS:
        _, _, material, color, _, _ = FILAMENTS[filament]
        model = api.post("/models", json={
            "name": name, "build_time_hours": hours, "default_filament_type": material,
            "color_requirements": {"slot_1": {"color": color, "grams": grams, "filament_type": material}},
            "cost_per_item": cost, "units_per_bed": per_plate, "quantity_per_bed": per_plate,
            "markup_percent": 200, "category": "Demo"})
        model_ids.append(model["id"])
    manifest["models"] = model_ids

    product_ids = []
    for name, sku, price, components in PRODUCTS:
        product = api.post("/products", json={"name": name, "sku": sku, "price": price, "components": [
            {"model_id": model_ids[m], "quantity_needed": pieces} for m, pieces in components]})
        product_ids.append(product["id"])
    manifest["products"] = product_ids

    # Serial numbers for finished pieces, before any print completes.
    api.post("/serial-sequences", json={"org_id": None, "name": "Finished pieces", "scope_kind": "all",
                                        "scope_id": None, "prefix": SERIAL_PREFIX, "date_part": "YYYYMM",
                                        "pad": 4, "reset": "never", "next_value": 1, "active": True})
    for number, customer, lines in ORDERS:
        order = api.post("/orders", json={
            "order_number": number, "platform": "website", "customer_name": customer,
            "customer_email": f"orders@{customer.split()[0].lower()}.example", "status": "pending",
            "order_date": _iso(now - timedelta(days=2)),
            "revenue": round(sum(PRODUCTS[p][2] * q for p, q in lines), 2),
            "items": [{"product_id": product_ids[p], "quantity": q, "unit_price": PRODUCTS[p][2]} for p, q in lines]})
        scheduled = api.post(f"/orders/{order['id']}/schedule")
        manifest["orders"].append({"id": order["id"], "number": number})

    # Order 2101: some plates made, one printing, one failed (pieces still owed), rest queued.
    jobs = api.get("/jobs")
    by_item = {}
    for job in sorted(jobs, key=lambda j: j["id"]):
        by_item.setdefault(job["order_item_id"], []).append(job["id"])
    first_order_items = sorted(by_item)[:2]
    brackets, handles = (by_item[i] for i in first_order_items)
    printers = manifest["printers"]
    plan = [(brackets[0], "complete", printers[0]), (brackets[1], "complete", printers[1]),
            (brackets[2], "complete", printers[0]), (brackets[3], "fail", printers[1]),
            (brackets[4], "start", printers[0]),
            (handles[0], "complete", printers[2]), (handles[1], "cancel", None),
            (handles[2], "start", printers[2])]
    for job_id, outcome, printer in plan:
        if outcome == "cancel":
            api.post(f"/jobs/{job_id}/cancel")
            continue
        api.post(f"/jobs/{job_id}/start", json={"printer_id": printer})
        if outcome == "complete":
            api.post(f"/jobs/{job_id}/complete")
        elif outcome == "fail":
            api.post(f"/jobs/{job_id}/fail", params={"notes": "Warped corner"})

    # Pack half of the finished brackets for order 2101 by serial number.
    first_order = manifest["orders"][0]["id"]
    detail = api.get(f"/orders/{first_order}")
    packed = detail["items"][0]["serials"][:6]
    for serial in packed:
        api.post(f"/serials/{serial}/pack", params={"org_id": detail["packing_org_id"]}, json={"order_id": first_order})
    manifest["packed_serials"] = packed
    manifest["serials"] = [s for item in detail["items"] for s in item["serials"]]

    # Queue outside orders: the farm's own stock prints and the studio's prototypes.
    for model, plates in ((1, 6), (3, 4)):
        job = api.post("/jobs", json={"item_name": MODELS[model][0], "model_id": model_ids[model], "quantity": plates})
        manifest["jobs"].append(job["id"])
    for model, plates in ((4, 3), (2, 2), (5, 2)):
        job = member_api.post("/jobs", json={"item_name": MODELS[model][0], "model_id": model_ids[model],
                                             "quantity": plates})
        manifest["jobs"].append(job["id"])
    # One studio print already finished this month: spent, beside the reserved queue.
    done = member_api.post("/jobs", json={"item_name": MODELS[4][0], "model_id": model_ids[4], "quantity": 2})
    member_api.post(f"/jobs/{done['id']}/start", json={"printer_id": printers[3]})
    member_api.post(f"/jobs/{done['id']}/complete")
    # Bay 1 is held for the studio this afternoon; the scheduler plans around it.
    start = (now + timedelta(hours=4)).replace(minute=0, second=0, microsecond=0)
    reservation = api.post(f"/printers/{printers[0]}/reservations", json={
        "starts_at": _iso(start), "ends_at": _iso(start + timedelta(hours=5)), "org_id": org,
        "note": "Prototype run"})
    manifest["reservation"] = reservation["id"]
    api.post("/scheduler/run")


    # The queue-shortage alert, raised by the same check the API process runs on its timer.
    from modules.inventory.demand_alerts import check_demand
    manifest["alerts_raised"] = check_demand(session_factory=session_factory)["raised"]
    manifest["server_errors"] = api.server_errors + member_api.server_errors
    return manifest, api


def main(argv=None):
    raise SystemExit("Import this module and call seed(); see the module docstring.")


if __name__ == "__main__":
    main()
