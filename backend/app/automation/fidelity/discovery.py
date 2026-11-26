"""
Field discovery against a page using accessible names — no invented CSS selectors.

Maps each FieldMappingDefinition.portal_field_intent to visible label/role matches.
Unmatched fields stay unmatched; callers must not fabricate locators.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Sequence

from app.automation.schemas import FieldMappingDefinition, MappingVerification

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiscoveredFieldCandidate:
    mapping_id: str
    portal_field_intent: str
    matched_accessible_name: str | None
    match_kind: str  # label | role | unmatched
    verified: bool
    notes: str | None = None


def _intent_tokens(intent: str) -> list[str]:
    """Split intent into searchable phrases (keep multi-word intents intact first)."""
    cleaned = " ".join(intent.split()).strip()
    if not cleaned:
        return []
    tokens = [cleaned]
    # Also try significant fragments (length >= 4) for fuzzy label matching
    for part in re.split(r"[/|()→\-–,]+", cleaned):
        part = part.strip()
        if len(part) >= 4 and part not in tokens:
            tokens.append(part)
    return tokens


class FieldDiscoveryEngine:
    """Discover portal controls for mapped fields without inventing selectors."""

    async def discover_mapping(
        self,
        page: Any,
        definition: FieldMappingDefinition,
        *,
        extra_name_candidates: Sequence[str] = (),
    ) -> DiscoveredFieldCandidate:
        verified = definition.verification == MappingVerification.verified
        candidates = list(extra_name_candidates) + _intent_tokens(
            definition.portal_field_intent
        )

        for name in candidates:
            label_loc = page.get_by_label(name, exact=False)
            try:
                if await label_loc.count() > 0 and await label_loc.first.is_visible():
                    return DiscoveredFieldCandidate(
                        mapping_id=definition.mapping_id,
                        portal_field_intent=definition.portal_field_intent,
                        matched_accessible_name=name,
                        match_kind="label",
                        verified=verified,
                    )
            except Exception:  # noqa: BLE001
                pass

            for role in ("textbox", "combobox", "spinbutton"):
                role_loc = page.get_by_role(role, name=name, exact=False)
                try:
                    if await role_loc.count() > 0 and await role_loc.first.is_visible():
                        return DiscoveredFieldCandidate(
                            mapping_id=definition.mapping_id,
                            portal_field_intent=definition.portal_field_intent,
                            matched_accessible_name=name,
                            match_kind="role",
                            verified=verified,
                        )
                except Exception:  # noqa: BLE001
                    continue

        logger.info(
            "Field discovery unmatched mapping_id=%s (no invented selector)",
            definition.mapping_id,
        )
        return DiscoveredFieldCandidate(
            mapping_id=definition.mapping_id,
            portal_field_intent=definition.portal_field_intent,
            matched_accessible_name=None,
            match_kind="unmatched",
            verified=verified,
            notes="No accessible-name match; portal verification required",
        )

    async def discover_all(
        self,
        page: Any,
        definitions: Sequence[FieldMappingDefinition],
    ) -> list[DiscoveredFieldCandidate]:
        results: list[DiscoveredFieldCandidate] = []
        for definition in definitions:
            results.append(await self.discover_mapping(page, definition))
        return results
