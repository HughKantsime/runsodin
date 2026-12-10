"""Read scheduled piece requirements and the jobs that can satisfy them."""
from core.base import JobStatus

JOB_PIECE_STATUS = {
    JobStatus.PENDING.value: "in_hand",
    JobStatus.SUBMITTED.value: "in_hand",
    JobStatus.SCHEDULED.value: "in_hand",
    JobStatus.PRINTING.value: "in_hand",
    JobStatus.PAUSED.value: "in_hand",
    JobStatus.COMPLETED.value: "completed",
    JobStatus.FAILED.value: "lost",
    JobStatus.CANCELLED.value: "lost",
    JobStatus.REJECTED.value: "lost",
}

IN_HAND = tuple(status for status, category in JOB_PIECE_STATUS.items() if category == "in_hand")
CLOSED_STATES = ("shipped", "cancelled", "fulfilled")
MATCHING_JOB = ("j.model_id=b.model_id AND j.order_item_id=b.order_item_id "
                "AND j.quantity_on_bed=b.piece_count AND j.quantity=1")


NO_WORK = "Nothing owed"
NO_SNAPSHOT = "This order has no scheduled print requirements."
LINE_CHANGED = "The order items have changed since scheduling."
MISSING_REQUIREMENTS = "The scheduled print requirements for this item are missing."
MISSING_PRODUCT = "An ordered product is missing or you cannot view it."
MISSING_MODEL = "A required model is missing or you cannot view it."
INVALID_CAPACITY = "Set the model's pieces per plate to a positive number."


def jobs_needed(owed, capacity):
    return -(-owed // capacity) if capacity > 0 else 0


def scheduled_lines(adapter, order_id):
    return adapter.rows("""SELECT s.*, i.quantity AS current_quantity, i.product_id AS current_product,
        i.order_id AS current_order FROM order_production_items s
        LEFT JOIN order_items i ON i.id=s.order_item_id WHERE s.order_id=:id ORDER BY s.order_item_id""",
        {"id": order_id})


def line_matches(line):
    return (line["current_order"] == line["order_id"] and line["current_product"] == line["product_id"]
            and line["current_quantity"] == line["ordered_quantity"])


def component_counts(adapter, item_id):
    """A job with changed identity can never fulfill its original binding."""
    groups = adapter.rows(f"""SELECT c.model_id, c.pieces_per_unit, CASE WHEN {MATCHING_JOB}
        THEN j.status ELSE NULL END AS matching_status, COALESCE(SUM(b.piece_count),0) AS pieces
        FROM order_production_components c LEFT JOIN order_production_jobs b
        ON b.order_item_id=c.order_item_id AND b.model_id=c.model_id LEFT JOIN jobs j ON j.id=b.job_id
        WHERE c.order_item_id=:item GROUP BY c.model_id,c.pieces_per_unit,matching_status ORDER BY c.model_id""",
        {"item": item_id})
    counts = {}
    for row in groups:
        component = counts.setdefault(row["model_id"], {
            "model_id": row["model_id"], "pieces_per_unit": row["pieces_per_unit"],
            "completed": 0, "in_hand": 0, "lost": 0,
        })
        status = row["matching_status"]
        if isinstance(status, JobStatus):
            status = status.value
        component[JOB_PIECE_STATUS.get(status, "lost")] += row["pieces"]
    return list(counts.values())


def owed_production(executor, order_id):
    from modules.orders.production import Execution
    adapter = Execution(executor)
    snapshots = scheduled_lines(adapter, order_id)
    reason = None if snapshots else NO_SNAPSHOT
    items = []
    for line in snapshots:
        item_id = line["order_item_id"]
        line_reason = None
        components = []
        if not line_matches(line):
            reason = LINE_CHANGED
        if line["mode"] == "historical":
            line_reason = "This item records production confirmed by hand."
        elif line["mode"] == "consumable_only":
            line_reason = "This item requires supplies only."
        else:
            components = component_counts(adapter, item_id)
            if not components:
                reason = MISSING_REQUIREMENTS
            for component in components:
                needed = line["ordered_quantity"] * component["pieces_per_unit"]
                component.update(needed=needed, owed=max(0, needed - component["completed"] - component["in_hand"]))
        items.append({"order_item_id": item_id, "components": components, "reason": line_reason})
    current_items = adapter.rows("SELECT id FROM order_items WHERE order_id=:id ORDER BY id", {"id": order_id})
    if snapshots and {r["id"] for r in current_items} != {s["order_item_id"] for s in snapshots}:
        reason = LINE_CHANGED
    return {"order_id": order_id, "items": items, "reason": reason}


def product_component_demands(item, quantity=None):
    """Live BOM demand for an unscheduled line, in pieces of each component."""
    if quantity is None:
        quantity = item.quantity or 0
    for component in item.product.components:
        yield component, quantity * (component.quantity_needed or 0)


def live_piece_requirements(item, quantity=None):
    models = {}
    if item.product:
        for component, pieces in product_component_demands(item, quantity):
            models[component.model_id] = models.get(component.model_id, 0) + pieces
    return models


def order_piece_requirements(db, order_id):
    """Required pieces by line and model, independent of how many jobs have completed."""
    from sqlalchemy.orm import joinedload
    from modules.orders.models import OrderItem, Product

    scheduled = owed_production(db, order_id)["items"]
    requirements = {line["order_item_id"]: {c["model_id"]: c["needed"] for c in line["components"]}
                    for line in scheduled if line["components"]}
    items = db.query(OrderItem).options(joinedload(OrderItem.product).selectinload(Product.components)).filter(
        OrderItem.order_id == order_id)
    for item in items:
        if item.id not in requirements:
            requirements[item.id] = live_piece_requirements(item)
    return requirements


def plate_sizes(pieces, capacity):
    for printed in range(0, pieces, capacity):
        yield min(capacity, pieces - printed)


def closed_order_reason(status):
    if status in CLOSED_STATES:
        return f"This order is {status.value}."
    return None


def queue_plan(db, order, actor):
    """Apply caller visibility before exposing model details or planning writes."""
    from core.controlled_parts import allowed
    from core.rbac import (_is_platform_superadmin, check_org_access, check_org_write,
                           is_scoped_token, token_scope_granted, unscoped_write_detail)
    from core.rbac_policy import action_roles
    from modules.models_library.services import Model
    from modules.orders.models import Product

    result = owed_production(db, order.id)
    reason = closed_order_reason(order.status)
    if not reason and not check_org_write(actor, order.org_id):
        reason = unscoped_write_detail("order")
    reason = reason or result["reason"]
    products = {item.id: item.product_id for item in order.items}
    planned = []
    for line in result["items"]:
        product = db.get(Product, products[line["order_item_id"]]) if line["order_item_id"] in products else None
        if not product or not check_org_access(actor, product.org_id):
            line.update(components=[], reason=MISSING_PRODUCT)
            reason = reason or line["reason"]
            continue
        visible = []
        for component in line["components"]:
            model = db.get(Model, component["model_id"])
            if not model or not check_org_access(actor, model.org_id) or not allowed(db, "model", model.id, actor):
                line["reason"] = MISSING_MODEL
                reason = reason or line["reason"]
                continue
            capacity = model.quantity_per_bed if model.quantity_per_bed is not None else 1
            owed = component["owed"]
            jobs = jobs_needed(owed, capacity)
            visible.append(dict(component, model=model.name, pieces_per_plate=capacity, jobs_needed=jobs))
            if capacity <= 0:
                reason = reason or INVALID_CAPACITY
            elif owed:
                planned.append((line["order_item_id"], model, owed, capacity))
        line["components"] = visible
    if not reason and not planned:
        reasons = {line["reason"] for line in result["items"]}
        reason = reasons.pop() if len(reasons) == 1 else None
        reason = reason or NO_WORK
    if not reason and (
        (not _is_platform_superadmin(actor) and actor.get("role") not in action_roles(db, "orders.create"))
        or (is_scoped_token(actor) and not token_scope_granted(actor.get("_token_scopes") or [], "write"))
    ):
        reason = "You need permission to schedule prints for this order."
    result.update(reason=reason, can_queue=reason is None)
    return result, planned


def open_components(db, actor, org, scoped):
    """Bulk read the same scheduled requirements and binding identities as queue_plan.

    A stale line or inaccessible requirement invalidates the whole order plan.
    Read permission suffices here: this projection creates no replacement jobs.
    """
    from itertools import groupby
    from sqlalchemy import bindparam, text
    from core.controlled_parts import any_controlled_data, model_visibility
    from core.rbac import check_org_access

    visible, params = model_visibility(actor) if any_controlled_data(db) else ("1=1", {})
    order_scope = "AND (o.org_id=:org OR o.org_id IS NULL)" if scoped else ""
    # All interpolated predicates are module-owned. Status values and organization are bound.
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- MATCHING_JOB constant, model_visibility's code-built predicate and a literal org scope; statuses, org and user are bound
    sql = text(f"""SELECT o.id AS order_id, o.order_number, s.order_item_id, s.ordered_quantity, s.mode,
        i.order_id AS current_order, s.product_id, i.quantity AS current_quantity,
        i.product_id AS current_product, p.id AS product_exists, p.org_id AS product_org,
        models.id, models.name, models.org_id AS model_org, models.color_requirements,
        models.default_filament_type, models.quantity_per_bed, c.model_id AS required_model, c.pieces_per_unit,
        pf.filaments_json, pf.org_id AS file_org, pf.id AS file_id, models.print_file_id,
        COALESCE(counts.pieces,0) AS credited,
        EXISTS (SELECT 1 FROM order_items extra WHERE extra.order_id=o.id AND NOT EXISTS
                (SELECT 1 FROM order_production_items snap WHERE snap.order_id=o.id
                 AND snap.order_item_id=extra.id)) AS added_line
        FROM orders o JOIN order_production_items s ON s.order_id=o.id
        LEFT JOIN order_items i ON i.id=s.order_item_id
        LEFT JOIN products p ON p.id=i.product_id
        LEFT JOIN order_production_components c ON c.order_item_id=s.order_item_id
        LEFT JOIN (SELECT b.order_item_id, b.model_id, SUM(b.piece_count) AS pieces
                   FROM order_production_jobs b JOIN jobs j ON j.id=b.job_id
                   WHERE {MATCHING_JOB} AND j.status IN :credited
                   GROUP BY b.order_item_id,b.model_id) counts
          ON counts.order_item_id=c.order_item_id AND counts.model_id=c.model_id
        LEFT JOIN models ON models.id=c.model_id AND ({visible})
        LEFT JOIN print_files pf ON pf.model_id=models.id AND pf.id=COALESCE(models.print_file_id,
          (SELECT MAX(v.id) FROM print_files v WHERE v.model_id=models.id))
        WHERE (o.status IS NULL OR o.status NOT IN :closed) {order_scope}
        ORDER BY o.id,s.order_item_id,c.model_id""").bindparams(bindparam("credited", expanding=True),
                                                     bindparam("closed", expanding=True))
    rows = db.execute(sql, dict(params, org=org, credited=(*IN_HAND, "completed"), closed=CLOSED_STATES)).mappings()
    for (order_id, number), lines in groupby(rows, key=lambda r: (r["order_id"], r["order_number"])):
        planned = []
        reason = None
        snapshot_reason = None
        items_changed = False
        for r in lines:
            if r["added_line"] or r["current_order"] != order_id:
                items_changed = True
            if not line_matches(r):
                snapshot_reason = LINE_CHANGED
            printed = r["mode"] not in ("historical", "consumable_only")
            if printed and r["required_model"] is None:
                snapshot_reason = MISSING_REQUIREMENTS
            if r["product_exists"] is None or not check_org_access(actor, r["product_org"]):
                reason = reason or MISSING_PRODUCT
            elif printed:
                capacity = 1 if r["quantity_per_bed"] is None else r["quantity_per_bed"]
                if r["id"] is None or not check_org_access(actor, r["model_org"]):
                    reason = reason or MISSING_MODEL
                elif capacity <= 0:
                    reason = reason or INVALID_CAPACITY
                else:
                    owed = max(0, r["ordered_quantity"] * r["pieces_per_unit"] - r["credited"])
                    if owed:
                        planned.append(dict(r, plates=jobs_needed(owed, capacity)))
        reason = LINE_CHANGED if items_changed else snapshot_reason or reason
        if reason:
            yield dict(order_id=order_id, order_number=number, reason=reason)
        else:
            yield from planned
