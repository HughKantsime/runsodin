"""Working directories left by deadline-killed historical restore children."""
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from core.schema import preserved035
from modules.system import restore_artifacts as artifacts
from modules.system import restore_coordinator as coordinator
from tests.test_contracts.test_preserved029_bundle import _control


@pytest.fixture
def temp_root(unpacked_old_sources, tmp_path, monkeypatch):
    root = tmp_path / "temp"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(root))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (root,))
    return root


def test_deadline_killed_restore_leaves_both_folders_until_stale(tmp_path, temp_root, monkeypatch):
    # Run the frozen runner up to its first chdir (inside the child temp directory).
    # Pause there, before database access, and advance just the supervisor's clock.
    child_root = tmp_path / "child-default"
    child_root.mkdir()
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (tmp_path / "absent", child_root))
    assert Path(tempfile.gettempdir()) == temp_root
    launch = subprocess.Popen
    processes = []
    pause_at_chdir = """
import os, runpy, signal, sys, tempfile
assert not {"TMPDIR", "TEMP", "TMP"}.intersection(os.environ)
child_root = sys.argv.pop(1)
tempfile._candidate_tempdir_list = lambda: [child_root]
def pause(event, args):
    if event == 'os.chdir':
        signal.pause()
sys.addaudithook(pause)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""

    def start(argv, **kwargs):
        assert "TMPDIR" not in kwargs["env"]
        process = launch([*argv[:2], "-B", "-c", pause_at_chdir, str(child_root), *argv[2:]], **kwargs)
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
    monkeypatch.setattr(preserved035, "monotonic", lambda: deadline if any(child_root.glob("preserved035-child-*")) else time.monotonic())
    with pytest.raises(preserved035.Preserved035Error, match="child deadline exhausted"):
        preserved035._bounded_child(control, deadline)
    assert processes[0].returncode == -signal.SIGKILL
    sources, = child_root.glob("odin-preserved035-sources-*")
    child, = child_root.glob("preserved035-child-*")
    backups = tmp_path / "backups"
    backups.mkdir()
    now = max(child.stat().st_mtime, sources.stat().st_mtime)
    assert artifacts.sweep_stale(backups, "unused", None, now=now + preserved035.MAX_SECONDS)["files"] == []
    assert sources.is_dir() and child.is_dir()
    with tempfile.TemporaryDirectory(prefix="preserved035-child-") as server_leftover:
        server_entry = Path(server_leftover)
        os.utime(server_entry, (1, 1))
        result = artifacts.sweep_stale(backups, "unused", None, now=now + artifacts.STALE_SECONDS + 1)
        assert set(result["files"]) == {sources.name, child.name, server_entry.name}
        assert not server_entry.exists()
    assert not list(child_root.iterdir())


def test_sweep_only_removes_owned_matching_directories(tmp_path, temp_root, monkeypatch):
    target = tmp_path / "untouched"
    target.mkdir()
    marker = target / "marker"
    marker.touch()
    removable = temp_root / "preserved066-child-stale123"
    removable.mkdir()
    (removable / "link").symlink_to(target)
    (temp_root / "odin-preserved066-sources-link1234").symlink_to(target)
    (temp_root / "odin-preserved066-sources-file1234").touch()
    foreign = temp_root / "preserved066-child-foreign1"
    for name in (foreign.name, "odin-preserved066-sourcesX", "preserved-child-1", "preserved066-child-",
                 "preserved999-child-fixtures", "preserved066-child-short", "preserved066-child-longer123"):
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
    blocked = temp_root / "preserved066-child-blocked1"
    blocked.mkdir()
    os.utime(blocked, (1, 1))
    after = temp_root / "preserved066-child-after123"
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


@pytest.fixture
def identify(tmp_path, monkeypatch):
    from modules.system import postgres_backup_service as service, pre026_restore_stage as stage

    archive = tmp_path / "archive"
    archive.write_bytes(b"x" * 128)
    monkeypatch.setattr(service, "_run_pg_tool", lambda *a: "")
    monkeypatch.setattr(service, "_toc_inventory", lambda *a: None)

    def identify_ids(ids):
        monkeypatch.setattr(stage, "archive_ledger_ids", lambda *a: ids)
        return stage.identify_contract(archive, "unused", None, tmp_path)

    return identify_ids


def test_parent_can_reuse_its_source_cache_after_a_later_sweep(tmp_path, temp_root, monkeypatch, identify):
    from modules.system import pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    assert identify(preserved035.ledger_ids()) is stage.PRESERVED035
    # Later bundles unpack their own copy of 035 on the way, so ask for the parent's.
    source = Path(preserved035.integrity._MATERIALIZED.name)
    assert source.parent.samefile(temp_root)
    os.utime(source, (1, 1))
    assert artifacts.sweep_stale(tmp_path, "unused", None)["files"] == []
    assert identify(preserved035.ledger_ids()) is stage.PRESERVED035


@pytest.mark.parametrize("stage_seconds", [3600, 20000])
def test_temp_age_uses_six_hours_and_longest_bundle(temp_root, monkeypatch, stage_seconds):
    monkeypatch.setattr(preserved035, "MAX_SECONDS", stage_seconds)
    entry = temp_root / "preserved035-child-abcdefgh"
    entry.mkdir()
    os.utime(entry, (100, 100))
    boundary = 100 + max(artifacts.STALE_SECONDS, 2 * stage_seconds)
    assert artifacts._sweep_preserved_temp(boundary) == []
    assert entry.is_dir()
    assert artifacts._sweep_preserved_temp(boundary + 1) == [entry.name]


def test_folder_removed_by_its_owner_during_the_sweep_is_not_a_warning(temp_root, monkeypatch, caplog):
    gone = temp_root / "odin-preserved035-sources-abcdefgh"
    stale = temp_root / "preserved035-child-abcdefgh"
    gone.mkdir()
    stale.mkdir()
    os.utime(stale, (1, 1))
    real_scan = type(temp_root).iterdir

    def scan_then_owner_removes(root):
        entries = list(real_scan(root))
        if root == temp_root and gone.exists():
            assert gone in entries
            gone.rmdir()
        return iter(entries)

    monkeypatch.setattr(type(temp_root), "iterdir", scan_then_owner_removes)
    with caplog.at_level("WARNING"):
        assert artifacts._sweep_preserved_temp(time.time()) == [stale.name]
    assert caplog.messages == [] and not gone.exists()


def test_cleanup_that_loses_a_child_but_leaves_the_folder_still_warns(temp_root, monkeypatch, caplog):
    entry = temp_root / "preserved035-child-abcdefgh"
    entry.mkdir()

    def child_vanished(path, cutoff):
        raise FileNotFoundError("child")

    monkeypatch.setattr(artifacts, "_remove_stale_temp_dir", child_vanished)
    with caplog.at_level("WARNING"):
        assert artifacts._sweep_preserved_temp(time.time()) == []
    assert caplog.messages == [f"Could not remove restore temp folder {entry.name} (FileNotFoundError)"]


def test_temp_root_alias_is_scanned_once(tmp_path, temp_root, monkeypatch):
    alias = tmp_path / "alias"
    alias.symlink_to(temp_root, target_is_directory=True)
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (alias,))
    entry = temp_root / "preserved035-child-abcdefgh"
    entry.mkdir()
    visited = []
    monkeypatch.setattr(artifacts, "_remove_stale_temp_dir", lambda path, cutoff: visited.append(path.name))
    artifacts._sweep_preserved_temp(time.time())
    assert visited == [entry.name]


@pytest.mark.parametrize("server_has_tempdir", [True, False])
def test_full_child_temp_root_is_still_swept(tmp_path, temp_root, monkeypatch, server_has_tempdir):
    child_root = tmp_path / "child-default"
    child_root.mkdir()
    entry = child_root / "preserved035-child-abcdefgh"
    entry.mkdir()
    os.utime(entry, (1, 1))
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (child_root, temp_root))

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", full)
    if not server_has_tempdir:
        def no_usable_tempdir():
            raise FileNotFoundError("no usable temporary directory")

        monkeypatch.setattr(tempfile, "gettempdir", no_usable_tempdir)
    assert artifacts._sweep_preserved_temp(time.time()) == [entry.name]
    assert not entry.exists()


def test_broken_bundle_does_not_stop_temp_sweep(temp_root, monkeypatch, caplog):
    names = ("preserved034", "preserved035")
    entries = []
    for name in names:
        entry = temp_root / f"{name}-child-abcdefgh"
        entry.mkdir()
        os.utime(entry, (1, 1))
        entries.append(entry)

    def load(name):
        if name == "core.schema.preserved034":
            raise RuntimeError("bundle initialization failed")
        assert name == "core.schema.preserved035"
        return preserved035

    monkeypatch.setattr(artifacts, "iter_modules", lambda path: [SimpleNamespace(name=n) for n in names])
    monkeypatch.setattr(artifacts, "import_module", load)
    assert artifacts._sweep_preserved_temp(time.time()) == [entries[1].name]
    assert entries[0].is_dir() and not entries[1].exists()
    assert len([r for r in caplog.records if r.levelname == "WARNING" and names[0] in r.message]) == 1


def test_child_cwd_fallback_leaves_server_cwd_alone(tmp_path, temp_root, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (tmp_path / "absent",))
    entry = tmp_path / "preserved035-child-abcdefgh"
    entry.mkdir()
    os.utime(entry, (1, 1))
    assert artifacts._sweep_preserved_temp(time.time()) == []
    assert entry.is_dir()


def test_early_contract_match_protects_later_loaded_cache(temp_root, monkeypatch, identify):
    from core.schema import preserved034
    from modules.system import pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    ids = preserved034.ledger_ids()

    def read_ledger():
        preserved035.ledger_ids()
        return ids

    monkeypatch.setattr(preserved034, "ledger_ids", read_ledger)
    assert identify(ids) is stage.PRESERVED034
    source = Path(preserved035.integrity._MATERIALIZED.name)
    os.utime(source, (1, 1))
    assert artifacts._sweep_preserved_temp(time.time()) == []
    assert source.is_dir()


@pytest.mark.parametrize("before_open", [False, True])
def test_swept_cache_is_materialized_again(temp_root, monkeypatch, identify, before_open):
    from modules.system import pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    ids = preserved035.ledger_ids()
    old = Path(preserved035.integrity._MATERIALIZED.name)
    flock = fcntl.flock

    def concurrent_sweep(fd, operation):
        if operation == fcntl.LOCK_SH and old.exists() and os.path.samestat(os.fstat(fd), old.stat()):
            artifacts.shutil.rmtree(old)
        return flock(fd, operation)

    if before_open:
        artifacts.shutil.rmtree(old)
    else:
        monkeypatch.setattr(fcntl, "flock", concurrent_sweep)
    assert identify(ids) is stage.PRESERVED035
    assert not old.exists()
    fresh = Path(preserved035.integrity._MATERIALIZED.name)
    assert fresh != old and fresh.is_dir()
    os.utime(fresh, (1, 1))
    assert artifacts._sweep_preserved_temp(time.time()) == []
    assert preserved035.ledger_ids() == ids


@pytest.mark.parametrize("operation,error", [("open", errno.ELOOP), ("flock", errno.EIO)])
def test_cache_io_error_rebuilds_cache(temp_root, monkeypatch, identify, operation, error):
    from modules.system import pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    ids = preserved035.ledger_ids()
    old = preserved035.integrity._MATERIALIZED
    if operation == "open":
        original = os.open

        def open_cache(path, *args, **kwargs):
            if path == old.name:
                raise OSError(error, "cache unavailable")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(os, "open", open_cache)
    else:
        original = fcntl.flock

        def lock_cache(fd, flags):
            if os.path.samestat(os.fstat(fd), os.stat(old.name)):
                raise OSError(error, "cache unavailable")
            return original(fd, flags)

        monkeypatch.setattr(fcntl, "flock", lock_cache)
    assert identify(ids) is stage.PRESERVED035
    fresh = preserved035.integrity._MATERIALIZED
    assert fresh is not old and fresh in stage._locked_caches


def test_repeated_cache_removal_has_three_rebuild_attempts(temp_root, monkeypatch, identify, caplog):
    from modules.system import pre026_restore_stage as stage

    ledger_ids = preserved035.ledger_ids
    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    ids = ledger_ids()
    preserved035.integrity._MATERIALIZED = None
    reads = 0

    def read_and_remove():
        nonlocal reads
        reads += 1
        if reads > 4:  # Initial contract read plus three rebuilds.
            pytest.fail("cache rebuild limit exceeded")
        result = ledger_ids()
        preserved035.integrity._MATERIALIZED.cleanup()
        return result

    monkeypatch.setattr(preserved035, "ledger_ids", read_and_remove)
    assert identify(ids) is stage.PRESERVED035
    assert reads == 4
    assert len([r for r in caplog.records if r.levelname == "WARNING" and "preserved035" in r.message]) == 1


@pytest.mark.parametrize("contract_fails", [False, True])
def test_final_cache_rebuild_preserves_contract_outcome(temp_root, monkeypatch, identify, caplog, contract_fails):
    from modules.system import pre026_restore_stage as stage

    monkeypatch.setattr(preserved035.integrity, "_MATERIALIZED", None)
    ids = preserved035.ledger_ids()
    cache = preserved035.integrity._MATERIALIZED
    preserved035.integrity._MATERIALIZED = None

    def read_ledger():
        if not Path(cache.name).exists():
            raise OSError("cache rebuild failed")
        preserved035.integrity._MATERIALIZED = cache
        cache.cleanup()
        if contract_fails:
            raise ValueError("original contract error")
        return ids

    monkeypatch.setattr(preserved035, "ledger_ids", read_ledger)
    if contract_fails:
        with pytest.raises(ValueError, match="original contract error"):
            identify(ids)
    else:
        assert identify(ids) is stage.PRESERVED035
    assert any(r.levelname == "WARNING" and "preserved035" in r.message for r in caplog.records)


def test_report_removal_with_closed_stdout_preserves_result(monkeypatch, caplog):
    output = io.StringIO()
    output.close()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", output)
        result = artifacts._report_removed([], ["removed"])
    assert result == {"databases": [], "files": ["removed"]}
    assert "Could not report restore cleanup (ValueError)" in caplog.messages
