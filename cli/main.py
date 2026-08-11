#!/usr/bin/env python3
"""
Threshold CLI - human review interface.

Usage:
    python3 -m cli.main queue
    python3 -m cli.main show <case_id>
    python3 -m cli.main resolve <case_id> --decision approve --notes "..."
    python3 -m cli.main summary

Deliberately a thin layer: all real logic lives in cli/review.py so it
stays unit-testable. This file only handles argument parsing and
printing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from db.case_store import CaseStore
from cli.review import get_review_queue, build_case_trace, resolve_case_by_human, queue_summary

DEFAULT_DB_PATH = Path(__file__).parent.parent / "threshold_cases.db"


def cmd_queue(store: CaseStore, args) -> None:
    cases = get_review_queue(store)
    if not cases:
        print("Review queue is empty.")
        return
    print(f"{'CASE ID':<20} {'INVOICE':<14} {'VENDOR':<28} {'AMOUNT':>10}  CREATED")
    for c in cases:
        amount = f"${c.invoice_amount:,.2f}" if c.invoice_amount is not None else "-"
        print(f"{c.id:<20} {c.invoice_id:<14} {(c.vendor_name or '-'):<28} {amount:>10}  {c.created_at}")
    print(f"\n{len(cases)} case(s) awaiting review.")


def cmd_show(store: CaseStore, args) -> None:
    try:
        case = store.get_case(args.case_id)
    except KeyError:
        print(f"No such case: {args.case_id}", file=sys.stderr)
        sys.exit(1)

    print(f"Case {case.id}")
    print(f"  Invoice:    {case.invoice_id}")
    print(f"  Vendor:     {case.vendor_name}")
    print(f"  PO number:  {case.po_number}")
    print(f"  Amount:     ${case.invoice_amount:,.2f}" if case.invoice_amount is not None else "  Amount:     -")
    print(f"  Status:     {case.status}")
    print(f"  Exception:  {case.exception_type}")
    print(f"  Confidence: {case.confidence}")
    print()
    print("Reasoning trace:")
    print("-" * 60)
    for line in build_case_trace(store, case.id):
        print(f"[{line.timestamp}] {line.summary}")
    print("-" * 60)


def cmd_resolve(store: CaseStore, args) -> None:
    result = resolve_case_by_human(store, args.case_id, args.decision, args.notes, reviewer=args.reviewer)
    if not result.success:
        print(f"Could not resolve case: {result.error.message}", file=sys.stderr)
        sys.exit(1)
    print(f"Case {args.case_id} resolved: {args.decision}")


def cmd_summary(store: CaseStore, args) -> None:
    counts = queue_summary(store)
    if not counts:
        print("No cases yet.")
        return
    print("Case status summary:")
    for status, n in sorted(counts.items()):
        print(f"  {status:<16} {n}")


def main():
    parser = argparse.ArgumentParser(prog="threshold", description="Threshold human review CLI")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Path to the case store database")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("queue", help="List cases awaiting human review")

    p_show = sub.add_parser("show", help="Show full detail and reasoning trace for a case")
    p_show.add_argument("case_id")

    p_resolve = sub.add_parser("resolve", help="Resolve an escalated case")
    p_resolve.add_argument("case_id")
    p_resolve.add_argument("--decision", required=True, choices=["approve", "reject", "override"])
    p_resolve.add_argument("--notes", required=True, help="Reviewer's reasoning - required, goes in the audit trail")
    p_resolve.add_argument("--reviewer", default="operator", help="Reviewer identifier")

    sub.add_parser("summary", help="Show case counts by status")

    args = parser.parse_args()
    store = CaseStore(args.db)

    dispatch = {
        "queue": cmd_queue, "show": cmd_show, "resolve": cmd_resolve, "summary": cmd_summary,
    }
    dispatch[args.command](store, args)


if __name__ == "__main__":
    main()
