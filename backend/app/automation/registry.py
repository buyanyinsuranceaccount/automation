"""Insurer adapter lookup (explicit registry — not a plugin loader)."""

from __future__ import annotations

from fastapi import HTTPException, status

from app.automation.base import InsurerAdapter
from app.automation.fidelity_united import FidelityUnitedAdapter
from app.automation.schemas import InsurerId
from app.automation.sukoon import SukoonAdapter

_ADAPTERS: dict[InsurerId, InsurerAdapter] = {
    InsurerId.fidelity_united: FidelityUnitedAdapter(),
    InsurerId.sukoon: SukoonAdapter(),
}


def get_adapter(insurer: InsurerId | str) -> InsurerAdapter:
    if isinstance(insurer, str):
        try:
            insurer = InsurerId(insurer)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported insurer: {insurer}",
            ) from exc
    adapter = _ADAPTERS.get(insurer)
    if adapter is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported insurer: {insurer}",
        )
    return adapter


def list_insurers() -> list[InsurerId]:
    return list(_ADAPTERS.keys())
