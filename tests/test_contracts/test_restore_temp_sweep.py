"""Working directories left by deadline-killed historical restore children."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from types import SimpleNamespace

import pytest

from core.schema import preserved035
from modules.system import restore_artifacts as artifacts
from modules.system import restore_coordinator as coordinator
from tests.test_contracts.test_preserved029_bundle import _control


@pytest.fixture
def temp_root(tmp_path, monkeypatch):
    root = tmp_path / "temp"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def test_deadline_killed_restore_leaves_both_folders_until_stale(tmp_path, temp_root, monkeypatch):
    # Run the frozen runner up to its first chdir (inside the child temp directory).
    # Pause there, before database access, and advance just the supervisor's clock.
    launch = subprocess.Popen
    processes = []
    pause_at_chdir = """
import runpy, signal, sys
def pause(event, args):
    if event == 'os.chdir':
        signal.pause()
sys.addaudithook(pause)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""

    def start(argv, **kwargs):
        assert "TMPDIR" not in kwargs["env"]
        kwargs["env"]["TMPDIR"] = str(temp_root)
        process = launch([*argv[:2], "-B", "-c", pause_at_chdir, *argv[2:]], **kwargs)
        processes.append(process)
        return process

    archive = tmp_path / "archive"
    archive.touch(mode=0o600)
    control = tmp_path / "control"
    deadline = time.monotonic() + 30
    data = _control(action="restore035", archive=str(archive), archive_sha256=hashlib.sha256(b"").hexdigest(),
                    password_file=str(archive), maintenance_password_file=str(archive),
                    journal=str(temp_root), directory=str(temp_root), deadline=deadline)
    control.write_text(json.dumps(data))
    control.chmod(0o600)
    monkeypatch.setattr(preserved035.subprocess, "Popen", start)
    monkeypatch.setattr(preserved035, "monotonic", lambda: deadline if any(temp_root.glob("preserved035-child-*")) else time.monotonic())
    with pytest.raises(preserved035.Preserved035Error, match="child deadline exhausted"):
        preserved035._bounded_child(control, deadline)
    assert processes[0].returncode == -signal.SIGKILL
    sources, = temp_root.glob("odin-preserved035-sources-*")
    child, = temp_root.glob("preserved035-child-*")
    backups = tmp_path / "backups"
    backups.mkdir()
    now = max(child.stat().st_mtime, sources.stat().st_mtime)
    assert artifacts.sweep_stale(backups, "unused", None, now=now + preserved035.MAX_SECONDS)["files"] == []
    assert sources.is_dir() and child.is_dir()
    result = artifacts.sweep_stale(backups, "unused", None, now=now + 2 * preserved035.MAX_SECONDS + 1)
    assert set(result["files"]) == {sources.name, child.name}
    assert not list(temp_root.iterdir())


def test_sweep_only_removes_owned_matching_directories(tmp_path, temp_root, monkeypatch):
    target = tmp_path / "untouched"
    target.mkdir()
    marker = target / "marker"
    marker.touch()
    removable = temp_root / "preserved066-child-stale"
    removable.mkdir()
    (removable / "link").symlink_to(target)
    (temp_root / "odin-preserved066-sources-link").symlink_to(target)
    (temp_root / "odin-preserved066-sources-file").touch()
    foreign = temp_root / "preserved066-child-foreign"
    for name in (foreign.name, "odin-preserved066-sourcesX", "preserved-child-1", "preserved066-child-"):
        (temp_root / name).mkdir()
    nested = temp_root / "preserved-child-1" / removable.name
    nested.mkdir()
    for entry in temp_root.iterdir():
        os.utime(entry, (1, 1), follow_symlinks=False)
    original_stat = Path.lstat

    def mock_owner(entry):
        facts = original_stat(entry)
        if entry == foreign:
            return SimpleNamespace(st_mode=facts.st_mode, st_uid=facts.st_uid + 1, st_mtime=facts.st_mtime)
        return facts

    monkeypatch.setattr(Path, "lstat", mock_owner)
    kept = set(temp_root.iterdir()) - {removable}
    assert artifacts.sweep_stale(tmp_path, "unused", None)["files"] == [removable.name]
    assert set(temp_root.iterdir()) == kept and marker.exists() and nested.is_dir()


@pytest.mark.parametrize("fail", [False, True])
def test_restore_sweeps_before_and_after_even_on_failure(tmp_path, temp_root, monkeypatch, caplog, capsys, fail):
    from modules.system import postgres_backup_service as service

    backups = tmp_path / "backups"
    backups.mkdir()
    blocked = temp_root / "preserved066-child-blocked"
    blocked.mkdir()
    os.utime(blocked, (1, 1))
    after = temp_root / "preserved066-child-after"
    remove = artifacts.shutil.rmtree

    def refuse_once(path, *args, **kwargs):
        if path == blocked and not any(blocked.name in msg for msg in caplog.messages):
            raise PermissionError("busy")
        return remove(path, *args, **kwargs)

    def identify(*args):
        assert blocked.exists() and any(blocked.name in msg for msg in caplog.messages)
        after.mkdir()
        os.utime(after, (1, 1))
        if fail:
            raise ValueError("invalid archive")

    monkeypatch.setattr(artifacts.shutil, "rmtree", refuse_once)
    monkeypatch.setattr("modules.system.pre026_restore_stage.identify_contract", identify)
    monkeypatch.setattr(service, "_validate_current_postgres_restore", lambda *a, **kw: "validated")

    def validate():
        return service.validate_postgres_restore(tmp_path / "archive", "unused", "unused", base_dir=tmp_path)
    if fail:
        with pytest.raises(ValueError, match="invalid archive"):
            validate()
    else:
        assert validate() == "validated"
    assert not after.exists()
    assert len([r for r in caplog.records if r.levelname == "WARNING" and blocked.name in r.message]) == 1
    assert after.name in capsys.readouterr().out


@pytest.mark.parametrize("fail", [False, True])
def test_staged_apply_sweeps_at_exit(temp_root, monkeypatch, fail):
    leftover = temp_root / "preserved035-child-leftover"

    def apply(*args, **kwargs):
        leftover.mkdir()
        os.utime(leftover, (1, 1))
        if fail:
            raise ValueError("bad archive")
        return "applied"

    monkeypatch.setattr(coordinator, "_check_server_version", lambda *args: None)
    monkeypatch.setattr(coordinator, "_sweep_stale", lambda *args: None)
    monkeypatch.setattr(coordinator, "postgres_restore_in_progress", lambda paths: True)
    monkeypatch.setattr(coordinator, "apply_pending_postgres_restore", apply)
    if fail:
        with pytest.raises(ValueError, match="bad archive"):
            coordinator._apply_postgres_with_retry("unused", "unused", None, None)
    else:
        assert coordinator._apply_postgres_with_retry("unused", "unused", None, None) == "applied"
    assert not leftover.exists()


def test_parent_can_reuse_its_source_cache_after_a_later_sweep(tmp_path, temp_root, monkeypatch):
    from modules.system import postgres_backup_service as service, pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    archive = tmp_path / "archive"
    archive.write_bytes(b"x" * 128)
    monkeypatch.setattr(service, "_run_pg_tool", lambda *a: "")
    monkeypatch.setattr(service, "_toc_inventory", lambda *a: None)
    monkeypatch.setattr(stage, "archive_ledger_ids", lambda *a: preserved035.ledger_ids())
    assert stage.identify_contract(archive, "unused", None, tmp_path) is stage.PRESERVED035
    source, = temp_root.glob("odin-preserved035-sources-*")
    os.utime(source, (1, 1))
    assert artifacts.sweep_stale(tmp_path, "unused", None)["files"] == []
    assert stage.identify_contract(archive, "unused", None, tmp_path) is stage.PRESERVED035
