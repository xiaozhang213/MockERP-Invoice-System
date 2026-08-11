"""
Threshold ERP service.

A real FastAPI/HTTP wrapper around mock_erp/erp.py's MockERP class.
Every endpoint here maps 1:1 onto an existing MockERP method - no
business logic lives in this file, it's purely the HTTP boundary.
This matters for two reasons:

  1. mock_erp/erp.py is already unit-tested (tests/test_phase1.py) -
     this file doesn't need its own logic tests, only endpoint/wiring
     tests (see tests/test_erp_service.py).
  2. Down the line, tools/erp_tools.py can be swapped from calling
     MockERP in-process to calling this service over HTTP with the
     same method signatures - the "tool calls an external system"
     boundary this project's design docs describe becomes literally
     true instead of simulated.

Run locally:
    pip install -r requirements.txt
    fastapi run main.py
    # or, for auto-reload during development:
    fastapi dev main.py

Configuration (environment variables):
    THRESHOLD_ERP_DB          Path to the SQLite file (default: ./erp.db)
    THRESHOLD_SEED_ON_STARTUP Seed demo data if the DB is empty (default: true)
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from mock_erp.erp import (
    MockERP,
    NotFoundError,
    PurchaseOrder,
    InvoiceHistoryEntry,
    seed_erp,
)

DB_PATH = os.environ.get("THRESHOLD_ERP_DB", "erp.db")
SEED_ON_STARTUP = os.environ.get("THRESHOLD_SEED_ON_STARTUP", "true").lower() == "true"

erp: MockERP  # set in lifespan


@asynccontextmanager
async def lifespan(app: FastAPI):
    global erp
    erp = MockERP(DB_PATH)
    if SEED_ON_STARTUP:
        with erp._connect() as conn:
            vendor_count = conn.execute("SELECT COUNT(*) AS n FROM vendors").fetchone()["n"]
        if vendor_count == 0:
            seed_erp(erp)
    yield


app = FastAPI(
    title="Threshold ERP",
    description="Mock ERP service: vendors, purchase orders, invoice history.",
    version="1.0.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------

class VendorIn(BaseModel):
    vendor_id: str
    name: str
    bank_last4: str = Field(..., min_length=4, max_length=4)


class VendorOut(BaseModel):
    vendor_id: str
    name: str
    bank_last4: str


class PurchaseOrderIn(BaseModel):
    po_number: str
    vendor_id: str
    description: str = ""
    unit_price: float
    quantity: int
    status: str = "open"
    goods_received: bool = False


class PurchaseOrderOut(BaseModel):
    po_number: str
    vendor_id: str
    description: str
    unit_price: float
    quantity: int
    total_amount: float
    status: str
    goods_received: bool


class InvoiceHistoryIn(BaseModel):
    invoice_number: str
    vendor_id: str
    amount: float
    po_number: Optional[str] = None
    processed_at: str


class DuplicateCheckOut(BaseModel):
    duplicate_found: bool
    previous_amount: Optional[float] = None
    previous_po_number: Optional[str] = None
    previously_processed_at: Optional[str] = None


# ---------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------

@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ---------------------------------------------------------------------
# Vendors
# ---------------------------------------------------------------------

@app.post("/vendors", response_model=VendorOut, status_code=201)
def create_vendor(vendor: VendorIn) -> VendorOut:
    erp.add_vendor(vendor.vendor_id, vendor.name, vendor.bank_last4)
    return VendorOut(**vendor.model_dump())


@app.get("/vendors/{vendor_id}", response_model=VendorOut)
def get_vendor(vendor_id: str) -> VendorOut:
    try:
        v = erp.get_vendor(vendor_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return VendorOut(vendor_id=v.vendor_id, name=v.name, bank_last4=v.bank_last4)


@app.get("/vendors", response_model=Optional[VendorOut])
def find_vendor_by_name(name: str = Query(..., description="Exact vendor name, case-insensitive")):
    v = erp.find_vendor_by_name(name)
    if v is None:
        raise HTTPException(status_code=404, detail=f"No vendor found matching '{name}'")
    return VendorOut(vendor_id=v.vendor_id, name=v.name, bank_last4=v.bank_last4)


# ---------------------------------------------------------------------
# Purchase orders
# ---------------------------------------------------------------------

@app.post("/purchase-orders", response_model=PurchaseOrderOut, status_code=201)
def create_purchase_order(po_in: PurchaseOrderIn) -> PurchaseOrderOut:
    po = PurchaseOrder(
        po_number=po_in.po_number,
        vendor_id=po_in.vendor_id,
        description=po_in.description,
        unit_price=po_in.unit_price,
        quantity=po_in.quantity,
        total_amount=round(po_in.unit_price * po_in.quantity, 2),
        status=po_in.status,
        goods_received=po_in.goods_received,
    )
    erp.add_purchase_order(po)
    return PurchaseOrderOut(**po.__dict__)


@app.get("/purchase-orders/{po_number}", response_model=PurchaseOrderOut)
def get_purchase_order(po_number: str) -> PurchaseOrderOut:
    """Mirrors tools/erp_tools.py:get_purchase_order - a 404 here is an
    expected, common outcome (invoice references a missing/typo'd PO),
    not a system error."""
    try:
        po = erp.get_purchase_order(po_number)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return PurchaseOrderOut(**po.__dict__)


@app.get("/purchase-orders", response_model=list[PurchaseOrderOut])
def search_purchase_orders(
    vendor_name: Optional[str] = None,
    amount_min: Optional[float] = None,
    amount_max: Optional[float] = None,
    status: Optional[str] = Query(None, pattern="^(open|closed|cancelled)$"),
) -> list[PurchaseOrderOut]:
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise HTTPException(status_code=422, detail="amount_min cannot be greater than amount_max")
    results = erp.search_purchase_orders(
        vendor_name=vendor_name, amount_min=amount_min, amount_max=amount_max, status=status
    )
    return [PurchaseOrderOut(**po.__dict__) for po in results]


# ---------------------------------------------------------------------
# Invoice history / duplicate detection
# ---------------------------------------------------------------------

@app.post("/invoice-history", status_code=201)
def record_invoice(entry_in: InvoiceHistoryIn) -> dict:
    erp.record_invoice(InvoiceHistoryEntry(**entry_in.model_dump()))
    return {"recorded": True}


@app.get("/invoice-history/duplicate-check", response_model=DuplicateCheckOut)
def check_duplicate(
    invoice_number: str,
    vendor_name: str,
) -> DuplicateCheckOut:
    """Mirrors tools/erp_tools.py:get_invoice_history."""
    vendor = erp.find_vendor_by_name(vendor_name)
    if vendor is None:
        raise HTTPException(status_code=404, detail=f"No vendor on file matching '{vendor_name}'")

    entry = erp.find_duplicate(invoice_number, vendor.vendor_id)
    if entry is None:
        return DuplicateCheckOut(duplicate_found=False)
    return DuplicateCheckOut(
        duplicate_found=True,
        previous_amount=entry.amount,
        previous_po_number=entry.po_number,
        previously_processed_at=entry.processed_at,
    )


# ---------------------------------------------------------------------
# Admin / dev convenience
# ---------------------------------------------------------------------

@app.post("/admin/reseed")
def reseed(num_purchase_orders: int = 40, seed: int = 42) -> dict:
    """Wipes and reseeds demo data. Not something you'd expose unauthenticated
    in a real deployment - included here for local dev/demo convenience only."""
    seed_erp(erp, num_purchase_orders=num_purchase_orders, seed=seed)
    return {"seeded": True, "num_purchase_orders": num_purchase_orders}
