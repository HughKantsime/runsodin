"""Structured entry points for contract, security, and telemetry gates."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from ops.edu_readiness.artifact_scan import scan_tree

from .report import render
from .run_gate import execute, sha256, validate_result

ROOT = Path(__file__).parents[2]


def _run_id() -> str:
    return os.getenv("RELEASE_CONTROL_RUN_ID") or datetime.now(timezone.utc).strftime("local-%Y%m%dT%H%M%SZ")


def _directory(target: str) -> Path:
    configured = os.getenv("RELEASE_CONTROL_COMPONENT_DIR")
    path = Path(configured) / target if configured else ROOT / "artifacts/release-control-standalone" / _run_id() / target
    path.mkdir(parents=True, exist_ok=False)
    return path


def _pytest_target(target: str, tests: str, timeout: int) -> int:
    directory = _directory(target)
    junit = directory / "junit.xml"
    result = execute(
        gate_id=target.replace("-", "_"),
        command=["python3.11", "-m", "pytest", tests,
                 "-v", "--tb=short", "-o", "xfail_strict=true", "--junitxml={junit}"],
        output=directory / "result.json", timeout=timeout, junit=junit,
        environment_allowlist=("ADMIN_USERNAME", "ADMIN_PASSWORD"),
        environment_overrides={"ADMIN_USERNAME": "ci", "ADMIN_PASSWORD": "ci"},
    )
    render(result, directory / "index.html")
    return 0 if result["status"] == "pass" else 1


# Measured 2026-10-18 on the M4 runner: 667 files / about 12,600 tests in 17 batches of 40
# files ran in 1,587 s wall with 6 concurrent batches (slowest batch 1,322 s). Serial
# pytest over the same suite takes about two hours.
# 2026-10-23: 688 files / 7,579 s of test time. Wall time was bounded by the
# slowest 40-file batch; simulating from per-file JUnit times, 10-file batches on
# 8 workers finish in about 15-17 minutes instead of 25, leaving two cores for
# the PostgreSQL and broker fixtures the batches start.
CONTRACT_BATCH_JOBS = 8
CONTRACT_BATCH_FILES = 10
# 2026-11-27 (hotfix 2.7.2 validation run 3 on odin-ci, 8 jobs, 116 batches, 1,154 files,
# 28,188 tests, 50,512 s sum of test time): slowest batch (batch-067) took 1,604 s
# (test_monitor_restart_reconciliation.py 837 s, test_moonraker_controls.py 253 s; longest
# single test 279 s). Silence stall detection (900 s) + faulthandler (600 s) catch stuck
# tests; because faulthandler's stack dump at 600 s writes to the log and resets the
# silence timer, a silently stuck test is killed about 600 + 900 s after its last line,
# not 900 s.
CONTRACT_BATCH_STALL_SECONDS = 900
# 2026-12-21 on odin-ci: the slowest single file took 3,033 s (56 % of 5,400 s).
# Slow files now run alone. The batch limit is a backstop; the 900 s silence
# stall limit and faulthandler still catch stuck tests.
CONTRACT_BATCH_TIMEOUT_SECONDS = 5400
# 2026-11-18 (2.4.0 RC1): 25,430 cases and 41,345 s of test time on 8 jobs; five of 112
# batches were unfinished at 5,400 s. 2026-11-27 (2.7.2 run 3): 6,576 s wall of 7,200 s
# (91 %). Suite deadline inside the runner is 14,400 s (2.2x measured 6,576 s); outer
# execute timeout adds 300 s so the runner always merges JUnit and reports before kill.
CONTRACT_SUITE_TIMEOUT_SECONDS = 14400
CONTRACT_TIMEOUT_SECONDS = CONTRACT_SUITE_TIMEOUT_SECONDS + 300


def contracts() -> int:
    """Contract suite in concurrent file batches (ops.release_control.contract_batches).

    Runs on the bootstrapped .venv-contracts interpreter (tests/requirements-contracts.txt:
    backend/requirements.txt plus pytest, playwright and pypdf), with PYTHONPATH for the worker subprocesses some tests spawn, and the
    runner's Docker host and Playwright browsers like the candidate and EDU gates."""
    directory = _directory("contracts")
    junit = directory / "junit.xml"
    python = ROOT / ".venv-contracts" / "bin" / "python"
    if not python.is_file():
        raise SystemExit(f"contract gate interpreter missing: {python} (bootstrap .venv-contracts first)")
    result = execute(
        gate_id="contracts",
        command=[str(python), "-m", "ops.release_control.contract_batches",
                 "--tests", "tests/test_contracts", "backend/tests", "--junit", "{junit}",
                 "--work", str(directory / "batches"), "--jobs", str(CONTRACT_BATCH_JOBS),
                 "--batch-size", str(CONTRACT_BATCH_FILES),
                 "--solo-files", "tests/test_contracts/solo_batch_files.txt",
                 "--batch-timeout", str(CONTRACT_BATCH_TIMEOUT_SECONDS),
                 "--stall-seconds", str(CONTRACT_BATCH_STALL_SECONDS),
                 "--suite-timeout", str(CONTRACT_SUITE_TIMEOUT_SECONDS),
                 # Live-environment suites leave this gate only by the committed inventory.
                 "--exclude-marker", "live_environment",
                 "--inventory", "tests/test_contracts/live_environment_inventory.txt"],
        output=directory / "result.json", timeout=CONTRACT_TIMEOUT_SECONDS, junit=junit,
        environment_allowlist=("ADMIN_USERNAME", "ADMIN_PASSWORD", "PYTHONPATH",
                               "DOCKER_HOST", "PLAYWRIGHT_BROWSERS_PATH"),
        environment_overrides={"ADMIN_USERNAME": "ci", "ADMIN_PASSWORD": "ci", "PYTHONPATH": "backend:."},
    )
    render(result, directory / "index.html")
    return 0 if result["status"] == "pass" else 1


def telemetry_contracts() -> int:
    return _pytest_target("telemetry-contracts", "tests/test_telemetry/", 1800)


def telemetry_smoke() -> int:
    directory = _directory("telemetry-smoke")
    manifest = directory / "smoke-manifest.json"
    raw_cell = ROOT / "stress-out" / f"trusted-{_run_id()}"
    result = execute(
        gate_id="telemetry_smoke",
        command=["tests/stress/mqtt/run_ci_smoke.sh"], output=directory / "result.json",
        timeout=1200, expected_artifacts=[str(manifest.relative_to(ROOT))],
        json_status=[f"{manifest.name}=pass"],
        environment_allowlist=("ODIN_TELEMETRY_SMOKE_RESULT", "ODIN_TELEMETRY_SMOKE_CELL_DIR"),
        environment_overrides={
            "ODIN_TELEMETRY_SMOKE_RESULT": str(manifest),
            "ODIN_TELEMETRY_SMOKE_CELL_DIR": str(raw_cell),
        },
    )
    privacy_findings = scan_tree(directory)
    if privacy_findings:
        result["status"] = "fail"
        result["findings"].extend(f"artifact privacy scan: {item}" for item in privacy_findings)
        validate_result(result)
        (directory / "result.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    render(result, directory / "index.html")
    return 0 if result["status"] == "pass" else 1


def security() -> int:
    directory = _directory("security")
    commands = [
        ("security_operational", ["python3.11", "-m", "pytest",
          "tests/privacy/test_operational_security.py", "tests/test_contracts/test_readiness_deploy_parity.py",
          "-q", "--tb=short", "-o", "xfail_strict=true", "--junitxml={junit}"], "junit"),
        ("gitleaks", ["gitleaks", "detect", "--source", ".", "--config", ".gitleaks.toml",
          "--redact=100", "--report-format", "json", "--report-path", str(directory / "gitleaks.json")], "gitleaks.json"),
        ("pip_audit", ["python3.11", "-m", "ops.release_control.pip_audit_policy",
          "--output", str(directory / 'pip-audit.json'), "--decision", str(directory / 'pip-audit-decision.json')], "pip-audit.json"),
        ("npm_audit", ["python3.11", "-m", "ops.release_control.npm_audit_policy",
          "--output", str(directory / 'npm-audit.json'), "--decision", str(directory / 'npm-audit-decision.json')], "npm-audit.json"),
        ("bandit", ["python3.11", "-m", "bandit", "-r", "backend/", "ops/edu_sandbox/",
          "ops/hardware_certification/", "-lll", "--exclude", "backend/vision_models_default/", "-f", "json", "-o", str(directory / "bandit.json")], "bandit.json"),
        ("semgrep", ["semgrep", "--config", "auto", "--error", "--no-git-ignore", "--json-output", str(directory / "semgrep.json"),
          "--exclude=tests/*", "--exclude=*.min.js", "backend/", "ops/edu_readiness/", "ops/edu_sandbox/", "ops/hardware_certification/"], "semgrep.json"),
        ("hadolint", ["bash", "-c", f"hadolint -f json Dockerfile > {directory / 'hadolint.json'}"], "hadolint.json"),
    ]
    results: list[dict[str, object]] = []
    for name, command, result_kind in commands:
        junit = directory / f"{name}.xml" if result_kind == "junit" else None
        expected = [] if junit else [str((directory / result_kind).relative_to(ROOT))]
        if name == "pip_audit":
            expected.append(str((directory / 'pip-audit-decision.json').relative_to(ROOT)))
        if name == "npm_audit":
            expected.append(str((directory / 'npm-audit-decision.json').relative_to(ROOT)))
        result = execute(
            gate_id=name, command=command, output=directory / f"{name}.result.json",
            timeout=900, junit=junit, expected_artifacts=expected,
            environment_allowlist=("PYTHONPATH",) if name == "security_operational" else (),
            environment_overrides={"PYTHONPATH": "backend"} if name == "security_operational" else None,
        )
        results.append(result)
    findings = [f"{item['gate_id']}: {finding}" for item in results for finding in item["findings"]]
    aggregate: dict[str, object] = {
        "schema_version": 1, "gate_id": "security", "status": "pass" if not findings else "fail",
        "command": ["security-structured"], "working_directory": str(ROOT),
        "started_at": min(str(item["started_at"]) for item in results),
        "ended_at": max(str(item["ended_at"]) for item in results),
        "duration_seconds": round(sum(float(item["duration_seconds"]) for item in results), 3),
        "exit_code": 0 if not findings else 1, "timed_out": any(item["timed_out"] for item in results),
        "counts": {"tests": sum(item["counts"]["tests"] for item in results),
                   "passed": sum(item["counts"]["passed"] for item in results),
                   "failures": sum(item["counts"]["failures"] for item in results),
                   "errors": sum(item["counts"]["errors"] for item in results),
                   "skipped": sum(item["counts"]["skipped"] for item in results),
                   "xfailed": sum(item["counts"]["xfailed"] for item in results)},
        "tool_versions": {"python": sys.version.split()[0]},
        "log": {"path": str(directory / "security.log"), "sha256": "0" * 64, "sanitized": True},
        "artifacts": [{"path": str(directory / f"{item['gate_id']}.result.json"),
                       "sha256": sha256(directory / f"{item['gate_id']}.result.json")} for item in results],
        "findings": findings,
    }
    log = directory / "security.log"
    log.write_text("\n".join(f"{item['gate_id']}: {item['status']}" for item in results) + "\n", encoding="utf-8")
    aggregate["log"]["sha256"] = sha256(log)  # type: ignore[index]
    validate_result(aggregate)
    (directory / "result.json").write_text(json.dumps(aggregate, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    render(aggregate, directory / "index.html")
    return 0 if aggregate["status"] == "pass" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("contracts", "security", "telemetry-contracts", "telemetry-smoke"))
    args = parser.parse_args()
    return {"contracts": contracts, "security": security,
            "telemetry-contracts": telemetry_contracts,
            "telemetry-smoke": telemetry_smoke}[args.target]()


if __name__ == "__main__":
    raise SystemExit(main())
