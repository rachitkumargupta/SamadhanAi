from __future__ import annotations

import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.jurisdiction import resolve_location
from backend.app.models import (
    JurisdictionReference,
    LocationJurisdictionMapping,
    MonitoringAuthority,
    RoutingDepartmentReference,
    RoutingOfficerEligibility,
    RoutingSLAPolicy,
    WardReference,
)
from backend.scripts.seed_demo_reference_data import seed_demo_reference_data


class DemoReferenceDataTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_seed_is_idempotent_and_all_records_are_labelled_synthetic(self):
        first = seed_demo_reference_data(self.session)
        self.session.commit()
        second = seed_demo_reference_data(self.session)
        self.assertEqual(first, {"inserted": 54, "updated": 0, "skipped": 0})
        self.assertEqual(second, {"inserted": 0, "updated": 0, "skipped": 54})
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(JurisdictionReference))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(WardReference))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(LocationJurisdictionMapping))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(RoutingDepartmentReference))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(RoutingOfficerEligibility))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(RoutingSLAPolicy))))
        self.assertTrue(all(row.synthetic for row in self.session.scalars(select(MonitoringAuthority))))

    def test_seed_does_not_overwrite_an_unrelated_jurisdiction_collision(self):
        self.session.add(JurisdictionReference(
            jurisdiction_id="SAMADHAN-DEMO-MUNICIPALITY", display_name="Existing record",
            timezone_name="UTC", source_reference="independent source", synthetic=False, active=True,
        ))
        self.session.commit()
        counts = seed_demo_reference_data(self.session)
        self.assertEqual(counts["inserted"], 0)
        self.assertEqual(counts["updated"], 0)
        self.assertEqual(counts["skipped"], 54)
        self.assertEqual(self.session.scalar(select(JurisdictionReference.display_name)), "Existing record")
        self.assertEqual(len(list(self.session.scalars(select(WardReference)))), 0)

    def test_location_resolution_is_explicit_and_ambiguous_matches_fail_closed(self):
        counts = seed_demo_reference_data(self.session)
        self.session.flush()
        resolved = resolve_location(self.session, "Near Ward 02 Riverbank, Samadhan Demo Municipality")
        self.assertEqual(resolved.jurisdiction_id, "SAMADHAN-DEMO-MUNICIPALITY")
        self.assertEqual(resolved.ward_id, "SAMADHAN-DEMO-WARD-02")
        self.assertIsNone(resolve_location(self.session, "Unknown district"))
        self.assertIsNone(resolve_location(self.session, "Ward 01 Civic Center and Ward 02 Riverbank"))
        self.assertEqual(counts["inserted"], 54)


if __name__ == "__main__":
    unittest.main()
