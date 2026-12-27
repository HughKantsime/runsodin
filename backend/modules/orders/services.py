"""Cross-module order lifecycle services; caller owns authorization and transaction."""


from modules.orders.production import ORDER_MISSING as ORDER_MISSING
from modules.orders.owed import IN_HAND, open_components, order_piece_requirements


def visible_order_labels(db, item_ids, actor):
    """Resolve line items in one read, with the access rules of GET /orders/{order_id}."""
    from core.auth import has_permission
    from core.rbac import check_org_access, is_scoped_token, token_scope_granted
    from modules.orders.models import Order, OrderItem

    if not item_ids or not actor or not has_permission(actor.get("role"), "viewer"):
        return {}
    if is_scoped_token(actor) and not token_scope_granted(actor.get("_token_scopes") or [], "read"):
        return {}
    rows = (db.query(OrderItem.id, Order.id, Order.order_number, Order.org_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(OrderItem.id.in_(item_ids)))
    return {item_id: (order_id, number or f"#{order_id}")
            for item_id, order_id, number, org_id in rows if check_org_access(actor, org_id)}


def lock_tenant_for_deletion(db, owner):
    """Serialize organization removal against connector and production writers."""
    from modules.orders.square_store import lock_owner
    lock_owner(db, owner)


def forget_tenant(db, owner):
    """Refuse retained production history, then remove local connector state.

    Caller must hold lock_tenant_for_deletion in this same transaction. This
    performs no commit and no external requests.
    """
    from modules.orders.square_store import forget_tenant as forget
    forget(db, owner)


def retain_component_model(db,owner,model_id):
    from modules.orders.finishing import guard_model_delete
    guard_model_delete(db,owner,model_id)


def assert_job_history_deletable(db, job_id):
    """Keep the job and its history while its production acceptance is retained."""
    from sqlalchemy import text
    from fastapi import HTTPException
    db.execute(text("UPDATE jobs SET id=id WHERE id=:id"), {"id":job_id})
    if db.execute(text('SELECT 1 FROM production_acceptances a JOIN jobs j ON j.economic_uid=a.job_uid WHERE j.id=:id LIMIT 1'),{'id':job_id}).first():
        raise HTTPException(409, 'Job has a retained production inspection; retain its timeline with that business record')


def print_next_count(db, user):
    """Products that need a plate, from recorded stock only: database reads, no Square call.

    None when the caller has no production organization or the feature is not licensed.
    """
    from fastapi import HTTPException
    from license_manager import get_license
    if not get_license().has_feature('products'):
        return None
    from modules.orders.replenishment import print_next_count as count
    try:
        return count(db, user)
    except HTTPException:
        return None
