"""Real local folders, migrated storage and the ordinary slicer HTTP receiver."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from core import drop_folders as folders
from core.models import SystemConfig
from modules.models_library import drop_worker as worker
from tests.test_contracts.test_slicer_receiver import (
    interactive_headers, mint, receiver, review_db, signed_license, sqlite_review_db, token_client, upload,
)


@pytest.fixture
def farm(receiver, review_db, tmp_path, monkeypatch):
    root = tmp_path.resolve() / "dropbox"
    monkeypatch.setenv("ODIN_DROP_ROOT", str(root))
    factory = sessionmaker(bind=review_db.get_bind())

    def switch(enabled):
        review_db.merge(SystemConfig(key=folders.KEY, value=enabled))
        review_db.commit()

    def listing():
        tokens = receiver.get("/tokens", headers=interactive_headers()).json()
        return next(entry for entry in tokens if entry["scopes"] == ["submit:slicer"])

    def create(arrival="queue", hold=True, **kwargs):
        key = mint(receiver, arrival=arrival, **kwargs)
        switch(True)
        url = f"/tokens/{listing()['id']}/drop-folder"
        response = receiver.put(url, headers=interactive_headers(), json={"enabled": True, "hold": hold})
        assert response.status_code == 200
        return SimpleNamespace(key=key, url=url, path=Path(listing()["drop"]["path"]))

    return SimpleNamespace(root=root, create=create, listing=listing, switch=switch,
                           poll=lambda state=None: worker.poll(state or {}, factory))


def test_stable_only_direct_print_files(farm, tmp_path, review_db):
    folder = farm.create().path
    outside = tmp_path / "outside.gcode"
    outside.write_bytes(b"G28")
    (folder / "link.gcode").symlink_to(outside)
    (folder / "hard.gcode").hardlink_to(outside)
    (folder / "sub").mkdir()
    (folder / "sub" / "part.gcode").write_bytes(b"G28")
    os.mkfifo(folder / "pipe.gcode")
    for name in (".x.gcode", "~x.3mf", "Thumbs.db", "desktop.ini", "x.gcode.tmp", "x.3mf.part",
                 "x.gcode.crdownload", "x.stl", "..\\x.gcode"):
        (folder / name).write_bytes(b"x")
    assert not worker.eligible("../x.gcode") and not worker.eligible("/x.gcode")
    assert not farm.poll()
    item = folder / "part.GCODE"
    item.write_bytes(b"G2")
    first = farm.poll()
    item.write_bytes(b"G28")
    second = farm.poll(first)
    assert item.exists()
    os.utime(item, (1, 1))
    third = farm.poll(second)
    assert item.exists()
    farm.poll(third)
    assert (folder / "processed" / item.name).read_bytes() == outside.read_bytes()
    assert (folder / "sub" / "part.gcode").exists()
    assert review_db.scalar(text("SELECT count(*) FROM print_files WHERE filename='part.GCODE'")) == 1


@pytest.mark.parametrize("arrival,hold", [("library", True), ("queue", True), ("queue", False)])
def test_receiver_parity(farm, receiver, review_db, arrival, hold):
    target = farm.create(arrival, hold)
    name = "part.gcode"
    (target.path / name).write_bytes(b"G28\n")
    farm.poll(farm.poll())
    assert (target.path / "processed" / name).exists()
    db = review_db

    def read():
        row = db.execute(text("SELECT f.id,f.filename,f.file_hash,f.created_by,f.org_id,m.name "
                              "FROM print_files f JOIN models m ON m.id=f.model_id ORDER BY f.id DESC LIMIT 1")).one()
        jobs = db.execute(text("SELECT plate_index,hold,status,submitted_by FROM jobs WHERE print_file_id=:id ORDER BY id DESC LIMIT 1"),
                          {"id": row.id}).all()
        receipt = db.execute(text("SELECT user_id,method,path,request_hash,state,response_status FROM idempotency_keys "
                                  "WHERE request_hash=:digest"), {"digest": row.file_hash}).all()
        audit = db.execute(text("SELECT action,details,ip_address FROM audit_logs WHERE action LIKE 'slicer.%' "
                                "ORDER BY id DESC LIMIT 1")).one()
        return (row[1:], jobs, receipt, audit.action), json.loads(audit.details), audit.ip_address

    dropped, details, address = read()
    assert address is None
    assert len(details.pop("claim")) == 32
    assert details.pop("source") == "drop_folder" and details.pop("folder") == target.path.name
    assert dropped[1] == ([(0, hold, "pending", 3)] if arrival == "queue" else [])
    assert len(dropped[2]) == (arrival == "queue")
    assert farm.listing()["drop"]["last_result"] == dropped[-1]
    db.execute(text("DELETE FROM idempotency_keys"))
    db.commit()
    assert upload(receiver, target.key, name, print="false" if hold else "true").status_code == 201
    sent, remote_details, _ = read()
    assert sent == dropped and remote_details == details


@pytest.mark.parametrize("case,word", [
    ("expired", "valid slicer key"), ("inactive", "valid slicer key"), ("scope", "Create a slicer key"),
    ("upload.upload", "upload files"), ("jobs.submit", "submit jobs"), ("printer", "selected destination"),
    ("duplicate", "existing job"), ("size", "MiB limit"), ("bad", "file format"),
    ("education", "student"), ("off", "turn on"), ("plan", "student"), ("disk", "free storage"),
    ("license", "license access"),
])
def test_refusal(farm, review_db, receiver, case, word, monkeypatch, signed_license):
    from modules.models_library import upload_stream
    from core import dependencies, license_lock

    db = review_db
    db.execute(text("INSERT INTO printers(id,name,org_id) VALUES (20,'Queue printer',1)"))
    db.commit()
    target = farm.create(printer_id=20 if case == "printer" else None)
    item = target.path / ("bad.3mf" if case == "bad" else "part.gcode")
    item.write_bytes(b"G28\n")
    previous = farm.poll()
    if case in ("off", "expired", "plan"):
        # Once disabled, no new claim is permitted. Lose authority just after rename.
        original = worker.submit

        def race(*args):
            if case == "off":
                farm.switch(False)
            elif case == "expired":
                db.execute(text("UPDATE api_tokens SET expires_at='2000-01-01'"))
                db.commit()
            else:
                signed_license()
            return original(*args)
        monkeypatch.setattr(worker, "submit", race)
    elif case == "inactive":
        db.execute(text("UPDATE users SET is_active=FALSE WHERE id=3"))
    elif case == "scope":
        db.execute(text("""UPDATE api_tokens SET scopes='["read"]'"""))
    elif case == "education":
        db.execute(text("UPDATE api_tokens SET arrival='education'"))
    elif case == "printer":
        db.execute(text("UPDATE printers SET org_id=2,shared=FALSE WHERE id=20"))
    elif "." in case:
        db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {case: []}}))
    elif case == "size":
        monkeypatch.setattr(upload_stream, "MAX_UPLOAD_BYTES", 3)
    elif case == "duplicate":
        assert upload(receiver, target.key).status_code == 201
    elif case == "disk":
        def full(*args):
            import errno
            raise OSError(errno.ENOSPC, "full")
        monkeypatch.setattr(upload_stream, "check_disk_space", full)
    elif case == "license":
        def locked(*args, **kwargs):
            raise license_lock.LicenseLockError("license_user_locked")
        monkeypatch.setattr(license_lock, "enabled", lambda: True)
        monkeypatch.setattr(dependencies, "authorize_user", locked)
    db.commit()
    farm.poll(previous)
    rejected = target.path / "rejected"
    assert (rejected / item.name).exists()
    assert word in (rejected / (item.name + ".reason.txt")).read_text()
    assert db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == (case == "duplicate")
    assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='slicer.refused'")) == 1


@pytest.mark.parametrize("case", ["expired", "deleted", "off", "disabled", "plan"])
def test_stopped_never_opens_folder(farm, receiver, review_db, monkeypatch, case, signed_license):
    target = farm.create()
    item = target.path / "part.gcode"
    item.write_bytes(b"G28")
    previous = farm.poll()
    if case == "expired":
        review_db.execute(text("UPDATE api_tokens SET expires_at='2000-01-01'"))
    elif case == "deleted":
        assert receiver.delete(target.url.removesuffix("/drop-folder"), headers=interactive_headers()).is_success
    elif case == "disabled":
        assert receiver.put(target.url, headers=interactive_headers(), json={"enabled": False}).is_success
    elif case == "plan":
        signed_license()
    else:
        farm.switch(False)
    review_db.commit()
    monkeypatch.setattr(folders, "open_folder", lambda *a, **k: pytest.fail("opened a stopped folder"))
    assert farm.poll(previous) == {}
    assert item.exists()


def test_two_workers(farm, review_db):
    target = farm.create()
    (target.path / "part.gcode").write_bytes(b"G28")
    ready = farm.poll()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(farm.poll, [ready, ready]))
    assert review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == 1
    assert review_db.scalar(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'slicer.%'")) == 1


def test_crash_recovery(farm, monkeypatch, review_db):
    folder = farm.create().path
    (folder / "part.gcode").write_bytes(b"G28")
    for attempt in range(2):
        with monkeypatch.context() as patch:
            def crash(*args):
                raise OSError()
            patch.setattr(worker, "finish", crash)
            farm.poll(farm.poll())
        claim, = (folder / ".claims").iterdir()
        farm.poll()
        assert claim.exists()
        os.utime(claim, (1, 1))
        farm.poll()
        if not attempt:
            assert len(list(folder.glob("retry-*.gcode"))) == 1
    assert worker.CRASH in (folder / "rejected/part.gcode.reason.txt").read_text()
    assert not review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL"))


def test_prune_and_collisions(farm, tmp_path):
    folder = farm.create("library").path
    old = time.time() - 8 * 86400
    outside = tmp_path / "keep"
    outside.write_bytes(b"keep")
    os.utime(outside, (old, old))
    for name in ("processed", "rejected"):
        archive = folder / name
        (archive / "link").symlink_to(outside)
        (archive / "old").write_bytes(b"x")
        os.utime(archive / "old", (old, old))
        (archive / "new").write_bytes(b"x")
    for name in ("part.gcode", "bad.3mf"):
        (folder / name).write_bytes(b"G28")
        (folder / ("processed" if name == "part.gcode" else "rejected") / name).write_bytes(b"keep")
    (folder / "rejected" / "bad-1.3mf.reason.txt").write_text("keep")
    farm.poll(farm.poll())
    assert (folder / "processed/part-1.gcode").exists()
    assert (folder / "rejected/bad-2.3mf.reason.txt").exists()
    for name in ("processed", "rejected"):
        archive = folder / name
        assert (archive / "new").exists() and not (archive / "old").exists()
        assert (archive / "link").is_symlink()
    assert outside.read_bytes() == b"keep"


@pytest.mark.parametrize("component", ["root", "inbox", "rejected", "processed", ".claims"])
def test_directory_swap(farm, tmp_path, component):
    folder = farm.create().path
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    sentinel = outside / "test.gcode"
    sentinel.write_bytes(b"keep")
    os.utime(sentinel, (1, 1))
    path = {"root": farm.root, "inbox": folder}.get(component, folder / component)
    path.rename(path.with_name("previous"))
    path.symlink_to(outside)
    assert farm.listing()["drop"]["warning"]
    assert not farm.poll()
    assert sentinel.read_bytes() == b"keep"


def test_admin_setting_and_credential_controls(farm, receiver, review_db, token_client, signed_license):
    from modules.system import routes_config
    receiver.app.include_router(routes_config.router)
    headers = interactive_headers()
    mint(receiver)
    url = f"/tokens/{farm.listing()['id']}/drop-folder"
    assert not farm.listing()["drop"]["available"]
    assert receiver.put(url, headers=headers, json={"enabled": True}).status_code == 403
    assert not farm.root.exists()
    body = {"drop_folders": True}
    assert receiver.put("/config", headers=headers, json=body).status_code == 403
    review_db.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    review_db.commit()
    assert receiver.put("/config", headers=headers, json=body).status_code == 200
    assert receiver.get("/config", headers=headers).json()["drop_folders"] is True
    assert receiver.put(url, headers=headers, json={"enabled": True, "path": "../x"}).status_code == 422
    assert receiver.put(url, headers=token_client[1](["admin"]), json={"enabled": True}).status_code == 403
    assert receiver.put(url, headers=headers, json={"enabled": True}).is_success
    assert farm.listing()["drop"]["hold"] is True
    signed_license()
    assert receiver.put(url, headers=headers, json={"enabled": True}).status_code == 403


def test_crash_after_commit_does_not_repeat_job(farm, review_db, monkeypatch):
    folder = farm.create().path
    (folder / "part.gcode").write_bytes(b"G28")
    with monkeypatch.context() as patch:
        def crash(*args):
            raise OSError()
        patch.setattr(worker, "publish", crash)
        farm.poll(farm.poll())
    claim, = (folder / ".claims").iterdir()
    review_db.execute(text("DELETE FROM idempotency_keys"))
    review_db.commit()
    os.utime(claim, (1, 1))
    farm.poll(farm.poll())
    assert (folder / "processed/part.gcode").exists()
    assert review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == 1


def test_admin_scope_and_owner(farm, receiver, review_db):
    from core.auth import create_access_token

    def headers(user):
        return {"Authorization": "Bearer " + create_access_token({"sub": user})}

    mint(receiver, user="student")
    mint(receiver, user="foreign")
    farm.switch(True)
    listing = receiver.get("/tokens?managed_slicers=true", headers=interactive_headers()).json()
    entry, = listing
    assert entry["owner_username"] == "student" and "prefix" not in entry
    url = f"/tokens/{entry['id']}/drop-folder"
    body = {"enabled": True}
    assert receiver.put(url, headers=headers("manager"), json=body).status_code == 404
    assert receiver.put(url, headers=headers("foreign"), json=body).status_code == 403
    assert receiver.put(url, headers=interactive_headers(), json=body).is_success
    owner, = receiver.get("/tokens", headers=headers("student")).json()
    assert owner["drop"]["enabled"]
    assert receiver.put(url, headers=headers("student"), json={"enabled": False}).is_success
    assert receiver.put(url, headers=headers("student"), json=body).is_success
    again, = receiver.get("/tokens", headers=headers("student")).json()
    assert again["drop"]["path"] == owner["drop"]["path"]


def test_disabled_while_parsing_blocks_storage(farm, monkeypatch, review_db):
    from modules.models_library import upload_stream
    folder = farm.create("library").path
    (folder / "part.gcode").write_bytes(b"G28")
    write = upload_stream.write_upload

    async def stop(*args, **kwargs):
        result = await write(*args, **kwargs)
        farm.switch(False)
        return result

    monkeypatch.setattr(upload_stream, "write_upload", stop)
    farm.poll(farm.poll())
    assert "turn on" in (folder / "rejected/part.gcode.reason.txt").read_text()
    assert not review_db.scalar(text("SELECT 1 FROM print_files WHERE filename='part.gcode'"))


def test_viewer_approval_alert_stays_local_in_itar(farm, receiver, review_db, monkeypatch, signed_license):
    from modules.notifications import services
    from tests.test_contracts.test_slicer_receiver import enable_students, _sliced_3mf

    signed_license(tier="pro", features=["job_approval"])
    enable_students(review_db)
    review_db.merge(SystemConfig(key="require_job_approval", value=True))
    review_db.commit()
    mint(receiver, user="student", arrival="queue")
    farm.switch(True)
    row, = receiver.get("/tokens?managed_slicers=true", headers=interactive_headers()).json()
    url = f"/tokens/{row['id']}/drop-folder"
    assert receiver.put(url, headers=interactive_headers(), json={"enabled": True}).is_success
    folder, = farm.root.iterdir()
    (folder / "student.gcode.3mf").write_bytes(_sliced_3mf())
    plans = []
    monkeypatch.setattr("core.itar.is_itar_mode", lambda: True)
    monkeypatch.setattr(services, "deliver_staged_alert", lambda db, plan: plans.append(plan))
    farm.poll(farm.poll())
    assert (folder / "processed/student.gcode.3mf").exists()
    assert len(plans) == 1 and plans[0].suppress_external
    assert review_db.execute(text("SELECT status,submitted_by FROM jobs ORDER BY id DESC LIMIT 1")).one() == ("submitted", 1)


def test_claim_link_swap_is_never_opened(farm, tmp_path, monkeypatch, review_db):
    folder = farm.create().path
    outside = tmp_path / "elsewhere.gcode"
    outside.write_bytes(b"G28")
    (folder / "part.gcode").write_bytes(b"G1")
    rename = os.rename

    def swap(name, target, *, src_dir_fd, dst_dir_fd):
        os.unlink(name, dir_fd=src_dir_fd)
        os.symlink(outside, name, dir_fd=src_dir_fd)
        rename(name, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(worker.os, "rename", swap)
    farm.poll(farm.poll())
    assert outside.read_bytes() == b"G28"
    assert not review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL"))


def test_corrupt_folder_path_is_never_traversed(farm, review_db, tmp_path):
    farm.create()
    review_db.execute(text("UPDATE api_tokens SET drop_folder='../outside'"))
    review_db.commit()
    (tmp_path / "outside").mkdir()
    assert farm.listing()["drop"]["warning"]
    assert not farm.poll()
    assert not list((tmp_path / "outside").iterdir())
