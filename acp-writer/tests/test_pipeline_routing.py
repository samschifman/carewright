"""Routing decisions for the two review loops."""
from acp_writer.limits import MAX_BRIEF_REVIEWS, MAX_FHIR_REVIEWS
from acp_writer.pipeline import _route_after_brief_review, _route_after_fhir_review


def test_brief_routing():
    assert _route_after_brief_review({}) == "automation_synthesizer"
    assert _route_after_brief_review({"brief_review_feedback": "x", "brief_review_count": 1}) == "plan_composer"
    assert _route_after_brief_review(
        {"brief_review_feedback": "x", "brief_review_count": MAX_BRIEF_REVIEWS}
    ) == "automation_synthesizer"


def test_fhir_routing():
    assert _route_after_fhir_review({}) == "fhir_server_writer"
    assert _route_after_fhir_review({"fhir_review_feedback": "x", "fhir_review_count": 1}) == "fhir_bundle_generator"
    assert _route_after_fhir_review(
        {"fhir_review_feedback": "x", "fhir_review_count": MAX_FHIR_REVIEWS}
    ) == "fhir_server_writer"
