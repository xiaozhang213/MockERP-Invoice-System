"""
Tool schemas in Anthropic API tool-use format.

These are what actually gets passed as the `tools` parameter in the
Phase 3 agent loop. Kept separate from the tool implementations
(erp_tools.py / case_tools.py) so the schema - what the model sees -
and the implementation - what the code does - can be reviewed and
changed independently.
"""

TOOL_SCHEMAS = [
    {
        "name": "get_purchase_order",
        "description": (
            "Look up a single purchase order by its PO number. Returns "
            "not_found if no such PO exists - this is a common, expected "
            "outcome (e.g. the invoice references a typo'd or missing PO "
            "number), not a system error."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "po_number": {"type": "string", "description": "The purchase order number, e.g. 'PO-20260001'."}
            },
            "required": ["po_number"],
        },
    },
    {
        "name": "search_purchase_orders",
        "description": (
            "Search for candidate purchase orders by vendor name and/or "
            "amount range. Use this when an invoice has no PO number, or "
            "the referenced PO number doesn't exist, to find a likely match "
            "before deciding whether to escalate."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "vendor_name": {"type": "string", "description": "Vendor name to filter by."},
                "amount_min": {"type": "number", "description": "Minimum PO total amount."},
                "amount_max": {"type": "number", "description": "Maximum PO total amount."},
                "status": {"type": "string", "enum": ["open", "closed", "cancelled"]},
            },
            "required": [],
        },
    },
    {
        "name": "get_invoice_history",
        "description": (
            "Check whether an invoice number has already been processed for "
            "a given vendor. Use this to detect duplicate invoice submissions "
            "before resolving or escalating."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "invoice_number": {"type": "string"},
                "vendor_name": {"type": "string"},
            },
            "required": ["invoice_number", "vendor_name"],
        },
    },
    {
        "name": "flag_for_human_review",
        "description": (
            "Escalate this case to a human reviewer. Use this whenever you "
            "cannot safely resolve the case yourself - low confidence, an "
            "exception type that's never auto-resolvable (vendor mismatch, "
            "duplicate, malformed data), or an amount above the auto-resolve "
            "ceiling. Always include your full reasoning in `reason` so the "
            "reviewer doesn't have to redo your work."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"},
                "reason": {"type": "string", "description": "Full explanation of why this needs human review."},
                "confidence": {"type": "number", "description": "Your confidence (0.0-1.0) in your own assessment."},
                "suggested_action": {"type": "string", "description": "What you'd recommend the reviewer do."},
            },
            "required": ["case_id", "reason", "confidence", "suggested_action"],
        },
    },
    {
        "name": "resolve_case",
        "description": (
            "Autonomously resolve this case as correct/approved. This tool "
            "is guardrail-gated: it will be rejected if the exception type "
            "is never auto-resolvable, the amount exceeds the auto-resolve "
            "ceiling, or your stated confidence is below the required "
            "minimum. If rejected, escalate the case instead - do not retry "
            "resolve_case with a higher confidence value just to get it to "
            "pass; the guardrail reflects a real policy limit, not a "
            "formatting error."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"},
                "exception_type": {
                    "type": "string",
                    "enum": ["none", "price_mismatch", "qty_mismatch", "missing_po",
                             "duplicate", "vendor_mismatch", "unreceived_goods",
                             "malformed_data", "other"],
                },
                "dollar_amount": {"type": "number", "description": "The invoice amount in question."},
                "confidence": {"type": "number", "description": "Your confidence (0.0-1.0) in this resolution."},
                "resolution": {"type": "string", "description": "Short label for the resolution, e.g. 'approved_within_tolerance'."},
                "rationale": {"type": "string", "description": "Full explanation, logged to the audit trail."},
            },
            "required": ["case_id", "exception_type", "dollar_amount", "confidence", "resolution", "rationale"],
        },
    },
    {
        "name": "send_vendor_query",
        "description": (
            "Draft a clarification request to the vendor about this invoice. "
            "In this version, no email is actually sent (simulated) - the "
            "message is logged to the case's audit trail. Use this when you "
            "need more information before you can classify or resolve a case."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"},
                "message": {"type": "string"},
            },
            "required": ["case_id", "message"],
        },
    },
]
