"""Order lookup and printable tags for pack by scan."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import get_org_scope, require_action, require_role, should_filter_org
from license_manager import feature_gate
from modules.orders.models import Order

router = APIRouter(prefix="/orders", tags=["Orders"])


def _packing_order(db, user, match):
    query = db.query(Order.id, Order.order_number).filter(match)
    org = get_org_scope(user)
    if should_filter_org(user, org):
        query = query.filter((Order.org_id == org) | Order.org_id.is_(None))
    matches = query.limit(2).all()
    if not matches:
        raise HTTPException(404, "Order not found.")
    if len(matches) > 1:
        raise HTTPException(409, "More than one order has that number. Scan the order tag.")
    return matches[0]


@router.get("/packing-reference", dependencies=[Depends(feature_gate("traceability")),
                                                Depends(require_action("jobs.traceability", scope="read"))])
def packing_reference(response: Response, order_id: int | None = Query(None, gt=0, lt=2**63),
                      order_number: str | None = Query(None, min_length=1, max_length=100),
                      current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    if (order_id is None) == (order_number is None):
        raise HTTPException(422, "Scan one order tag or enter an order number.")
    order = _packing_order(db, current_user, Order.id == order_id if order_id is not None else Order.order_number == order_number)
    response.headers["Cache-Control"] = "private, no-store"
    return {"id": order.id, "order_number": order.order_number or str(order.id)}


@router.get("/{order_id}/tag", dependencies=[Depends(feature_gate("traceability"))])
def order_tag(order_id: int, format: Literal["png", "pdf"] = "png",
              current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    from modules.inventory.services import render_order_tag
    order = _packing_order(db, current_user, Order.id == order_id)
    raw = render_order_tag(order.id, order.order_number, format)
    return Response(raw, media_type="image/png" if format == "png" else "application/pdf",
                    headers={"Cache-Control": "private, no-store", "Content-Disposition": f'inline; filename="order-tag.{format}"'})
