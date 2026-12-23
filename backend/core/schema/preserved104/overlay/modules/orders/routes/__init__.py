"""Orders routes package — assembles all sub-routers."""

from fastapi import APIRouter, Depends

from license_manager import feature_gate
from .attempt_valuation import router as attempt_valuation_router
from .finance_settings import router as finance_settings_router
from .invoice_tax import router as invoice_tax_router
from .products import router as products_router
from .shopify import router as shopify_router
from .square import router as square_router
from .batches import router as batches_router
from .replenishment import router as replenishment_router
from .operations import router as operations_router
from .packing import router as packing_router
from .orders_crud import router as orders_crud_router
from .orders_owed import router as orders_owed_router
from .show_orders import router as show_orders_router
from .consumables import router as consumables_router
from .materials import router as materials_router

router = APIRouter()
router.include_router(attempt_valuation_router)
# Pro production features. Existing records stay readable/deletable on every
# tier (downgrade policy, see license_manager.feature_gate).
router.include_router(operations_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
router.include_router(batches_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
# The print-next list is computed advice, not a stored record: every method needs the entitlement.
router.include_router(replenishment_router, dependencies=[Depends(feature_gate("products"))])
router.include_router(square_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
router.include_router(products_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
router.include_router(finance_settings_router)
router.include_router(invoice_tax_router)
router.include_router(shopify_router, dependencies=[Depends(feature_gate("orders", keep_existing_records=True))])
router.include_router(show_orders_router, dependencies=[Depends(feature_gate("orders", keep_existing_records=True))])
router.include_router(packing_router, dependencies=[Depends(feature_gate("orders", keep_existing_records=True))])
router.include_router(orders_crud_router, dependencies=[Depends(feature_gate("orders", keep_existing_records=True))])
router.include_router(orders_owed_router, dependencies=[Depends(feature_gate("orders", keep_existing_records=True))])
router.include_router(materials_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
router.include_router(consumables_router, dependencies=[Depends(feature_gate("products", keep_existing_records=True))])
