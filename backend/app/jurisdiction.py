"""Resolve citizen-supplied location text only through configured, explicit aliases."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import (
    JurisdictionReference,
    LocationJurisdictionMapping,
    WardReference,
)


def normalize_location_alias(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[\w]+", normalized, flags=re.UNICODE))


@dataclass(frozen=True)
class LocationResolution:
    jurisdiction_id: str
    ward_id: str


def resolve_location(session: Session, location_text: str | None) -> LocationResolution | None:
    """Return a mapping only when all matched aliases point to exactly one ward.

    Unmatched and cross-ward ambiguous text returns None. This deliberately does
    not use AI, geocoding, client-supplied IDs, or a device location assumption.
    """
    normalized = normalize_location_alias(location_text or "")
    if not normalized:
        return None
    statement = (
        select(LocationJurisdictionMapping, JurisdictionReference, WardReference)
        .join(JurisdictionReference, JurisdictionReference.jurisdiction_id == LocationJurisdictionMapping.jurisdiction_id)
        .join(WardReference, (WardReference.jurisdiction_id == LocationJurisdictionMapping.jurisdiction_id)
              & (WardReference.ward_id == LocationJurisdictionMapping.ward_id))
        .where(
            LocationJurisdictionMapping.active.is_(True),
            JurisdictionReference.active.is_(True),
            WardReference.active.is_(True),
        )
    )
    targets: dict[tuple[str, str], int] = {}
    for mapping, _, _ in session.execute(statement):
        alias = normalize_location_alias(mapping.normalized_alias)
        if alias and f" {alias} " in f" {normalized} ":
            target = (mapping.jurisdiction_id, mapping.ward_id)
            targets[target] = max(targets.get(target, 0), len(alias))
    if len(targets) != 1:
        return None
    jurisdiction_id, ward_id = next(iter(targets))
    return LocationResolution(jurisdiction_id=jurisdiction_id, ward_id=ward_id)
