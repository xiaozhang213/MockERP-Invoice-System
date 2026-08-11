"""
Phase 1 smoke test.

Not a full pytest suite yet (that comes with Phase 2 tool tests) - this
is a runnable script that proves the foundations work end to end:
  1. Case store initializes and supports create/update/log/idempotency
  2. Mock ERP seeds and supports lookups + search
  3. Invoice generator produces a labeled dataset covering every
     exception type, matched against the seeded ERP

Run with: python3 tests/test_phase1.py
"""

import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from db.case_store import CaseStore, IdempotencyError
from mock_erp.erp import MockERP, seed_erp
from data_gen.generate_invoices import generate_dataset


def test_case_store():
    print("== CaseStore ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")

        case = store.create_case(invoice_id="INV-000123", vendor_name="Acme Office Supplies",
                                  po_number="PO-20260001", invoice_amount=1200.00)
        assert case.status == "new"
        print(f"  created case {case.id} status={case.status}")

        store.log_event(case.id, "tool_call", {"tool": "get_purchase_order", "args": {"po_number": "PO-20260001"}})
        store.log_event(case.id, "tool_result", {"result": "found", "total_amount": 1200.00})

        updated = store.update_case(case.id, status="classifying", exception_type="none", confidence=0.97)
        assert updated.status == "classifying"
        assert updated.confidence == 0.97
        print(f"  updated case status={updated.status} confidence={updated.confidence}")

        events = store.get_events(case.id)
        # status_change(->new) + tool_call + tool_result + status_change(new->classifying)
        assert len(events) == 4
        print(f"  {len(events)} events logged for case (full audit trail)")

        # idempotency: first claim succeeds, second raises
        store.claim_idempotency_key("resolve-" + case.id, case.id, "resolve_case")
        try:
            store.claim_idempotency_key("resolve-" + case.id, case.id, "resolve_case")
            raise AssertionError("expected IdempotencyError on second claim")
        except IdempotencyError:
            print("  idempotency correctly blocked duplicate action")

        print("  status_counts:", store.status_counts())
    print("  PASS\n")


def test_mock_erp():
    print("== MockERP ==")
    with tempfile.TemporaryDirectory() as tmp:
        erp = MockERP(Path(tmp) / "erp.db")
        seed_erp(erp, num_purchase_orders=40)

        open_pos = erp.search_purchase_orders(status="open")
        assert len(open_pos) > 0
        print(f"  seeded ERP: {len(open_pos)} open POs")

        po = open_pos[0]
        fetched = erp.get_purchase_order(po.po_number)
        assert fetched.po_number == po.po_number
        print(f"  fetched PO {po.po_number}: vendor={po.vendor_id} total=${po.total_amount:,.2f}")

        vendor = erp.get_vendor(po.vendor_id)
        print(f"  vendor: {vendor.name}")

        results = erp.search_purchase_orders(vendor_name=vendor.name)
        assert any(p.po_number == po.po_number for p in results)
        print(f"  search by vendor name returned {len(results)} PO(s)")

        try:
            erp.get_purchase_order("PO-DOES-NOT-EXIST")
            raise AssertionError("expected NotFoundError")
        except Exception as e:
            print(f"  not-found handled correctly: {type(e).__name__}")
    print("  PASS\n")


def test_invoice_generation():
    print("== Invoice Generator ==")
    with tempfile.TemporaryDirectory() as tmp:
        erp = MockERP(Path(tmp) / "erp.db")
        seed_erp(erp, num_purchase_orders=40)

        dataset = generate_dataset(erp, num_clean=30, num_per_exception=10)
        print(f"  generated {len(dataset)} synthetic invoices")

        counts = Counter(inv.ground_truth_type for inv in dataset)
        for exc_type, n in sorted(counts.items()):
            print(f"    {exc_type:20s} {n}")

        assert counts["none"] == 30
        assert counts["price_mismatch"] == 10
        assert counts["qty_mismatch"] == 10
        assert counts["missing_po"] == 10
        assert counts["vendor_mismatch"] == 10
        assert counts["malformed_data"] == 10
        assert counts["duplicate"] >= 1  # depends on prior clean invoices available

        sample = next(i for i in dataset if i.ground_truth_type == "price_mismatch")
        print(f"\n  sample price_mismatch invoice:\n{'-'*50}")
        print(sample.raw_text)
        print(f"  ground_truth: type={sample.ground_truth_type} action={sample.ground_truth_action}")
        print(f"  notes: {sample.notes}")
    print("\n  PASS\n")


if __name__ == "__main__":
    test_case_store()
    test_mock_erp()
    test_invoice_generation()
    print("All Phase 1 smoke tests passed.")
