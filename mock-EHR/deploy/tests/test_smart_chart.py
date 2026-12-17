"""Preserve EHR SMART configuration checks without legacy shell wrappers."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "chart"
WRITER = "https://writer.example.test"


@pytest.fixture(scope="module")
def helm():
    binary = shutil.which("helm")
    if binary is None:
        pytest.skip("Helm is required for offline prerequisite-chart checks")
    return binary


def render(helm, *settings):
    command = [helm, "template", "ehr", str(CHART), "--namespace", "test"]
    for name, value in settings:
        escaped = value.replace(",", "\\,")
        command.extend(["--set-string", f"{name}={escaped}"])
    return subprocess.run(command, capture_output=True, text=True, timeout=30)


def objects(result):
    assert result.returncode == 0, result.stderr
    return [obj for obj in yaml.safe_load_all(result.stdout) if obj]


def config(manifests):
    cm = next(obj for obj in manifests if obj["kind"] == "ConfigMap" and "config.json" in obj.get("data", {}))
    return json.loads(cm["data"]["config.json"])


def loader_env(manifests):
    job = next(obj for obj in manifests if obj["kind"] == "Job")
    return {item["name"]: item.get("value", item.get("valueFrom"))
            for item in job["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_unconfigured_browser_allowlist_is_closed(helm):
    manifests = objects(render(helm))
    assert config(manifests)["smartRedirectOrigins"] == ""


@pytest.mark.parametrize("origin", [WRITER, WRITER + "/"])
def test_loader_and_browser_share_the_explicit_writer_origin(helm, origin):
    manifests = objects(render(helm, ("acpWriterOrigin", origin)))
    env = loader_env(manifests)
    assert env["ACP_WRITER_LAUNCH_URI"] == WRITER + "/api/v1/launch"
    assert env["ACP_WRITER_REDIRECT_URI"] == WRITER + "/api/v1/launch/callback"
    assert config(manifests)["smartRedirectOrigins"] == WRITER


def test_extra_redirect_origins_must_include_the_writer(helm):
    origins = WRITER + ",http://localhost:3001"
    manifests = objects(render(helm, ("acpWriterOrigin", WRITER),
                               ("mockEhrApp.smartRedirectOrigins", origins)))
    assert config(manifests)["smartRedirectOrigins"] == origins
    rejected = render(helm, ("acpWriterOrigin", WRITER),
                      ("mockEhrApp.smartRedirectOrigins", "https://other.example.test"))
    assert rejected.returncode != 0
    assert "must include the writer origin" in rejected.stderr


def test_redirect_config_changes_roll_the_ehr_ui(helm):
    def checksum(origin):
        manifests = objects(render(helm, ("acpWriterOrigin", origin)))
        deployment = next(obj for obj in manifests if obj["kind"] == "Deployment"
                          and obj["metadata"]["name"].endswith("-mock-ehr-app"))
        return deployment["spec"]["template"]["metadata"]["annotations"]["checksum/config"]

    assert checksum(WRITER) != checksum("https://other-writer.example.test")


def test_client_secret_is_not_mounted_or_injected_into_a_ui(helm):
    manifests = objects(render(helm, ("acpWriterOrigin", WRITER)))
    env = loader_env(manifests)
    assert env["MEDPLUM_ADMIN_PASSWORD"]["secretKeyRef"]["name"] == "medplum-user-credentials"
    for obj in manifests:
        if obj["kind"] == "Deployment" and obj["metadata"]["name"].endswith(("-mock-ehr-app", "-medplum-app")):
            assert "smart-client-credentials" not in json.dumps(obj)
    assert "smart-client-credentials" not in json.dumps(config(manifests))
