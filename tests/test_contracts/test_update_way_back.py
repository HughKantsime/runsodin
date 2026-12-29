"""Exercise the distributed updater with local SQLite files and a stand-in Docker CLI."""
import json
import os
import pty
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

UPDATE = Path(__file__).resolve().parents[2] / "install/update.sh"
IMAGE_ID = "sha256:" + "a" * 64
POSTGRES = "postgresql://sample@sample/value"
COMPOSE = "compose -p sample -f docker-compose.yml -f docker-compose.test.yml --env-file .env up -d"

DOCKER = r"""#!/bin/bash
set -eu
echo "$* image=${ODIN_IMAGE:-}" >> calls
case "$1" in
    ps)
        if [ "$SAMPLE" != absent ] && { [ "$2" = -a ] || [ "$SAMPLE" != stopped ]; }; then echo sample; fi ;;
    inspect)
        case "$*" in
            *Config.Env*DATABASE_URL*)
                case "$SAMPLE_DATABASE_URL" in
                    sqlite:///*)
                        if [[ "$*" == *'slice . (len $prefix)'* ]]; then
                            printf '%s|\n' "${SAMPLE_DATABASE_URL#sqlite:///}"
                        else
                            echo sqlite
                        fi ;;
                    postgresql:*|postgres:*) echo postgresql ;;
                esac ;;
            *Config.Env*DATABASE_PATH*) echo "${SAMPLE_DATABASE_PATH:-}" ;;
            *Config.Image*) echo sample:latest ;;
            *'{{.Image}}'*) echo "$SAMPLE_ID" ;;
            *Labels*) echo unknown ;;
            *) exit 2 ;;
        esac ;;
    exec)
        if [ "$SAMPLE" = stopped ] && [ ! -f running ]; then exit 1; fi
        if [ "$SAMPLE" = unknown ] && [ ! -f running ]; then exit 1; fi
        cat running 2>/dev/null || echo 1.0.0 ;;
    cp) [ "$SAMPLE" != unknown ] || exit 1; tar -cf - -C sample VERSION ;;
    image)
        if [ "$SAMPLE" = missing ] && [ "$3" = "$SAMPLE_ID" ]; then exit 1; fi
        echo 1048576 ;;
    pull|start) ;;
    stop) [ "$SAMPLE" != stop ] ;;
    run)
        while [ "$1" != "$SAMPLE_ID" ]; do shift; done
        shift
        if [ "$SAMPLE" = helper ]; then exit 1; fi
        if [ "$SAMPLE" = space ]; then
            exec python3 -c 'import shutil,sys,types
shutil.disk_usage = lambda path: types.SimpleNamespace(free=0)
exec(sys.stdin.read())' "${@:2}"
        fi
        if [ "$2" = backup ]; then
            exec python3 "$@" > helper-output
        fi
        exec python3 "$@" ;;
    compose)
        if [ "$2" = version ]; then exit 0; fi
        if [ "$SAMPLE" = restart ]; then exit 1; fi
        if [ "${ODIN_IMAGE:-}" = "$SAMPLE_ID" ] && [ "$SAMPLE" != wrong ]; then
            echo 1.0.0 > running
        else
            cat VERSION > running
        fi ;;
    *) exit 2 ;;
esac
"""


class Ready(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"ready": self.path == "/health/ready"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    with HTTPServer(("127.0.0.1", 0), Ready) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{http.server_port}"
        http.shutdown()
        thread.join()


class Install:
    def __init__(self, root, url):
        self.root = root
        self.data = root / "data"
        self.data.mkdir()
        self.db = self.data / "odin.db"
        self.folder = self.data / "pre-update"
        self.state = root / ".odin-update-rollback"
        self.ready = url
        self.source = root / "update.sh"
        shutil.copy(UPDATE, self.source)
        (root / "docker-compose.yml").touch()
        (root / "docker-compose.test.yml").touch()
        (root / ".env").write_text("ODIN_HOST_IP=127.0.0.1\n")
        (root / "VERSION").write_text("2.0.0\n")
        (root / "sample").mkdir()
        (root / "sample/VERSION").write_text("1.0.0\n")
        # macOS mktemp without a template can ignore TMPDIR inside a sandbox.
        mktemp = f'#!/bin/sh\n[ "$#" -gt 0 ] || set -- "$TMPDIR/sample.XXXXXX"\nexec {shutil.which("mktemp")} "$@"\n'
        for name, script in (("docker", DOCKER), ("sleep", "#!/bin/sh\nexit 0\n"), ("mktemp", mktemp)):
            (root / name).write_text(script)
            (root / name).chmod(0o755)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE sample (value TEXT)")
            db.execute("INSERT INTO sample VALUES ('sample')")

    @property
    def copy(self):
        return next(self.folder.glob("odin_pre_update_*.db"))

    def run(self, *args, code=0, sample="", url="sqlite:////data/odin.db", path=None, answer=None):
        calls = self.root / "calls"
        calls.write_text("")
        env = {
            "TMPDIR": str(self.root), "PATH": f"{self.root}:{os.environ['PATH']}", "ODIN_REPO": self.root.as_uri(),
            "ODIN_UPDATE_SOURCE": str(self.source), "ODIN_INSTALL_TEST_MODE": "1",
            "ODIN_CONTAINER_NAME": "sample", "ODIN_COMPOSE_PROJECT": "sample",
            "ODIN_READINESS_URL": self.ready + ("/value" if sample == "health" else "/health/ready"),
            "ODIN_UPDATE_DATA_DIR": str(self.data), "SAMPLE_ID": IMAGE_ID, "SAMPLE": sample,
            "SAMPLE_DATABASE_URL": url, "ODIN_SKIP_IMAGE_PULL": str(int(sample == "candidate")),
        }
        if path is not None:
            env["SAMPLE_DATABASE_PATH"] = path
        if answer is not None:
            master, slave = pty.openpty()
            os.write(master, answer.encode() + b"\n")
        try:
            result = subprocess.run(
                ["bash", "./update.sh", *args], cwd=self.root, env=env, text=True,
                stdin=slave if answer is not None else subprocess.DEVNULL, capture_output=True, timeout=30,
            )
        finally:
            if answer is not None:
                os.close(master)
                os.close(slave)
        self.calls = calls.read_text()
        self.out = result.stdout + result.stderr
        assert url not in self.out + self.calls + (self.state.read_text() if self.state.exists() else "")
        assert result.returncode == code, self.out

    def rollback(self, **kwargs):
        self.run("--rollback", "--yes", **kwargs)


@pytest.fixture
def install(tmp_path, server):
    return Install(tmp_path, server)


def rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return db.execute("SELECT value FROM sample ORDER BY rowid").fetchall()


@pytest.mark.parametrize("sample", ["", "stopped"])
def test_copy_before_restart(install, sample):
    install.run(sample=sample)
    assert rows(install.copy) == rows(install.db) == [("sample",)]
    assert re.fullmatch(r"odin_pre_update_v1\.0\.0_\d{8}T\d{6}Z.db", install.copy.name)
    assert stat.S_IMODE(install.state.stat().st_mode) == 0o600
    state = dict(line.split("=", 1) for line in install.state.read_text().splitlines())
    assert state == {
        "previous_id": IMAGE_ID, "previous_image": "sample:latest", "previous_version": "1.0.0",
        "database_kind": "sqlite", "database_path": "/data/odin.db", "project": "sample", "container": "sample",
        "copy_path": "/data/pre-update/" + install.copy.name, "copy_time": install.copy.stem.split("_")[-1],
    }
    receipt, = (install.root / "helper-output").read_text().splitlines()
    assert json.loads(receipt) == {"path": state["copy_path"], "size": install.copy.stat().st_size, "integrity": "ok"}
    assert "://" not in install.state.read_text()
    assert state["copy_path"] in install.out and "./update.sh --rollback" in install.out
    helper = f"run --rm -i --network none --volumes-from sample --entrypoint python3 {IMAGE_ID} - backup"
    calls = install.calls
    assert calls.index("pull ") < calls.index("stop sample") < calls.index(helper) < calls.index(COMPOSE)
    assert f"{helper} /data/odin.db " in calls


@pytest.mark.parametrize("path", [None, "/data/odin.db"])
def test_custom_url_copy_and_rollback_leave_stale_default_untouched(install, path):
    farm = install.data / "db/farm.db"
    farm.parent.mkdir()
    shutil.copyfile(install.db, farm)
    stale = install.db.read_bytes()
    with closing(sqlite3.connect(farm)) as db, db:
        db.execute("INSERT INTO sample VALUES ('value')")
    install.run(url="sqlite:////data/db/farm.db", path=path)
    assert rows(install.copy) == [("sample",), ("value",)]
    assert "database_path=/data/db/farm.db\n" in install.state.read_text()
    with closing(sqlite3.connect(farm)) as db, db:
        db.execute("DELETE FROM sample")
    install.rollback()
    assert rows(farm) == [("sample",), ("value",)]
    assert install.db.read_bytes() == stale


@pytest.mark.parametrize("path", ["odin.db", "", "/data/odin.db?mode=ro", "/data/odin.db\n", "/data/od\nin.db"])
def test_unsupported_sqlite_path_needs_consent(install, path):
    url = "sqlite:///" + path
    install.run(url=url, code=1)
    assert "could not tell which database" in install.out and "--no-backup" in install.out
    assert "stop sample" not in install.calls and COMPOSE not in install.calls
    assert not install.state.exists()
    install.run("--no-backup", url=url)
    assert "database_kind=unknown\n" in install.state.read_text()
    assert COMPOSE in install.calls and "stop sample" not in install.calls and "run --rm" not in install.calls


def test_copy_includes_uncheckpointed_rows(install):
    with closing(sqlite3.connect(install.db)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("INSERT INTO sample VALUES ('value')")
        db.commit()
        assert (install.data / "odin.db-wal").stat().st_size > 0
        with closing(sqlite3.connect(install.db.as_uri() + "?immutable=1", uri=True)) as main:
            assert main.execute("SELECT count(*) FROM sample").fetchone() == (1,)
        install.run()
        assert rows(install.copy) == [("sample",), ("value",)]


def damage(path):
    # Falsify the freelist count without preventing the backup API from copying pages.
    with path.open("r+b") as file:
        file.seek(36)
        file.write((1).to_bytes(4, "big"))


@pytest.mark.parametrize("sample", ["space", "damage", "helper", "stop"])
def test_backup_failure_restarts_old_container(install, sample):
    if sample == "damage":
        damage(install.db)
    install.run(sample=sample, code=1)
    assert "Update not applied" in install.out and "O.D.I.N. is healthy" in install.out
    if sample != "stop":
        assert "Fix the cause and try again, or take your own backup and run ./update.sh --no-backup" in install.out
    if sample == "space":
        assert "Not enough free space" in install.out
    if sample == "damage":
        assert "failed its integrity check" in install.out
    assert "start sample" in install.calls and "up -d" not in install.calls
    assert not list(install.data.rglob("*.part")) and not install.state.exists()


def test_skip_copy_and_restart_failure(install):
    install.run("--no-backup", sample="restart", code=1)
    assert "stop sample" not in install.calls and "run --rm" not in install.calls
    assert COMPOSE in install.calls and "today's data" in install.out
    assert "There is no database copy" in install.out and "Restore your own backup" in install.out
    assert "copy_path=\n" in install.state.read_text()


@pytest.mark.parametrize("url", [POSTGRES, "sample://value"])
def test_other_database_needs_consent(install, url):
    install.run(url=url, code=1)
    assert "--no-backup" in install.out and "own backup" in install.out
    assert "stop sample" not in install.calls and COMPOSE not in install.calls
    assert not install.state.exists()
    install.run("--no-backup", url=url)
    assert COMPOSE in install.calls and "stop sample" not in install.calls
    assert "run --rm" not in install.calls and "copy_path=\n" in install.state.read_text()


def test_terminal_defaults_to_no(install):
    install.run(url=POSTGRES, answer="")
    assert "Continue without a copy? [y/N]" in install.out
    assert "stop sample" not in install.calls and COMPOSE not in install.calls
    install.run(url=POSTGRES, answer="y")
    assert COMPOSE in install.calls and "stop sample" not in install.calls


@pytest.mark.parametrize("sample", ["health", "restart"])
def test_failure_hint(install, sample):
    install.run(sample=sample, code=1)
    assert "To go back to v1.0.0 with your data as it was before this update: ./update.sh --rollback" in install.out
    assert "vunknown" not in install.out and "Rollback: ODIN_IMAGE=" not in install.out


def test_rollback_offline_keeps_replaced_database_and_logs(install):
    install.run()
    assert COMPOSE in install.calls
    original = install.copy.read_bytes()
    install.source = install.root / "value"
    install.source.write_text("exit 2\n")  # rollback must not fetch a replacement updater
    install.run("--rollback", code=1)
    assert "--yes" in install.out and "stop sample" not in install.calls
    install.run("--rollback", answer="")
    assert "stop sample" not in install.calls
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("INSERT INTO sample VALUES ('value')")
    for suffix in ("-wal", "-shm"):
        (install.data / ("odin.db" + suffix)).write_text("sample")
    install.rollback()
    calls = install.calls
    assert calls.index(" - present ") < calls.index("stop sample") < calls.index(" - restore ") < calls.index(COMPOSE)
    assert f"{COMPOSE} image={IMAGE_ID}" in calls and "pull " not in calls
    assert install.copy.read_bytes() == original
    saved = next(install.folder.glob("odin_failed_update_*.db"))
    assert saved.name in install.out and "ODIN_IMAGE=ghcr.io/hughkantsime/odin:v1.0.0" in install.out
    for suffix in ("-wal", "-shm"):
        assert not (install.data / ("odin.db" + suffix)).exists()
        assert Path(str(saved) + suffix).read_text() == "sample"
    assert rows(install.db) == [("sample",)]
    with closing(sqlite3.connect(saved.as_uri() + "?immutable=1", uri=True)) as db:
        assert db.execute("SELECT value FROM sample").fetchall() == [("sample",), ("value",)]


@pytest.mark.parametrize("sample", ["state", "empty", "postgres", "copy", "missing", "incomplete"])
def test_refuse_rollback_before_stopping(install, sample):
    if sample == "postgres":
        install.run("--no-backup", url=POSTGRES)
    elif sample == "empty":
        install.run("--no-backup")
    elif sample != "state":
        install.run()
        if sample == "copy":
            install.copy.unlink()
        if sample == "incomplete":
            install.state.write_text(install.state.read_text().split("\n", 1)[1])
    original = install.db.read_bytes()
    install.rollback(code=1, sample=sample)
    assert "stop sample" not in install.calls and COMPOSE not in install.calls
    assert install.db.read_bytes() == original and not list(install.folder.glob("odin_failed*"))
    if sample == "postgres":
        assert "PostgreSQL's tools" in install.out


@pytest.mark.parametrize("sample", ["damage", "part"])
def test_restore_failure_puts_original_back(install, sample):
    install.run()
    if sample == "damage":
        damage(install.copy)
    else:
        (install.data / "odin.db.part").write_text("sample")
    wal = install.data / "odin.db-wal"
    wal.write_text("value")
    original = install.db.read_bytes()
    install.rollback(code=1)
    assert "stop sample" in install.calls and "start sample" in install.calls and COMPOSE not in install.calls
    assert install.db.read_bytes() == original and wal.read_text() == "value"
    assert not list(install.folder.glob("odin_failed*"))


def test_prune_only_older_copies(install):
    install.folder.mkdir()
    for index in range(4):
        path = install.folder / f"odin_pre_update_sample_{index}.db"
        path.touch()
        os.utime(path, (index, index))
    other = install.folder / "odin_failed_update_sample.db"
    other.write_text("sample")
    install.run()
    copies = sorted(p.name for p in install.folder.glob("odin_pre_update_*.db"))
    assert len(copies) == 3 and copies[:2] == ["odin_pre_update_sample_2.db", "odin_pre_update_sample_3.db"]
    assert other.read_text() == "sample"


def test_current_skips_backup_unless_forced(install):
    (install.root / "VERSION").write_text("1.0.0")
    install.run()
    assert "Already up to date" in install.out and not install.state.exists()
    assert "stop sample" not in install.calls and "run --rm" not in install.calls
    install.run("--force", sample="candidate")
    assert "pull " not in install.calls and rows(install.copy) == rows(install.db)


def test_no_container(install):
    install.run(sample="absent")
    assert "no database to copy" in install.out and COMPOSE in install.calls
    assert "stop sample" not in install.calls and "run --rm" not in install.calls


def test_custom_path_and_wrong_version(install):
    install.db.rename(install.data / "sample.db")
    install.run(url="sqlite:////data/sample.db", path="/data/sample.db")
    assert rows(install.copy) == [("sample",)]
    install.rollback(sample="wrong", code=1)
    assert "does not match" in install.out


def test_unknown_version_uses_image_id(install):
    install.run(sample="unknown")
    install.rollback()
    assert f"ODIN_IMAGE={IMAGE_ID} in .env" in install.out and "vunknown" not in install.out
