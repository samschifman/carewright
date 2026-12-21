"""Offline fixture assertions and optional literal PlanningBrief diagnostics."""
import hashlib
import json
import sys
from pathlib import Path

from cpg_contracts.recommendations import RecommendationBundle

root = Path(__file__).parent
checkout = Path(sys.argv[1])
pin = json.loads((root.parent / "case.json").read_text())["revision"]
ages = {"crc-fit": 58, "crc-selective": 76, "crc-disagreement": 47,
        "bp-confirm": 52, "hdl-low": 44}
for name in ([sys.argv[2]] if len(sys.argv) > 2 else ages):
    folder = root / name
    case = json.loads((folder / "case.json").read_text())
    assert case["revision"] == pin and case["case_id"] == name
    held = name in {"crc-selective", "crc-disagreement"}
    assert case["split"] == ("proposed-holdout" if held else "tuning")
    ids, cpgs, data = set(), set(), {}
    for key, source in case["sources"].items():
        path = (folder if source.get("local") else checkout) / source["path"]
        raw = path.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == source["sha256"], path
        if path.suffix == ".json":
            data[key] = json.loads(raw)
        if key.startswith("recommendations"):
            bundle = RecommendationBundle.model_validate(data[key])
            cpgs.add(bundle.source_cpg)
            for rec in bundle.recommendations:
                assert rec.source_cpg == bundle.source_cpg and rec.id not in ids
                ids.add(rec.id)
    assert len(cpgs) == (2 if name == "crc-disagreement" else 1) and ids
    patient, *facts = [e["resource"] for e in data["ips"]["entry"]]
    ref = "Patient/" + name
    assert patient["resourceType"] == "Patient" and patient["id"] == name
    assert patient["birthDate"] == f"{2026 - ages[name]}-01-01"
    assert all(f["subject"]["reference"] == ref for f in facts)
    audit = data["dmn_audit"]
    if name == "hdl-low":
        row, = audit
        assert row["inputs"] == {"HDL Cholesterol": facts[0]["valueQuantity"]["value"]}
        assert row["inputs"]["HDL Cholesterol"] == 39 and row["outputs"] == {"Category": "Low"}
        assert row["fhir_references"] == ["Observation/" + facts[0]["id"]]
    else:
        assert audit == [] and facts[-1]["valueString"]
    if name == "bp-confirm":
        assert [f["valueQuantity"]["value"] for f in facts[:2]] == [148, 92]
    if len(sys.argv) == 4:
        plan = json.loads(Path(sys.argv[3]).read_text())
        assert plan["patient_reference"] == ref
        assert plan["dmn_audit_trail"] == audit
        cited = set()
        for item in plan["goals"] + plan["activities"]:
            cited.update(item.get("source_recommendation_ids") or [])
            if item.get("source_recommendation_id"):
                cited.add(item["source_recommendation_id"])
        print("Unresolved", sorted(cited - ids), "Unlinked", sorted(ids - cited))
    print(name, "checked")
