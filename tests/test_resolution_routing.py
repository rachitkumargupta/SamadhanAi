from __future__ import annotations

import unittest
from uuid import uuid4

from pydantic import ValidationError

from backend.app.agents.complaint_analyst import (
    AnalysisOutcome, ComplaintAnalysis, ConfidenceLevel, DetectedIssue, MissingInformationCode,
)
from backend.app.agents.resolution_routing import (
    DepartmentSuggestion, GeminiDepartmentRecommender, RoutingDraft, RoutingInput,
    RoutingInputError, RoutingProviderError, adapt_analysis, build_routing_proposal,
    retrieve_draft_context,
)


def agent1_result(*, two_issues: bool = False, uncertainty: list[str] | None = None) -> ComplaintAnalysis:
    first = DetectedIssue(
        problem_description="A pothole is visible in the road.",
        category="roads_potholes", confidence_level=ConfidenceLevel.HIGH,
        visible_evidence=["A depression is visible in the road surface."],
        human_review_recommended=False,
    )
    issues = [first]
    if two_issues:
        issues.append(DetectedIssue(
            problem_description="Garbage is accumulated near the road.",
            category="garbage_sanitation", confidence_level=ConfidenceLevel.MEDIUM,
            visible_evidence=["A pile of waste is visible beside the road."],
            human_review_recommended=True,
        ))
    return ComplaintAnalysis(
        outcome=AnalysisOutcome.NEEDS_REVIEW if two_issues or uncertainty else AnalysisOutcome.COMPLETED,
        generated_description="A roadway report.", visible_evidence=["Two visible civic issues."],
        facts=["Two issues were reported."], inferences=["The conditions may affect access."],
        category=issues[0].category, uncertainty=uncertainty or [], missing_information=[],
        contradictory_information=[], detected_issues=issues,
        possible_multi_department=two_issues, confidence_level=ConfidenceLevel.MEDIUM,
        human_review_recommended=two_issues or bool(uncertainty),
    )


class ResolutionRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.analysis_id, self.complaint_id = uuid4(), uuid4()

    def adapt(self, result: ComplaintAnalysis):
        return adapt_analysis(
            analysis_id=self.analysis_id, complaint_id=self.complaint_id,
            public_reference="SAM-TEST", original_complaint="Pothole report",
            location_text="Ward 4", result=result,
        )

    def test_valid_agent1_handoff_preserves_traceability_evidence_and_uncertainty(self):
        result = agent1_result(uncertainty=["The road ownership is unknown."]).model_copy(update={
            "generated_description": "Grounded analyst description.",
            "missing_information": ["Confirm which authority owns this road."],
            "missing_information_codes": [MissingInformationCode.LOCATION],
            "contradictory_information": ["The location text conflicts with the image context."],
            "possible_multi_department": True,
            "human_review_recommended": True,
        })
        adapted = self.adapt(result)
        again = self.adapt(result)
        self.assertEqual(adapted.issues[0].issue_id, again.issues[0].issue_id)
        self.assertEqual(adapted.issues[0].evidence, result.detected_issues[0].visible_evidence)
        self.assertEqual(adapted.issues[0].facts, result.facts)
        self.assertEqual(adapted.issues[0].inferences, result.inferences)
        self.assertEqual(adapted.uncertainty, result.uncertainty)
        self.assertEqual(adapted.grounded_description, result.generated_description)
        self.assertEqual(adapted.missing_information_codes, ["location"])
        self.assertEqual(adapted.contradictory_information, result.contradictory_information)
        self.assertTrue(adapted.possible_multi_department)
        self.assertEqual(adapted.issues[0].priority_score, result.detected_issues[0].priority_score)

    def test_insufficient_agent1_output_is_rejected_without_model_input(self):
        result = agent1_result()
        result.detected_issues = []
        with self.assertRaises(RoutingInputError):
            self.adapt(result)

    def test_two_issues_and_multiple_departments_remain_separate_and_provisional(self):
        adapted = self.adapt(agent1_result(two_issues=True))
        labels = ["Roads Department", "Sanitation Department"]
        draft = RoutingDraft(suggestions=[
            DepartmentSuggestion(issue_id=issue.issue_id, department_label=label,
                                 rationale="Category and evidence support this provisional destination.", confidence=0.8)
            for issue, label in zip(adapted.issues, labels)
        ])
        proposal = build_routing_proposal(
            analysis_id=self.analysis_id, routed_input=adapted, draft=draft,
            retrieved_context=[{"document_status": "DRAFT", "source": "sample.txt"}],
        )
        self.assertTrue(proposal["multi_department_recommended"])
        self.assertTrue(proposal["human_review_required"])
        self.assertFalse(proposal["retrieved_sources_are_authoritative"])
        self.assertEqual({x["issue_id"] for x in proposal["issues"]}, {x.issue_id for x in adapted.issues})
        self.assertTrue(all(x["is_provisional"] and not x["assignment_authorized"] for x in proposal["issues"]))
        self.assertTrue(all(x["department_id"] is None and x["sla_deadline_at"] is None for x in proposal["issues"]))

    def test_empty_duplicate_or_unsupported_issue_mappings_are_rejected(self):
        adapted = self.adapt(agent1_result(two_issues=True))
        with self.assertRaises(ValidationError):
            RoutingInput.model_validate({
                "complaint_id": "x", "public_reference": "SAM", "analysis_outcome": "needs_review",
                "grounded_description": None, "location_text": None, "original_complaint": None,
                "possible_multi_department": False, "human_review_recommended": True,
                "uncertainty": [], "missing_information": [], "missing_information_codes": [],
                "contradictory_information": [], "issues": [],
            })
        issue = adapted.issues[0].model_dump(mode="json")
        with self.assertRaises(ValidationError):
            RoutingInput.model_validate({
                "complaint_id": str(self.complaint_id), "public_reference": "SAM",
                "analysis_outcome": "needs_review", "grounded_description": None,
                "original_complaint": None, "location_text": None, "possible_multi_department": False,
                "human_review_recommended": True, "uncertainty": [], "missing_information": [],
                "missing_information_codes": [], "contradictory_information": [],
                "issues": [issue, issue],
            })
        one = adapted.issues[0]
        duplicate = RoutingDraft(suggestions=[
            DepartmentSuggestion(issue_id=one.issue_id, department_label="Public Works", rationale="Evidence.", confidence=0.8),
            DepartmentSuggestion(issue_id=one.issue_id, department_label="Public Works", rationale="Evidence.", confidence=0.8),
        ])
        with self.assertRaises(RoutingInputError):
            build_routing_proposal(analysis_id=self.analysis_id, routed_input=adapted, draft=duplicate, retrieved_context=[])
        unsupported = RoutingDraft(suggestions=[
            DepartmentSuggestion(issue_id="made-up", department_label="Public Works", rationale="Evidence.", confidence=0.8),
        ])
        with self.assertRaises(RoutingInputError):
            build_routing_proposal(analysis_id=self.analysis_id, routed_input=adapted, draft=unsupported, retrieved_context=[])
        with self.assertRaises(RoutingInputError):
            build_routing_proposal(analysis_id=self.analysis_id, routed_input=adapted, draft=RoutingDraft(), retrieved_context=[])

    def test_missing_provider_result_becomes_review_only_with_no_deadline_or_assignment(self):
        adapted = self.adapt(agent1_result(uncertainty=["Image is unclear."]))
        proposal = build_routing_proposal(
            analysis_id=self.analysis_id, routed_input=adapted, draft=None,
            retrieved_context=[], failure_code="provider_quota_exhausted",
        )
        self.assertTrue(proposal["human_review_required"])
        self.assertIn("provider_quota_exhausted", proposal["human_review_reasons"])
        self.assertIsNone(proposal["issues"][0]["department_recommendation"])
        self.assertIsNone(proposal["issues"][0]["sla_deadline_at"])
        self.assertFalse(proposal["issues"][0]["assignment_authorized"])

    def test_default_tfidf_lookup_reads_only_local_policy_documents(self):
        context = retrieve_draft_context(
            "electrical hazard cable", "backend/app/agents/ai agent 2/policies", top_k=3
        )
        self.assertTrue(all(item["document_status"] == "DRAFT" for item in context))
        self.assertTrue(all("source" in item and item["relevance_score"] > 0 for item in context))

    def test_gemini_boundary_makes_one_text_only_structured_request_with_configured_model(self):
        adapted = self.adapt(agent1_result())

        class Response:
            text = RoutingDraft(suggestions=[DepartmentSuggestion(
                issue_id=adapted.issues[0].issue_id, department_label="Roads",
                rationale="The evidence shows road damage.", confidence=0.8,
            )]).model_dump_json()

        class Models:
            calls = []
            def generate_content(self, **kwargs):
                self.calls.append(kwargs)
                return Response()

        class Client:
            models = Models()

        fake = Client()
        provider = GeminiDepartmentRecommender(
            api_key="not-used-in-test", model="gemini-3.1-flash-lite", timeout_seconds=1,
            client=fake, sdk_types=object(),
        )
        result = provider.recommend(adapted, [], ["Roads"])
        self.assertEqual(len(fake.models.calls), 1)
        self.assertEqual(fake.models.calls[0]["model"], "gemini-3.1-flash-lite")
        self.assertIsInstance(fake.models.calls[0]["contents"], str)
        self.assertEqual(result.suggestions[0].issue_id, adapted.issues[0].issue_id)

    def test_gemini_rejects_department_outside_approved_allowlist(self):
        adapted = self.adapt(agent1_result())

        class Models:
            def generate_content(self, **kwargs):
                return type("Response", (), {"text": RoutingDraft(suggestions=[DepartmentSuggestion(
                    issue_id=adapted.issues[0].issue_id, department_label="Unapproved Department",
                    rationale="Unsupported label.", confidence=0.7,
                )]).model_dump_json()})()

        provider = GeminiDepartmentRecommender(
            api_key="not-used-in-test", model="gemini-3.1-flash-lite", timeout_seconds=1,
            client=type("Client", (), {"models": Models()})(), sdk_types=object(),
        )
        with self.assertRaises(RoutingProviderError) as caught:
            provider.recommend(adapted, [], ["Approved Roads Department"])
        self.assertEqual(caught.exception.code, "provider_ineligible_department")

    def test_quota_failure_is_terminal_and_network_failure_is_retryable(self):
        adapted = self.adapt(agent1_result())

        class QuotaError(Exception):
            code = 429

        class Models:
            def __init__(self, error): self.error = error
            def generate_content(self, **kwargs): raise self.error

        class Client:
            def __init__(self, error): self.models = Models(error)

        for error, expected_code, expected_retry in [
            (QuotaError("quota exhausted"), "provider_quota_exhausted", False),
            (TimeoutError("network timeout"), "provider_network_error", True),
        ]:
            provider = GeminiDepartmentRecommender(
                api_key="not-used-in-test", model="gemini-3.1-flash-lite", timeout_seconds=1,
                client=Client(error), sdk_types=object(),
            )
            with self.assertRaises(RoutingProviderError) as caught:
                provider.recommend(adapted, [], ["Roads"])
            self.assertEqual(caught.exception.code, expected_code)
            self.assertEqual(caught.exception.retryable, expected_retry)


if __name__ == "__main__":
    unittest.main()
