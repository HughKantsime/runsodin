"""Real local folders, migrated storage and the ordinary slicer HTTP receiver."""
import errno
import json
import stat
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from core import drop_folders as folders
from core.models import SystemConfig
from modules.models_library import drop_worker as worker
from tests.test_contracts.test_slicer_receiver import (
    interactive_headers, mint, receiver, review_db, signed_license, sqlite_review_db, token_client, upload,
)


def export(path, data=b"G28"):
    path.write_bytes(data)
    old = time.time() - 30
    os.utime(path, (old, old))
    return path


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
    export(target.path / name, b"G28\n")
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
    export(item, b"G28\n")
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
    export(target.path / "part.gcode")
    ready = farm.poll()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(farm.poll, [ready, ready]))
    assert review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == 1
    assert review_db.scalar(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'slicer.%'")) == 1


def test_crash_recovery(farm, monkeypatch, review_db):
    folder = farm.create().path
    export(folder / "part.gcode")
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
        export(folder / name)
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
    assert not farm.poll()
    assert farm.listing()["drop"]["warning"]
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
    export(folder / "part.gcode")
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


@pytest.mark.parametrize("setting", ["switch", "hold", "scope"])
def test_disabled_while_parsing_blocks_storage(farm, monkeypatch, review_db, setting):
    from modules.models_library import upload_stream
    folder = farm.create("library").path
    export(folder / "part.gcode")
    write = upload_stream.write_upload

    def change_setting():
        if setting == "switch":
            farm.switch(False)
        elif setting == "hold":
            review_db.execute(text("UPDATE api_tokens SET drop_hold=FALSE"))
        else:
            review_db.execute(text("""UPDATE api_tokens SET scopes='["read"]'"""))
        review_db.commit()

    async def stop(*args, **kwargs):
        result = await write(*args, **kwargs)
        # A separate interactive writer changes settings during the scoped upload.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(change_setting).result()
        return result

    monkeypatch.setattr(upload_stream, "write_upload", stop)
    farm.poll(farm.poll())
    assert (folder / "rejected/part.gcode.reason.txt").read_text().strip() == (
        "The drop folder settings changed while ODIN was reading this file. Export it again.")
    assert not review_db.scalar(text("SELECT 1 FROM print_files WHERE filename='part.gcode'"))


def test_viewer_approval_alert_matches_receiver_in_itar(farm, receiver, review_db, monkeypatch, signed_license):
    from modules.notifications import services
    from tests.test_contracts.test_slicer_receiver import enable_students, _sliced_3mf

    signed_license(tier="pro", features=["job_approval"])
    enable_students(review_db)
    review_db.merge(SystemConfig(key="require_job_approval", value=True))
    review_db.commit()
    key = mint(receiver, user="student", arrival="queue")
    farm.switch(True)
    row, = receiver.get("/tokens?managed_slicers=true", headers=interactive_headers()).json()
    url = f"/tokens/{row['id']}/drop-folder"
    assert receiver.put(url, headers=interactive_headers(), json={"enabled": True}).is_success
    folder, = farm.root.iterdir()
    export(folder / "student.gcode.3mf", _sliced_3mf())
    plans = []
    monkeypatch.setattr("core.itar.is_itar_mode", lambda: True)
    monkeypatch.setattr(services, "deliver_staged_alert", lambda db, plan: plans.append(plan))
    farm.poll(farm.poll())
    assert (folder / "processed/student.gcode.3mf").exists()
    review_db.execute(text("DELETE FROM idempotency_keys"))
    review_db.commit()
    assert upload(receiver, key, "student.gcode.3mf", _sliced_3mf()).status_code == 201
    assert len(plans) == 2 and plans[0].suppress_external == plans[1].suppress_external
    assert review_db.execute(text("SELECT status,submitted_by FROM jobs ORDER BY id DESC LIMIT 1")).one() == ("submitted", 1)


def test_claim_link_swap_is_never_opened(farm, tmp_path, monkeypatch, review_db):
    folder = farm.create().path
    outside = tmp_path / "elsewhere.gcode"
    outside.write_bytes(b"G28")
    export(folder / "part.gcode", b"G1")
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
    assert not farm.poll()
    assert farm.listing()["drop"]["warning"]
    assert not list((tmp_path / "outside").iterdir())


def test_quiet_period_and_inode(farm, monkeypatch):
    folder = farm.create().path
    item = export(folder / "part.gcode")
    now = int(time.time())
    os.utime(item, (now, now))
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now + 14))
    previous = farm.poll(farm.poll())
    assert item.exists()
    replacement = export(folder / ".new")
    os.utime(replacement, (now, now))
    replacement.replace(item)
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now + 15))
    previous = farm.poll(previous)
    assert item.exists()
    farm.poll(previous)
    assert (folder / "processed/part.gcode").exists()


@pytest.mark.parametrize("reset", ["restart", "change"])
def test_future_mtime_waits_from_first_sighting(farm, monkeypatch, reset):
    folder = farm.create().path
    item = export(folder / "part.gcode")
    now = int(time.time())
    future = now + (11 if reset == "restart" else 3600)
    os.utime(item, (future, future))
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    state = farm.poll()
    now += 10
    if reset == "restart":
        state = {}
    else:
        item.write_bytes(b"G28\nG1")
        os.utime(item, (future, future))
    state = farm.poll(state)
    now += 14
    state = farm.poll(state)
    assert item.exists()
    now += 1
    farm.poll(state)
    assert (folder / "processed/part.gcode").exists()


def test_changed_refused_upload_explains_incomplete_file(farm, monkeypatch, review_db):
    folder = farm.create().path
    export(folder / "bad.3mf")
    submit = worker.submit

    def change(*args):
        result = submit(*args)
        assert "file format" in result[0]
        next(folder.glob(".claims/*/bad.3mf")).write_bytes(b"")
        return result

    monkeypatch.setattr(worker, "submit", change)
    farm.poll(farm.poll())
    assert (folder / "rejected/bad.3mf.reason.txt").read_text().strip() == worker.WRITING
    assert review_db.execute(text("SELECT action FROM audit_logs WHERE action LIKE 'slicer.%'")).all() == [
        ("slicer.refused",)]


@pytest.mark.parametrize("case", ["gcode", "3mf", "reused"])
def test_source_change_after_staging_rolls_back(farm, monkeypatch, receiver, review_db, case, tmp_path):
    from modules.models_library.routes import slicer
    from tests.test_contracts.test_slicer_receiver import _sliced_3mf

    target = farm.create(hold=False)
    if case == "reused":
        assert upload(receiver, target.key).status_code == 201
        review_db.execute(text("DELETE FROM idempotency_keys"))
        review_db.commit()
    before = set((tmp_path / "library").rglob("*.*"))
    item = export(target.path / ("part.3mf" if case == "3mf" else "part.gcode"),
                  _sliced_3mf() if case == "3mf" else b"G28\n")
    original = slicer.queue_upload

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        next(target.path.glob(".claims/*/" + item.name)).write_bytes(b"G28\nG1")
        return result

    monkeypatch.setattr(slicer, "queue_upload", change)
    farm.poll(farm.poll())
    reason = target.path / "rejected" / (item.name + ".reason.txt")
    assert reason.read_text().strip() == "This file was still being written. Export it again."
    assert set((tmp_path / "library").rglob("*.*")) == before
    assert review_db.scalar(text("SELECT count(*) FROM print_files WHERE filename LIKE 'part.%'")) == (case == "reused")
    assert review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == (case == "reused")
    assert not review_db.scalar(text("SELECT count(*) FROM idempotency_keys"))


@pytest.mark.parametrize("arrival", ["queue", "library"])
def test_changed_after_submit(farm, monkeypatch, review_db, arrival):
    folder = farm.create(arrival, hold=False).path
    export(folder / "part.gcode")
    submit = worker.submit

    def change(*args):
        result = submit(*args)
        next(folder.glob(".claims/*/part.gcode")).write_bytes(b"G28\nG1")
        return result

    monkeypatch.setattr(worker, "submit", change)
    farm.poll(farm.poll())
    rows = review_db.execute(text("SELECT action,details,entity_id FROM audit_logs WHERE action LIKE 'slicer.%' ORDER BY id")).all()
    assert len(rows) == 2 and rows[-1].action == "slicer.changed_after_pickup"
    assert rows[0][1:] == rows[1][1:]
    assert farm.listing()["drop"]["last_result"] == rows[-1].action
    assert review_db.scalar(text("SELECT count(*) FROM print_files WHERE filename='part.gcode'")) == 1
    reason = (folder / "rejected/part.gcode.reason.txt").read_text().strip()
    if arrival == "queue":
        assert review_db.scalar(text("SELECT hold FROM jobs WHERE print_file_id IS NOT NULL"))
        assert reason == ("This file changed after ODIN picked it up. Its job was put on hold. "
                          "Check the job or export the file again.")
    else:
        assert "library" in reason and "hold" not in reason


def test_sticky_inbox_created_and_upgraded(farm):
    folder = farm.create().path
    assert folder.stat().st_mode & stat.S_ISVTX
    folder.chmod(0o770)
    farm.poll()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o1770


@pytest.mark.parametrize("name", ["", "processed", "rejected", ".claims"])
def test_foreign_directory_stops_scan(farm, monkeypatch, name, caplog):
    folder = farm.create().path
    old = export(folder / "processed/keep")
    os.utime(old, (1, 1))
    target = (folder / name).stat()
    fstat = os.fstat

    def foreign(fd):
        info = fstat(fd)
        if os.path.samestat(info, target):
            return SimpleNamespace(st_uid=os.geteuid() + 1, st_mode=info.st_mode,
                                   st_dev=info.st_dev, st_ino=info.st_ino)
        return info

    monkeypatch.setattr(os, "fstat", foreign)
    farm.poll()
    farm.poll()
    assert old.exists() and farm.listing()["drop"]["warning"]
    assert len([r for r in caplog.records if r.name == "odin.drop"]) == 1


@pytest.mark.parametrize("name", ["processed", "rejected", ".claims", "sticky"])
def test_moved_after_lock_skips_pruning(farm, monkeypatch, name):
    folder = farm.create().path
    old = export(folder / "processed/keep")
    os.utime(old, (1, 1))
    lock = worker.fcntl.flock

    def swap(fd, flags):
        lock(fd, flags)
        if os.path.samestat(os.fstat(fd), folder.stat()):
            if name == "sticky":
                folder.chmod(0o750)
            else:
                (folder / name).rename(folder / "moved")
                (folder / name).mkdir()

    monkeypatch.setattr(worker.fcntl, "flock", swap)
    farm.poll()
    assert (folder / ("moved" if name == "processed" else "processed") / "keep").exists()
    assert farm.listing()["drop"]["warning"]


@pytest.mark.parametrize("child", folders.CHILDREN)
def test_separate_device_refuses_enable_and_scan(farm, receiver, monkeypatch, child):
    target = farm.create()
    item = export(target.path / "part.gcode")
    ready = farm.poll()
    mounted = (target.path / child).stat()

    def on_other_device(read):
        def info(*args, **kwargs):
            result = read(*args, **kwargs)
            if os.path.samestat(result, mounted):
                return os.stat_result((*result[:2], result.st_dev + 1, *result[3:]))
            return result
        return info

    monkeypatch.setattr(os, "fstat", on_other_device(os.fstat))
    monkeypatch.setattr(os, "stat", on_other_device(os.stat))
    farm.poll(ready)
    assert item.exists() and farm.listing()["drop"]["warning"]
    result = receiver.put(target.url, headers=interactive_headers(), json={"enabled": True})
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "drop_unsupported"


@pytest.mark.parametrize("destination", ["processed", "rejected", "retry", "inbox", "foreign", "extra"])
def test_interrupted_link(farm, destination, review_db, tmp_path):
    folder = farm.create().path
    claim = folder / ".claims" / ("a" * 32)
    claim.mkdir()
    source = export(claim / "part.gcode")
    twin = {"retry": folder / ("retry-" + "b" * 32 + "-part.gcode"),
            "inbox": folder / source.name, "foreign": tmp_path / source.name,
            "extra": folder / "processed" / source.name}.get(destination, folder / destination / source.name)
    twin.hardlink_to(source)
    if destination == "extra":
        (tmp_path / "other").hardlink_to(source)
    os.utime(claim, (1, 1))
    farm.poll()
    assert not claim.exists() and twin.read_bytes() == b"G28"
    if destination in ("foreign", "extra"):
        assert (folder / "rejected/part.gcode.reason.txt").read_text()
    else:
        assert twin.stat().st_nlink == 1
    if destination == "rejected":
        assert (folder / "rejected/part.gcode.reason.txt").read_text().strip() == (
            "ODIN stopped while refusing this file. Export it again if you still need it.")
    assert not review_db.scalar(text("SELECT count(*) FROM print_files WHERE filename='part.gcode'"))


@pytest.mark.parametrize("existing", [False, True])
def test_interrupted_rejection_recovers_collision_note(farm, monkeypatch, existing):
    folder = farm.create().path
    export(folder / "bad.3mf")
    (folder / "rejected/bad.3mf").write_bytes(b"keep")
    open_file = os.open

    def interrupt(name, *args, **kwargs):
        if name == "bad-1.3mf.reason.txt":
            raise OSError()
        return open_file(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", interrupt)
        farm.poll(farm.poll())
        claim, = (folder / ".claims").iterdir()
        os.utime(claim, (1, 1))
        farm.poll()
        assert (claim / "bad.3mf").exists()
    note = folder / "rejected/bad-1.3mf.reason.txt"
    assert not note.exists()
    if existing:
        note.write_text("keep")
    farm.poll()
    assert note.read_text().strip() == ("keep" if existing else worker.REFUSED)
    assert not claim.exists()


@pytest.mark.parametrize("changed", [False, True])
def test_final_audit_before_crash(farm, monkeypatch, review_db, changed):
    folder = farm.create(hold=False).path
    export(folder / "part.gcode")
    submit = worker.submit

    def interrupt(*args):
        if changed:
            result = submit(*args)
            next(folder.glob(".claims/*/part.gcode")).write_bytes(b"G1")
            return result
        return submit(*args[:4], "Refused.", *args[5:])

    def crash(*args):
        raise OSError()

    with monkeypatch.context() as patch:
        patch.setattr(worker, "submit", interrupt)
        patch.setattr(worker, "publish", crash)
        farm.poll(farm.poll())
    claim, = (folder / ".claims").iterdir()
    os.utime(claim, (1, 1))
    review_db.execute(text("DELETE FROM idempotency_keys"))
    review_db.commit()
    farm.poll(farm.poll())
    assert not list(folder.glob("*.gcode"))
    reason = (folder / "rejected/part.gcode.reason.txt").read_text().strip()
    if changed:
        assert "put on hold" in reason
    else:
        assert reason == "ODIN refused this file before a restart. Export it again if you still need it."
    assert review_db.scalar(text("SELECT count(*) FROM jobs WHERE print_file_id IS NOT NULL")) == int(changed)


@pytest.mark.parametrize("operation", ["link", "rename", "flock", "replace"])
def test_enable_probes_filesystem(farm, monkeypatch, receiver, operation):
    mint(receiver, arrival="queue")
    farm.switch(True)
    url = f"/tokens/{farm.listing()['id']}/drop-folder"

    def unsupported(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "unsupported")

    if operation == "replace":
        # A broken link implementation silently accepts an occupied destination.
        link = os.link

        def overwrite(*args, **kwargs):
            try:
                link(*args, **kwargs)
            except FileExistsError:
                pass
        monkeypatch.setattr(os, "link", overwrite)
    else:
        monkeypatch.setattr(worker.fcntl if operation == "flock" else os, operation, unsupported)
    result = receiver.put(url, headers=interactive_headers(), json={"enabled": True})
    assert result.status_code == 409
    assert result.json()["detail"] == {
        "code": "drop_unsupported",
        "message": ("This folder's file system cannot be used for drop folders. "
                    "Use a folder on ODIN's own data volume."),
    }
    assert not list(farm.root.glob("*/.claims/*"))


def test_probe_only_cleans_old_owned_probe_directories(farm, monkeypatch, caplog):
    folder = farm.create().path
    claims = folder / ".claims"
    stale, recent, extra, foreign, linked, invalid = [
        claims / ("probe-" + c * 32) for c in "abcdez"]
    for path in (stale, recent, extra, foreign, linked, invalid):
        path.mkdir()
        (path / "a").touch()
    (stale / "c").hardlink_to(stale / "a")
    (extra / "keep").touch()
    (linked / "b").symlink_to(extra / "keep")
    (claims / ("probe-" + "f" * 32)).symlink_to(invalid)
    for path in (stale, extra, foreign, linked, invalid):
        os.utime(path, (1, 1))
    fstat = os.fstat
    other = foreign.stat()

    def foreign_owner(fd):
        info = fstat(fd)
        if os.path.samestat(info, other):
            return os.stat_result((*info[:4], info.st_uid + 1, *info[5:]))
        return info

    monkeypatch.setattr(os, "fstat", foreign_owner)
    with folders.open_folder(folder.name) as opened:
        folders.probe(opened.claims)
    assert not stale.exists()
    assert all((path / "a").exists() for path in (recent, extra, foreign, linked, invalid))
    assert (extra / "keep").exists() and (linked / "b").is_symlink()
    assert all(path.name in caplog.text for path in (extra, linked))


def test_scan_removes_only_orphan_health_in_one_statement(farm, review_db):
    folder = farm.create().path
    retained = folders.HEALTH + folder.name
    unrelated = "dropXhealth:other"
    orphaned = [folders.HEALTH + suffix for suffix in ("one", "two")]
    review_db.execute(text("UPDATE api_tokens SET drop_hold=NULL"))
    for name in (retained, unrelated, *orphaned):
        review_db.add(SystemConfig(key=name, value={"issues": []}))
    review_db.commit()
    deletes = []

    def count_deletes(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("DELETE"):
            deletes.append(statement)

    engine = review_db.get_bind()
    event.listen(engine, "before_cursor_execute", count_deletes)
    try:
        farm.poll()
    finally:
        event.remove(engine, "before_cursor_execute", count_deletes)
    assert len(deletes) == 1
    review_db.expire_all()
    assert all(review_db.get(SystemConfig, name) is None for name in orphaned)
    assert all(review_db.get(SystemConfig, name) for name in (retained, unrelated))


def test_lock_error_probe_limit_and_warning(farm, monkeypatch, caplog):
    folder = farm.create().path
    calls = []
    clock = SimpleNamespace(time=time.time)
    now = time.time()
    monkeypatch.setattr(worker, "time", clock)

    def failed(fd, flags):
        calls.append(fd)
        raise OSError(errno.ENOLCK, "lock unavailable")

    monkeypatch.setattr(worker.fcntl, "flock", failed)
    for offset in (0, 5, 599, 600):
        clock.time = lambda: now + offset
        farm.poll()
    assert len(calls) == 6  # four scans and two probes
    assert farm.listing()["drop"]["warning"]
    assert len([r for r in caplog.records if r.name == "odin.drop"]) == 1
    assert not list((folder / ".claims").iterdir())


def test_prune_skips_one_bad_file(farm, monkeypatch, caplog):
    folder = farm.create().path
    export(folder / "new.gcode")
    for name in ("keep", "remove"):
        os.utime(export(folder / "processed" / name), (1, 1))
    unlink = os.unlink

    def denied(name, *args, **kwargs):
        if name == "keep":
            raise PermissionError()
        return unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", denied)
    farm.poll(farm.poll())
    assert (folder / "processed/new.gcode").exists()
    assert (folder / "processed/keep").exists() and not (folder / "processed/remove").exists()
    assert len([r for r in caplog.records if r.name == "odin.drop"]) == 1


def test_data_dir_and_override(farm, monkeypatch, receiver):
    data = farm.root.parent / "volume"
    monkeypatch.setenv("ODIN_DATA_DIR", str(data))
    monkeypatch.delenv("ODIN_DROP_ROOT")
    assert folders.root() == data / "dropbox"
    mint(receiver, arrival="library")
    farm.switch(True)
    url = f"/tokens/{farm.listing()['id']}/drop-folder"
    result = receiver.put(url, headers=interactive_headers(), json={"enabled": True})
    assert result.status_code == 409 and "check the drop folder" in result.text and not data.exists()
    data.mkdir()
    assert receiver.put(url, headers=interactive_headers(), json={"enabled": True}).is_success
    relative = Path(farm.listing()["drop"]["path"])
    assert relative.parent == Path("dropbox") and (data / relative).is_dir()
    monkeypatch.setenv("ODIN_DROP_ROOT", str(data / "custom"))
    assert folders.display_path("key") == "custom/key"


@pytest.mark.parametrize("case", ["off", "plan", "scope"])
def test_can_always_disable(farm, receiver, signed_license, case, review_db):
    target = farm.create()
    if case == "off":
        farm.switch(False)
    elif case == "plan":
        signed_license()
    else:
        review_db.execute(text("""UPDATE api_tokens SET scopes='["read"]'"""))
        review_db.commit()
    assert receiver.put(target.url, headers=interactive_headers(), json={"enabled": False}).is_success
    assert review_db.scalar(text("SELECT drop_hold FROM api_tokens WHERE drop_folder IS NOT NULL")) is None


def test_listing_only_reads_worker_health(farm, monkeypatch, review_db):
    folder = farm.create().path
    with monkeypatch.context() as patch:
        patch.setattr(folders, "open_folder", lambda *a: pytest.fail("route touched disk"))
        initial = farm.listing()["drop"]
        assert not initial["warning"] and not initial["checked"]
    farm.poll()
    assert farm.listing()["drop"]["checked"]
    folder.rename(folder.with_name("moved"))
    assert not farm.listing()["drop"]["warning"]
    farm.poll()
    review_db.expire_all()
    assert farm.listing()["drop"]["warning"]
    folder.with_name("moved").rename(folder)
    farm.poll()
    assert not farm.listing()["drop"]["warning"]


def test_request_and_drop_expiry_agree(monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    from core import dependencies

    monkeypatch.setattr(dependencies, "verify_password", lambda *a: True)
    monkeypatch.setattr(dependencies, "_token_principal", lambda *a, **kw: {"id": 1})
    db = MagicMock()
    row = SimpleNamespace(id=1, token_hash="sample", last_used_at=datetime.now(timezone.utc), user_id=1,
                          token_prefix="odin_x", arrival="library", drop_hold=True)
    db.execute.return_value.fetchall.return_value = [row]
    db.execute.return_value.first.return_value = row
    request = SimpleNamespace(state=SimpleNamespace())
    for raw in (None, "2000-01-01T10:00:00", "2999-01-01T10:00:00", "2000-01-01T10:00:00Z",
                "2999-01-01T10:00:00+02:00", datetime(2999, 1, 1), "invalid", 12, 0, ""):
        row.expires_at = raw
        allowed = dependencies.resolve_user_api_token("odin_x", db, request, for_slicer=True)
        owner = dependencies.resolve_drop_owner(db, request, 1, "key")
        assert bool(owner) == bool(allowed), raw


def test_limits_documented():
    repo = Path(__file__).resolve().parents[2]
    for path in ("CHANGELOG.md", "docs/SCHEMA_MIGRATIONS.md"):
        assert any("15 seconds" in line and "local file system" in line and "one ODIN installation" in line
                   for line in (repo / path).read_text().splitlines())


def test_two_workers_one_failed_lock_probe(farm, monkeypatch, caplog):
    import threading

    folder = farm.create().path
    barrier = threading.Barrier(2)
    probes = []

    def failed(fd, flags):
        if os.path.samestat(os.fstat(fd), folder.stat()):
            barrier.wait(timeout=5)
        else:
            probes.append(fd)
        raise OSError(errno.ENOLCK, "lock unavailable")

    monkeypatch.setattr(worker.fcntl, "flock", failed)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(farm.poll, [{}, {}]))
    assert len(probes) == 1
    assert len([r for r in caplog.records if r.name == "odin.drop"]) == 1
    assert farm.listing()["drop"]["warning"]


@pytest.mark.parametrize("crash", [False, True])
def test_started_job_is_not_held_on_replacement(farm, monkeypatch, review_db, crash):
    folder = farm.create(hold=False).path
    export(folder / "part.gcode")
    submit = worker.submit

    def started(*args):
        result = submit(*args)
        review_db.execute(text("UPDATE jobs SET status='printing',actual_start=CURRENT_TIMESTAMP "
                               "WHERE print_file_id IS NOT NULL"))
        review_db.commit()
        replacement = export(folder / ".new", b"G1")
        replacement.replace(next(folder.glob(".claims/*/part.gcode")))
        return result

    def interrupt(*args):
        raise OSError()

    with monkeypatch.context() as patch:
        patch.setattr(worker, "submit", started)
        if crash:
            patch.setattr(worker, "publish", interrupt)
        farm.poll(farm.poll())
    if crash:
        claim, = (folder / ".claims").iterdir()
        os.utime(claim, (1, 1))
        farm.poll()
    assert (folder / "rejected/part.gcode").read_bytes() == b"G1"
    assert "hold" not in (folder / "rejected/part.gcode.reason.txt").read_text()
    assert review_db.scalar(text("SELECT hold FROM jobs WHERE print_file_id IS NOT NULL")) == 0
    assert farm.listing()["drop"]["last_result"] == "slicer.changed_after_pickup"
