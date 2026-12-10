"""Order production still owed and replacement print jobs."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import check_org_access, require_action, require_org_write, require_role
from modules.orders.models import Order
from modules.orders.owed import closed_order_reason, plate_sizes, queue_plan
from modules.orders.schemas import QueueOwedRequest
from .orders_crud import _create_order_job, _fulfillment, _locked_order

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.get("/{order_id}/owed")
def get_owed(order_id: int, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if not order or not check_org_access(current_user, order.org_id):
        raise HTTPException(404, "Order not found")
    result, _ = queue_plan(db, order, current_user)
    return result


class QueueOwedRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                if not any(error["loc"][0] == "body" for error in exc.errors()):
                    raise
                raise HTTPException(422, "Send the expected components and piece counts from the order's owed plan.") from None

        return handle


queue_owed_router = APIRouter(route_class=QueueOwedRoute)


@queue_owed_router.post("/{order_id}/queue-owed")
def queue_owed(order_id: int, body: QueueOwedRequest, current_user: dict = Depends(require_action("orders.create", scope="write")), db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    require_org_write(current_user, order.org_id, "order")
    order = _locked_order(db, order_id, current_user)
    reason = closed_order_reason(order.status)
    if reason:
        raise HTTPException(409, reason)
    result, planned = queue_plan(db, order, current_user)
    expected = {(c.order_item_id, c.model_id, c.owed) for c in body.expected}
    current = {(line["order_item_id"], component["model_id"], component["owed"])
               for line in result["items"] for component in line["components"] if component["owed"] > 0}
    if expected != current:
        raise HTTPException(409, "What is still owed has changed. Check the new numbers and try again.")
    if not result["can_queue"]:
        raise HTTPException(409, result["reason"])
    details = []
    components = []
    provider = _fulfillment()
    try:
        for item_id, model, owed, capacity in planned:
            job_ids = []
            for pieces in plate_sizes(owed, capacity):
                job = _create_order_job(db, provider, order, item_id, model, pieces, current_user)
                details.append({"model": model.name, "quantity_on_bed": pieces, "job_id": job.id})
                job_ids.append(job.id)
            components.append({"order_item_id": item_id, "model_id": model.id, "pieces": owed, "job_ids": job_ids})
        log_audit(db, "order.owed_queued", "order", order_id, {"components": components, "actor_id": current_user["id"]})
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"order_id": order_id, "jobs_created": len(details), "details": details}


router.include_router(queue_owed_router)
