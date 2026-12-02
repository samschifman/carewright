"""F13: meaningful conflict-path functions must carry @mlflow.trace.

AGENTS.md requires every function doing meaningful work (data transformations,
external calls) to be traced. These conflict read-back / provenance / normalize
functions were previously untraced. ``mlflow.trace`` marks the wrapped callable
with ``__mlflow_traced__`` — assert it is present.
"""

from acp_writer.planning_brief import coerce_conflicts
from acp_writer.automation_policy import load_automation_policy, validate_automation_policy
from acp_writer.services.ai_transparency import (
    build_conflict_provenance,
    plan_conflict_from_provenance,
)
from acp_writer.services.artifact_resolver import (
    _automation_view_from_entry,
    enrich_run_detail,
    plan_activity_from_entry,
    plan_conflict_from_entry,
    plan_goal_from_entry,
)
from acp_writer.services.bff import (
    _automation_view_from_fhir_extension,
    _extract_view_from_bundle,
    _library_ready,
    _list_published_keys,
    _process_notification_artifact,
    _reconcile_downstream,
    _register_cpg_inventory,
    _registration_retry_round,
)
from acp_writer.nodes.fhir_server_writer import _read_on_server
from acp_writer.review_verdict import parse_review, run_review
from acp_writer.services.automation_publisher import (
    AutomationPublisher,
)


def test_conflict_functions_are_traced():
    for fn in (
        coerce_conflicts,
        build_conflict_provenance,
        plan_conflict_from_provenance,
        plan_conflict_from_entry,
        plan_goal_from_entry,
        plan_activity_from_entry,
        _automation_view_from_entry,
        enrich_run_detail,
        _automation_view_from_fhir_extension,
        _extract_view_from_bundle,
        load_automation_policy,
        validate_automation_policy,
        run_review,
        parse_review,
        _reconcile_downstream,
        _list_published_keys,
        _register_cpg_inventory,
        _library_ready,
        _registration_retry_round,
        _process_notification_artifact,
        _read_on_server,
        AutomationPublisher._provenance_candidates,
        AutomationPublisher._collect_provenances,
        AutomationPublisher._complete_recovered_ids,
    ):
        assert getattr(fn, "__mlflow_traced__", False) or getattr(fn, "__trace_safe__", False), f"{fn.__name__} is not traced"
