"""Read retained pieces through the same job and related-record policies in every view."""
from fastapi import HTTPException
from core.controlled_parts import allowed
from core.rbac import _is_platform_superadmin, check_org_access, is_scoped_token, token_scope_granted
from core.print_attempts import attempt_seq, sqlalchemy_runner
from core.traceability import decoded, one, owned_job, rows
from modules.jobs.education_guard import assert_generic_model_reference_allowed
from modules.jobs.serials import local_day


def owner_access(db, user, org, *, lock_scope=None):
    if user["role"] != "admin":
        raise HTTPException(403, "Only an administrator can manage serial numbers.")
    if not _is_platform_superadmin(user) and user.get("group_id") != org:
        raise HTTPException(404, "Organization not found")
    if lock_scope:
        exists = lock_scope(db, org)
    else:
        exists = org is None or one(db, "SELECT id FROM groups WHERE id=:id", id=org)
    if not exists:
        raise HTTPException(404, "Organization not found")


def can_read(user, scope):
    return not is_scoped_token(user) or token_scope_granted(user.get("_token_scopes", []), scope)


def visible_model(db, user, identifier):
    if not can_read(user, "read:models") or not allowed(db, "model", identifier, user):
        return False
    try:
        assert_generic_model_reference_allowed(db, identifier)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return False
    return True


def job_pieces(db, user, job_id, attempt):
    seq = attempt_seq(sqlalchemy_runner(db), job_id) if attempt is None else attempt
    job = owned_job(db, job_id, user, attempt=seq)
    pieces = rows(db, """SELECT * FROM piece_serials WHERE job_id=:id AND attempt=:seq
        AND COALESCE(org_id,0)=:owner ORDER BY piece_index""", id=job_id, seq=seq, owner=job["charged_to_org_id"] or 0)
    return job, seq, pieces


def find_piece(db, user, serial, org_id=None):
    org = user.get("group_id")
    platform = _is_platform_superadmin(user)
    if org_id is not None and not platform and org_id != (org or 0):
        raise HTTPException(404, "Serial number not found")
    candidates = rows(db, """SELECT * FROM piece_serials WHERE serial=:serial AND
        (:all_owners=1 OR COALESCE(org_id,0)=:owner) ORDER BY org_id,id""",
        serial=serial, all_owners=int(platform and org_id is None), owner=org_id or org or 0)
    visible = []
    for piece in candidates:
        try:
            job = owned_job(db, piece["job_id"], user, attempt=piece["attempt"])
        except HTTPException as exc:
            if exc.status_code in (403, 404, 409):
                continue
            raise
        if job["charged_to_org_id"] == piece["org_id"]:
            visible.append((piece, job))
    if not visible:
        raise HTTPException(404, "Serial number not found")
    if len(visible) > 1:
        raise HTTPException(409, "Choose an organization to look up this serial number.")
    return visible[0]


def readable_order(db, user, order_id, piece_org):
    if order_id is None or not can_read(user, "read"):
        return None
    order = one(db, "SELECT id, org_id, order_number, status FROM orders WHERE id=:id", id=order_id)
    if order and order["org_id"] == piece_org and check_org_access(user, piece_org):
        order["order_number"] = order["order_number"] or str(order["id"])
        return order
    return None


def visible_piece_references(db, user, piece, job):
    result = {}
    model = one(db, "SELECT id,org_id,name FROM models WHERE id=:id", id=piece["model_id"])
    if model and check_org_access(user, model["org_id"]) and visible_model(db, user, model["id"]):
        result.update(model_id=model["id"], model_name=model["name"])
    if can_read(user, "read"):
        product = one(db, "SELECT id,org_id,name,sku FROM products WHERE id=:id", id=piece["product_id"])
        if product and check_org_access(user, product["org_id"]):
            result.update(product_id=product["id"], product_name=product["name"], product_sku=product["sku"])
        order = one(db, """SELECT o.id,o.org_id,o.order_number FROM orders o JOIN order_items i ON i.order_id=o.id
            WHERE i.id=:id AND i.product_id=:product""", id=piece["order_item_id"], product=piece["product_id"])
        if (order and order["org_id"] == piece["org_id"] and job["order_item_id"] == piece["order_item_id"]
                and check_org_access(user, order["org_id"])):
            result.update(order_id=order["id"], order_number=order["order_number"], order_item_id=piece["order_item_id"])
    return result


def print_facts(db, job, attempt):
    record = one(db, "SELECT snapshot FROM traceability_records WHERE job_id=:id AND attempt=:attempt",
                 id=job["id"], attempt=attempt)
    if record:
        snapshot = decoded(record["snapshot"], {})
        ended = (snapshot.get("timestamps") or {}).get("actual_end")
        printer = (snapshot.get("printer") or {}).get("name")
    else:
        ended = job["actual_end"]
        printer = (one(db, """SELECT name FROM printers WHERE id=:id AND
            (shared OR org_id IS NULL OR org_id=:owner)""", id=job["printer_id"], owner=job["charged_to_org_id"]) or {}).get("name")
    return {"job_name": job["item_name"], "completed_at": local_day(db, ended).isoformat() if ended else None,
            "printer_name": printer}


def piece_record(db, user, piece, job, *, details):
    result = {k: piece[k] for k in ("serial", "job_id", "attempt", "piece_index")}
    refs = visible_piece_references(db, user, piece, job)
    if not details:
        return result | {k: v for k, v in refs.items() if k.endswith("_id")}
    if piece["packed_order_id"] is not None:
        order = readable_order(db, user, piece["packed_order_id"], piece["org_id"])
        result["packed"] = ({"order_id": order["id"], "order_number": order["order_number"]}
                            if order else {"packed": True})
    count = one(db, """SELECT count(*) AS n FROM piece_serials WHERE job_id=:id AND attempt=:attempt
        AND COALESCE(org_id,0)=:owner""", id=piece["job_id"], attempt=piece["attempt"], owner=piece["org_id"] or 0)
    return result | refs | print_facts(db, job, piece["attempt"]) | {"piece_count": count["n"]}
