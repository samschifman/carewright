"""C8 / D15: every goal and activity must cite a retrieved recommendation
from a guideline that was actually applied."""

import json
from unittest.mock import patch

from acp_writer.citations import (
    applied_cpg_ids,
    build_sources,
    check_citations,
    citation_gaps,
    cited_ids,
)
from acp_writer.nodes import brief_reviewer as brief_reviewer_mod
from acp_writer.nodes import conflict_analyst as conflict_analyst_mod
from acp_writer.nodes import plan_composer as plan_composer_mod
from acp_writer.services import llm_reasoning
from tests.test_revision_flow import (
    APPROVE,
    EmptyTemplateClient,
    ScriptedLLM,
    _analyst_json,
)

APPLIED = ["CPG-A"]
RECOMMENDATIONS = [
    {
        "id": "rec-a",
        "source_cpg": "CPG-A",
        "title": "Recommendation A",
        "section": "Section 1",
        "source_location": {"page_start": 3, "page_end": 5},
        "content": "Source text A",
    },
    {"id": "rec-b", "source_cpg": "CPG-B", "title": "Recommendation B"},
]


def _brief(*, goals=None, activities=None):
    return {
        "goals": goals if goals is not None else [],
        "activities": activities if activities is not None else [],
    }


class TestCitedIds:
    def test_singular_and_plural_are_merged_and_deduplicated(self):
        item = {
            "source_recommendation_id": "rec-a",
            "source_recommendation_ids": ["rec-a", "rec-b"],
        }
        assert cited_ids(item) == ["rec-a", "rec-b"]

    def test_no_citation(self):
        assert cited_ids({}) == []
        assert cited_ids({"source_recommendation_ids": []}) == []


class TestAppliedCpgIds:
    def test_reads_a_selection_record(self):
        selection = {
            "applied": [{"cpg_id": "CPG-A", "title": "A"}, {"cpg_id": "CPG-A"}],
            "not_applied": [{"cpg_id": "CPG-Z"}],
        }
        assert applied_cpg_ids(selection) == ["CPG-A"]

    def test_reads_a_legacy_applicable_cpgs_list(self):
        assert applied_cpg_ids(["CPG-A", {"cpg_id": "CPG-B"}]) == ["CPG-A", "CPG-B"]


class TestCitationGaps:
    def test_a_valid_citation_has_no_gap(self):
        brief = _brief(goals=[{
            "id": "g0", "description": "g",
            "source_cpg": "CPG-A", "source_recommendation_id": "rec-a",
        }])
        assert citation_gaps(brief, RECOMMENDATIONS, APPLIED) == []
        assert check_citations(brief, RECOMMENDATIONS, APPLIED) == []

    def test_unknown_recommendation(self):
        brief = _brief(activities=[{
            "id": "a0", "description": "a",
            "source_cpg": "CPG-A", "source_recommendation_id": "never-retrieved",
        }])
        assert citation_gaps(brief, RECOMMENDATIONS, APPLIED) == [
            {"kind": "activity", "id": "a0", "reason": "unknown-recommendation"},
        ]

    def test_guideline_mismatch(self):
        brief = _brief(goals=[{
            "id": "g0", "description": "g",
            "source_cpg": "CPG-B", "source_recommendation_id": "rec-a",
        }])
        reasons = {g["reason"] for g in citation_gaps(brief, RECOMMENDATIONS, APPLIED)}
        assert reasons == {"guideline-mismatch"}

    def test_guideline_not_applied(self):
        # rec-b's guideline is correct for the citation but was never applied.
        brief = _brief(activities=[{
            "id": "a0", "description": "a",
            "source_cpg": "CPG-B", "source_recommendation_id": "rec-b",
        }])
        assert citation_gaps(brief, RECOMMENDATIONS, APPLIED) == [
            {"kind": "activity", "id": "a0", "reason": "guideline-not-applied"},
        ]

    def test_no_citation_at_all(self):
        brief = _brief(goals=[{"id": "g0", "description": "g", "source_cpg": "CPG-A"}])
        assert citation_gaps(brief, RECOMMENDATIONS, APPLIED) == [
            {"kind": "goal", "id": "g0", "reason": "no-citation"},
        ]

    def test_messages_name_the_index_and_field_only(self):
        brief = _brief(activities=[{
            "description": "Take the secret drug at exactly 7 mg",
            "source_cpg": "CPG-A", "source_recommendation_id": "never-retrieved",
        }])
        messages = check_citations(brief, RECOMMENDATIONS, APPLIED)
        assert messages == ["activities[0].source_recommendation_id: unknown-recommendation"]
        assert "secret drug" not in messages[0]


class TestBuildSources:
    def test_includes_applied_guidelines_and_only_cited_recommendations(self):
        selection = {"applied": [{
            "cpg_id": "CPG-A", "title": "Guideline A", "version": "2026.1",
            "effective_date": "2026-01-01", "publication_date": "2025-12-01",
        }]}
        brief = _brief(
            goals=[{"source_cpg": "CPG-A", "source_recommendation_id": "rec-a"}],
            activities=[{"source_cpg": "CPG-A",
                         "source_recommendation_ids": ["rec-a", "not-retrieved"]}],
        )
        sources = build_sources(selection, RECOMMENDATIONS, brief)
        assert sources["guidelines"] == [{
            "cpg_id": "CPG-A", "title": "Guideline A", "version": "2026.1",
            "effective_date": "2026-01-01", "publication_date": "2025-12-01",
        }]
        assert sources["recommendations"] == [{
            "id": "rec-a", "source_cpg": "CPG-A", "title": "Recommendation A",
            "section": "Section 1", "page_start": 3, "page_end": 5,
            "content": "Source text A",
        }]

    def test_accepts_the_legacy_applicable_cpgs_list(self):
        sources = build_sources(
            [{"cpg_id": "CPG-A", "title": "Guideline A"}],
            RECOMMENDATIONS,
            _brief(goals=[{"source_cpg": "CPG-A", "source_recommendation_id": "rec-a"}]),
        )
        assert sources["guidelines"][0]["cpg_id"] == "CPG-A"
        assert sources["guidelines"][0]["version"] is None


UNKNOWN_CITATION_BRIEF = json.dumps({
    "patient_reference": "Patient/p1",
    "applicable_cpgs": APPLIED,
    "goals": [{
        "description": "A goal", "source_cpg": "CPG-A",
        "source_recommendation_id": "never-retrieved",
    }],
    "activities": [{
        "type": "lifestyle", "description": "An activity", "source_cpg": "CPG-A",
        "source_recommendation_id": "never-retrieved",
    }],
    "review_status": "pending",
})


def _run_composer_loop(payload, composer):
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(_analyst_json([]))
    with patch.object(llm_reasoning, "_store", None), \
         patch.object(llm_reasoning, "_phi_store", None), \
         patch.object(plan_composer_mod, "get_llm", return_value=composer), \
         patch.object(brief_reviewer_mod, "get_llm", return_value=reviewer), \
         patch.object(conflict_analyst_mod, "get_llm", return_value=analyst), \
         patch.object(llm_reasoning, "TemplateClient", EmptyTemplateClient):
        return llm_reasoning._compose_pipeline(dict(payload)), reviewer


class TestComposerFeedbackLoop:
    def test_an_unknown_citation_is_sent_back_then_flagged_at_the_budget(self):
        payload = {
            "patient_reference": "Patient/p1",
            "recommendations": RECOMMENDATIONS,
            "applicable_cpgs": APPLIED,
        }
        composer = ScriptedLLM(UNKNOWN_CITATION_BRIEF)

        result, reviewer = _run_composer_loop(payload, composer)

        # Schema errors never reach the reviewer LLM; they go straight back.
        assert reviewer.calls == []
        assert len(composer.calls) == 4  # MAX_BRIEF_REVIEWS
        assert "never-retrieved" not in composer.user_prompt(1)
        assert "activities[0].source_recommendation_id" in composer.user_prompt(1)

        brief = result["planning_brief"]
        assert brief["automated_review"]["citation_gaps"] == [
            {"kind": "goal", "id": "g0", "reason": "unknown-recommendation"},
            {"kind": "activity", "id": brief["activities"][0]["id"],
             "reason": "unknown-recommendation"},
        ]


def test_a_goal_without_an_id_uses_the_card_synthetic_id():
    brief = _brief(goals=[{"description": "g", "source_cpg": "CPG-A"}])
    assert citation_gaps(brief, RECOMMENDATIONS, APPLIED) == [
        {"kind": "goal", "id": "g0", "reason": "no-citation"},
    ]
    assert check_citations(brief, RECOMMENDATIONS, APPLIED) == [
        "goals[0].source_recommendation_id: no-citation",
    ]
