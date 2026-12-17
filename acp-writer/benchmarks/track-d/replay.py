"""Run the production composition node against frozen synthetic evidence."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acp_writer.nodes import plan_composer
from acp_writer.nodes.condition_scanner import condition_scanner
from cpg_contracts.recommendations import RecommendationBundle
from prompt_eval.models import CaseResult, StageSummary
from prompt_eval.security import traced

HERE = Path(__file__).resolve().parent


def read_case():
    return json.loads((HERE / "case.json").read_text())


def cited_ids(plan):
    ids = set()
    for item in plan["goals"] + plan["activities"]:
        ids.update(item.get("source_recommendation_ids") or [])
        if item.get("source_recommendation_id"):
            ids.add(item["source_recommendation_id"])
    return ids


class WriterReplay:
    def __init__(self, evidence_root):
        self.evidence_root = evidence_root

    @traced
    def execute(self, case, repetition, capture):
        data = {}
        for name, source in read_case()["sources"].items():
            root = HERE if source.get("local") else self.evidence_root
            path = root / source["path"]
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != case.source_digests[name]:
                raise ValueError(f"Evidence digest mismatch for {name}")
            if path.suffix == ".json":
                data[name] = json.loads(raw)

        bundle = RecommendationBundle.model_validate(data["recommendations"])
        recommendations = [rec.model_dump(mode="json") for rec in bundle.recommendations]
        state = condition_scanner({"ips_bundle": data["ips"]})
        state.update(
            applicable_cpgs=[{"cpg_id": bundle.source_cpg}],
            recommendations=recommendations,
            dmn_results=data["dmn_audit"],
        )

        requested = set()

        def invoke(messages):
            user_prompt = next(message["content"] for message in messages if message["role"] == "user")
            requested.update(rec.id for rec in bundle.recommendations if rec.id in user_prompt)
            response = {"content": json.dumps(data["sample"])}
            with capture.attempt({"messages": messages}) as attempt:
                attempt.response(response)
            return SimpleNamespace(**response)

        with patch.object(plan_composer, "get_llm", return_value=SimpleNamespace(invoke=invoke)):
            result = plan_composer.plan_composer(state)
        brief = result["planning_brief"]
        if result.get("brief_parse_failed"):
            raise ValueError("Production composer rejected the scripted response")
        delivered = {rec.id for rec in bundle.recommendations}
        cited = cited_ids(brief)
        findings = {
            "composer_input_recommendation_ids": sorted(delivered),
            "composer_input_ids_absent_from_prompt": sorted(delivered - requested),
            "prompt_ids_without_draft_links": sorted(requested - cited),
            "draft_ids_missing_from_bundle": sorted(cited - delivered),
            "patient_reference_matches": brief["patient_reference"] == state["patient_reference"],
            "human_assessment": "pending independent source review",
            "live_retrieval": "bypassed with frozen input",
            "revision": "unexercised",
        }
        return CaseResult(
            case_id=case.case_id,
            metrics={"unresolved_recommendation_links": len(cited - delivered)},
            findings=findings,
            artifacts={"inputs": data, "planning-brief": brief},
            expected_count=1,
            produced_count=1,
            accounted_count=1,
            known_limitations=(
                "Scripted provider output. No live inference.",
                "Frozen expected DMN audit. No DMN execution in this adapter.",
                "ID checks measure traceability only.",
            ),
        )

    @traced
    def validate(self, record):
        return record.findings["patient_reference_matches"]

    @traced
    def summarize(self, records):
        return StageSummary(metrics={"usable_replays": sum(r.usable for r in records)})


def adapters(stages):
    stage, = stages
    return {stage.name: WriterReplay(Path(stage.parameters["evidence_root"]))}
