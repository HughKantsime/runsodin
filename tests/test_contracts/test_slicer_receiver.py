"""In-process desktop slicer HTTP contracts, backed by migrated storage."""
import asyncio
import hashlib
import io
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers, token_client
from tests.test_contracts.test_education_review_workflow import review_db as sqlite_review_db
from tests.test_contracts.test_monitor_restart_reconciliation_postgres import pg_server, review_db as pg_review_db
from tests.test_contracts.test_education_submission_upload import _ample_disk, _sliced_3mf
from tests.test_contracts.test_license_user_limits import signed_license

VERSION = "/slicer/api/version"
UPLOAD = "/slicer/api/files/local"
DATABASES = ["sqlite_review_db", pytest.param("pg_review_db", marks=pytest.mark.postgresql)]


@pytest.fixture
def review_db(request):
    return request.getfixturevalue(getattr(request, "param", "sqlite_review_db"))


@pytest.fixture
def receiver(token_client, review_db, tmp_path, monkeypatch):
    from modules.models_library import register
    from modules.organizations.services import EducationPolicyService
    from core.registry import registry
    from modules.organizations import education_submission_service
    client, _ = token_client
    register(client.app, registry)
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    monkeypatch.setenv("PRINT_FILE_STORAGE_ROOT", str(tmp_path / "library"))
    monkeypatch.setattr(education_submission_service, "UPLOAD_ROOT", tmp_path / "education")
    _ample_disk(monkeypatch)
    return client


def mint(client, *, user="admin", token_path="/tokens", **settings):
    from core.auth import create_access_token
    response = client.post(token_path, headers={"Authorization": "Bearer " + create_access_token({"sub": user})},
                           json={"name": "Desktop", "scopes": ["submit:slicer"], **settings})
    assert response.status_code == 200, response.text if response.status_code != 200 else ""
    return {"X-Api-Key": response.json()["token"]}


def upload(client, headers, filename="part.gcode", payload=b"G28\n", **fields):
    return client.post(UPLOAD, headers=headers, files={"file": (filename, payload)}, data=fields)


def enable_students(db):
    from core.models import SystemConfig
    db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {"upload.upload": ["admin", "viewer"]}}))
    db.commit()


def multi_plate():
    out = io.BytesIO(_sliced_3mf())
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("Metadata/plate_2.gcode", "; second plate\nG28\n")
    return out.getvalue()


def test_key_contract_and_scope_isolation(receiver, token_client, review_db):
    from core.app import __version__
    client = receiver
    key = mint(client)
    for headers in (key, {"Authorization": "Bearer " + key["X-Api-Key"]}):
        assert client.get(VERSION, headers=headers).json() == {"api": "0.1", "server": __version__}
    for headers in ({}, {"X-Api-Key": "wrong"}, interactive_headers()):
        result = client.get(VERSION, headers=headers)
        assert result.status_code == 401 and result.headers["content-type"].startswith("text/plain")
        assert __version__ not in result.text
    admin_key = token_client[1](["admin"])
    for result in (client.get(VERSION, headers=admin_key), upload(client, admin_key)):
        assert (result.status_code, result.text) == (401, "Create a slicer key in ODIN.")
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")).scalar_one() == 2
    for path in ("/tokens", "/api/models"):
        assert client.get(path, headers=key).status_code in (401, 403)
    assert client.post("/api/v1/print-files/upload", headers=key,
                       files={"file": ("x.gcode", b"x")}).status_code in (401, 403)
    assert client.post("/tokens", headers=key, json={"name": "child", "scopes": ["submit:slicer"]}).status_code in (401, 403)
    assert client.post("/tokens", headers=interactive_headers(), json={"name": "mixed", "scopes": ["admin", "submit:slicer"]}).status_code == 403
    tokens = client.get("/tokens", headers=interactive_headers()).json()
    record = next(t for t in tokens if t["scopes"] == ["submit:slicer"])
    assert record["arrival"] == "library" and "token" not in record
    assert client.delete(f"/tokens/{record['id']}", headers=interactive_headers()).status_code == 200
    assert client.get(VERSION, headers=key).status_code == 401
    assert client.get("/slicer/missing").status_code == 404
    schema = client.app.openapi()
    assert {p for p in schema["paths"] if "/slicer" in p} == {VERSION, UPLOAD}


def test_slicer_token_resolution_without_request(receiver, token_client, review_db):
    from core.dependencies import resolve_user_api_token

    ordinary = token_client[1](["admin"])["X-API-Key"]
    slicer = mint(receiver)["X-Api-Key"]
    for token in (ordinary, slicer):
        with pytest.raises(ValueError, match="request"):
            resolve_user_api_token(token, review_db, for_slicer=True)


@pytest.mark.parametrize("arrival", ["library", "queue", "education"])
@pytest.mark.parametrize(("kind", "review_db"), [
    *((kind, "sqlite_review_db") for kind in ("gcode", "bgcode", "single", "multi")),
    pytest.param("single", "pg_review_db", marks=pytest.mark.postgresql),
], indirect=["review_db"])
def test_file_matrix(receiver, review_db, signed_license, monkeypatch, arrival, kind):
    from modules.organizations import education_access
    _, license = signed_license()
    monkeypatch.setattr(education_access, "get_license", lambda: license)
    enable_students(review_db)
    edu = arrival == "education"
    user = "student" if edu else "admin"
    if edu and review_db.get_bind().dialect.name == "postgresql":
        review_db.execute(text("INSERT INTO education_cost_center_grants "
                               "(org_id,cost_center_id,user_id,role,state,granted_by) "
                               "VALUES (1,7,1,'student','active',3)"))
        review_db.commit()
    key = mint(receiver, user=user, arrival=arrival, **({"cost_center_id": 7} if edu else {}))
    from core.auth import create_access_token
    listing = receiver.get("/tokens", headers={"Authorization": "Bearer " + create_access_token({"sub": user})})
    record, = listing.json()
    assert (record["arrival"], record["printer_id"], record["cost_center_id"]) == (arrival, None, 7 if edu else None)
    archive = kind in ("single", "multi")
    name = "part.gcode.3mf" if archive else "part." + kind
    payload = {"gcode": b"G28\n", "bgcode": b"GCDE\x00", "single": _sliced_3mf(), "multi": multi_plate()}[kind]
    plate = "2" if kind == "multi" and not edu else "1"
    result = upload(receiver, key, name, payload, print="true", plateindex=plate, select="true")
    if edu and not archive:
        assert result.status_code == 400 and "sliced 3MF" in result.text
        return
    assert result.status_code == 201, result.text
    assert result.json() == {"done": True, "files": {"local": {"name": name}}}
    file = review_db.execute(text("SELECT id,model_id,file_hash,created_by,org_id FROM print_files WHERE filename=:name"),
                             {"name": name}).one()
    assert (file.file_hash, file.created_by, file.org_id) == (hashlib.sha256(payload).hexdigest(), 1 if edu else 3, 1)
    from urllib.parse import urlencode
    model = review_db.execute(text("SELECT name FROM models WHERE id=:id"), {"id": file.model_id}).scalar_one()
    assert result.headers["location"] == ("/education?tab=submissions" if edu else "/models?" + urlencode({"q": model}))
    job = review_db.execute(text("SELECT plate_index,hold,status,submitted_by FROM jobs WHERE print_file_id=:id"),
                            {"id": file.id}).first()
    if arrival == "library":
        assert job is None
    else:
        assert tuple(job) == (int(plate) - 1, False, "submitted" if edu else "pending", file.created_by)
    if edu:
        assert review_db.execute(text("SELECT cost_center_id FROM education_submissions WHERE print_file_id=:id"),
                                 {"id": file.id}).scalar_one() == 7
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE entity_id=:id AND action LIKE 'slicer.%'"),
                             {"id": file.id}).scalar_one() == 1


@pytest.mark.parametrize("review_db", DATABASES, indirect=True)
@pytest.mark.parametrize(("arrival", "suffix"), [("library", ".gcode"), ("queue", ".gcode"), ("queue", ".gcode.3mf")])
def test_duplicate_upload_library_rows_and_files(receiver, review_db, tmp_path, arrival, suffix):
    key = mint(receiver, arrival=arrival)
    payload = _sliced_3mf() if suffix.endswith(".3mf") else b"G28\n; same bytes under different names"
    digest = hashlib.sha256(payload).hexdigest()
    first = upload(receiver, key, "first" + suffix, payload)
    assert first.status_code == 201
    storage = tmp_path / "library"
    first_paths = set(storage.iterdir())
    assert len(first_paths) == 1
    second = upload(receiver, key, "second" + suffix, payload)
    queued = arrival == "queue"
    assert second.status_code == (409 if queued else 201)
    paths = set(storage.iterdir())
    expected = 1 if queued else 2  # Library uploads keep variants, like the web uploader.
    assert review_db.execute(text("SELECT COUNT(*) FROM print_files WHERE file_hash=:digest AND created_by=3"),
                             {"digest": digest}).scalar_one() == expected
    assert len(paths) == expected and first_paths <= paths
    assert all(path.read_bytes() == payload for path in paths)
    if queued:
        assert second.text == "Check the existing job before sending this file again."


@pytest.mark.parametrize("review_db", DATABASES, indirect=True)
def test_competing_uploads_and_same_name_variant(receiver, review_db, tmp_path):
    key = mint(receiver, arrival="queue")
    def send(payload):
        return upload(receiver, key, payload=payload, print="false")
    assert send(b"G28\n; original").status_code == 201
    payload = b"G28\n; variant"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, [payload, payload]))
    assert sorted(r.status_code for r in results) == [201, 409]
    digest = hashlib.sha256(payload).hexdigest()
    assert len(list((tmp_path / "library").iterdir())) == 2
    assert review_db.execute(text("SELECT count(*) FROM print_files WHERE file_hash=:digest"), {"digest": digest}).scalar_one() == 1
    assert review_db.execute(text("SELECT j.hold,j.payload_sha256 FROM jobs j JOIN print_files f ON f.id=j.print_file_id "
                                  "WHERE f.file_hash=:digest"), {"digest": digest}).all() == [(True, digest)]


def test_queue_upload_and_web_upload_share_one_sqlite_event_loop(receiver, review_db, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from modules.models_library.routes import print_files

    assert review_db.get_bind().url.database.endswith("review.db")
    key = mint(receiver, arrival="queue")
    fresh_actor = print_files._fresh_upload_actor

    async def concurrent_uploads():
        web_ready, queue_writing = threading.Event(), threading.Event()

        def overlap_writes(db, actor, scope):
            if scope == "submit:slicer":
                assert web_ready.wait(5)
                actor = fresh_actor(db, actor, scope)
                queue_writing.set()  # The queue request now holds the SQLite writer lock.
                return actor
            db.execute(text("PRAGMA busy_timeout=500"))
            web_ready.set()
            assert queue_writing.wait(5)
            return fresh_actor(db, actor, scope)

        monkeypatch.setattr(print_files, "_fresh_upload_actor", overlap_writes)
        async with AsyncClient(transport=ASGITransport(app=receiver.app), base_url="http://testserver") as client:
            return await asyncio.wait_for(asyncio.gather(
                client.post(UPLOAD, headers=key, files={"file": ("queue.gcode", b"G28")}),
                client.post("/api/print-files/upload", headers=interactive_headers(),
                            files={"file": ("web.gcode", b"G28 X")}),
            ), timeout=10)

    queued, web = asyncio.run(concurrent_uploads())
    assert (queued.status_code, web.status_code) == (201, 200)
    assert review_db.execute(text("SELECT filename FROM print_files WHERE filename IN ('queue.gcode','web.gcode') "
                                  "ORDER BY filename")).scalars().all() == ["queue.gcode", "web.gcode"]
    assert review_db.execute(text("SELECT count(*) FROM jobs j JOIN print_files f ON f.id=j.print_file_id "
                                  "WHERE f.filename='queue.gcode'")).scalar_one() == 1


@pytest.mark.parametrize("filename", ["cancel.gcode", "cancel.gcode.3mf"])
def test_cancellation_during_queue_staging(receiver, review_db, tmp_path, monkeypatch, filename):
    from httpx import ASGITransport, AsyncClient
    from modules.models_library.routes import slicer

    key = mint(receiver, arrival="queue")
    stage = slicer.queue_upload
    storage = tmp_path / "library"

    def cancel(*args):
        stage(*args)
        assert len(list(storage.iterdir())) == 1
        raise asyncio.CancelledError("cancel during staging")

    monkeypatch.setattr(slicer, "queue_upload", cancel)

    async def send():
        async with AsyncClient(transport=ASGITransport(app=receiver.app), base_url="http://testserver") as client:
            payload = _sliced_3mf() if filename.endswith(".3mf") else b"G28"
            await client.post(UPLOAD, headers=key, files={"file": (filename, payload)})

    def counts():
        return review_db.execute(text(
            "SELECT (SELECT count(*) FROM print_files), (SELECT count(*) FROM models), "
            "(SELECT count(*) FROM jobs), (SELECT count(*) FROM idempotency_keys)"
        )).one()

    before = counts()
    review_db.rollback()
    with pytest.raises(asyncio.CancelledError, match="cancel during staging"):
        asyncio.run(send())
    assert counts() == before
    assert list(storage.iterdir()) == []


@pytest.mark.parametrize("username", ["admin", "operator", "outsider", "student"])
def test_pinned_printer_name_visible_to_interactive_roles(receiver, review_db, username):
    from core.auth import create_access_token
    from modules.printers.models import Printer
    from modules.printers.routes_crud import router

    receiver.app.include_router(router, prefix="/api")
    printer = Printer(name="Workshop", org_id=1)
    review_db.add(printer)
    review_db.execute(text("UPDATE users SET username='operator',role='operator' WHERE id=2"))
    review_db.commit()
    headers = {"Authorization": "Bearer " + create_access_token({"sub": username})}
    response = receiver.get(f"/api/printers/{printer.id}", headers=headers)
    assert response.status_code == 200
    assert response.json()["name"] == "Workshop"


def test_plate_failure_retains_file_and_no_job(receiver, review_db):
    response = upload(receiver, mint(receiver, arrival="queue"), "two.gcode.3mf", multi_plate(), plateindex="3")
    assert (response.status_code, response.text) == (400, "The file is in your library. Choose a plate that exists in this file.")
    assert review_db.execute(text("SELECT count(*) FROM print_files f JOIN jobs j ON j.print_file_id=f.id WHERE f.filename='two.gcode.3mf'")).scalar() == 0
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")).scalar() == 1


@pytest.mark.parametrize("filename,payload", [("retry.3mf", multi_plate()), ("retry.gcode", b"G28\n")],
                         ids=["3mf", "gcode"])
def test_resend_after_queue_refusal(receiver, review_db, tmp_path, filename, payload):
    key = mint(receiver, arrival="queue")
    refusal = (400, "The file is in your library. Choose a plate that exists in this file.")
    states = []
    for plate in ("3", "3", "1"):
        response = upload(receiver, key, filename, payload, plateindex=plate)
        if plate == "3":
            assert (response.status_code, response.text) == refusal
        else:
            assert response.status_code == 201
        rows = review_db.execute(text("SELECT id,storage_bytes FROM print_files WHERE filename=:name ORDER BY id"),
                                 {"name": filename}).all()
        paths = set((tmp_path / "library").iterdir())
        if not states:
            first_id, size = rows[0]
            first_paths = paths
            assert size == len(payload)
        jobs = review_db.execute(text("SELECT print_file_id FROM jobs WHERE item_name='retry'")).scalars().all()
        assert jobs == ([first_id] if plate == "1" else [])
        states.append((len(rows), len(paths)))
        review_db.rollback()
    assert states == [(1, 1), (1, 1), (1, 1)]
    assert rows == [(first_id, len(payload))] and paths == first_paths
    assert next(iter(paths)).read_bytes() == payload


@pytest.mark.parametrize(("first", "second", "plate"), [("gcode", "3mf", 2), ("3mf", "gcode", 1)])
def test_queue_resend_matches_file_kind(receiver, review_db, first, second, plate):
    key = mint(receiver, arrival="queue")
    payload = multi_plate()
    assert upload(receiver, key, "retry." + first, payload, plateindex="3").status_code == 400
    response = upload(receiver, key, "retry." + second, payload, plateindex=str(plate))
    assert response.status_code == 201, response.text
    rows = review_db.execute(text(
        "SELECT f.filename,j.plate_index FROM print_files f LEFT JOIN jobs j ON j.print_file_id=f.id "
        "WHERE f.file_hash=:digest ORDER BY f.id"
    ), {"digest": hashlib.sha256(payload).hexdigest()}).all()
    assert rows == [("retry." + first, None), ("retry." + second, plate - 1)]


def test_queue_resend_replaces_missing_payload(receiver, review_db, tmp_path):
    key = mint(receiver, arrival="queue")
    payload = b"G28\n"
    assert upload(receiver, key, payload=payload, plateindex="2").status_code == 400
    missing, = (tmp_path / "library").iterdir()
    missing.unlink()

    response = upload(receiver, key, payload=payload)
    assert response.status_code == 201, response.text
    path, = (tmp_path / "library").iterdir()
    assert path.read_bytes() == payload
    queued = review_db.execute(text("SELECT f.stored_path FROM print_files f JOIN jobs j ON j.print_file_id=f.id "
                                    "WHERE f.filename='part.gcode'")).scalar_one()
    assert Path(queued) == path


def test_queue_resend_uses_the_senders_own_copy(receiver, review_db):
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=2"))
    review_db.commit()
    first = mint(receiver, arrival="queue")
    second = mint(receiver, user="manager", arrival="queue")
    for key in (first, second):
        assert upload(receiver, key, plateindex="3").status_code == 400
    for key in (second, first):
        assert upload(receiver, key, plateindex="1").status_code == 201
    rows = review_db.execute(text("SELECT f.created_by,j.submitted_by FROM print_files f "
                                  "LEFT JOIN jobs j ON j.print_file_id=f.id "
                                  "WHERE f.filename='part.gcode' ORDER BY f.created_by")).all()
    assert rows == [(2, 2), (3, 3)]


@pytest.mark.parametrize("review_db", DATABASES, indirect=True)
def test_owner_and_expiry_are_current(receiver, review_db):
    key = mint(receiver)
    for update, status in [("UPDATE users SET role='viewer' WHERE id=3", 403),
                           ("UPDATE users SET is_active=FALSE WHERE id=3", 401),
                           ("UPDATE users SET role='admin',is_active=TRUE WHERE id=3", 200),
                           ("UPDATE api_tokens SET expires_at='2000-01-01'", 401)]:
        review_db.execute(text(update))
        review_db.commit()
        assert receiver.get(VERSION, headers=key).status_code == status


def test_bounded_file_and_bad_type(receiver, review_db, monkeypatch):
    from modules.models_library.routes import slicer
    from core.print_upload_limits import MAX_UPLOAD_BYTES
    assert slicer.MAX_UPLOAD_BYTES == MAX_UPLOAD_BYTES == 512 * 1024**2
    monkeypatch.setattr(slicer, "MAX_UPLOAD_BYTES", 10)
    key = mint(receiver)
    assert upload(receiver, key, payload=b"x" * 10).status_code == 201
    result = upload(receiver, key, payload=b"x" * 11)
    assert result.status_code == 413 and "512 MiB" in result.text
    assert upload(receiver, key, "test.stl").status_code == 400


def test_viewer_approval_and_mapping_hold(receiver, review_db, signed_license, monkeypatch):
    from core.models import SystemConfig
    signed_license(features=["job_approval", "education_workflows"])
    enable_students(review_db)
    review_db.merge(SystemConfig(key="require_job_approval", value=True))
    review_db.execute(text("UPDATE printers SET slot_count=4 WHERE id=9"))
    review_db.commit()
    monkeypatch.setattr("modules.notifications.alert_dispatcher.deliver_staged_alert", lambda *args: None)
    key = mint(receiver, user="student", arrival="queue", printer_id=9)
    result = upload(receiver, key, "class.gcode.3mf", _sliced_3mf(), print="true")
    assert result.status_code == 201, result.text
    job = review_db.execute(text("SELECT status,hold,submitted_by,printer_id,ams_mapping,notes FROM jobs ORDER BY id DESC LIMIT 1")).one()
    assert tuple(job[:5]) == ("submitted", True, 1, 9, None) and "tray" in job.notes


@pytest.mark.parametrize("client_name", ["OrcaSlicer/2.5.2", "PrusaSlicer/2.9.7"])
def test_source_ordered_multipart_bytes(receiver, review_db, client_name):
    # Pinned OctoPrint.cpp sends print, path, optional Orca plateindex, file.
    # A fixed boundary makes both byte sequences repeatable without a live slicer.
    orca = client_name.startswith("Orca")
    name, payload = ("gear.gcode.3mf", _sliced_3mf()) if orca else ("gear.bgcode", b"GCDE\x00\xff\r\n")
    boundary = b"------------------------odinfixture"
    parts = [(b"print", b"false"), (b"path", b"folder")]
    if orca:
        parts.append((b"plateindex", b"1"))
    body = b"".join(b"--" + boundary + b'\r\nContent-Disposition: form-data; name="' + field
                    + b'"\r\n\r\n' + value + b"\r\n" for field, value in parts)
    body += (b"--" + boundary + b'\r\nContent-Disposition: form-data; name="file"; filename="' + name.encode()
             + b'"\r\nContent-Type: application/octet-stream\r\n\r\n' + payload + b"\r\n--" + boundary + b"--\r\n")
    headers = {**mint(receiver), "User-Agent": client_name, "Accept": "*/*",
               "Content-Type": "multipart/form-data; boundary=" + boundary.decode(), "Content-Length": str(len(body))}
    request = receiver.build_request("POST", UPLOAD, headers=headers, content=body)
    assert "Expect" not in request.headers and request.content == body
    assert receiver.get(VERSION, headers={k: headers[k] for k in ("X-Api-Key", "User-Agent")}).status_code == 200
    result = receiver.send(request)
    assert result.status_code == 201, result.text
    from pathlib import Path
    path = review_db.execute(text("SELECT stored_path FROM print_files WHERE filename=:name"), {"name": name}).scalar_one()
    assert Path(path).read_bytes() == payload


@pytest.mark.parametrize("failure,status,word", [
    ("license", 403, "license"), ("grant", 403, "cost center"), ("center", 403, "cost center"),
    ("quota", 413, "quota"), ("disk", 507, "storage"), ("attempts", 429, "wait"),
    ("unsliced", 400, "file"), ("wrong_plate", 400, "plate"), ("training", 403, "training"),
])
def test_education_refusals(receiver, review_db, signed_license, monkeypatch, failure, status, word):
    from core.errors import ErrorCode, OdinError
    from modules.organizations import education_access, education_submission_service as service
    from modules.organizations import education_training_policy
    enable_students(review_db)
    _, license = signed_license()
    monkeypatch.setattr(education_access, "get_license", lambda: license)
    key = mint(receiver, user="student", arrival="education", cost_center_id=7)
    if failure == "license":
        _, license = signed_license(tier="community")
    elif failure == "grant":
        review_db.execute(text("UPDATE education_cost_center_grants SET state='revoked' WHERE user_id=1"))
    elif failure == "center":
        review_db.execute(text("UPDATE education_cost_centers SET state='archived' WHERE id=7"))
    elif failure == "quota":
        monkeypatch.setattr(service, "USER_STORAGE_CAP_BYTES", 1)
    elif failure == "disk":
        from shutil import _ntuple_diskusage
        monkeypatch.setattr(service.shutil, "disk_usage", lambda p: _ntuple_diskusage(2**40, 2**40, 0))
    elif failure == "attempts":
        monkeypatch.setattr(service, "_admit_counter", lambda *a, **k: False)
    elif failure == "training":
        def required(*args, **kwargs):
            raise OdinError(ErrorCode.training_required, "training required", status=403)
        monkeypatch.setattr(education_training_policy, "require_submission_training", required)
    review_db.commit()
    payload = b"not a sliced file" if failure == "unsliced" else _sliced_3mf()
    result = upload(receiver, key, "school.3mf", payload, plateindex="2" if failure == "wrong_plate" else "1")
    assert result.status_code == status and word in result.text.lower(), result.text
    assert result.headers["content-type"].startswith("text/plain") and "library" not in result.text
    assert review_db.execute(text("SELECT count(*) FROM print_files WHERE filename='school.3mf'")).scalar() == 0
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")).scalar() == 1
    if failure in ("license", "grant", "center", "training"):
        from core.auth import create_access_token
        result = receiver.post("/tokens", headers={"Authorization": "Bearer " + create_access_token({"sub": "student"})},
                               json={"name": "student key", "scopes": ["submit:slicer"], "arrival": "education",
                                     "cost_center_id": 7})
        assert result.status_code == status


def test_education_duplicate(receiver, review_db, signed_license, monkeypatch):
    from modules.organizations import education_access
    _, license = signed_license()
    monkeypatch.setattr(education_access, "get_license", lambda: license)
    enable_students(review_db)
    key = mint(receiver, user="student", arrival="education", cost_center_id=7)
    for status in (201, 409):
        result = upload(receiver, key, "school.3mf", _sliced_3mf())
        assert result.status_code == status, result.text
    assert review_db.execute(text("SELECT count(*) FROM print_files WHERE filename='school.3mf'")).scalar() == 1


@pytest.mark.parametrize("change", ["permission", "printer"])
def test_queue_authority_before_storage(receiver, review_db, change):
    from core.models import SystemConfig
    review_db.execute(text("INSERT INTO printers(id,name,org_id) VALUES (20,'Queue printer',1)"))
    review_db.commit()
    key = mint(receiver, arrival="queue", printer_id=20)
    if change == "permission":
        review_db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {"jobs.submit": []}}))
        expected = (403, "Ask an administrator for permission to submit jobs.")
    else:
        review_db.execute(text("UPDATE printers SET org_id=2,shared=FALSE WHERE id=20"))
        expected = (404, "Check that you can still use the selected destination.")
    review_db.commit()
    for result in (receiver.get(VERSION, headers=key), upload(receiver, key)):
        assert (result.status_code, result.text) == expected
    assert not review_db.execute(text("SELECT 1 FROM print_files WHERE filename='part.gcode'")).first()
    assert not review_db.execute(text("SELECT 1 FROM jobs WHERE item_name='part'")).first()


def test_queue_permission_lost_during_upload(receiver, review_db, monkeypatch):
    from core.models import SystemConfig
    from modules.models_library import upload_stream
    key = mint(receiver, arrival="queue")
    write = upload_stream.write_upload

    async def revoke_after_staging(*args, **kwargs):
        staged = await write(*args, **kwargs)
        review_db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {"jobs.submit": []}}))
        review_db.commit()
        return staged

    monkeypatch.setattr(upload_stream, "write_upload", revoke_after_staging)
    result = upload(receiver, key)
    assert (result.status_code, result.text) == (
        403, "The file is in your library. Ask an administrator for permission to submit jobs.")
    assert review_db.execute(text("SELECT 1 FROM print_files WHERE filename='part.gcode'")).first()
    assert not review_db.execute(text("SELECT 1 FROM jobs WHERE item_name='part'")).first()


def test_license_lock_refuses_authenticated_key(receiver, review_db, monkeypatch):
    from core.license_lock import LicenseLockError
    key = mint(receiver)
    def locked(*args, **kwargs):
        raise LicenseLockError("license_user_locked")
    monkeypatch.setenv("ODIN_LICENSE_FLEET_LOCK_ENABLED", "true")
    monkeypatch.setattr("core.dependencies.authorize_user", locked)
    response = receiver.get(VERSION, headers=key)
    assert response.status_code == 403 and "license" in response.text and response.headers["content-type"].startswith("text/plain")
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")).scalar() == 1


@pytest.fixture
def production_client(review_db, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from core import app as factory
    from core.config import settings
    # Mount the real SPA fallback using a test-owned distribution directory.
    dist = tmp_path / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>test web app</html>")
    monkeypatch.setattr(factory, "__file__", str(tmp_path / "backend" / "core" / "app.py"))
    (tmp_path / "backend" / "core").mkdir(parents=True)
    monkeypatch.setattr("core.db.SessionLocal", lambda: Session(review_db.get_bind()))
    monkeypatch.setattr(settings, "trusted_hosts", "*")
    monkeypatch.setattr(settings, "api_key", None)
    app = factory.create_app()
    from core.rate_limit import limiter
    limiter._storage.reset()
    monkeypatch.setenv("PRINT_FILE_STORAGE_ROOT", str(tmp_path / "library"))
    return TestClient(app, client=("198.51.100.1", 5000))


@pytest.mark.parametrize("scenario", ["disconnect", "connected", "empty_then_disconnect", "receive_error"])
def test_education_disconnect_during_analysis(request, review_db, signed_license, tmp_path, monkeypatch, scenario):
    import json
    from modules.organizations import education_access, education_submission_service as service

    _, license_info = signed_license()
    monkeypatch.setattr(education_access, "get_license", lambda: license_info)
    storage = tmp_path / "education"
    monkeypatch.setattr(service, "UPLOAD_ROOT", storage)
    _ample_disk(monkeypatch)
    enable_students(review_db)
    # Exercise unusual receive events at the router, before middleware can transform them.
    full_stack = scenario in ("disconnect", "connected")
    client = request.getfixturevalue("production_client" if full_stack else "receiver")
    cancel = scenario in ("disconnect", "empty_then_disconnect")
    key = mint(client, user="student", token_path="/api/tokens" if full_stack else "/tokens",
               arrival="education", cost_center_id=7)
    payload = _sliced_3mf()
    req = client.build_request("POST", UPLOAD, headers=key, files={"file": ("cancel.3mf", payload)})
    body = req.read()
    analyze = service._analyze_3mf_isolated

    async def send_upload():
        loop = asyncio.get_running_loop()
        disconnected = asyncio.Event()
        body_sent = False
        empty_pending = scenario == "empty_then_disconnect"
        statuses = []

        def during_analysis(path, ticket):
            assert path.read_bytes() == payload
            if cancel:
                loop.call_soon_threadsafe(disconnected.set)
            return analyze(path, ticket)

        async def receive():
            nonlocal body_sent, empty_pending
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            if empty_pending:
                empty_pending = False
                return {"type": "http.request", "body": b"", "more_body": False}
            if scenario == "receive_error":
                raise RuntimeError("receive failed")
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                statuses.append(message["status"])

        monkeypatch.setattr(service, "_analyze_3mf_isolated", during_analysis)
        scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": UPLOAD, "query_string": b"",
                 "headers": [(k.lower(), v) for k, v in req.headers.raw],
                 "client": ("198.51.100.1", 5000), "server": ("testserver", 80)}
        await asyncio.wait_for(client.app(scope, receive, send), timeout=30)
        return statuses

    statuses = asyncio.run(send_upload())
    expected = 0 if cancel else 1
    assert review_db.execute(text("SELECT count(*) FROM education_submissions s JOIN print_files f "
                                  "ON f.id=s.print_file_id WHERE f.filename='cancel.3mf'")).scalar_one() == expected
    assert review_db.execute(text("SELECT count(*) FROM print_files WHERE filename='cancel.3mf'")).scalar_one() == expected
    assert len([p for p in storage.rglob("*") if p.is_file()]) == expected
    accounts = review_db.execute(text("SELECT reserved_bytes,accounted_bytes FROM education_storage_accounts")).all()
    assert accounts == [(0, expected * len(payload))] * 2
    action, details = review_db.execute(text("SELECT action,details FROM audit_logs WHERE action LIKE 'slicer.%'")).one()
    if cancel:
        assert action == "slicer.refused" and json.loads(details)["reason"] == "cancelled"
        operation = review_db.execute(text("SELECT state,reservation_released_at FROM education_upload_operations "
                                           "WHERE expected_hash=:digest"), {"digest": hashlib.sha256(payload).hexdigest()}).one()
        assert operation.state == "aborted" and operation.reservation_released_at is not None
    else:
        assert statuses == [201] and action == "slicer.submitted"


def test_production_router_and_ip_allowlist(production_client, review_db):
    from core.ip_allowlist_cache import invalidate
    from core.models import SystemConfig
    outside = production_client
    assert outside.get("/a-browser-page").text == "<html>test web app</html>"
    assert outside.get("/slicer/missing").status_code == 404
    assert outside.get(VERSION).status_code == 401
    key = mint(outside, token_path="/api/tokens")
    for path in ("/api/health", "/api/version", "/api/v1/models"):
        assert outside.get(path, headers=key).status_code == 403
    assert outside.get(VERSION, headers=key).status_code == 200
    from core.rate_limit import limiter
    limiter._storage.reset()
    for _ in range(30):
        assert outside.post(UPLOAD).status_code == 401
    from unittest.mock import patch
    with patch("modules.models_library.routes.slicer.authorize") as auth:
        for _ in range(40):
            limited = outside.post(UPLOAD, headers=key)
            assert (limited.status_code, limited.text) == (429, "Wait a moment before sending the file again.")
        auth.assert_not_called()
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")).scalar() == 0
    review_db.merge(SystemConfig(key="ip_allowlist", value={"enabled": True, "cidrs": ["192.0.2.0/24"]}))
    review_db.commit()
    invalidate()
    try:
        for result in (outside.get(VERSION), outside.post(UPLOAD)):
            assert result.status_code == 403 and result.headers["content-type"].startswith("text/plain")
    finally:
        invalidate()


def test_queue_quota_and_partial_job_rollback(receiver, review_db, monkeypatch):
    from core.registry import registry
    key = mint(receiver, arrival="queue")
    review_db.execute(text("UPDATE users SET quota_jobs=1 WHERE id=3"))
    review_db.commit()
    first = upload(receiver, key, payload=b"first")
    assert first.status_code == 201, first.text
    refused = upload(receiver, key, payload=b"second")
    assert refused.status_code == 429 and "quota" in refused.text and "library" in refused.text
    review_db.execute(text("UPDATE users SET quota_jobs=NULL WHERE id=3"))
    review_db.commit()
    creator = registry.get_provider("QueueCreationProvider")
    stage = creator.stage_values
    def fail_after_insert(*args):
        stage(*args)
        raise RuntimeError("synthetic staging failure")
    monkeypatch.setattr(creator, "stage_values", fail_after_insert)
    failed = upload(receiver, key, payload=b"third")
    assert failed.status_code == 500 and "library" in failed.text and "synthetic" not in failed.text
    assert review_db.execute(text("SELECT count(*) FROM jobs WHERE submitted_by=3 AND item_name='part'")).scalar() == 1
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='slicer.queued'")).scalar() == 1


def test_unpinned_multifilament_gcode_waits_for_mapping(receiver, review_db):
    key = mint(receiver, arrival="queue")
    result = upload(receiver, key, payload=b"; filament_type = PLA;PETG\nG28\n", print="true")
    assert result.status_code == 201, result.text
    row = review_db.execute(text("SELECT hold,ams_mapping,printer_id FROM jobs WHERE item_name='part'")).one()
    assert tuple(row) == (True, None, None)


def test_stream_rejects_the_byte_after_512_mib(receiver, review_db):
    import asyncio
    from starlette.requests import Request
    from core.print_upload_limits import MAX_UPLOAD_BYTES
    from modules.models_library.routes.slicer import receive

    key = mint(receiver)["X-Api-Key"]
    headers = [(b"x-api-key", key.encode()), (b"content-type", b"multipart/form-data; boundary=cap")]
    scope = {"type": "http", "method": "POST", "path": UPLOAD, "headers": headers, "state": {}}
    # Drive ASGI directly so the test client does not buffer a 512 MiB request in RAM.
    chunk = bytes(1024 * 1024)
    def chunks():
        yield b'--cap\r\nContent-Disposition: form-data; name="file"; filename="cap.gcode"\r\n\r\n'
        for _ in range(MAX_UPLOAD_BYTES // len(chunk)):
            yield chunk
        yield b'x\r\n--cap--\r\n'
    stream = iter(chunks())
    async def next_message():
        data = next(stream, b"")
        return {"type": "http.request", "body": data, "more_body": bool(data)}
    response = asyncio.run(receive(Request(scope, next_message), review_db, upload=True))
    assert response.status_code == 413 and b"512 MiB" in response.body
    assert not review_db.execute(text("SELECT id FROM print_files WHERE filename='cap.gcode'")).first()

@pytest.mark.parametrize("prefix", ["", "/farm"])
def test_perimeter_and_slicer_addresses(production_client, review_db, monkeypatch, prefix):
    from core.config import settings
    from fastapi.testclient import TestClient
    client = TestClient(production_client.app, root_path=prefix, follow_redirects=False)
    key = mint(client, token_path=prefix + "/api/tokens")
    monkeypatch.setattr(settings, "api_key", "fixture-perimeter")
    assert client.get(prefix + VERSION, headers=key).status_code == 200
    received = client.post(prefix + UPLOAD, headers=key, files={"file": ("part.gcode", b"G28")})
    assert received.status_code == 201
    assert received.headers["location"] == prefix + "/models?q=part"
    for headers in ({}, {"X-Api-Key": "fixture-perimeter"}):
        for method, path in (("GET", VERSION), ("POST", UPLOAD)):
            assert client.request(method, prefix + path, headers=headers).status_code == 401
    for path in ("/slicer", "/slicer/", "/slicer/typo", VERSION + "/", UPLOAD + "/"):
        for headers in ({}, key):
            result = client.get(prefix + path, headers=headers)
            assert (result.status_code, result.text) == (404, "Check the slicer address in ODIN.")
    denied = client.get(prefix + "/api/v1/models", headers=key)
    assert (denied.status_code, denied.json()["detail"]) == (403, "A slicer key can only send files.")
    assert client.post(prefix + "/api/v1/models").status_code == 401
    assert client.get(prefix + "/api/version").status_code == 401


@pytest.mark.parametrize("case", ["header", "fields", "field_value", "files"])
def test_multipart_limits(receiver, case):
    files = [("file", ("part.gcode", b"G28"))]
    if case == "header":
        files.append(("extra", (None, "ok", "text/plain", {"X-Note": "a" * 8193})))
    elif case == "fields":
        files.extend((f"field{i}", (None, "ok")) for i in range(33))
    elif case == "field_value":
        files.append(("extra", (None, "a" * 4097)))
    else:
        files.append(("file", ("second.gcode", b"G28")))
    response = receiver.post(UPLOAD, headers=mint(receiver), files=files)
    assert (response.status_code, response.text) == (400, "Send one file using your slicer's upload button.")
    assert response.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize("note_headers", [
    {"X-Note": "a" * (9 * 1024)},
    {f"X-Note-{i}": "a" * (3 * 1024) for i in range(3)},
    {f"X-{i}": "v" for i in range(7)},  # Plus Content-Disposition and Content-Type.
], ids=["single-header", "combined-headers", "header-count"])
def test_oversized_file_headers_leave_no_upload(receiver, review_db, tmp_path, monkeypatch, note_headers):
    from starlette import formparsers

    def unexpected_spool(*args, **kwargs):
        pytest.fail("Opened a file spool before validating its headers")

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", unexpected_spool)
    key = mint(receiver, arrival="queue")
    part = ("header-check.gcode", b"G28", "text/plain", note_headers)
    response = receiver.post(UPLOAD, headers=key, files={"file": part})
    assert (response.status_code, response.text) == (400, "Send one file using your slicer's upload button.")
    assert response.headers["content-type"].startswith("text/plain")
    assert not list((tmp_path / "library").glob("*"))
    assert not review_db.execute(text("SELECT 1 FROM print_files WHERE filename='header-check.gcode'")).first()
    assert not review_db.execute(text("SELECT 1 FROM idempotency_keys WHERE path=:path"), {"path": UPLOAD}).first()


@pytest.mark.parametrize("finished_parts", [0, 8], ids=["part", "request"])
@pytest.mark.parametrize("callback", ["on_header_field", "on_header_value"])
def test_header_limit_checked_before_buffering(finished_parts, callback):
    from starlette.datastructures import Headers
    from starlette.formparsers import MultiPartException
    from modules.models_library.routes.slicer import SlicerForm

    parser = SlicerForm(Headers(), None)
    # Each part has two headers whose names and values total exactly 8 KiB.
    value = b"a" * 4095
    for _ in range(finished_parts or 1):
        parser.on_part_begin()
        for _ in range(2):
            parser.on_header_field(b"x", 0, 1)
            parser.on_header_value(value, 0, len(value))
            parser.on_header_end()
    if finished_parts:
        parser.on_part_begin()
    with pytest.raises(MultiPartException):
        getattr(parser, callback)(b"x", 0, 1)
    buffered = sum(len(k) + len(v) for k, v in parser._current_part.item_headers)
    buffered += len(parser._current_partial_header_name) + len(parser._current_partial_header_value)
    assert buffered == (0 if finished_parts else 8 * 1024)


@pytest.mark.parametrize("review_db", DATABASES, indirect=True)
def test_duplicate_window_is_independent_of_audit_retention(receiver, review_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import event
    from core import slicer_tokens

    start = datetime.now(timezone.utc)
    now = start

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(slicer_tokens, "datetime", Clock)
    engine = review_db.get_bind()
    if engine.dialect.name == "postgresql":
        @event.listens_for(engine, "begin")
        def set_time_zone(conn):
            zone = "America/Los_Angeles" if now == start else "Asia/Tokyo"
            conn.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": zone})

    try:
        key = mint(receiver, arrival="queue")
        first = upload(receiver, key)
        assert first.status_code == 201
        review_db.execute(text("DELETE FROM audit_logs WHERE action='slicer.queued'"))
        review_db.commit()
        now = start + timedelta(minutes=4, seconds=59)
        duplicate = upload(receiver, key)
        assert duplicate.status_code == 409
        now = start + timedelta(minutes=5, seconds=1)
        expired = upload(receiver, key)
        assert expired.status_code == 201
        assert review_db.execute(text("SELECT count(*) FROM jobs WHERE item_name='part'")).scalar_one() == 2
    finally:
        if engine.dialect.name == "postgresql":
            event.remove(engine, "begin", set_time_zone)


@pytest.mark.parametrize("review_db", DATABASES, indirect=True)
def test_upgrade_from_078_keeps_existing_tokens(review_db):
    from core.schema import bootstrap_database
    engine = review_db.get_bind()
    # Undo only 079 in the disposable database to recreate the 078 token schema.
    with engine.begin() as conn:
        for column in ("arrival", "printer_id", "cost_center_id"):
            conn.exec_driver_sql(f"ALTER TABLE api_tokens DROP COLUMN {column}")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id='python:079-slicer-arrival'"))
        assert conn.execute(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id='python:078-job-not-before-printer-bed-clear'")).first()
        conn.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes) "
                          "VALUES (3,'Existing','fixture','fixture',:scopes)"), {"scopes": '["read"]'})
    assert bootstrap_database(engine)["applied"] == ["python:079-slicer-arrival"]
    record = review_db.execute(text("SELECT arrival,printer_id,cost_center_id FROM api_tokens WHERE name='Existing'")).one()
    assert tuple(record) == (None, None, None)
    review_db.rollback()
    assert bootstrap_database(engine)["applied"] == []


@pytest.mark.parametrize(("case", "status", "sentence"), [
    ("no_key", 401, "Enter a valid slicer key from your ODIN account."),
    ("wrong_scope", 401, "Create a slicer key in ODIN."),
    ("expired", 401, "Enter a valid slicer key from your ODIN account."),
    ("revoked", 401, "Enter a valid slicer key from your ODIN account."),
    ("type", 400, "Send a 3MF, G-code, or binary G-code file."),
    ("size", 413, "The file exceeds the 512 MiB limit."),
    ("plate", 400, "Choose a plate that exists in this file."),
    ("upload", 403, "Ask an administrator for permission to upload files."),
    ("queue", 403, "Ask an administrator for permission to submit jobs."),
    ("submit", 403, "Choose a cost center where you can submit work."),
    ("quota", 413, "Your quota has been reached, so check your allowance before sending again."),
    ("license", 403, "Ask an administrator to check the license for this action."),
    ("disk", 507, "Ask an administrator to free storage space."),
])
def test_refusal_sentences(receiver, review_db, token_client, signed_license, monkeypatch, case, status, sentence):
    import errno
    from core.models import SystemConfig
    from core.errors import ErrorCode, OdinError
    from modules.models_library.routes import slicer
    from modules.organizations import education_access

    name, fields = "part.gcode", {}
    if case in ("submit", "license"):
        _, license_info = signed_license()
        monkeypatch.setattr(education_access, "get_license", lambda: license_info)
        enable_students(review_db)
        key = mint(receiver, user="student", arrival="education", cost_center_id=7)
        if case == "license":
            _, license_info = signed_license(tier="community")
        else:
            review_db.execute(text("UPDATE education_cost_center_grants SET state='revoked' WHERE user_id=1"))
    elif case == "no_key":
        key = {}
    elif case == "wrong_scope":
        key = token_client[1](["admin"])
    else:
        key = mint(receiver, arrival="queue" if case == "queue" else "library")
        if case == "expired":
            review_db.execute(text("UPDATE api_tokens SET expires_at='2000-01-01'"))
        elif case == "revoked":
            review_db.execute(text("DELETE FROM api_tokens"))
        elif case == "type":
            name = "part.stl"
        elif case == "size":
            monkeypatch.setattr(slicer, "MAX_UPLOAD_BYTES", 3)
        elif case == "plate":
            fields["plateindex"] = "2"
        elif case in ("upload", "queue"):
            action = "upload.upload" if case == "upload" else "jobs.submit"
            review_db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {action: []}}))
        elif case in ("quota", "disk"):
            async def unavailable(*args, **kwargs):
                if case == "quota":
                    raise OdinError(ErrorCode.quota_exceeded, "Too large for the current allowance", status=413)
                raise OSError(errno.ENOSPC, "Internal detail")
            monkeypatch.setattr(slicer, "store_print_file", unavailable)
    review_db.commit()
    response = upload(receiver, key, name, **fields)
    assert (response.status_code, response.text) == (status, sentence)
    assert response.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize("reason", ["missing", "permission"])
def test_storage_unavailable(receiver, review_db, monkeypatch, caplog, reason):
    import errno
    from modules.models_library.routes import print_files

    error = errno.ENOENT if reason == "missing" else errno.EACCES
    def unavailable(*args):
        raise OSError(error, "synthetic storage detail", "/test-data/library/file.gcode")
    monkeypatch.setattr(print_files, "_new_upload_path", unavailable)
    result = upload(receiver, mint(receiver))
    assert (result.status_code, result.text) == (503, "Ask an administrator to check ODIN's file storage.")
    assert result.headers["content-type"].startswith("text/plain")
    assert f"errno={error}" in caplog.text
    assert "synthetic storage detail" in caplog.text
    assert "/test-data/library/file.gcode" in caplog.text
    assert not review_db.execute(text("SELECT 1 FROM print_files WHERE filename='part.gcode'")).first()


def test_multipart_disconnect_closes_incomplete_spool(monkeypatch):
    import asyncio
    from starlette.datastructures import Headers, UploadFile
    from starlette.requests import ClientDisconnect
    from modules.models_library.routes.slicer import SlicerForm

    opened = []
    init = UploadFile.__init__
    def track(self, *args, **kwargs):
        init(self, *args, **kwargs)
        opened.append(self.file)
    monkeypatch.setattr(UploadFile, "__init__", track)

    async def interrupted():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="part.gcode"\r\n\r\nG28'
        raise ClientDisconnect()

    parser = SlicerForm(Headers({"Content-Type": "multipart/form-data; boundary=b"}), interrupted())
    with pytest.raises(ClientDisconnect):
        asyncio.run(parser.parse())
    assert len(opened) == 1 and opened[0].closed


@pytest.mark.parametrize("name,payload", [("stored.gcode", b"G28\n"), ("stored.3mf", _sliced_3mf())])
def test_web_and_slicer_record_stored_bytes(receiver, review_db, name, payload):
    from pathlib import Path
    web = receiver.post("/api/print-files/upload", headers=interactive_headers(), files={"file": (name, payload)})
    assert web.status_code == 200
    assert upload(receiver, mint(receiver), name, payload).status_code == 201
    files = review_db.execute(text("SELECT stored_path, storage_bytes FROM print_files WHERE filename=:name"),
                              {"name": name}).all()
    assert len(files) == 2
    for path, size in files:
        assert size == Path(path).stat().st_size == len(payload)


def test_unknown_key_has_no_audit_actor(receiver, review_db):
    assert receiver.get(VERSION, headers={"X-Api-Key": "odin_unknown.slicer"}).status_code == 401
    assert not review_db.execute(text("SELECT 1 FROM audit_logs WHERE action LIKE 'slicer.%'")).first()


@pytest.mark.parametrize("education", [False, True])
def test_slicer_checks_declared_size_before_reading(receiver, review_db, signed_license, monkeypatch, education):
    from starlette.requests import Request
    from core.print_file_limits import EDUCATION_UPLOAD_BYTES, MAX_COMPRESSED_BYTES, MIB
    from core.print_upload_limits import MULTIPART_FRAMING_BYTES
    from modules.models_library.routes.slicer import receive
    from modules.organizations import education_access
    if education:
        _, license_info = signed_license()
        monkeypatch.setattr(education_access, "get_license", lambda: license_info)
        enable_students(review_db)
        key = mint(receiver, user="student", arrival="education", cost_center_id=7)
    else:
        key = mint(receiver)
    limit = EDUCATION_UPLOAD_BYTES if education else MAX_COMPRESSED_BYTES
    headers = [(b"x-api-key", key["X-Api-Key"].encode()),
               (b"content-length", str(limit + MULTIPART_FRAMING_BYTES + 1).encode())]
    async def unread():
        pytest.fail("Oversized request body was read")
    request = Request({"type": "http", "method": "POST", "path": UPLOAD, "headers": headers}, unread)
    result = asyncio.run(receive(request, review_db, upload=True))
    assert (result.status_code, result.body.decode()) == (413, f"The file exceeds the {limit // MIB} MiB limit.")


def test_read_only_token_refused_by_declared_slicer_scope(receiver, token_client, review_db):
    from core.api_token_policy import SLICER_SCOPE
    from core.rbac import _route_scope_marks
    from core.rbac_routes import SLICER_ROUTES
    for method, path in SLICER_ROUTES:
        route, = (r for r in receiver.app.routes if r.path == path and method in r.methods)
        assert SLICER_SCOPE in _route_scope_marks(route)
    result = upload(receiver, token_client[1](["read"]))
    assert (result.status_code, result.text) == (401, "Create a slicer key in ODIN.")
    assert not review_db.execute(text("SELECT 1 FROM print_files WHERE filename='part.gcode'")).first()


@pytest.mark.parametrize("can_create,status", [(True, 201), (False, 403)])
def test_viewer_without_approval_uses_current_scheduling_permissions(receiver, review_db, can_create, status):
    from core.models import SystemConfig
    review_db.merge(SystemConfig(key="require_job_approval", value=False))
    review_db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {
        "upload.upload": ["viewer"], "jobs.submit": ["viewer"], "jobs.create": ["viewer"] if can_create else [],
    }}))
    review_db.commit()
    result = upload(receiver, mint(receiver, user="student", arrival="queue"), print="false")
    assert result.status_code == status
    job = review_db.execute(text("SELECT status,hold FROM jobs WHERE item_name='part'")).first()
    if can_create:
        assert tuple(job) == ("pending", True)
    else:
        assert result.text.startswith("The file is in your library.") and job is None


@pytest.mark.parametrize("length", [None, "1"])
def test_slicer_stream_counts_framing_before_storage(receiver, review_db, monkeypatch, length):
    import httpx
    from core import multipart_bounds
    from modules.models_library.routes import slicer
    monkeypatch.setattr(slicer, "MAX_UPLOAD_BYTES", 64)
    monkeypatch.setattr(multipart_bounds, "MULTIPART_FRAMING_BYTES", 64)
    headers = {**mint(receiver), "content-type": "multipart/form-data; boundary=b"}
    if length:
        headers["content-length"] = length

    async def chunks():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="sample.gcode"\r\n\r\nx'
        yield b'\r\n--b\r\nContent-Disposition: form-data; name="note"\r\n\r\nx\r\n--b--\r\n'

    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver.app),
                                     base_url="http://testserver") as http:
            return await http.post(UPLOAD, headers=headers, content=chunks())
    before = review_db.execute(text("SELECT count(*) FROM print_files")).scalar_one()
    assert asyncio.run(send()).status_code == 413
    assert review_db.execute(text("SELECT count(*) FROM print_files")).scalar_one() == before


def test_slicer_request_header_budget(receiver, review_db):
    fields = [("file", ("sample.gcode", b"G28"))]
    fields.extend(("note", (None, "", None, {"X-Note": "a" * 3500})) for _ in range(20))
    before = review_db.execute(text("SELECT count(*) FROM print_files")).scalar_one()
    response = receiver.post(UPLOAD, files=fields, headers=mint(receiver))
    assert response.status_code == 400 and response.text == "Send one file using your slicer's upload button."
    assert review_db.execute(text("SELECT count(*) FROM print_files")).scalar_one() == before
