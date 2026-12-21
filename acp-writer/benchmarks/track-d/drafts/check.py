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
ages.update({
    "gout-flare": 51, "gout-titrate": 63, "gout-maintain": 59,
    "oa-clinical": 45, "oa-exercise": 67, "acr-69": 55, "acr-70": 55,
    "egfr-new": 61, "postural-missing": 74, "postural-drop": 78,
})
reserved = {
    "crc-selective", "crc-disagreement", "acr-69", "acr-70",
    "egfr-new", "postural-missing", "postural-drop",
}
if not __debug__:
    raise RuntimeError("Fixture checks require assertions enabled")
assert set(ages) == {p.parent.name for p in root.glob("*/case.json")}
for name in ([sys.argv[2]] if len(sys.argv) > 2 else ages):
    folder = root / name
    case = json.loads((folder / "case.json").read_text())
    assert case["revision"] == pin and case["case_id"] == name
    held = name in reserved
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
    if not held:
        assert cpgs.isdisjoint({"nice-ng203", "nice-ng136"})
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
    expected = {
        "acr-69": [(69, "mg/mmol")], "acr-70": [(70, "mg/mmol")],
        "egfr-new": [(54, "mL/min/1.73 m²")],
        "gout-flare": [(330, "µmol/L")], "gout-titrate": [(360, "µmol/L")],
        "gout-maintain": [(310, "µmol/L")],
        "postural-drop": [(v, "mmHg") for v in (142, 84, 130, 74)],
    }
    if name in expected:
        assert [(f["valueQuantity"]["value"], f["valueQuantity"]["unit"])
                for f in facts[:-1]] == expected[name]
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
