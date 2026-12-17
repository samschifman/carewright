"""Keep the retained evaluation harness independent of retired deployments."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SLICE = yaml.safe_load((ROOT / "compose.slice.yml").read_text())
EXPECTED_SERVICES = {
    "medplum-postgres", "medplum-redis", "medplum-server", "medplum-loader",
    "kogito", "litellm", "mlflow", "acp-writer", "automation", "artifact-store",
}
RETIRED_PATHS = (
    "compose.yml", "compose.orchestrated.yml", "compose.acp-dev.yml",
    "scripts/demo-up.sh", "scripts/demo-down.sh", "scripts/demo-backup.sh",
    "scripts/demo-common.sh", "scripts/render-workflows-for-compose.py",
)


def test_full_system_compose_entrypoints_are_retired():
    for name in RETIRED_PATHS:
        assert not (ROOT / name).exists(), f"Retired deployment returned: {name}"


def test_slice_is_standalone_and_contains_only_evaluation_services():
    assert set(SLICE) == {"services", "volumes"}
    assert set(SLICE["services"]) == EXPECTED_SERVICES
    for service in SLICE["services"].values():
        assert "extends" not in service
        assert "profiles" not in service
        assert set(service.get("depends_on", {})) <= EXPECTED_SERVICES


def test_slice_build_inputs_and_named_volumes_exist():
    for service in SLICE["services"].values():
        if build := service.get("build"):
            assert (ROOT / build["context"] / build["dockerfile"]).is_file()
        targets = []
        for mount in service.get("volumes", []):
            source, target, *_ = mount.split(":")
            targets.append(target)
            if not source.startswith("."):
                assert source in SLICE["volumes"], f"Undeclared volume: {source}"
        assert len(targets) == len(set(targets)), "Duplicate mount targets"


def test_every_slice_host_listener_is_loopback_only():
    for name, service in SLICE["services"].items():
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:"), f"Non-loopback {name} port: {port}"
    assert SLICE["services"]["automation"]["ports"] == ["127.0.0.1:8096:8080"]


def test_slice_automation_caller_and_receiver_use_the_same_credential():
    writer = SLICE["services"]["acp-writer"]["environment"]
    automation = SLICE["services"]["automation"]["environment"]
    assert writer["AUTOMATION_SERVICE_URL"] == "http://automation:8080"
    assert writer["AUTOMATION_SERVICE_TOKEN"] == automation["AUTOMATION_SERVICE_TOKEN"]
    assert writer["AUTOMATION_SERVICE_TOKEN"].startswith("${AUTOMATION_SERVICE_TOKEN:-")
    assert writer["LITELLM_API_KEY"] == "${SLICE_LLM_API_KEY:?SLICE_LLM_API_KEY must be set}"
    assert SLICE["services"]["litellm"]["environment"]["OPENAI_API_KEY"] == "${OPENAI_API_KEY:?OPENAI_API_KEY must be set}"
    assert "APPROVAL_SIGNING_KEY" not in automation
    assert "SESSION_SIGNING_KEY" not in automation


def test_slice_state_and_tracing_configuration_are_preserved():
    writer = SLICE["services"]["acp-writer"]
    assert writer["environment"]["ACP_JOB_STORE_DIR"] == "/data/jobs"
    assert writer["environment"]["ACP_RUN_ARTIFACT_DIR"] == "/slice-run/careplans"
    assert "acp-job-data:/data/jobs" in writer["volumes"]
    assert "./working/slice-run:/slice-run" in writer["volumes"]
    for name in ("acp-writer", "automation"):
        assert SLICE["services"][name]["environment"]["MLFLOW_TRACKING_URI"] == "http://mlflow:5000"
    assert "slice-mlflow-data:/mlflow" in SLICE["services"]["mlflow"]["volumes"]


def test_active_instructions_and_launchers_do_not_use_retired_entrypoints():
    paths = [ROOT / name for name in ("README.md", "CONTRIBUTING.md", "AGENTS.md")]
    paths += list((ROOT / "docs").rglob("*.md"))
    paths += list((ROOT / "scripts").glob("*.sh"))
    paths += list((ROOT / "scripts").glob("*.py"))
    paths += list((ROOT / ".github" / "workflows").glob("*.yml"))
    paths += [ROOT / name / "README.md" for name in ("acp-writer", "cpg-ingester", "mock-EHR", "platform")]
    paths += [ROOT / "platform" / "mlflow" / "README.md", ROOT / "website" / "index.html"]
    for path in paths:
        # The migration note intentionally names removed files and old backups.
        if path == ROOT / "docs" / "deployment-migration.md":
            continue
        content = path.read_text()
        for name in RETIRED_PATHS:
            assert name not in content, f"{path.relative_to(ROOT)} still refers to {name}"
            if name.startswith("scripts/"):
                assert Path(name).name not in content, f"{path.relative_to(ROOT)} still refers to {name}"
