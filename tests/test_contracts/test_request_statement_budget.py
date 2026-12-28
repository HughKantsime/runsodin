"""Statement ceilings for one warmed request on the signed Education fixture."""
import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

BUDGETS = {
    # 18 since per-printer available hours (D72(4)): one read of printer_availability for the whole list.
    "GET /api/printers": 18,
    "GET /api/jobs?limit=50": 7,
    "GET /api/permissions": 4,
    "GET /api/quotas": 5,
    # +1 each since B287: the alert publish helper attaches the live-page forwarder itself, so this
    # harness (which runs without the app lifespan) now counts the one ws_events insert per alert
    # that the running API has always made through its lifespan subscription.
    "POST /api/jobs": 65,
    "POST /api/jobs/{id}/approve": 48,
}


async def measure(directory):
    from ops.edu_readiness.request_profile import ROOT, load_workload
    from ops.edu_readiness.request_profile_layers import Profile, statement_groups

    workload = load_workload(ROOT)
    os.environ["ODIN_AUDIT_KEY_DIR"] = str(directory / "audit")
    app, tokens = workload._prepare_database(directory / "odin.db")
    from core.db import engine

    profile = Profile()
    results = {}
    try:
        operations = workload.warmup_workload()
        with profile.database(engine):
            for request in BUDGETS:
                # Distinct seeded approvals and create bodies, same authenticated user.
                pair = [op for op in operations if f"{op.method} {op.path}" == request
                        or (op.category == "job_approve" and request.endswith("/approve"))][:2]
                assert len(pair) == 2, request
                for measured, operation in enumerate(pair):
                    with profile.request(request, statements=bool(measured)) as sample:
                        _, errors, leaks, _ = await workload._execute_repetition(app, tokens, [operation], 1)
                    assert not errors and not leaks, (request, errors, leaks)
                results[request] = {"count": sample.statements, "groups": statement_groups(sample.sql_trace)}
        return results
    finally:
        engine.dispose()


def test_request_statement_budget():
    # The load fixture owns the process's application engine and licence paths.
    child = subprocess.run([sys.executable, "-B", __file__], capture_output=True, text=True, timeout=120)
    assert child.returncode == 0, child.stderr
    results = json.loads(child.stdout)
    failures = []
    for request, budget in BUDGETS.items():
        count = results[request]["count"]
        assert count > 0, f"No statements captured for {request}"
        if count > budget:
            failures.append(f"{request}: {count} statements (budget {budget})")
            failures.extend(f"  {n} x {group}" for group, n in results[request]["groups"].items())
    assert not failures, "\n".join([*failures, "lower the count or raise the budget in this file with the reason in the commit."])


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from ops.edu_readiness.request_profile import isolate

    isolate()
    with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
        results = asyncio.run(measure(Path(directory)))
    print(json.dumps(results))
