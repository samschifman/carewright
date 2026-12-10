"""Notification rejections must reach the run as a warning with codes only."""

from cpg_ingester.services.sonataflow_client import map_to_run_detail


def test_notification_errors_become_a_codes_only_warning():
    detail = map_to_run_detail({
        "id": "run-1",
        "workflowdata": {
            "notificationResult": {
                "errors": [
                    {"type": "dmn", "error": "decision-engine-unavailable"},
                    {"type": "bpmn", "error": "template-invalid"},
                ],
            },
        },
    })

    warnings = [w for w in detail["warnings"] if w["type"] == "notification"]
    assert len(warnings) == 1
    assert "rejected 2 delivered artifact(s)" in warnings[0]["message"]
    assert "dmn:decision-engine-unavailable" in warnings[0]["message"]
    assert "bpmn:template-invalid" in warnings[0]["message"]


def test_no_notification_errors_means_no_warning():
    detail = map_to_run_detail({
        "id": "run-2",
        "workflowdata": {"notificationResult": {"errors": []}},
    })

    assert "warnings" not in detail
