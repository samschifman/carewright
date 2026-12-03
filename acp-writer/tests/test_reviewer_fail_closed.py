"""Unreadable or persistently negative automated reviews escalate, never approve."""
from tests.test_revision_flow import (
    ANALYST_RESOLVED,
    ANALYST_STILL_DETECTED,
    APPROVE,
    REVISE_ONCE,
    REVISION_PAYLOAD,
    REVISED_BRIEF_JSON,
    UNREVISED_BRIEF_JSON,
    ScriptedLLM,
    _run_pipeline,
)


def test_prose_reviewer_escalates_instead_of_recomposing():
    composer = ScriptedLLM(REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM("The brief looks good overall.")
    analyst = ScriptedLLM(ANALYST_RESOLVED)

    result = _run_pipeline(REVISION_PAYLOAD, composer, reviewer, analyst)

    brief = result["planning_brief"]
    assert brief["review_status"] == "flagged"
    assert brief["automated_review"]["status"] == "unverified"
    assert brief["automated_review"]["reason"] == "unparseable"
    assert composer.calls == [] or len(composer.calls) == 1
    assert len(composer.calls) == 1  # no recomposition driven by unreadable review
    assert len(reviewer.calls) == 3  # one review, two in-place re-asks


def test_prose_then_approve_is_approved_after_two_calls():
    composer = ScriptedLLM(REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM("not json", APPROVE)
    analyst = ScriptedLLM(ANALYST_RESOLVED)

    result = _run_pipeline(REVISION_PAYLOAD, composer, reviewer, analyst)

    assert result["planning_brief"]["automated_review"]["status"] == "approved"
    assert len(reviewer.calls) == 2


def test_always_revise_exhausts_budget_and_is_flagged_unresolved():
    composer = ScriptedLLM(REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM(REVISE_ONCE)
    analyst = ScriptedLLM(ANALYST_RESOLVED)

    result = _run_pipeline(REVISION_PAYLOAD, composer, reviewer, analyst)

    brief = result["planning_brief"]
    assert brief["review_status"] == "flagged"
    assert brief["automated_review"]["status"] == "unresolved"
    assert brief["automated_review"]["issues"][0]["description"] == "tighten monitoring interval"
    assert len(reviewer.calls) >= 4


def test_directive_enforcement_recomposition_is_flagged_not_approved():
    composer = ScriptedLLM(UNREVISED_BRIEF_JSON, REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(ANALYST_STILL_DETECTED, ANALYST_RESOLVED)

    result = _run_pipeline(REVISION_PAYLOAD, composer, reviewer, analyst)

    brief = result["planning_brief"]
    assert brief["review_status"] == "flagged"
    assert brief["automated_review"] == {
        "status": "unverified",
        "reason": "recomposed-after-review",
    }
