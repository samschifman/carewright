#!/usr/bin/env python3
"""Validate a fresh A3 report; never infer authentication from HTTP or timeout."""
import argparse
import datetime as dt
import json
import re
import sys

ROWS = {
    "anonymous-refusal": ("Gateway creation without credential", "In-namespace Pod: gRPC Unauthenticated (16), verified TLS"),
    "wrong-audience-refusal": ("Gateway creation with API-server-audience token", "gRPC Unauthenticated (16)"),
    "malformed-token-refusal": ("Gateway creation with malformed token", "gRPC Unauthenticated (16)"),
    "controller-authentication-failure-status": ("Controller authentication failure status", "Ready=False / GatewayAuthenticationFailed"),
    "controller-create": ("Controller authenticated sandbox creation", "Ready=True; AgentSandbox and running owned workload Pod"),
    "kubelet-rotation": ("Controller projected-token renewal", "Second creation after original token expiry, same controller Pod"),
    "controller-delete": ("Controller authenticated sandbox cleanup", "Finalizers completed and AgentSandbox resources removed"),
}


def validate(report, namespace, environment, candidate, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if report.get("schemaVersion") != 1 or report.get("passed") is not True:
        raise ValueError("Incomplete or failed A3 report")
    if report.get("namespace") != namespace or report.get("environment") != environment:
        raise ValueError("A3 namespace/environment does not match this matrix")
    if not re.fullmatch(r"[0-9a-f]{40}", candidate) or report.get("candidateSHA") != candidate:
        raise ValueError("A3 candidate commit does not match")
    if report.get("gatewayVersion") != "0.1.12":
        raise ValueError("A3 gateway version differs from pin")
    if not isinstance(report.get("controllerImage"), str) or not report["controllerImage"].startswith("quay.io/carewright/"):
        raise ValueError("A3 controller image is not a Carewright candidate")
    started = dt.datetime.fromisoformat(report["startedAt"].replace("Z", "+00:00"))
    completed = dt.datetime.fromisoformat(report["completedAt"].replace("Z", "+00:00"))
    if started.tzinfo is None or completed.tzinfo is None or completed < started:
        raise ValueError("Invalid A3 timestamps")
    if completed > now + dt.timedelta(minutes=5) or now - started > dt.timedelta(hours=24):
        raise ValueError("A3 evidence is future-dated or older than 24 hours")
    rows = report.get("rows")
    if not isinstance(rows, list) or len(rows) != len(ROWS):
        raise ValueError("A3 acceptance rows are missing")
    ids = [row.get("id") for row in rows]
    if len(set(ids)) != len(ids) or set(ids) != set(ROWS) or any(row.get("passed") is not True for row in rows):
        raise ValueError("A3 acceptance rows are duplicate, missing or failed")
    return ROWS.values()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--environment", choices=["kind", "openshift"], required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--tsv", action="store_true")
    args = parser.parse_args()
    try:
        with open(args.report, encoding="utf-8") as stream:
            rows = validate(json.load(stream), args.namespace, args.environment, args.candidate)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("A3 evidence refused: failed, incomplete, stale, or candidate/environment mismatch", file=sys.stderr)
        return 1
    if not args.tsv:
        print("| Probe | Result | Observed |\n| --- | --- | --- |")
    for label, observed in rows:
        print(f"{label}\tPASS\t{observed}" if args.tsv else f"| {label} | PASS | {observed} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
