"""Connections a job create and a job approval open, pinned (cv06 api_load).

With NullPool both operations opened two SQLite connections, one for the request
and one for after-commit alert dispatch. Each new connection re-parsed the schema.
Once the API pool and configuration caches are warm both operations reuse idle
connections and open zero. Measure in a fresh process as the EDU fixture requires."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = r'''
import json, sys, tempfile, traceback
from pathlib import Path
from ops.edu_readiness.api_load import _prepare_database
from starlette.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import Pool
app, tokens = _prepare_database(Path(tempfile.mkdtemp()) / "odin.db")
from core.db import engine
opened = []
@event.listens_for(Pool, "connect")
def connect(*_):
    stack = " <- ".join(f"{Path(f.filename).name}:{f.name}" for f in traceback.extract_stack()
                        if "/backend/" in f.filename)[-200:]
    # The idle WebSocket broadcaster re-reads its watermark on its own timer, in its own
    # thread. It is not part of a request and landed inside the window on a loaded runner.
    if stack != "ws_hub.py:current_event_id":
        opened.append(stack)
with TestClient(app) as client:
    headers = {"Authorization": "Bearer " + tokens["viewer"][0]}
    for index in range(3):  # warm the policy, quiet-hours, republish and VAPID caches
        client.post("/api/jobs", headers=headers, json={"item_name": f"warm-{index}", "quantity": 1, "duration_hours": 0.25})
    engine.dispose()
    connected, closed = [], []
    event.listen(engine, "connect", lambda db, _: connected.append(db))
    event.listen(engine, "close", lambda db, _: closed.append(db))
    opened.clear()
    control = client.post("/api/jobs", headers=headers, json={"item_name": "control", "quantity": 1, "duration_hours": 0.25})
    assert control.status_code == 201
    assert opened, "The recorder missed the fresh connection after engine.dispose()"
    opened.clear()
    response = client.post("/api/jobs", headers=headers, json={"item_name": "measured", "quantity": 1, "duration_hours": 0.25})
    created = {"status": response.status_code, "opened": list(opened)}
    operator = {"Authorization": "Bearer " + tokens["operator"][0]}
    client.post("/api/jobs/10290/approve", headers=operator)  # warm
    opened.clear()
    response = client.post("/api/jobs/10291/approve", headers=operator)
    approved = {"status": response.status_code, "opened": list(opened)}
    assert set(connected) - set(closed), "Expected an idle connection before shutdown"
assert len(closed) == len(connected) and set(closed) == set(connected), "Lifespan left API connections open"
print(json.dumps({"create": created, "approve": approved}))
'''


def _measure(tmp_path, probe=PROBE):
    result = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True, timeout=300,
                            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": f"{ROOT / 'backend'}:{ROOT}",
                                 "HOME": str(tmp_path), "TMPDIR": str(tmp_path)})
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_lifespan_disposes_engine_even_if_planning_ignores_cancellation(tmp_path):
    measured = _measure(tmp_path, r'''
import asyncio, json, tempfile
from pathlib import Path
from unittest.mock import patch
from ops.edu_readiness.api_load import _prepare_database
app, _ = _prepare_database(Path(tempfile.mkdtemp()) / "odin.db")
from core import app as application
from core.db import engine
from modules.jobs.services import auto_plan

async def exercise():
    started, release = asyncio.Event(), asyncio.Event()

    async def stubborn():
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    assert application._TASK_SHUTDOWN_SECONDS == 10
    application._TASK_SHUTDOWN_SECONDS = 0.1
    auto_plan.run = stubborn
    loop = asyncio.get_running_loop()
    with patch.object(application.log, "warning") as warning:
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(started.wait(), 5)
            pool = engine.pool
            loop.call_later(3, release.set)  # Bound the test even if shutdown regresses.
            start = loop.time()
        elapsed = loop.time() - start
        release.set()
        return {"elapsed": elapsed, "disposed": engine.pool is not pool,
                "warned": any("planning" in str(call) for call in warning.call_args_list)}

print(json.dumps(asyncio.run(exercise())))
''')
    assert 0.1 <= measured["elapsed"] < 2
    assert measured["disposed"] and measured["warned"]


def test_a_job_create_opens_no_new_database_connections(tmp_path):
    measured = _measure(tmp_path)["create"]
    assert measured["status"] == 201
    assert not measured["opened"], measured["opened"]


def test_a_job_approval_opens_no_new_database_connections(tmp_path):
    # The approval alert is staged and delivered after the commit on one dispatch
    # connection (as a create's alert); the response needs no refresh.
    measured = _measure(tmp_path)["approve"]
    assert measured["status"] == 200
    assert not measured["opened"], measured["opened"]
