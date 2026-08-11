"""
ERP-facing tools (read-only).

These wrap MockERP methods with:
  - failure injection hooks (for testing timeout/rate-limit handling)
  - conversion of exceptions into ToolResult error envelopes
  - input validation before the ERP is ever touched

None of these mutate state, so idempotency isn't a concern here - that
only matters for the side-effecting tools in case_tools.py.
"""

from __future__ import annotations

from typing import Optional

from mock_erp.erp import MockERP, NotFoundError
from tools.envelope import ToolResult, ok, err
from tools.failures import FailureInjector


def _check_injected_failure(injector: FailureInjector, tool_name: str) -> Optional[ToolResult]:
    failure = injector.should_fail(tool_name)
    if failure == "timeout":
        return err("timeout", f"{tool_name}: request to ERP timed out after 30s", retryable=True)
    if failure == "rate_limited":
        return err("rate_limited", f"{tool_name}: ERP API rate limit exceeded", retryable=True)
    if failure == "internal_error":
        return err("internal_error", f"{tool_name}: ERP returned malformed response", retryable=False)
    return None


def get_purchase_order(injector: FailureInjector, erp: MockERP, po_number: str) -> ToolResult:
    """Look up a single PO by number. Returns not_found (not an exception)
    if it doesn't exist - this is an expected, common outcome, not a bug."""
    if not po_number or not isinstance(po_number, str):
        return err("invalid_input", "po_number must be a non-empty string")

    injected = _check_injected_failure(injector, "get_purchase_order")
    if injected:
        return injected

    try:
        po = erp.get_purchase_order(po_number)
    except NotFoundError:
        return err("not_found", f"No purchase order found with number '{po_number}'")

    return ok({
        "po_number": po.po_number,
        "vendor_id": po.vendor_id,
        "description": po.description,
        "unit_price": po.unit_price,
        "quantity": po.quantity,
        "total_amount": po.total_amount,
        "status": po.status,
        "goods_received": po.goods_received,
    })


def search_purchase_orders(
    injector: FailureInjector,
    erp: MockERP,
    vendor_name: Optional[str] = None,
    amount_min: Optional[float] = None,
    amount_max: Optional[float] = None,
    status: Optional[str] = None,
) -> ToolResult:
    """Search for candidate POs - used when an invoice has no PO number
    and the agent needs to find a likely match. An empty result list is
    a valid success outcome, not an error - the agent decides what to
    do with zero matches (usually: escalate)."""
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        return err("invalid_input", "amount_min cannot be greater than amount_max")

    injected = _check_injected_failure(injector, "search_purchase_orders")
    if injected:
        return injected

    results = erp.search_purchase_orders(
        vendor_name=vendor_name, amount_min=amount_min, amount_max=amount_max, status=status
    )
    return ok([
        {
            "po_number": po.po_number,
            "vendor_id": po.vendor_id,
            "total_amount": po.total_amount,
            "status": po.status,
        }
        for po in results
    ])


def get_invoice_history(
    injector: FailureInjector,
    erp: MockERP,
    invoice_number: str,
    vendor_name: str,
) -> ToolResult:
    """Checks whether this exact invoice number has already been processed
    for this vendor - the primary duplicate-detection signal."""
    if not invoice_number or not vendor_name:
        return err("invalid_input", "invoice_number and vendor_name are required")

    injected = _check_injected_failure(injector, "get_invoice_history")
    if injected:
        return injected

    vendor = erp.find_vendor_by_name(vendor_name)
    if vendor is None:
        return err("not_found", f"No vendor on file matching '{vendor_name}'")

    entry = erp.find_duplicate(invoice_number, vendor.vendor_id)
    if entry is None:
        return ok({"duplicate_found": False})

    return ok({
        "duplicate_found": True,
        "previous_amount": entry.amount,
        "previous_po_number": entry.po_number,
        "previously_processed_at": entry.processed_at,
    })
