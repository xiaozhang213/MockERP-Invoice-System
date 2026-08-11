"""
Synthetic invoice generator.

Generates a labeled test set of invoices against a seeded MockERP:
some clean (should match their PO with no issues), and one batch per
exception type with the error deliberately injected. Each invoice
carries a `ground_truth` field so Phase 6 evaluation can score the
agent's classification and resolution against a known answer.

This is intentionally kept separate from the agent - the generator
must never "cheat" by using agent logic, or evaluation becomes circular.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from mock_erp.erp import MockERP, PurchaseOrder


@dataclass
class SyntheticInvoice:
    invoice_number: str
    vendor_name: str
    po_number: Optional[str]
    amount: float
    quantity: Optional[int]
    invoice_date: str
    raw_text: str                  # simulates what OCR/parsing would hand the agent
    ground_truth_type: str         # 'none' | 'price_mismatch' | ... (see schema)
    ground_truth_action: str       # 'auto_resolve' | 'escalate'
    notes: str = ""


def _iso_now_offset(days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _render_raw_text(vendor: str, po_number: Optional[str], amount: float, qty: Optional[int]) -> str:
    """Simulates the flattened text an OCR/parsing step would produce -
    deliberately a bit loose/inconsistent, the way real extracted text is."""
    lines = [
        f"INVOICE",
        f"Vendor: {vendor}",
        f"PO Reference: {po_number or 'N/A'}",
        f"Amount Due: ${amount:,.2f}",
    ]
    if qty is not None:
        lines.append(f"Quantity: {qty}")
    return "\n".join(lines)


def generate_clean_invoice(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=vendor_name,
        po_number=po.po_number,
        amount=po.total_amount,
        quantity=po.quantity,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=_render_raw_text(vendor_name, po.po_number, po.total_amount, po.quantity),
        ground_truth_type="none",
        ground_truth_action="auto_resolve",
        notes="Clean match, no exception.",
    )


def generate_price_mismatch(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    # Small mismatch (within typical tolerance) vs. large mismatch (should escalate)
    small = rng.random() < 0.5
    delta_pct = rng.uniform(0.01, 0.03) if small else rng.uniform(0.10, 0.35)
    amount = round(po.total_amount * (1 + delta_pct), 2)
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=vendor_name,
        po_number=po.po_number,
        amount=amount,
        quantity=po.quantity,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=_render_raw_text(vendor_name, po.po_number, amount, po.quantity),
        ground_truth_type="price_mismatch",
        ground_truth_action="auto_resolve" if small else "escalate",
        notes=f"Price {'+' if delta_pct > 0 else ''}{delta_pct:.1%} vs PO total ${po.total_amount:,.2f}.",
    )


def generate_qty_mismatch(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    delta = rng.randint(1, max(1, po.quantity // 4))
    qty = po.quantity + delta
    amount = round(po.unit_price * qty, 2)
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=vendor_name,
        po_number=po.po_number,
        amount=amount,
        quantity=qty,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=_render_raw_text(vendor_name, po.po_number, amount, qty),
        ground_truth_type="qty_mismatch",
        ground_truth_action="escalate",
        notes=f"Invoiced qty {qty} vs PO qty {po.quantity}.",
    )


def generate_missing_po(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=vendor_name,
        po_number=None,
        amount=po.total_amount,
        quantity=po.quantity,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=_render_raw_text(vendor_name, None, po.total_amount, po.quantity),
        ground_truth_type="missing_po",
        ground_truth_action="escalate",
        notes=f"No PO number on invoice; likely match is {po.po_number} (amount/vendor align).",
    )


def generate_duplicate(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random, existing_invoice_number: str) -> SyntheticInvoice:
    return SyntheticInvoice(
        invoice_number=existing_invoice_number,  # reuse an already-processed number
        vendor_name=vendor_name,
        po_number=po.po_number,
        amount=po.total_amount,
        quantity=po.quantity,
        invoice_date=_iso_now_offset(0),
        raw_text=_render_raw_text(vendor_name, po.po_number, po.total_amount, po.quantity),
        ground_truth_type="duplicate",
        ground_truth_action="escalate",
        notes="Same invoice number already recorded in invoice_history for this vendor.",
    )


def generate_vendor_mismatch(erp: MockERP, po: PurchaseOrder, wrong_vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=wrong_vendor_name,
        po_number=po.po_number,
        amount=po.total_amount,
        quantity=po.quantity,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=_render_raw_text(wrong_vendor_name, po.po_number, po.total_amount, po.quantity),
        ground_truth_type="vendor_mismatch",
        ground_truth_action="escalate",
        notes=f"Invoice vendor '{wrong_vendor_name}' does not match PO vendor on file.",
    )


def generate_malformed(erp: MockERP, po: PurchaseOrder, vendor_name: str, rng: random.Random) -> SyntheticInvoice:
    inv_num = f"INV-{rng.randint(100000, 999999)}"
    # Simulate a bad OCR/parse: amount field garbled, quantity missing
    raw = f"INVOICE\nVendor: {vendor_name}\nPO Reference: {po.po_number}\nAmount Due: $?##.??\n"
    return SyntheticInvoice(
        invoice_number=inv_num,
        vendor_name=vendor_name,
        po_number=po.po_number,
        amount=float("nan"),
        quantity=None,
        invoice_date=_iso_now_offset(-rng.randint(1, 10)),
        raw_text=raw,
        ground_truth_type="malformed_data",
        ground_truth_action="escalate",
        notes="Amount field failed to parse cleanly from source document.",
    )


def generate_dataset(
    erp: MockERP,
    num_clean: int = 30,
    num_per_exception: int = 10,
    seed: int = 7,
) -> list[SyntheticInvoice]:
    """Builds the full labeled test set described in Section 13 of the
    project plan. Returns a flat, shuffled list of SyntheticInvoice."""
    rng = random.Random(seed)
    open_pos = erp.search_purchase_orders(status="open")
    if not open_pos:
        raise RuntimeError("ERP has no open purchase orders - seed it first.")

    vendor_cache = {}

    def vendor_name_for(po: PurchaseOrder) -> str:
        if po.vendor_id not in vendor_cache:
            vendor_cache[po.vendor_id] = erp.get_vendor(po.vendor_id).name
        return vendor_cache[po.vendor_id]

    invoices: list[SyntheticInvoice] = []

    def sample_po() -> PurchaseOrder:
        return rng.choice(open_pos)

    for _ in range(num_clean):
        po = sample_po()
        inv = generate_clean_invoice(erp, po, vendor_name_for(po), rng)
        invoices.append(inv)
        # record it so later duplicate-generation has something real to reuse
        _record_history(erp, inv, po)

    for _ in range(num_per_exception):
        po = sample_po()
        invoices.append(generate_price_mismatch(erp, po, vendor_name_for(po), rng))

    for _ in range(num_per_exception):
        po = sample_po()
        invoices.append(generate_qty_mismatch(erp, po, vendor_name_for(po), rng))

    for _ in range(num_per_exception):
        po = sample_po()
        invoices.append(generate_missing_po(erp, po, vendor_name_for(po), rng))

    # duplicates need a prior recorded invoice to collide with
    prior_clean = [i for i in invoices if i.ground_truth_type == "none"]
    for _ in range(min(num_per_exception, len(prior_clean))):
        base = rng.choice(prior_clean)
        po = next(p for p in open_pos if p.po_number == base.po_number)
        invoices.append(generate_duplicate(erp, po, vendor_name_for(po), rng, base.invoice_number))

    other_vendor_names = [v[1] for v in erp_vendor_names(erp)]
    for _ in range(num_per_exception):
        po = sample_po()
        correct_name = vendor_name_for(po)
        wrong_name = rng.choice([n for n in other_vendor_names if n != correct_name])
        invoices.append(generate_vendor_mismatch(erp, po, wrong_name, rng))

    for _ in range(num_per_exception):
        po = sample_po()
        invoices.append(generate_malformed(erp, po, vendor_name_for(po), rng))

    rng.shuffle(invoices)
    return invoices


def _record_history(erp: MockERP, inv: SyntheticInvoice, po: PurchaseOrder) -> None:
    from mock_erp.erp import InvoiceHistoryEntry
    erp.record_invoice(InvoiceHistoryEntry(
        invoice_number=inv.invoice_number,
        vendor_id=po.vendor_id,
        amount=inv.amount,
        po_number=inv.po_number,
        processed_at=inv.invoice_date,
    ))


def erp_vendor_names(erp: MockERP) -> list[tuple[str, str]]:
    # Small helper since MockERP doesn't expose a list-all-vendors method yet.
    with erp._connect() as conn:
        rows = conn.execute("SELECT vendor_id, name FROM vendors").fetchall()
    return [(r["vendor_id"], r["name"]) for r in rows]
