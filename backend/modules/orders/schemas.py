"""
modules/orders/schemas.py — Pydantic schemas for the orders domain.
"""

from datetime import datetime
from typing import Annotated, Optional, List, Any
from pydantic import BaseModel, BeforeValidator, Field, ConfigDict, StrictInt, field_validator, model_serializer

from core.base import OrderStatus
from core.schemas import read_null_as_default, reject_explicit_null


# ============== Product Schemas ==============

class ProductComponentBase(BaseModel):
    model_id: int
    quantity_needed: int = 1
    notes: Optional[str] = None


class ProductComponentCreate(ProductComponentBase):
    pass


class ProductComponentResponse(ProductComponentBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    # Include model name for display
    model_name: Optional[str] = None


class ProductConsumableCreate(BaseModel):
    consumable_id: int
    quantity_per_product: float = 1.0
    notes: Optional[str] = None


class ProductConsumableResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    consumable_id: int
    quantity_per_product: float = 1.0
    notes: Optional[str] = None
    consumable_name: Optional[str] = None


class ProductBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    sku: Optional[str] = None
    price: Optional[float] = None
    description: Optional[str] = None


class ProductCreate(ProductBase):
    components: Optional[List[ProductComponentCreate]] = None


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    sku: Optional[str] = None
    price: Optional[float] = None
    description: Optional[str] = None


class ProductResponse(ProductBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime
    components: List[ProductComponentResponse] = []
    consumables: List[ProductConsumableResponse] = []

    # Calculated fields (populated by API)
    estimated_cogs: Optional[float] = None
    component_count: Optional[int] = None


class ProductSummary(BaseModel):
    """Lighter product response for dropdowns."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    sku: Optional[str] = None
    price: Optional[float] = None


# ============== Order Schemas ==============

class OrderItemBase(BaseModel):
    product_id: int
    quantity: int = 1
    unit_price: Optional[float] = None


class OrderItemCreate(OrderItemBase):
    pass


class OrderItemUpdate(BaseModel):
    _require_quantity = field_validator('quantity')(reject_explicit_null)
    quantity: Optional[int] = None
    unit_price: Optional[float] = None


class ExpectedOwedComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_item_id: StrictInt = Field(gt=0)
    model_id: StrictInt = Field(gt=0)
    owed: StrictInt = Field(gt=0)


class QueueOwedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected: list[ExpectedOwedComponent]

    @field_validator("expected")
    @classmethod
    def unique_components(cls, components):
        if len({(c.order_item_id, c.model_id) for c in components}) != len(components):
            raise ValueError("Each owed component must appear once.")
        return components


class OrderProductionConfirmation(BaseModel):
    quantity: StrictInt = Field(ge=0)


class OrderLineSerialGroup(BaseModel):
    job_id: int
    attempt: int
    serials: List[str]


class OrderItemResponse(OrderItemBase):
    serials: Optional[List[str]] = None
    packed_count: Optional[int] = None
    pieces_needed: Optional[int] = None
    packed_serials: Optional[List[str]] = None
    serial_groups: Optional[List[OrderLineSerialGroup]] = None
    _legacy_quantity = field_validator('quantity', mode='before')(read_null_as_default)
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    fulfilled_quantity: int = 0
    production_mode: Optional[str] = None
    can_confirm_production: bool = False
    created_at: datetime

    @model_serializer(mode="wrap")
    def omit_unassigned_serials(self, serialize):
        data = serialize(self)
        if self.packed_count is None:
            data.pop("packed_count", None)
            data.pop("pieces_needed", None)
            data.pop("packed_serials", None)
        if self.serials is None:
            data.pop("serials", None)
        if self.serial_groups is None:
            data.pop("serial_groups", None)
        return data

    # Include product name for display
    product_name: Optional[str] = None
    product_sku: Optional[str] = None

    # Calculated
    subtotal: Optional[float] = None
    is_fulfilled: Optional[bool] = None


class OrderBase(BaseModel):
    order_number: Optional[str] = None
    platform: Optional[str] = None
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    order_date: Optional[datetime] = None
    notes: Optional[str] = None

    # Financials
    revenue: Optional[float] = None
    platform_fees: Optional[float] = None
    payment_fees: Optional[float] = None
    shipping_charged: Optional[float] = None
    shipping_cost: Optional[float] = None
    labor_minutes: Optional[int] = 0


class OrderCreate(OrderBase):
    items: Optional[List[OrderItemCreate]] = None


class OrderUpdate(BaseModel):
    _require_status = field_validator('status')(reject_explicit_null)
    order_number: Optional[str] = None
    platform: Optional[str] = None
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    status: Optional[OrderStatus] = None
    order_date: Optional[datetime] = None
    shipped_date: Optional[datetime] = None
    tracking_number: Optional[str] = None
    notes: Optional[str] = None

    # Financials
    revenue: Optional[float] = None
    platform_fees: Optional[float] = None
    payment_fees: Optional[float] = None
    shipping_charged: Optional[float] = None
    shipping_cost: Optional[float] = None
    labor_minutes: Optional[int] = None


StoredOrderStatus = Annotated[OrderStatus, BeforeValidator(lambda value: OrderStatus.PENDING if value is None else value)]


class OrderResponse(OrderBase):
    packing_org_id: Optional[int] = None

    @model_serializer(mode="wrap")
    def omit_packing_scope(self, serialize):
        data = serialize(self)
        if self.packing_org_id is None:
            data.pop("packing_org_id", None)
        return data

    has_show_fulfillment: bool = False
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: StoredOrderStatus
    shipped_date: Optional[datetime] = None
    tracking_number: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    items: List[OrderItemResponse] = []

    # Calculated P&L fields (populated by API)
    total_items: Optional[int] = None
    fulfilled_items: Optional[int] = None
    estimated_cost: Optional[float] = None
    actual_cost: Optional[float] = None
    profit: Optional[float] = None
    margin_percent: Optional[float] = None
    # BOM estimates (filament + consumables per component), never measured actuals.
    estimated_cogs: Optional[float] = None
    estimated_profit: Optional[float] = None
    estimated_margin_percent: Optional[float] = None
    jobs_total: Optional[int] = None
    jobs_complete: Optional[int] = None


class OrderSummary(BaseModel):
    has_show_fulfillment: bool = False
    """Lighter order response for lists."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_number: Optional[str] = None
    platform: Optional[str] = None
    customer_name: Optional[str] = None
    status: StoredOrderStatus
    revenue: Optional[float] = None
    order_date: Optional[datetime] = None
    # Orders entered in the app carry no order_date; the list falls back to this.
    created_at: Optional[datetime] = None
    item_count: int = 0
    total_items: Optional[int] = None
    fulfilled_items: Optional[int] = None
    fulfilled: bool = False
    estimated_cogs: Optional[float] = None
    estimated_profit: Optional[float] = None
    estimated_margin_percent: Optional[float] = None


class OrderShipRequest(BaseModel):
    """Request to mark order as shipped."""
    tracking_number: Optional[str] = None
    shipped_date: Optional[datetime] = None  # Defaults to now


# ============== Consumable Schemas ==============

class ConsumableCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    sku: Optional[str] = None
    unit: str = "piece"
    cost_per_unit: float = 0
    current_stock: float = 0
    min_stock: float = 0
    vendor: Optional[str] = None
    notes: Optional[str] = None
    status: str = "active"


class ConsumableUpdate(BaseModel):
    _require_value = field_validator('name', 'unit', 'current_stock', 'min_stock', 'status')(reject_explicit_null)
    name: Optional[str] = None
    sku: Optional[str] = None
    unit: Optional[str] = None
    cost_per_unit: Optional[float] = None
    current_stock: Optional[float] = None
    min_stock: Optional[float] = None
    vendor: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None


class ConsumableResponse(BaseModel):
    _legacy_defaults = field_validator('unit', 'current_stock', 'min_stock', 'status', mode='before')(read_null_as_default)
    managed_material: bool = False
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    sku: Optional[str] = None
    unit: str = "piece"
    cost_per_unit: Optional[float] = None
    current_stock: float = 0
    min_stock: float = 0
    vendor: Optional[str] = None
    notes: Optional[str] = None
    status: str = "active"
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    is_low_stock: Optional[bool] = None


class ConsumableAdjust(BaseModel):
    type: str = Field(..., pattern="^(restock|deduct)$")
    quantity: float = Field(..., gt=0)
    notes: Optional[str] = None
