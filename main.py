"""
Entry point for `fastapi run` / `fastapi dev` (and most deploy platforms
that look for a default `main.py` with an `app` object at module level).

This is the file that fixes:
    "Could not find a default file to run, please provide an explicit path"

All real logic lives in mock_erp/service.py - this file just re-exports
`app` so the FastAPI CLI can find it with zero configuration.
"""

from mock_erp.service import app  # noqa: F401
