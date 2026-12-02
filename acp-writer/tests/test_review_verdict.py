"""The strict reviewer-verdict parser and the in-place re-ask loop."""
import json
from unittest.mock import MagicMock

import pytest

from acp_writer.review_verdict import READ_AGAIN_MESSAGE, parse_review, run_review


def _obj(**kwargs):
    return json.dumps(kwargs)


@pytest.mark.parametrize("text,status,reason", [
    ("The plan looks fine.", "unverified", "unparseable"),
    ("", "unverified", "unparseable"),
    ("{}", "unverified", "missing-verdict"),
    ('{"verdict": null}', "unverified", "unknown-verdict"),
    ("[]", "unverified", "not-an-object"),
    ('{"verdict": "MAYBE"}', "unverified", "unknown-verdict"),
    ('{"verdict": "REVISE"}', "unverified", "revise-without-issues"),
    ('{"verdict": "REVISE", "issues": []}', "unverified", "revise-without-issues"),
    ('{"verdict": "APPROVE", "issues": ["bad"]}', "unverified", "malformed-issues"),
    ('{"verdict": "APPROVE", "issues": [{}]}', "unverified", "malformed-issues"),
    ('{"verdict": "APPROVE", "issues": [{"severity": "warning"}]}', "unverified", "malformed-issues"),
    ('{"verdict": "APPROVE", "issues": [{"severity": "fatal", "description": "x"}]}', "unverified", "malformed-issues"),
    (_obj(verdict="APPROVE", issues=[]), "approved", None),
    (_obj(verdict="approve"), "approved", None),
    (_obj(verdict="APPROVE", issues=[{"severity": "warning", "description": "w"}]), "approved", None),
    (_obj(verdict="REVISE", issues=[{"severity": "warning", "description": "w"}]), "revise", None),
    ('```json\n{"verdict":"APPROVE","issues":[]}\n```', "approved", None),
    ('```\n{"verdict":"REVISE","issues":[{"severity":"error","description":"d"}]}\n```', "revise", None),
    ('```json\n{"verdict":"APPROVE","issues":[]}', "approved", None),
    ('Here is my review:\n```json\n{"verdict":"APPROVE","issues":[]}\n```', "unverified", "unparseable"),
    (_obj(verdict="REVISE", issues=[{"severity": "error", "description": "d", "resource": 5}]),
     "unverified", "malformed-issues"),
])
def test_parse_table(text, status, reason):
    outcome = parse_review(text)
    assert outcome["status"] == status
    assert outcome["reason"] == reason


def test_approve_with_error_issue_downgrades_to_revise():
    outcome = parse_review(_obj(verdict="APPROVE", issues=[{"severity": "error", "description": "bad"}]))
    assert outcome["status"] == "revise"
    assert outcome["issues"] == [{"severity": "error", "description": "bad", "fix": ""}]


def test_revise_normalises_issues():
    outcome = parse_review(_obj(verdict="REVISE", issues=[{"severity": "error", "description": "bad", "fix": "do x"}]))
    assert outcome["issues"] == [{"severity": "error", "description": "bad", "fix": "do x"}]


def test_reviewer_resource_is_kept_when_present():
    outcome = parse_review(_obj(
        verdict="REVISE",
        issues=[{"severity": "error", "description": "d", "resource": "Observation/1"}]))
    assert outcome["issues"][0]["resource"] == "Observation/1"


def test_reviewer_issue_without_resource_has_no_resource_key():
    outcome = parse_review(_obj(
        verdict="REVISE", issues=[{"severity": "error", "description": "d"}]))
    assert "resource" not in outcome["issues"][0]


def _llm(*contents):
    llm = MagicMock()
    responses = []
    for content in contents:
        response = MagicMock()
        response.content = content
        responses.append(response)
    llm.invoke.side_effect = responses
    return llm


def test_run_review_reasks_twice_then_gives_up():
    llm = _llm("prose", "prose", "prose")
    result = run_review(llm, [{"role": "user", "content": "review"}])
    assert result["status"] == "unverified"
    assert result["attempts"] == 3
    assert llm.invoke.call_count == 3
    second_messages = llm.invoke.call_args_list[1].args[0]
    assert second_messages[-1] == {"role": "user", "content": READ_AGAIN_MESSAGE}


def test_run_review_stops_on_first_readable_response():
    llm = _llm("prose", _obj(verdict="APPROVE"))
    result = run_review(llm, [{"role": "user", "content": "review"}])
    assert result["status"] == "approved"
    assert result["attempts"] == 2
    assert llm.invoke.call_count == 2


def test_run_review_counts_an_exception_as_an_attempt():
    good = MagicMock()
    good.content = _obj(verdict="REVISE", issues=[{"severity": "error", "description": "x"}])
    llm = MagicMock()
    llm.invoke.side_effect = [RuntimeError("secret"), good]
    result = run_review(llm, [{"role": "user", "content": "review"}])
    assert result["status"] == "revise"
    assert result["attempts"] == 2
