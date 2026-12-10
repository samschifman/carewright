"""C6: the split compose path carries and seals the resolver's selection."""

import json

import pytest

from acp_writer.services import llm_reasoning
from tests.test_revision_flow import (
    ANALYST_RESOLVED,
    ANALYST_STILL_DETECTED,
    APPROVE,
    REVISION_PAYLOAD,
    REVISED_BRIEF_JSON,
    UNREVISED_BRIEF_JSON,
    ScriptedLLM,
    _run_pipeline,
)

SELECTION = {
    "applied": [
        {
            "cpg_id": "SYN-HTN-2026-001",
            "title": "Hypertension",
            "version": "1.0",
            "scope": "Adults (age 18+) with essential hypertension",
            "match": {
                "basis": "display-tokens",
                "display": "Essential hypertension",
                "system": "http://snomed.info/sct",
                "code": "59621000",
                "reference": "Condition/cond-1",
            },
        },
        {
            "cpg_id": "SYN-DM2-2026-001",
            "title": "Type 2 Diabetes",
            "version": "1.0",
            "scope": "Adults (age 18+) with type 2 diabetes mellitus",
            "match": {
                "basis": "display-tokens",
                "display": "Type 2 diabetes mellitus",
                "system": "http://snomed.info/sct",
                "code": "44054006",
                "reference": "Condition/cond-2",
            },
        },
    ],
    "not_applied": [
        {"cpg_id": "SYN-DECOY-2026-001", "title": "Decoy",
         "reason": "no-matching-condition"},
    ],
}

BOGUS_SELECTION_BRIEF = json.dumps({
    "patient_reference": "Patient/robert",
    "applicable_cpgs": ["SYN-HTN-2026-001", "SYN-DM2-2026-001"],
    "goals": [], "activities": [], "review_status": "pending",
    "guideline_selection": {"applied": [{"cpg_id": "MODEL-WROTE-THIS"}]},
    "addressed_conditions": [{"display": "Model wrote this too"}],
})


def _payload(**overrides):
    payload = dict(REVISION_PAYLOAD)
    payload["guideline_selection"] = SELECTION
    payload.update(overrides)
    return payload


def test_selection_survives_the_enforcement_retry():
    composer = ScriptedLLM(UNREVISED_BRIEF_JSON, REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(ANALYST_STILL_DETECTED, ANALYST_RESOLVED)

    result = _run_pipeline(_payload(), composer, reviewer, analyst)

    brief = result["planning_brief"]
    assert brief["guideline_selection"] == SELECTION
    # The enforcement retry still ends with the selection in the stored brief.
    assert brief["automated_review"] == {
        "status": "unverified",
        "reason": "recomposed-after-review",
    }
    assert brief["addressed_conditions"] == [
        SELECTION["applied"][0]["match"],
        SELECTION["applied"][1]["match"],
    ]


def test_the_model_cannot_write_the_selection_or_addressed_conditions():
    from acp_writer.nodes import brief_reviewer as brief_reviewer_mod
    from acp_writer.nodes import plan_composer as plan_composer_mod
    from unittest.mock import patch

    composer = ScriptedLLM(BOGUS_SELECTION_BRIEF)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(ANALYST_RESOLVED)
    with patch.object(llm_reasoning, "_store", None), \
         patch.object(llm_reasoning, "_phi_store", None), \
         patch.object(plan_composer_mod, "get_llm", return_value=composer), \
         patch.object(brief_reviewer_mod, "get_llm", return_value=reviewer), \
         patch("acp_writer.nodes.conflict_analyst.get_llm", return_value=analyst), \
         patch.object(llm_reasoning, "TemplateClient", _EmptyTemplateClient):
        result = llm_reasoning._compose_pipeline(_payload())

    brief = result["planning_brief"]
    assert brief["guideline_selection"] == SELECTION
    assert all(
        entry["cpg_id"] != "MODEL-WROTE-THIS"
        for entry in brief["guideline_selection"]["applied"]
    )
    assert brief["addressed_conditions"] == [
        SELECTION["applied"][0]["match"],
        SELECTION["applied"][1]["match"],
    ]


def test_duplicate_match_references_are_collapsed():
    from tests.test_revision_flow import EmptyTemplateClient
    from unittest.mock import patch

    duplicated = json.loads(json.dumps(SELECTION))
    duplicated["applied"][1]["match"]["reference"] = "Condition/cond-1"
    composer = ScriptedLLM(REVISED_BRIEF_JSON)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(ANALYST_RESOLVED)
    with patch.object(llm_reasoning, "_store", None), \
         patch.object(llm_reasoning, "_phi_store", None), \
         patch("acp_writer.nodes.plan_composer.get_llm", return_value=composer), \
         patch("acp_writer.nodes.brief_reviewer.get_llm", return_value=reviewer), \
         patch("acp_writer.nodes.conflict_analyst.get_llm", return_value=analyst), \
         patch.object(llm_reasoning, "TemplateClient", EmptyTemplateClient):
        result = llm_reasoning._compose_pipeline(
            _payload(guideline_selection=duplicated)
        )

    assert result["planning_brief"]["addressed_conditions"] == [
        duplicated["applied"][0]["match"],
    ]


_EmptyTemplateClient = type(
    "EmptyTemplateClient",
    (),
    {"list": lambda self, **_: [], "validate": lambda self, payload: pytest.fail("no template")},
)
