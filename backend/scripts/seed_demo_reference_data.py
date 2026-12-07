"""Idempotently load the clearly-labelled synthetic evaluator reference data."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal
from backend.app.jurisdiction import normalize_location_alias
from backend.app.models import (
    JurisdictionReference,
    LocationJurisdictionMapping,
    MonitoringAuthority,
    RoutingDepartmentReference,
    RoutingOfficerEligibility,
    RoutingSLAPolicy,
    WardReference,
)


DATA_PATH = Path(__file__).resolve().parents[1] / "seed_data" / "demo_municipality.json"
SYNTHETIC_PREFIX = "SYNTHETIC DEMO ONLY:"


def _load_data(path: Path = DATA_PATH) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    marker = data.get("source_reference", "")
    if not marker.startswith(SYNTHETIC_PREFIX) or not data.get("synthetic_notice", "").startswith(SYNTHETIC_PREFIX):
        raise ValueError("Demo dataset must carry the synthetic-only notice.")
    ZoneInfo(data["jurisdiction"]["timezone_name"])
    aliases = [normalize_location_alias(alias) for ward in data["wards"] for alias in ward["aliases"]]
    if not aliases or any(not alias for alias in aliases) or len(aliases) != len(set(aliases)):
        raise ValueError("Location aliases must be non-empty and unique after normalization.")
    department_ids = {department["department_id"] for department in data["departments"]}
    if len(department_ids) != len(data["departments"]):
        raise ValueError("Department identifiers must be unique.")
    for authority in data["escalation_authorities"]:
        if authority["department_id"] not in department_ids:
            raise ValueError("Escalation authority references an unknown department.")
    return data


def _upsert(session: Session, model, statement, values: dict, owned: bool, counts: Counter, dry_run: bool) -> None:
    row = session.scalar(statement)
    if row is None:
        counts["inserted"] += 1
        if not dry_run:
            session.add(model(**values))
        return
    if not owned(row):
        counts["skipped"] += 1
        return
    changed = any(getattr(row, key) != value for key, value in values.items())
    if changed:
        counts["updated"] += 1
        if not dry_run:
            for key, value in values.items():
                setattr(row, key, value)
    else:
        counts["skipped"] += 1


def seed_demo_reference_data(session: Session, *, dry_run: bool = False) -> dict[str, int]:
    data = _load_data()
    source = data["source_reference"]
    jurisdiction = data["jurisdiction"]
    jurisdiction_active = jurisdiction.get("active", True)
    counts: Counter = Counter()
    existing_jurisdiction = session.scalar(select(JurisdictionReference).where(
        JurisdictionReference.jurisdiction_id == jurisdiction["jurisdiction_id"]))
    if existing_jurisdiction and not (
        existing_jurisdiction.synthetic and existing_jurisdiction.source_reference.startswith(SYNTHETIC_PREFIX)
    ):
        counts["skipped"] = 1 + sum(1 + len(ward["aliases"]) for ward in data["wards"])
        counts["skipped"] += sum(1 + len(dept["officers"]) + 2 for dept in data["departments"])
        counts["skipped"] += len(data["escalation_authorities"]) + len(data["independent_reviewers"])
        return {key: counts[key] for key in ("inserted", "updated", "skipped")}

    _upsert(session, JurisdictionReference,
        select(JurisdictionReference).where(JurisdictionReference.jurisdiction_id == jurisdiction["jurisdiction_id"]),
        {**jurisdiction, "source_reference": source, "synthetic": True, "active": jurisdiction.get("active", True)},
        lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)
    if not dry_run:
        session.flush()

    for ward in data["wards"]:
        existing_ward = session.scalar(select(WardReference).where(
            WardReference.jurisdiction_id == jurisdiction["jurisdiction_id"], WardReference.ward_id == ward["ward_id"]))
        ward_owned = existing_ward is None or (
            existing_ward.synthetic and existing_ward.source_reference.startswith(SYNTHETIC_PREFIX)
        )
        _upsert(session, WardReference,
            select(WardReference).where(WardReference.jurisdiction_id == jurisdiction["jurisdiction_id"], WardReference.ward_id == ward["ward_id"]),
            {"jurisdiction_id": jurisdiction["jurisdiction_id"], "ward_id": ward["ward_id"],
             "display_name": ward["display_name"], "source_reference": source, "synthetic": True,
             "active": jurisdiction_active and ward.get("active", True)},
            lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)
        if not ward_owned:
            counts["skipped"] += len(ward["aliases"])
        if not dry_run:
            session.flush()
        for alias in ward["aliases"] if ward_owned else []:
            normalized = normalize_location_alias(alias)
            _upsert(session, LocationJurisdictionMapping,
                select(LocationJurisdictionMapping).where(LocationJurisdictionMapping.normalized_alias == normalized),
                {"normalized_alias": normalized, "display_alias": alias,
                 "jurisdiction_id": jurisdiction["jurisdiction_id"], "ward_id": ward["ward_id"],
                 "source_reference": source, "synthetic": True,
                 "active": jurisdiction_active and ward.get("active", True)},
                lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)

    for department in data["departments"]:
        department_id = department["department_id"]
        existing_department = session.scalar(select(RoutingDepartmentReference).where(
            RoutingDepartmentReference.jurisdiction_id == jurisdiction["jurisdiction_id"],
            RoutingDepartmentReference.department_id == department_id))
        department_owned = existing_department is None or (
            existing_department.synthetic and existing_department.source_reference.startswith(SYNTHETIC_PREFIX)
        )
        _upsert(session, RoutingDepartmentReference,
            select(RoutingDepartmentReference).where(RoutingDepartmentReference.jurisdiction_id == jurisdiction["jurisdiction_id"], RoutingDepartmentReference.department_id == department_id),
            {"jurisdiction_id": jurisdiction["jurisdiction_id"], "department_id": department_id,
             "display_name": department["display_name"], "source_reference": source,
             "timezone_name": jurisdiction["timezone_name"], "synthetic": True, "approved": True,
             "active": jurisdiction_active and department.get("active", True)},
            lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)
        if not department_owned:
            counts["skipped"] += len(department["officers"]) + 2
        for subject in department["officers"] if department_owned else []:
            _upsert(session, RoutingOfficerEligibility,
                select(RoutingOfficerEligibility).where(RoutingOfficerEligibility.jurisdiction_id == jurisdiction["jurisdiction_id"], RoutingOfficerEligibility.department_id == department_id, RoutingOfficerEligibility.officer_subject == subject),
                {"jurisdiction_id": jurisdiction["jurisdiction_id"], "department_id": department_id,
                 "officer_subject": subject, "capacity": 8, "source_reference": source,
                 "synthetic": True, "approved": True,
                 "active": jurisdiction_active and department.get("active", True)},
                lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)
        for policy_id, duration in (((f"DEMO-{department_id}-72H", department["sla_seconds"]),
                                    (f"DEMO-{department_id}-ESCALATION-60S", 60)) if department_owned else []):
            _upsert(session, RoutingSLAPolicy,
                select(RoutingSLAPolicy).where(RoutingSLAPolicy.jurisdiction_id == jurisdiction["jurisdiction_id"], RoutingSLAPolicy.department_id == department_id, RoutingSLAPolicy.policy_id == policy_id, RoutingSLAPolicy.version == "demo-v1"),
                {"jurisdiction_id": jurisdiction["jurisdiction_id"], "department_id": department_id,
                 "policy_id": policy_id, "version": "demo-v1", "duration_seconds": duration,
                 "source_reference": source, "synthetic": True, "approved": True,
                 "active": jurisdiction_active and department.get("active", True)},
                lambda row: row.synthetic and row.source_reference.startswith(SYNTHETIC_PREFIX), counts, dry_run)

    for authority in data["escalation_authorities"]:
        existing_department = session.scalar(select(RoutingDepartmentReference).where(
            RoutingDepartmentReference.jurisdiction_id == jurisdiction["jurisdiction_id"],
            RoutingDepartmentReference.department_id == authority["department_id"]))
        if existing_department and not (
            existing_department.synthetic and existing_department.source_reference.startswith(SYNTHETIC_PREFIX)
        ):
            counts["skipped"] += 1
            continue
        _upsert(session, MonitoringAuthority,
            select(MonitoringAuthority).where(MonitoringAuthority.subject == authority["subject"]),
            {"subject": authority["subject"], "display_name": authority["display_name"],
             "authority_type": "senior_authority", "jurisdiction_id": jurisdiction["jurisdiction_id"],
             "department_id": authority["department_id"], "escalation_level": authority["escalation_level"],
             "eligibility_basis": source, "synthetic": True,
             "active": jurisdiction_active and authority.get("active", True)},
            lambda row: row.synthetic and row.eligibility_basis.startswith(SYNTHETIC_PREFIX), counts, dry_run)
    for reviewer in data["independent_reviewers"]:
        _upsert(session, MonitoringAuthority,
            select(MonitoringAuthority).where(MonitoringAuthority.subject == reviewer["subject"]),
            {"subject": reviewer["subject"], "display_name": reviewer["display_name"],
             "authority_type": "independent_reviewer", "jurisdiction_id": jurisdiction["jurisdiction_id"],
             "department_id": None, "escalation_level": 1,
             "eligibility_basis": source, "synthetic": True,
             "active": jurisdiction_active and reviewer.get("active", True)},
            lambda row: row.synthetic and row.eligibility_basis.startswith(SYNTHETIC_PREFIX), counts, dry_run)

    if not dry_run:
        session.flush()
    return {key: counts[key] for key in ("inserted", "updated", "skipped")}


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed labelled synthetic Samadhan evaluator reference data.")
    parser.add_argument("--dry-run", action="store_true", help="Report expected actions without writing data.")
    args = parser.parse_args()
    with SessionLocal() as session:
        try:
            counts = seed_demo_reference_data(session, dry_run=args.dry_run)
            if args.dry_run:
                session.rollback()
            else:
                session.commit()
            print(json.dumps({"dataset": _load_data()["dataset_id"], "dry_run": args.dry_run, **counts, "failed": 0}, sort_keys=True))
        except Exception as exc:
            session.rollback()
            print(json.dumps({"dataset": _load_data()["dataset_id"], "dry_run": args.dry_run,
                              "inserted": 0, "updated": 0, "skipped": 0,
                              "failed": 1, "error_type": type(exc).__name__}, sort_keys=True))
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
