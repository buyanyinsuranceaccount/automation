"""Insurer automation adapters (Fidelity United / Sukoon).

Phase 4A: shared interface, field mapping, and dry-run validation.
Phase 4B prep: Playwright browser foundation for Fidelity (no live submit).
Do not invent selectors or fabricate quotation results.
"""

from app.automation.registry import get_adapter, list_insurers
from app.automation.schemas import InsurerId

__all__ = ["InsurerId", "get_adapter", "list_insurers"]
