"""C9 / D16: units are preserved, compared and withheld, never guessed."""

import json
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from acp_writer.api import _parse_dmn_metadata
from acp_writer.nodes.dmn_executor import (
    _extract_input_value,
    _extract_temporal,
    dmn_executor,
)
from acp_writer.planning_brief import DMNAuditEntry
from acp_writer.review_findings import collect_findings
from acp_writer.services.artifact_resolver import enrich_run_detail
from acp_writer.tools.bundle_inventory import build_bundle_inventory
from acp_writer.tools.ips_extractor import _extract_obs_value
from acp_writer.tools.temporal_index import build_temporal_index
from acp_writer.tools.units import (
    UCUM,
    reset_conversions,
    resolve_unit,
)
from cpg_contracts import DecisionVariable, Extraction

UNITS = Path(__file__).parent / "fixtures" / "dmn" / "units"
LOINC_SBP = "http://loinc.org|8480-6"


def _load(name: str) -> dict:
    return json.loads((UNITS / name).read_text())


@pytest.fixture(autouse=True)
def clear_conversions():
    reset_conversions()
    yield
    reset_conversions()


class TestObsValuePreserved:
    def test_quantity_keeps_display_unit_ucum_code_and_system(self):
        value, unit, unit_code, unit_system = _extract_obs_value({
            "valueQuantity": {
                "value": 130, "unit": "mmHg", "system": UCUM, "code": "mm[Hg]",
            }
        })
        assert (value, unit, unit_code, unit_system) == (130, "mmHg", "mm[Hg]", UCUM)

    def test_display_only_quantity(self):
        value, unit, unit_code, unit_system = _extract_obs_value({
            "valueQuantity": {"value": 130, "unit": "mm[Hg]"},
        })
        assert (value, unit, unit_code, unit_system) == (130, "mm[Hg]", None, None)

    def test_non_quantity_values_have_no_unit(self):
        assert _extract_obs_value({"valueString": "x"}) == ("x", None, None, None)


class TestResolveUnit:
    def test_match_by_ucum_code(self):
        r = resolve_unit(130, unit="mmHg", unit_code="mm[Hg]", unit_system=UCUM,
                         expected="mm[Hg]")
        assert r["status"] == "match"
        assert r["value"] == 130

    def test_match_by_display_unit(self):
        r = resolve_unit(130, unit="mm[Hg]", expected="mm[Hg]")
        assert r["status"] == "match"

    def test_unsupported_withholds(self):
        r = resolve_unit(17.3, unit="kPa", unit_code="kPa", unit_system=UCUM,
                         expected="mm[Hg]", code_token=LOINC_SBP)
        assert r["status"] == "unsupported"
        assert r["value"] is None
        assert r["source_unit"] == "kPa"
        assert r["expected_unit"] == "mm[Hg]"

    def test_missing_source_unit_withholds(self):
        r = resolve_unit(130, unit=None, expected="mm[Hg]")
        assert r["status"] == "unsupported"
        assert r["value"] is None

    def test_non_numeric_under_a_declared_unit_withholds(self):
        r = resolve_unit(True, unit="mm[Hg]", expected="mm[Hg]")
        assert r["status"] == "not-numeric"
        assert r["value"] is None

    def test_no_declared_unit_passes_value_as_recorded(self):
        r = resolve_unit(130, unit="mmHg", unit_code="mm[Hg]", unit_system=UCUM,
                         expected=None)
        assert r["status"] == "not-declared"
        assert r["value"] == 130
        assert r["source_unit"] == "mm[Hg]"

    def test_converted_only_with_the_configured_file(self, monkeypatch):
        assert resolve_unit(
            180, unit="cm", unit_code="cm", unit_system=UCUM,
            expected="m", code_token="http://example.org|body-length",
        )["status"] == "unsupported"

        monkeypatch.setenv("ACP_UNIT_CONVERSIONS_FILE", str(UNITS / "conversions.json"))
        reset_conversions()
        r = resolve_unit(
            180, unit=None, unit_code="cm", unit_system=UCUM,
            expected="m", code_token="http://example.org|body-length",
        )
        assert r["status"] == "converted"
        assert r["value"] == pytest.approx(1.8)

    def test_a_listed_pair_only_converts_for_its_listed_code(self, monkeypatch):
        monkeypatch.setenv("ACP_UNIT_CONVERSIONS_FILE", str(UNITS / "conversions.json"))
        reset_conversions()
        r = resolve_unit(
            180, unit="cm", unit_code="cm", unit_system=UCUM,
            expected="m", code_token="http://loinc.org|8302-2",
        )
        assert r["status"] == "unsupported"

    def test_malformed_conversions_file_fails_loudly(self, tmp_path, monkeypatch):
        bad = tmp_path / "conversions.json"
        bad.write_text('{"conversions": [{"code": "*", "from": "cm"}]}')
        monkeypatch.setenv("ACP_UNIT_CONVERSIONS_FILE", str(bad))
        reset_conversions()
        with pytest.raises(ValueError):
            resolve_unit(1, unit="cm", expected="m")


class TestContract:
    def test_decision_variable_accepts_a_unit(self):
        var = DecisionVariable(name="SBP", type="number", unit="mm[Hg]")
        assert var.unit == "mm[Hg]"

    def test_extraction_unit_must_be_a_non_empty_string(self):
        with pytest.raises(ValueError):
            Extraction(function="observations_in_window",
                       params={"code": LOINC_SBP, "duration": "P1Y", "unit": ""})
        assert Extraction(
            function="observations_in_window",
            params={"code": LOINC_SBP, "duration": "P1Y", "unit": "mm[Hg]"},
        ).params["unit"] == "mm[Hg]"

    def test_dmn_unit_annotation_is_parsed_and_not_a_code(self):
        summary = _parse_dmn_metadata((UNITS / "unit-metric-check.dmn").read_text())
        assert summary.inputs[0].unit == "mm[Hg]"
        assert summary.inputs[0].codes is None


class TestExecutorUnits:
    def test_matching_ucum_code_passes_the_value(self):
        value, _, audit = _extract_input_value(
            _load("ips-ucum-code.json"), "Metric Value", "number", {},
            codes=[LOINC_SBP], unit="mm[Hg]",
        )
        assert value == 130
        assert audit["unit_status"] == "match"

    def test_display_only_unit_matches(self):
        value, _, audit = _extract_input_value(
            _load("ips-display-only.json"), "Metric Value", "number", {},
            codes=[LOINC_SBP], unit="mm[Hg]",
        )
        assert value == 130
        assert audit["unit_status"] == "match"

    def test_unsupported_unit_withholds_and_the_engine_never_sees_the_value(self):
        """Exit test: unsupported units."""
        bundle = _load("ips-other-unit.json")
        value, _, audit = _extract_input_value(
            bundle, "Metric Value", "number", {}, codes=[LOINC_SBP],
            unit="mm[Hg]",
        )
        assert value is None
        assert audit["unit_status"] == "unsupported"
        assert audit["degraded"] is True

        @patch("acp_writer.nodes.dmn_executor.get_evaluation_client")
        def run(mock_factory):
            client = mock_factory.return_value
            client.evaluate.return_value = {"Band": "high"}
            result = dmn_executor({
                "ips_bundle": bundle,
                "applicable_dmn_models": [{
                    "id": "unit-metric-check", "name": "Unit Metric Check",
                    "source_cpg": "CPG-A",
                    "inputs": [{
                        "name": "Metric Value", "type": "number",
                        "codes": [LOINC_SBP], "unit": "mm[Hg]",
                    }],
                }],
                "dmn_dependency_graph": [["unit-metric-check"]],
            })
            client.evaluate.assert_called_once_with("unit-metric-check", {})
            assert result["dmn_results"][0]["inputs"] == {}
            assert result["dmn_results"][0]["input_resolution"]["Metric Value"][
                "unit_status"
            ] == "unsupported"

        run()

    def test_converted_value_uses_the_configured_file(self, monkeypatch):
        monkeypatch.setenv("ACP_UNIT_CONVERSIONS_FILE", str(UNITS / "conversions.json"))
        reset_conversions()
        value, _, audit = _extract_input_value(
            _load("ips-length-cm.json"), "Body Length", "number", {},
            codes=["http://example.org|body-length"], unit="m",
        )
        assert value == pytest.approx(1.8)
        assert audit["unit_status"] == "converted"

    def test_no_declared_unit_passes_the_recorded_value(self):
        value, _, audit = _extract_input_value(
            _load("ips-ucum-code.json"), "Metric Value", "number", {},
            codes=[LOINC_SBP],
        )
        assert value == 130
        assert audit["unit_status"] == "not-declared"
        assert audit["observation_backed"] is True

    @pytest.mark.parametrize("coded_input", [True, False])
    def test_unitless_observation_is_included_in_the_undeclared_unit_advisory(self, coded_input):
        bundle = _load("ips-no-unit.json")
        with patch("acp_writer.tools.terminology_lookup.find_candidates", return_value=[]):
            value, _, audit = _extract_input_value(
                bundle, "Systolic BP", "number", {},
                codes=[LOINC_SBP] if coded_input else None,
                inventory=build_bundle_inventory(bundle),
            )
        assert value == 130
        assert audit["source_unit"] is None
        findings = collect_findings(
            bundle=None,
            brief={"dmn_audit_trail": [{
                "model_id": "unitless-observation",
                "input_resolution": {"Systolic BP": audit},
            }]},
            workflow_data={},
        )
        undeclared = [f for f in findings if f["code"] == "unit-undeclared"]
        assert len(undeclared) == 1
        assert undeclared[0]["detail"] == ["Systolic BP=130 no-unit"]

    def test_declared_unit_input_filled_by_a_prior_output_is_withheld(self):
        prior = {"m1": {"Metric Value": 130}}
        value, _, audit = _extract_input_value(
            {}, "Metric Value", "number", prior,
            source_cpg="CPG-A", prior_sources={"m1": "CPG-A"}, unit="mm[Hg]",
        )
        assert value is None
        assert audit["unit_status"] == "unsupported"
        assert audit["reason"] == "prior-output-has-no-unit"


class TestTemporalUnits:
    @pytest.mark.parametrize("declared_unit", ["mm[Hg]", None])
    def test_default_rate_window_keeps_the_same_baseline_as_an_explicit_year(self, declared_unit):
        bundle = _load("ips-ucum-code.json")
        followup = bundle["entry"][-1]["resource"]
        baseline = deepcopy(followup)
        reference_date = date(2026, 6, 1)
        baseline.update(
            id="baseline",
            effectiveDateTime=(reference_date - timedelta(days=362)).isoformat(),
        )
        baseline["valueQuantity"]["value"] = 120
        followup["effectiveDateTime"] = reference_date.isoformat()
        bundle["entry"].append({"resource": baseline})
        index = build_temporal_index(bundle)
        implicit = _extract_temporal(
            bundle, {"function": "rate_of_change", "params": {"code": LOINC_SBP}},
            index, reference_date, declared_unit=declared_unit,
        )
        explicit = _extract_temporal(
            bundle, {"function": "rate_of_change", "params": {"code": LOINC_SBP, "duration": "P1Y"}},
            index, reference_date, declared_unit=declared_unit,
        )
        assert implicit == explicit
        assert implicit[0] == pytest.approx(10.1)
        assert len(implicit[1]) == 2
        assert len(implicit[2]["observed"]) == 2

    def test_observations_in_window_inherits_the_input_unit(self):
        bundle = _load("ips-ucum-code.json")
        value, _, audit = _extract_temporal(
            bundle,
            {"function": "observations_in_window",
             "params": {"code": LOINC_SBP, "duration": "P12M"}},
            build_temporal_index(bundle),
            "2026-06-01",
            declared_unit="mm[Hg]",
        )
        assert value and value[0]["value"] == 130
        assert audit["unit_status"] == "match"

    def test_inherited_unit_withholds_on_an_unsupported_observation(self):
        bundle = {
            "entry": [{
                "resource": {
                    "resourceType": "Observation", "id": "o1", "status": "final",
                    "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
                    "effectiveDateTime": "2026-01-01T00:00:00Z",
                    "valueQuantity": {
                        "value": 17.3, "unit": "kPa", "system": UCUM, "code": "kPa",
                    },
                },
            }],
        }
        value, refs, audit = _extract_temporal(
            bundle,
            {"function": "observations_in_window",
             "params": {"code": LOINC_SBP, "duration": "P12M"}},
            build_temporal_index(bundle),
            "2026-06-01",
            declared_unit="mm[Hg]",
        )
        assert value is None
        assert refs == []
        assert audit["unit_status"] == "unsupported"
        assert audit["excluded_observations"] == 1

    def test_observation_count_with_a_declared_unit_withholds_on_a_mixed_observation(self):
        bundle = _load("ips-mixed-sbp.json")
        value, _, audit = _extract_temporal(
            bundle,
            {"function": "observation_count",
             "params": {"code": "http://loinc.org|8462-4", "duration": "P12M",
                        "unit": "mm[Hg]"}},
            build_temporal_index(bundle),
            "2026-06-01",
        )
        assert value is None
        assert audit["unit_status"] == "unsupported"

    def test_observation_count_without_a_declared_unit_counts_toward_the_finding(self):
        bundle = _load("ips-ucum-code.json")
        value, _, audit = _extract_temporal(
            bundle,
            {"function": "observation_count",
             "params": {"code": LOINC_SBP, "duration": "P12M",
                        "threshold": 120, "comparator": "ge"}},
            build_temporal_index(bundle),
            "2026-06-01",
            declared_unit="mm[Hg]",
        )
        # A count has no quantity unit; the input-level unit is not applicable.
        assert value == 1
        assert audit["unit_status"] == "not-applicable"

    def test_threshold_extraction_without_unit_is_undeclared(self):
        bundle = _load("ips-ucum-code.json")
        value, _, audit = _extract_temporal(
            bundle,
            {"function": "consecutive_above",
             "params": {"code": LOINC_SBP, "threshold": 120}},
            build_temporal_index(bundle),
            "2026-06-01",
        )
        assert value == 1
        assert audit["unit_status"] == "not-declared"
        assert audit["observation_backed"] is True


AUDIT = [{
    "model_id": "unit-metric-check",
    "model_name": "Unit Metric Check",
    "source_cpg": "CPG-A",
    "inputs": {"Metric Value": 130},
    "outputs": {"Band": "high"},
    "input_resolution": {
        "Metric Value": {
            "match_basis": "decision_variable_codes",
            "unit_status": "not-declared",
            "source_value": 130,
            "source_unit": "mm[Hg]",
            "expected_unit": None,
            "observation_backed": True,
            "observed": ["130 mm[Hg]"],
        }
    },
}]


class TestFindings:
    def test_undeclared_units_are_one_aggregated_advisory_finding(self):
        findings = collect_findings(
            bundle=None, brief={"dmn_audit_trail": AUDIT}, workflow_data={},
        )
        undeclared = [f for f in findings if f["code"] == "unit-undeclared"]
        assert len(undeclared) == 1
        assert undeclared[0]["severity"] == "advisory"
        assert undeclared[0]["detail"] == ["Metric Value=130 mm[Hg]"]

    def test_unsupported_unit_is_an_advisory_finding_per_input(self):
        audit = [{
            **AUDIT[0],
            "inputs": {},
            "input_resolution": {"Metric Value": {
                "unit_status": "unsupported",
                "source_unit": "kPa",
                "expected_unit": "mm[Hg]",
            }},
        }]
        findings = collect_findings(
            bundle=None, brief={"dmn_audit_trail": audit}, workflow_data={},
        )
        unsupported = [f for f in findings if f["code"] == "unit-unsupported"]
        assert len(unsupported) == 1
        assert unsupported[0]["severity"] == "advisory"
        assert unsupported[0]["subject"] == {
            "model_id": "unit-metric-check", "input": "Metric Value",
        }
        assert unsupported[0]["detail"] == ["source:kPa", "expected:mm[Hg]"]

    def test_audit_entry_keeps_the_input_resolution(self):
        entry = DMNAuditEntry.model_validate({
            "model_id": "m", "model_name": "M", "inputs": {"Metric Value": 130},
            "outputs": {}, "input_resolution": AUDIT[0]["input_resolution"],
            "timestamp": "2026-01-01T00:00:00Z",
        })
        assert entry.input_resolution["Metric Value"]["unit_status"] == "not-declared"


class TestView:
    def test_decisions_view_maps_inputs_and_units(self):
        detail = {
            "workflowData": {
                "composerData": {"planning_brief": {
                    "goals": [], "activities": [], "dmn_audit_trail": AUDIT,
                }},
            }
        }
        out = enrich_run_detail(detail, phi_store=None, artifacts_store=None)
        decision = out["decisions"][0]
        assert decision["modelId"] == "unit-metric-check"
        assert decision["status"] == "evaluated"
        assert decision["inputs"] == [{
            "name": "Metric Value",
            "value": 130,
            "sourceValue": 130,
            "sourceUnit": "mm[Hg]",
            "expectedUnit": None,
            "unitStatus": "not-declared",
        }]
