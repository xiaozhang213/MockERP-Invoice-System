"""
ERP service endpoint tests.

IMPORTANT: these tests require `fastapi` and `httpx` to be installed
(`pip install -r requirements.txt` gets you fastapi; TestClient also
needs httpx, usually pulled in automatically by fastapi[standard] or
installable directly with `pip install httpx`).

This sandbox has no network access, so these were written but NOT
executed here - run them yourself before trusting this file:
    pip install -r requirements.txt httpx
    python3 tests/test_erp_service.py

If anything fails, it's most likely a version-sensitivity issue
(FastAPI/Pydantic API surface does shift between versions) rather than
a logic error - the endpoints are thin wrappers around the
already-tested MockERP class in mock_erp/erp.py.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def run_tests():
    # Point the service at a throwaway DB before importing it, since
    # module-level DB_PATH is read at import time.
    tmp_dir = tempfile.mkdtemp()
    os.environ["THRESHOLD_ERP_DB"] = str(Path(tmp_dir) / "erp_test.db")
    os.environ["THRESHOLD_SEED_ON_STARTUP"] = "false"

    from fastapi.testclient import TestClient
    from mock_erp.service import app

    with TestClient(app) as client:
        print("== health ==")
        r = client.get("/health")
        _assert(r.status_code == 200 and r.json()["status"] == "ok", "health check failed")
        print("  PASS\n")

        print("== vendors ==")
        r = client.post("/vendors", json={"vendor_id": "V001", "name": "Acme Office Supplies", "bank_last4": "4471"})
        _assert(r.status_code == 201, f"expected 201, got {r.status_code}: {r.text}")

        r = client.get("/vendors/V001")
        _assert(r.status_code == 200 and r.json()["name"] == "Acme Office Supplies", "vendor lookup failed")

        r = client.get("/vendors/DOES_NOT_EXIST")
        _assert(r.status_code == 404, f"expected 404, got {r.status_code}")

        r = client.get("/vendors", params={"name": "Acme Office Supplies"})
        _assert(r.status_code == 200 and r.json()["vendor_id"] == "V001", "find-by-name failed")
        print("  PASS\n")

        print("== purchase orders ==")
        r = client.post("/purchase-orders", json={
            "po_number": "PO-1001", "vendor_id": "V001", "description": "Office chairs",
            "unit_price": 40.0, "quantity": 5, "status": "open", "goods_received": True,
        })
        _assert(r.status_code == 201, f"expected 201, got {r.status_code}: {r.text}")
        _assert(r.json()["total_amount"] == 200.0, "total_amount should be computed server-side")

        r = client.get("/purchase-orders/PO-1001")
        _assert(r.status_code == 200 and r.json()["po_number"] == "PO-1001", "PO lookup failed")

        r = client.get("/purchase-orders/PO-NOPE")
        _assert(r.status_code == 404, f"expected 404, got {r.status_code}")

        r = client.get("/purchase-orders", params={"vendor_name": "Acme Office Supplies"})
        _assert(r.status_code == 200 and len(r.json()) == 1, "search by vendor_name failed")

        r = client.get("/purchase-orders", params={"amount_min": 1000, "amount_max": 10})
        _assert(r.status_code == 422, f"expected 422 for invalid range, got {r.status_code}")
        print("  PASS\n")

        print("== invoice history / duplicates ==")
        r = client.post("/invoice-history", json={
            "invoice_number": "INV-1", "vendor_id": "V001", "amount": 200.0,
            "po_number": "PO-1001", "processed_at": "2026-08-01T00:00:00Z",
        })
        _assert(r.status_code == 201, f"expected 201, got {r.status_code}: {r.text}")

        r = client.get("/invoice-history/duplicate-check",
                        params={"invoice_number": "INV-1", "vendor_name": "Acme Office Supplies"})
        _assert(r.status_code == 200 and r.json()["duplicate_found"] is True, "expected duplicate_found=True")

        r = client.get("/invoice-history/duplicate-check",
                        params={"invoice_number": "INV-NEW", "vendor_name": "Acme Office Supplies"})
        _assert(r.status_code == 200 and r.json()["duplicate_found"] is False, "expected duplicate_found=False")
        print("  PASS\n")

    print("All ERP service endpoint tests passed.")


if __name__ == "__main__":
    run_tests()
