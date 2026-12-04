"""Assign retained pieces to order lines inside the order's shipping lock."""
from fastapi import HTTPException
from sqlalchemy import text

from core.dependencies import log_audit
from core.rbac import require_org_write
from core.traceability import one, rows
from modules.orders.services import order_piece_requirements
from modules.jobs.serial_records import find_piece, piece_record, readable_order, visible_piece_references


def lock_destination(db, user, piece, order_id):
    order = readable_order(db, user, order_id, piece["org_id"])
    if not order:
        raise HTTPException(404, "Order not found.")
    require_org_write(user, order["org_id"], "order")
    # Same parent row as shipping. The write also takes SQLite's writer lock.
    db.execute(text("UPDATE orders SET status=status WHERE id=:id"), {"id": order_id})
    order = readable_order(db, user, order_id, piece["org_id"])
    if not order:
        raise HTTPException(404, "Order not found.")
    return order


def already_packed(db, user, piece):
    order = readable_order(db, user, piece["packed_order_id"], piece["org_id"])
    if order:
        return HTTPException(409, f"This piece is already packed for order {order['order_number']}.")
    return HTTPException(409, "This piece is already packed.")


def pack_piece(db, user, serial, org_id, order_id):
    piece, job = find_piece(db, user, serial, org_id)
    order = lock_destination(db, user, piece, order_id)
    if order["status"] in ("shipped", "cancelled"):
        raise HTTPException(409, f"This order has already been {order['status']}.")
    # Different destinations can compete for the same stock piece.
    locked = db.execute(text("UPDATE piece_serials SET id=id WHERE id=:id"), {"id": piece["id"]})
    if locked.rowcount != 1:
        raise HTTPException(404, "Serial number not found.")
    piece, job = find_piece(db, user, serial, piece["org_id"] or 0)
    if piece["packed_order_id"] is not None:
        raise already_packed(db, user, piece)
    source = piece["order_item_id"]
    if source is not None:
        origin = one(db, "SELECT order_id FROM order_items WHERE id=:id", id=source)
        if not origin or origin["order_id"] != order_id:
            refs = visible_piece_references(db, user, piece, job)
            number = refs.get("order_number") or refs.get("order_id")
            raise HTTPException(409, f"This piece was printed for order {number}." if number else
                                "This piece was printed for a different order.")
    model = piece["model_id"]
    if model is None:
        raise HTTPException(409, "This piece has no model and cannot be packed for an order.")
    requirements = order_piece_requirements(db, order_id)
    candidates = rows(db, """SELECT i.id, i.quantity, count(p.id) AS packed_count,
        count(CASE WHEN p.model_id=:model THEN 1 END) AS model_count FROM order_items i
        LEFT JOIN piece_serials p ON p.packed_order_id=i.order_id AND p.packed_order_item_id=i.id
        WHERE i.order_id=:order AND i.product_id=COALESCE(:product,i.product_id) AND (:source=0 OR i.id=:source)
        GROUP BY i.id,i.quantity ORDER BY i.id""",
        order=order_id, product=piece["product_id"], source=source or 0, model=model)
    for line in candidates:
        models = requirements[line["id"]]
        if models:
            if line["model_count"] < models.get(model, 0):
                break
        elif source is not None and line["packed_count"] < (line["quantity"] or 0):
            break
        if source is not None and (not models or model in models):
            raise HTTPException(409, "This order line has no room for another piece.")
    else:
        raise HTTPException(409, "This order has no open line for this piece.")
    saved = one(db, """UPDATE piece_serials SET packed_order_id=:order, packed_order_item_id=:line,
        packed_at=CURRENT_TIMESTAMP, packed_by=:actor WHERE id=:id RETURNING *""",
        order=order_id, line=line["id"], actor=user["id"], id=piece["id"])
    log_audit(db, "piece.packed", "piece_serial", piece["id"], {"order_id": order_id, "order_item_id": line["id"]})
    result = piece_record(db, user, saved, job, details=True)
    result["packed"].update(order_item_id=line["id"], packed_at=saved["packed_at"])
    result.update(packed_count=line["packed_count"] + 1, quantity=line["quantity"],
                  pieces_needed=sum(models.values()) if models else line["quantity"])
    db.commit()
    return result


def unpack_piece(db, user, serial, org_id, expected_order=None):
    piece, _ = find_piece(db, user, serial, org_id)
    order_id = piece["packed_order_id"]
    if expected_order is not None and expected_order != order_id:
        raise HTTPException(409, "The packing record changed. Look up this piece again.")
    if order_id is None:
        raise HTTPException(409, "This piece is not packed.")
    order = lock_destination(db, user, piece, order_id)
    if order["status"] == "shipped":
        raise HTTPException(409, "This order has already been shipped.")
    result = db.execute(text("""UPDATE piece_serials SET packed_order_id=NULL, packed_order_item_id=NULL,
        packed_at=NULL, packed_by=NULL WHERE id=:id AND packed_order_id=:order"""), {"id": piece["id"], "order": order_id})
    if result.rowcount != 1:
        raise HTTPException(409, "The packing record changed. Look up this piece again.")
    log_audit(db, "piece.unpacked", "piece_serial", piece["id"],
              {"order_id": order_id, "order_item_id": piece["packed_order_item_id"]})
    db.commit()
