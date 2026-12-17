"""Retire legacy deployment artifacts without losing builds or prerequisites."""

from pathlib import Path
import re
import shlex
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[2]
RETIRED = (
    "compose.yml", "compose.orchestrated.yml", "compose.acp-dev.yml",
    "scripts/demo-up.sh", "scripts/demo-down.sh", "scripts/demo-backup.sh",
    "scripts/demo-common.sh", "scripts/render-workflows-for-compose.py",
    "deploy/install.sh", "deploy/deploy-all.sh", "deploy/teardown-all.sh",
    "deploy/verify-all.sh", "deploy/lib.sh", "deploy/load-published-artifacts.sh",
    "deploy/setup/setup-namespace.sh", "deploy/setup/setup-openshell.sh",
    "deploy/setup/setup-secrets.sh", "deploy/config/cluster.env.template",
    "deploy/config/secrets.env.template", "scripts/run-e2e-openshift.sh",
    "mock-EHR/deploy/deploy.sh", "mock-EHR/deploy/teardown.sh",
    "mock-EHR/deploy/verify.sh", "mock-EHR/deploy/setup-openshift.sh",
    "mock-EHR/deploy/smart-lib.sh",
) + tuple(
    f"{component}/deploy/{script}"
    for component in ("cpg-ingester", "acp-writer")
    for script in ("deploy.sh", "teardown.sh", "verify.sh", "setup-images.sh", "openshell/deploy.sh")
)
RETIRED_MANIFEST_DIRS = (
    "cpg-ingester/deploy/chart/", "acp-writer/deploy/chart/",
    "acp-writer/deploy/chart-pods/", "acp-writer/decision-service/deploy/chart/",
    "cpg-ingester/deploy/openshell/", "acp-writer/deploy/openshell/",
    "deploy/mcp-gateway/", "acp-writer/deploy/mcp/", "mock-EHR/deploy/mcp/",
)
RETIRED_MANIFEST_FILES = (
    "deploy/openshell-router/deploy.yaml", "deploy/openshell/gateway.toml.tmpl",
    "deploy/platform/minio.yaml", "acp-writer/ui/deploy/acp-dev.yaml",
    "docs/mcp-gateway-tool-governance.md",
)
BUILD_CONTEXTS = {
    "cpg-ingester/deploy/Containerfile": ".",
    "cpg-ingester/ui/Containerfile": ".",
    "acp-writer/deploy/Containerfile": ".",
    "acp-writer/ui/Containerfile": ".",
    "acp-writer/decision-service/deploy/Containerfile": "acp-writer/decision-service",
    "mock-EHR/deploy/Containerfile.loader": "mock-EHR",
    "mock-EHR/ui/Containerfile": "mock-EHR/ui",
    "platform/litellm/deploy/Containerfile": "platform/litellm",
    "automation/deploy/Containerfile": ".",
    "carewright-operator/Dockerfile": "carewright-operator",
    **{f"cpg-ingester/deploy/pods/Containerfile.{role}": "." for role in (
        "ingestion", "llm-analysis", "assembly", "delivery", "bff",
    )},
    **{f"acp-writer/deploy/pods/Containerfile.{role}": "." for role in (
        "patient-data", "llm-reasoning", "decision-engine", "fhir-generation",
        "fhir-server", "bff", "mcp",
    )},
}


def test_legacy_deployment_wrappers_are_absent():
    for name in RETIRED:
        assert not (ROOT / name).exists(), f"Retired entrypoint returned: {name}"
    for directory in ("deploy", "deploy/setup", "deploy/tests"):
        assert not list((ROOT / directory).glob("*.sh"))
    for component in ("cpg-ingester", "acp-writer"):
        assert not list((ROOT / component / "deploy").rglob("*.sh"))
    scripts = {path.relative_to(ROOT).as_posix()
               for path in (ROOT / "mock-EHR/deploy").rglob("*.sh")}
    assert scripts == {"mock-EHR/deploy/load-medplum.sh"}


def test_obsolete_application_charts_and_templates_are_absent():
    for name in RETIRED_MANIFEST_DIRS:
        files = [path for path in (ROOT / name).rglob("*") if path.is_file()]
        assert not files, f"Retired deployment directory is not empty: {name}"
    for name in RETIRED_MANIFEST_FILES:
        assert not (ROOT / name).exists(), f"Retired deployment returned: {name}"


def test_component_containerfiles_and_copy_inputs_are_retained():
    guide = (ROOT / "docs/component-images.md").read_text()
    for name, context in BUILD_CONTEXTS.items():
        path = ROOT / name
        assert path.is_file(), name
        assert f"`{name}`" in guide, f"Undocumented build input: {name}"
        for line in path.read_text().splitlines():
            if not line.startswith(("COPY ", "ADD ")):
                continue
            args = shlex.split(line)[1:]
            if any(arg.startswith("--from=") for arg in args):
                continue  # A previous image stage, not an input from the context.
            sources = [arg for arg in args if not arg.startswith("--")][:-1]
            for source in sources:
                assert (ROOT / context / source).exists(), f"Missing {name} input: {source}"


def test_publishing_workflows_keep_valid_build_matrices():
    workflow = yaml.safe_load((ROOT / ".github/workflows/publish-images.yml").read_text())
    images = []
    for job in workflow["jobs"].values():
        for entry in job.get("strategy", {}).get("matrix", {}).get("include", []):
            images.append(entry["image"])
            assert BUILD_CONTEXTS[entry["file"]] == entry["context"]
    assert len(images) == 17
    assert len(set(images)) == len(images)
    assert (ROOT / ".github/workflows/publish-operator-image.yml").is_file()


def test_operator_prerequisite_and_evaluation_inputs_remain():
    for name in (
        "carewright-operator/scripts/bootstrap-prerequisites.sh",
        "carewright-operator/scripts/ingester-launch-link.sh",
        "carewright-operator/config/bootstrap/openshell-service-proxy.yaml.tmpl",
        "carewright-operator/config/bootstrap/profiles/carewright-s3.yaml.tmpl",
        "carewright-operator/config/bootstrap/profiles/carewright-openai.yaml.tmpl",
        "carewright-operator/config/bootstrap/profiles/carewright-service-tokens.yaml.tmpl",
        "carewright-operator/config/bootstrap/profiles/carewright-approval-signing.yaml.tmpl",
        "acp-writer/src/acp_writer/mcp_proxy.py", "acp-writer/src/acp_writer/mcp_server.py",
        "acp-writer/api/mcp-tools.json", "acp-writer/deploy/pods/Containerfile.mcp",
        "mock-EHR/deploy/chart/Chart.yaml", "mock-EHR/deploy/load-medplum.sh",
        "mock-EHR/deploy/medplum.config.json",
        "platform/litellm/deploy/chart/Chart.yaml",
        "scripts/run-slice-local.sh", "scripts/slice_automation_guard.py",
        "compose.slice.yml", "mock-EHR/deploy/compose-medplum.yml",
        "cpg-ingester/deploy/orchestrator/cpg-ingester-workflow.yaml",
        "acp-writer/deploy/orchestrator/acp-writer-workflow.yaml",
        "cpg-ingester/deploy/orchestrator/cpgingester-props.yaml",
        "acp-writer/deploy/orchestrator/acpwriter-props.yaml",
        "carewright-operator/internal/controller/workflows/cpg-ingester-props.yaml",
        "carewright-operator/internal/controller/workflows/care-plan-writer-props.yaml",
        "carewright-operator/internal/controller/workflows/cpg-ingester-workflow.yaml",
        "carewright-operator/internal/controller/workflows/care-plan-writer-workflow.yaml",
    ):
        assert (ROOT / name).is_file(), name


def test_active_docs_and_callers_do_not_reference_retired_artifacts():
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    paths = {ROOT / name for name in tracked if name}
    paths.update((ROOT / "docs").glob("*.md"))  # Include newly added guides.
    for path in sorted(paths):
        relative = path.relative_to(ROOT)
        if not path.is_file() or path.suffix not in {".md", ".html", ".sh", ".py", ".yaml", ".yml", ".tmpl", ".go", ".toml", ".json"}:
            continue
        if (relative.parts[0] == "dev_docs" or "tests" in relative.parts
                or "test" in relative.parts or path.name.endswith("_test.go")
                or relative.as_posix() == "docs/deployment-migration.md"):
            continue
        content = path.read_text()
        for name in RETIRED + RETIRED_MANIFEST_DIRS + RETIRED_MANIFEST_FILES:
            assert name not in content, f"{relative} still refers to {name}"

        # A component README can link to "deploy/deploy.sh" without spelling
        # the root-relative path above. Resolve local Markdown links as well.
        if path.suffix == ".md":
            for link in re.findall(r"\[[^\]]*\]\(([^)]+)\)", content):
                if ":" in link or link.startswith("#"):
                    continue
                target = (path.parent / link.split("#", 1)[0]).resolve()
                if not target.is_relative_to(ROOT):
                    continue
                name = target.relative_to(ROOT).as_posix()
                assert name not in RETIRED + RETIRED_MANIFEST_FILES, (
                    f"{relative} still links to retired artifact: {link}"
                )
                assert not any(name == directory.rstrip("/") or name.startswith(directory)
                               for directory in RETIRED_MANIFEST_DIRS), (
                    f"{relative} still links to retired directory: {link}"
                )
