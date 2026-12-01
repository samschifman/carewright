"""The unvalidated-DMN bypass must never be switched on by configuration.

The bypass exists for one-off local work. If it were baked into the operator,
a deploy template, a Helm value or a Compose profile, every cluster would store
decision models without engine validation. Only code, tests and docs may name
it.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FLAG = "ACP_ALLOW_UNVALIDATED_DMN"
FORBIDDEN_DIRS = [
    ROOT / "carewright-operator" / "config",
    ROOT / "carewright-operator" / "scripts",
    ROOT / "carewright-operator" / "internal" / "controller",
    ROOT / "acp-writer" / "deploy",
    ROOT / "cpg-ingester" / "deploy",
]
FORBIDDEN_GLOBS = ["deploy/config/*.template", "compose*.yml"]


def _files():
    for directory in FORBIDDEN_DIRS:
        if directory.is_dir():
            yield from (path for path in directory.rglob("*") if path.is_file())
    for pattern in FORBIDDEN_GLOBS:
        yield from ROOT.glob(pattern)


def _names_the_flag(path):
    try:
        return FLAG in path.read_text(errors="ignore")
    except OSError:
        return False


def test_flag_absent_from_environment_configuration():
    offenders = [
        str(path.relative_to(ROOT))
        for path in _files()
        if _names_the_flag(path)
    ]
    assert offenders == [], (
        f"{FLAG} must be absent from every environment configuration; "
        f"found in: {offenders}"
    )
