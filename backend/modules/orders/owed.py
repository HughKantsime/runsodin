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

NO_WORK = "Nothing owed"
NO_SNAPSHOT = "This order has no scheduled print requirements."
LINE_CHANGED = "The order items have changed since scheduling."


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
    groups = adapter.rows("""SELECT c.model_id, c.pieces_per_unit, CASE WHEN j.model_id=b.model_id
        AND j.order_item_id=b.order_item_id AND j.quantity_on_bed=b.piece_count AND j.quantity=1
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
                reason = "The scheduled print requirements for this item are missing."
            for component in components:
                needed = line["ordered_quantity"] * component["pieces_per_unit"]
                component.update(needed=needed, owed=max(0, needed - component["completed"] - component["in_hand"]))
        items.append({"order_item_id": item_id, "components": components, "reason": line_reason})
    current_items = adapter.rows("SELECT id FROM order_items WHERE order_id=:id ORDER BY id", {"id": order_id})
    if snapshots and {r["id"] for r in current_items} != {s["order_item_id"] for s in snapshots}:
        reason = LINE_CHANGED
    return {"order_id": order_id, "items": items, "reason": reason}


def plate_sizes(pieces, capacity):
    for printed in range(0, pieces, capacity):
        yield min(capacity, pieces - printed)


def closed_order_reason(status):
    if status in ("shipped", "cancelled", "fulfilled"):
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
            line.update(components=[], reason="An ordered product is missing or you cannot view it.")
            reason = reason or line["reason"]
            continue
        visible = []
        for component in line["components"]:
            model = db.get(Model, component["model_id"])
            if not model or not check_org_access(actor, model.org_id) or not allowed(db, "model", model.id, actor):
                line["reason"] = "A required model is missing or you cannot view it."
                reason = reason or line["reason"]
                continue
            capacity = model.quantity_per_bed if model.quantity_per_bed is not None else 1
            owed = component["owed"]
            jobs = -(-owed // capacity) if capacity > 0 else 0
            visible.append(dict(component, model=model.name, pieces_per_plate=capacity, jobs_needed=jobs))
            if capacity <= 0:
                reason = reason or "Set the model's pieces per plate to a positive number."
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
