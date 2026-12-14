"""A3 evidence must be complete, current and bound to its deployment/candidate."""
import copy
import datetime as dt
import importlib.util
from pathlib import Path

import unittest

spec = importlib.util.spec_from_file_location(
    "gateway_evidence", Path(__file__).resolve().parents[2] / "tests/security/gateway-evidence.py")
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)
SHA = "a" * 40


def valid_report():
    now = dt.datetime.now(dt.timezone.utc)
    return {
        "schemaVersion": 1, "passed": True, "namespace": "a3-fixture", "environment": "kind",
        "candidateSHA": SHA, "gatewayVersion": "0.1.12",
        "controllerImage": "quay.io/carewright/carewright-operator:a3-aaaaaaa",
        "startedAt": (now - dt.timedelta(minutes=12)).isoformat(), "completedAt": now.isoformat(),
        "rows": [{"id": key, "passed": True, "observed": "synthetic"} for key in evidence.ROWS],
    }


class GatewayEvidenceTest(unittest.TestCase):
    def test_complete_report(self):
        self.assertEqual(len(list(evidence.validate(valid_report(), "a3-fixture", "kind", SHA))), 7)

    def test_rejects_unproven_acceptance(self):
        changes = [
            lambda r: r.update(passed=False),
            lambda r: r.update(namespace="another-namespace"),
            lambda r: r.update(environment="openshift"),
            lambda r: r.update(candidateSHA="b" * 40),
            lambda r: r.update(gatewayVersion="0.1.3"),
            lambda r: r["rows"].pop(),
            lambda r: r["rows"][0].update(passed=False),
            lambda r: r["rows"][0].update(passed="true"),
            lambda r: r["rows"].__setitem__(1, copy.deepcopy(r["rows"][0])),
            lambda r: r.update(startedAt=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=2)).isoformat()),
            lambda r: r.update(completedAt=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(hours=1)).isoformat()),
            lambda r: r.update(startedAt="not-a-date"),
        ]
        for index, change in enumerate(changes):
            with self.subTest(case=index):
                report = valid_report()
                change(report)
                with self.assertRaises((ValueError, TypeError)):
                    evidence.validate(report, "a3-fixture", "kind", SHA)


if __name__ == "__main__":
    unittest.main()
