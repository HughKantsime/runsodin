import sqlite3

from core import crypto
from modules.system.backup_service import apply_pending_restore, finalize_pending_restore, stage_restore
from tests.backup_restore.test_backup_service import _database, _marker


def test_restore_with_a_camera_from_another_key(tmp_path, monkeypatch):
    live, candidate = tmp_path / "live.db", tmp_path / "candidate.db"
    _database(live, "before")
    _database(candidate, "after")
    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    stored = crypto.encrypt("https://192.0.2.80/stream")
    with sqlite3.connect(candidate) as conn:
        conn.execute("ALTER TABLE printers ADD COLUMN camera_url TEXT")
        conn.execute("UPDATE printers SET camera_url=?", (stored,))

    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    target = f"sqlite:///{live}"
    stage_restore(candidate, target)
    apply_pending_restore(target, pid_file=None)
    assert finalize_pending_restore(target, pid_file=None)["status"] == "restored"
    assert _marker(live) == "after"
    with sqlite3.connect(live) as conn:
        assert conn.execute("SELECT camera_url FROM printers").fetchone() == (stored,)
