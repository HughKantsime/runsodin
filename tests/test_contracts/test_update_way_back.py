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
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

UPDATE = Path(__file__).resolve().parents[2] / "install/update.sh"
IMAGE_ID = "sha256:" + "a" * 64
NEW_ID = "sha256:" + "b" * 64
POSTGRES = "postgresql://sample@sample/value"
COMPOSE = "compose -p sample -f docker-compose.yml -f docker-compose.test.yml --env-file .env up -d"

DOCKER = r"""#!/bin/bash
set -eu
echo "$* image=${ODIN_IMAGE:-}" >> calls
if [ "$SAMPLE" = check-lock ]; then
    [[ -f .odin-update.lock/pid && $(<.odin-update.lock/pid) = "$SAMPLE_UPDATER" ]] || exit 1
fi
read -r state image < container
delay_step() {
    if [[ "$SAMPLE" = signal-"$1"-* ]]; then
        /bin/sleep 0.05
        kill -"${SAMPLE##*-}" "$SAMPLE_UPDATER" "$$"
        /bin/sleep 0.05
        echo "finished $1" >> calls
    fi
}
case "$1" in
    ps)
        if [ "$2" = -aq ]; then
            [[ "$*" = *"label=com.docker.compose.project=sample"* ]] || exit 2
            if [[ "$SAMPLE" = renamed ||
                  ( "$SAMPLE" = one-off && "$*" != *"label=com.docker.compose.oneoff=False"* ) ||
                  ( "$SAMPLE" = other && "$*" != *"label=com.docker.compose.service=odin"* ) ]]; then echo value; fi
            exit 0
        fi
        if [ "$state" != absent ] && { [ "$2" = -a ] || [ "$state" = running ]; }; then echo sample; fi ;;
    inspect)
        if [ "$3" = '--format={{index .Config.Labels "org.opencontainers.image.version"}}' ]; then
            echo unknown; exit 0
        fi
        if [ "$state" = absent ] && [ "$SAMPLE" = gone ]; then
            echo "No such container: sample" >&2
            exit 1
        fi
        [ "$state" != absent ] && [ "$2" = -f ] && [ "$4" = sample ] || exit 1
        case "$3" in
            *'range .Config.Env'*'DATABASE_URL=sqlite:'*'slice . (len $prefix)'*)
                # Older Go templates evaluate both operands of "and", even for PATH=/bin.
                if [ "$SAMPLE" = short ] && [[ "$3" != *'if ge (len .) (len $prefix) -}}'*'{{if eq (slice . 0 (len $prefix)) $prefix -}}'* ]]; then
                    exit 1
                fi
                case "$SAMPLE_DATABASE_URL" in
                    sqlite:///*) printf '%s|\n' "${SAMPLE_DATABASE_URL#sqlite:///}" ;;
                    postgresql:*|postgres:*) echo postgresql ;;
                esac ;;
            '{{.Id}}') cat container-id ;;
            '{{.Image}} '*com.docker.compose.project*com.docker.compose.service*)
                echo "$image sample odin" ;;
            '{{.Config.Image}}') echo sample:latest ;;
            '{{.Image}}') echo "$image" ;;
            '{{.State.Running}}') if [ "$state" = running ]; then echo true; else echo false; fi ;;
            *) exit 2 ;;
        esac ;;
    exec)
        [ "$state" = running ] || exit 1
        delay_step version
        if [ "$SAMPLE" = unknown ] && [ "$image" = "$SAMPLE_ID" ]; then exit 1; fi
        if [ "$image" = "$SAMPLE_ID" ] && [ "$SAMPLE" != wrong ]; then
            cat sample/VERSION
        else
            cat VERSION
        fi ;;
    cp) [ "$SAMPLE" != unknown ] || exit 1; tar -cf - -C sample VERSION ;;
    image)
        if [ "$SAMPLE" = missing ] && [ "$3" = "$SAMPLE_ID" ]; then exit 1; fi
        echo 1048576 ;;
    pull) ;;
    stop)
        [ "$state" != absent ] && [ "$SAMPLE" != stop ] || exit 1
        if [[ "$SAMPLE" = undo-stop && "$image" = "$SAMPLE_ID" ]]; then exit 1; fi
        delay_step stop
        echo "stopped $image" > container ;;
    start)
        [ "$state" != absent ] && [ "$SAMPLE" != start-fails ] || exit 1
        echo "running $image" > container ;;
    rm)
        if [ "$2" = -f ]; then exit 0; fi
        if [ "$SAMPLE" = remove-fails ]; then exit 1; fi
        [ "$2" = sample ] && [ "$state" = stopped ] || exit 1
        echo "absent -" > container ;;
    run)
        while [ "$1" != "$SAMPLE_ID" ]; do shift; done
        shift
        if [ "$2" != present ] && [ "$state" != stopped ]; then exit 1; fi
        if [ "$SAMPLE" = helper ]; then exit 1; fi
        delay_step "$2"
        if [[ "$2" = undo && "$SAMPLE" = undo-fails ]]; then
            exec python3 -c 'import pathlib, sys
rename = pathlib.Path.rename
def fault(path, target):
    if path.name.endswith("-wal"):
        raise OSError(5, "sample undo failed")
    rename(path, target)
pathlib.Path.rename = fault
exec(sys.stdin.read())' "${@:2}"
        fi
        if [[ "$2" = restore && ( "$SAMPLE" = killed* || "$SAMPLE" = part ) ]]; then
            exec python3 -c 'import os, pathlib, sys
rename = pathlib.Path.rename
def fault(path, target):
    if path.name == "odin.db.part":
        raise OSError(5, "sample rename failed")
    rename(path, target)
    if os.environ["SAMPLE"] == "killed-first" or (
        os.environ["SAMPLE"] == "killed-wal" and path.name == "odin.db-wal"
    ):
        os._exit(1)
pathlib.Path.rename = fault
exec(sys.stdin.read())' "${@:2}"
        fi
        if [ "$SAMPLE" = space ]; then
            exec python3 -c 'import shutil,sys,types
shutil.disk_usage = lambda path: types.SimpleNamespace(free=0)
exec(sys.stdin.read())' "${@:2}"
        fi
        if [ "$2" = backup ]; then
            exec python3 "$@" > helper-output
        fi
        if [ "$2" = present ] && [ "$SAMPLE" = gone ]; then echo "absent -" > container; fi
        exec python3 "$@" ;;
    compose)
        if [ "$2" = version ]; then exit 0; fi
        case "$*" in
            *" ps -aq")
                if [[ "$SAMPLE" = renamed || "$SAMPLE" = one-off || "$SAMPLE" = other ]]; then echo value; fi
                exit 0 ;;
            *" up --no-start")
                [ "$state" = absent ] || exit 1
                echo "stopped $ODIN_IMAGE" > container
                echo created > container-id
                if [ "$SAMPLE" = create-fails ]; then exit 1; fi
                exit 0 ;;
            *" up -d") delay_step compose ;;
            *) exit 2 ;;
        esac
        if [ "${ODIN_IMAGE:-}" != "$SAMPLE_NEW_ID" ]; then
            case "$SAMPLE" in
                restart) echo "absent -" > container; exit 1 ;;
                replaced|replaced-unready) echo replaced > container-id; echo "stopped $SAMPLE_NEW_ID" > container; exit 1 ;;
                same-image) echo replaced > container-id; echo "stopped $image" > container; exit 1 ;;
                already-started) echo replaced > container-id; echo "running $SAMPLE_NEW_ID" > container; exit 1 ;;
                running) echo "running $image" > container; echo "sample compose error" >&2; exit 1 ;;
                unchanged|start-fails|undo-fails) echo "sample compose error" >&2; exit 1 ;;
            esac
        fi
        if [ "${ODIN_IMAGE:-}" = "$SAMPLE_ID" ]; then
            echo previous > container-id
            echo "running $SAMPLE_ID" > container
            if [[ "$SAMPLE" = partial-start || "$SAMPLE" = undo-stop ]]; then
                echo sample > "$ODIN_UPDATE_DATA_DIR/odin.db-wal"
                exit 1
            fi
            if [ "$SAMPLE" = missing-original ]; then
                mv "$ODIN_UPDATE_DATA_DIR"/pre-update/odin_failed_update_*.db original
                exit 1
            fi
        else
            echo updated > container-id
            echo "running $SAMPLE_NEW_ID" > container
        fi ;;
    *) exit 2 ;;
esac
"""


class Ready(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        state = self.server.container.read_text()
        running = state.startswith("running ") and state.strip() != self.server.unready
        self.wfile.write(json.dumps({"ready": running and self.path == "/health/ready"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    with HTTPServer(("127.0.0.1", 0), Ready) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        yield http
        http.shutdown()
        thread.join()


class Install:
    def __init__(self, root, server):
        self.root = root
        self.data = root / "data"
        self.data.mkdir()
        self.db = self.data / "odin.db"
        self.folder = self.data / "pre-update"
        self.state = root / ".odin-update-rollback"
        self.lock = root / ".odin-update.lock"
        self.ready = f"http://127.0.0.1:{server.server_port}"
        self.container = server.container = root / "container"
        self.url = "sqlite:////data/odin.db"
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

    def run(self, *args, code=0, sample="", url=None, path=None, answer=None, close_stderr=False):
        if not self.container.exists():
            state = "absent" if sample in ("absent", "renamed", "one-off", "other") else "stopped" if sample == "stopped" else "running"
            self.container.write_text(f"{state} {IMAGE_ID}\n")
            (self.root / "container-id").write_text("original\n")
        if url is not None:
            self.url = url
        url = self.url
        calls = self.root / "calls"
        calls.write_text("")
        env = {
            "TMPDIR": str(self.root), "PATH": f"{self.root}:{os.environ['PATH']}", "ODIN_REPO": self.root.as_uri(),
            "ODIN_UPDATE_SOURCE": str(self.source), "ODIN_INSTALL_TEST_MODE": "1",
            "ODIN_CONTAINER_NAME": "sample", "ODIN_COMPOSE_PROJECT": "sample",
            "ODIN_READINESS_URL": self.ready + ("/value" if sample in ("health", "replaced-unready") else "/health/ready"),
            "ODIN_UPDATE_DATA_DIR": str(self.data), "SAMPLE_ID": IMAGE_ID, "SAMPLE": sample,
            "SAMPLE_NEW_ID": NEW_ID, "SAMPLE_DATABASE_URL": url, "ODIN_SKIP_IMAGE_PULL": str(int(sample == "candidate")),
        }
        if path is not None:
            env["SAMPLE_DATABASE_PATH"] = path
        if sample == "remove-fails":
            # Rollback itself doesn't stage an updater or a state file.
            for name in ("tmp_self", "tmp_state"):
                env[name] = str(self.root / name)
                (self.root / name).touch()
        if answer is not None:
            master, slave = pty.openpty()
            os.write(master, answer.encode() + b"\n")
        command = ["bash", "-c", 'export SAMPLE_UPDATER=$$; exec bash ./update.sh "$@"', "sample", *args]
        if close_stderr:
            command = ["bash", "-c", 'exec 2>&-; exec "$@"', "sample", *command]
        try:
            result = subprocess.run(
                command, cwd=self.root, env=env, text=True,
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
    server.unready = None
    return Install(tmp_path, server)


def rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return db.execute("SELECT value FROM sample ORDER BY rowid").fetchall()


def stub_owner_command(install, command):
    # Use a live PID even where the sandbox forbids reading process arguments.
    ps = install.root / "ps"
    ps.write_text(f'#!/bin/sh\n[ "$*" = "-p {os.getpid()} -o args=" ] || exit 1\n{command}\n')
    ps.chmod(0o755)


@pytest.mark.parametrize("args", [(), ("--rollback", "--yes")])
def test_live_lock_refuses_run_before_self_update_or_docker(install, args):
    stub_owner_command(install, "echo bash /sample/update.sh --rollback --yes")
    install.lock.mkdir()
    owner = str(os.getpid())
    (install.lock / "pid").write_text(owner)
    install.state.write_text("sample")
    install.source = install.root / "value"
    install.source.write_text("exit 4\n")
    install.run(*args, code=1)
    assert "Another update or rollback is running." in install.out
    assert not install.calls and install.state.read_text() == "sample"
    assert (install.root / "update.sh").read_bytes() == UPDATE.read_bytes()
    assert (install.lock / "pid").read_text() == owner


@pytest.mark.parametrize("command", ["echo sleep 600", "exit 1", "echo"])
def test_lock_owner_command(install, command):
    install.lock.mkdir()
    owner = str(os.getpid())
    (install.lock / "pid").write_text(owner)
    stub_owner_command(install, command)
    if command == "echo sleep 600":
        install.run(sample="check-lock")
        assert COMPOSE in install.calls and not install.lock.exists()
    else:
        install.run(code=1)
        assert "Another update or rollback is running." in install.out
        assert not install.calls and (install.lock / "pid").read_text() == owner


@pytest.mark.parametrize("program", ["mkdir", "mktemp", "write", "ln"])
def test_lock_creation_failure(install, program):
    # Simulate a read-only install directory, failed PID staging/write or no hard links.
    stub = install.root / ("mktemp" if program == "write" else program)
    stub.write_text("#!/bin/sh\n" + ("echo missing/pid\n" if program == "write" else "exit 1\n"))
    stub.chmod(0o755)
    install.run(code=1)
    assert f"Could not create the update lock in {install.root}." in install.out
    assert "Another update" not in install.out and "remove the folder" not in install.out
    assert not install.calls and not install.lock.exists()
    assert not list(install.root.glob(".odin-update.pid.*"))


@pytest.mark.parametrize("owner", ["2147483647", None, "sample"])
def test_stale_lock_taken_over(install, owner):
    install.lock.mkdir()
    if owner is not None:
        (install.lock / "pid").write_text(owner)
    install.run(sample="check-lock")
    assert COMPOSE in install.calls and not install.lock.exists()


def test_competing_run_claims_lock_during_stale_takeover(install):
    stub_owner_command(install, "echo bash ./update.sh")
    install.lock.mkdir()
    owner = str(os.getpid())
    # A second process wins mkdir just after the stale directory goes away.
    mkdir = install.root / "mkdir"
    mkdir.write_text(f'#!/bin/sh\n{shutil.which("mkdir")} "$@" && echo {owner} > "$1/pid"\nexit 1\n')
    mkdir.chmod(0o755)
    install.run(code=1)
    assert "Another update or rollback is running." in install.out
    assert not install.calls and not install.state.exists()
    assert (install.lock / "pid").read_text().strip() == owner


def test_self_update_keeps_lock_across_exec(install):
    install.source = install.root / "value"
    install.source.write_text('[[ $(<.odin-update.lock/pid) = "$$" ]] || exit 4\n' + UPDATE.read_text())
    install.run(sample="check-lock")
    assert "Updater has a new version" in install.out
    assert COMPOSE in install.calls and not install.lock.exists()


@pytest.mark.parametrize("arg", ["--help", "--unknown"])
def test_usage_leaves_stale_lock_untouched(install, arg):
    install.lock.mkdir()
    install.run(arg, code=2)
    assert install.out.startswith("Usage:") and install.lock.is_dir() and not install.calls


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
    name = re.search(r"--name (odin-update-\d+-\d+-backup) ", install.calls)[1]
    helper = f"run --rm -i --network none --volumes-from sample --name {name} --entrypoint python3 {IMAGE_ID} - backup"
    calls = install.calls
    assert calls.index("pull ") < calls.index("stop sample") < calls.index(helper) < calls.index(COMPOSE)
    assert f"{helper} /data/odin.db " in calls


@pytest.mark.parametrize("path", [None, "/data/odin.db"])
def test_custom_url_copy_and_rollback_leave_stale_default_untouched(install, path):
    farm = install.data / "db/farm.db"
    farm.parent.mkdir()
    install.folder = farm.parent / "pre-update"
    shutil.copyfile(install.db, farm)
    stale = install.db.read_bytes()
    with closing(sqlite3.connect(farm)) as db, db:
        db.execute("INSERT INTO sample VALUES ('value')")
    install.run(url="sqlite:////data/db/farm.db", path=path)
    assert rows(install.copy) == [("sample",), ("value",)]
    assert "database_path=/data/db/farm.db\n" in install.state.read_text()
    assert "copy_path=/data/db/pre-update/" + install.copy.name in install.state.read_text()
    assert "/data/db/pre-update/" + install.copy.name in install.out
    with closing(sqlite3.connect(farm)) as db, db:
        db.execute("DELETE FROM sample")
    install.rollback()
    assert rows(farm) == [("sample",), ("value",)]
    assert install.db.read_bytes() == stale
    assert next(install.folder.glob("odin_failed_update_*.db")).name in install.out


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
    assert not install.lock.exists()
    assert "To go back to v1.0.0 with your data as it was before this update: ./update.sh --rollback" in install.out
    assert "vunknown" not in install.out and "Rollback: ODIN_IMAGE=" not in install.out


def test_rollback_readiness_timeouts_exhaust_attempts(install):
    install.run(sample="restart", code=1)
    # Simulate curl timing out without receiving a response.
    curl = install.root / "curl"
    curl.write_text('#!/bin/sh\necho "curl $*" >> calls\nexit 28\n')
    curl.chmod(0o755)
    install.rollback(code=1)
    attempts = [line for line in install.calls.splitlines() if line.startswith("curl ")]
    assert len(attempts) == 60
    assert all("--connect-timeout 2 " in line and "--max-time 5 " in line for line in attempts)
    assert "did not become ready" in install.out and " - undo " in install.calls
    assert not install.lock.exists()


def test_rollback_offline_keeps_replaced_database_and_logs(install):
    install.run()
    assert not install.lock.exists()
    assert COMPOSE in install.calls
    original = install.copy.read_bytes()
    install.source = install.root / "value"
    install.source.write_text("exit 2\n")  # rollback must not fetch a replacement updater
    install.run("--rollback", code=1)
    assert "--yes" in install.out and "stop sample" not in install.calls
    install.run("--rollback", answer="")
    assert not install.lock.exists()
    assert "stop sample" not in install.calls
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("INSERT INTO sample VALUES ('value')")
    for suffix in ("-wal", "-shm", "-journal"):
        (install.data / ("odin.db" + suffix)).write_text("sample")
    install.rollback(sample="check-lock")
    assert not install.lock.exists()
    assert install.out.index("Waiting for O.D.I.N. to become ready...") < install.out.index("O.D.I.N. is healthy")
    calls = install.calls
    assert calls.index(" - present ") < calls.index("stop sample") < calls.index(" - restore ") < calls.index(COMPOSE)
    assert f"{COMPOSE} image={IMAGE_ID}" in calls and "pull " not in calls
    assert install.copy.read_bytes() == original
    saved = next(install.folder.glob("odin_failed_update_*.db"))
    assert saved.name in install.out and "ODIN_IMAGE=ghcr.io/hughkantsime/odin:v1.0.0" in install.out
    for suffix in ("-wal", "-shm", "-journal"):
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
    install.rollback(code=1, sample=sample)
    assert "stop sample" in install.calls and "start sample" in install.calls and COMPOSE not in install.calls
    if sample == "part":
        assert "sample rename failed" in install.out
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
    assert COMPOSE.removesuffix("up -d") + "ps -aq" in install.calls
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


@pytest.mark.parametrize("sample", ["unchanged", "running"])
def test_compose_failure_starts_previous_image(install, sample):
    install.run(sample=sample, code=1)
    if sample == "running":
        assert "start sample" not in install.calls
    else:
        assert install.calls.index(COMPOSE) < install.calls.index("start sample")
    assert install.container.read_text().strip() == f"running {IMAGE_ID}"
    assert "sample compose error" in install.out and "O.D.I.N. is healthy" in install.out
    assert "Update not applied. The previous version is running again." in install.out
    assert "./update.sh --rollback" not in install.out


@pytest.mark.parametrize("sample", ["restart", "start-fails"])
def test_compose_failure_without_recoverable_container(install, sample):
    install.run(sample=sample, code=1)
    assert install.calls.count("start sample") == int(sample == "start-fails")
    assert "./update.sh --rollback" in install.out and "running again" not in install.out


@pytest.mark.parametrize("sample", ["replaced", "same-image", "already-started", "replaced-unready"])
def test_failed_compose_recovers_replacement_by_container_id(install, sample):
    install.run(sample=sample, code=1)
    assert install.calls.count("start sample") == int(sample != "already-started")
    image = IMAGE_ID if sample == "same-image" else NEW_ID
    assert install.container.read_text().strip() == f"running {image}"
    assert "new version was started" in install.out and "previous version is running again" not in install.out
    assert ("./update.sh --rollback" in install.out) == (sample == "replaced-unready")
    assert ("O.D.I.N. is healthy" in install.out) == (sample != "replaced-unready")


@pytest.mark.parametrize("signal", ["INT", "TERM", "HUP"])
@pytest.mark.parametrize("rollback,step", [(False, "stop"), (False, "backup"), (False, "compose"),
                                           (True, "stop"), (True, "restore"), (True, "compose")])
def test_stop_copy_start_ignores_signals(install, signal, rollback, step):
    sample = f"signal-{step}-{signal}"
    if rollback:
        install.run()
        with closing(sqlite3.connect(install.db)) as db, db:
            db.execute("DELETE FROM sample")
        install.rollback(sample=sample)
        saved, = install.folder.glob("odin_failed_update_*.db")
        assert rows(saved) == [] and saved.name in install.out
        assert f"{COMPOSE} image={IMAGE_ID}" in install.calls
        assert "Restored v1.0.0" in install.out
    else:
        install.run(sample=sample, close_stderr=step == "backup" and signal == "HUP")
        assert "O.D.I.N. updated!" in install.out
    assert f"finished {step}" in install.calls and "start sample" not in install.calls
    assert "cannot be interrupted" in install.out and "Interrupted." not in install.out
    assert "O.D.I.N. is healthy" in install.out
    assert install.container.read_text().strip() == f"running {IMAGE_ID if rollback else NEW_ID}"
    assert rows(install.copy) == rows(install.db) == [("sample",)]


def assert_helper_removed(calls, action):
    name = re.search(r"run .*--name (\S+) .* - " + action, calls)[1]
    removed = calls.index("rm -f " + name)
    helper = calls.index(f" - {action} ")
    assert helper < removed
    assert "start sample" not in calls[helper:removed] and COMPOSE not in calls[helper:removed]


def test_failed_backup_removes_helper_even_with_closed_stderr(install):
    install.run(sample="helper", close_stderr=True, code=1)
    assert_helper_removed(install.calls, "backup")
    assert "start sample" in install.calls and COMPOSE not in install.calls
    assert install.container.read_text().strip() == f"running {IMAGE_ID}"


def test_failed_presence_check_removes_helper(install):
    install.run()
    install.copy.unlink()
    install.rollback(code=1)
    assert_helper_removed(install.calls, "present")
    assert "stop sample" not in install.calls


def test_stale_part_is_replaced(install):
    install.run()
    part = install.data / "odin.db.part"
    part.write_text("sample")
    install.rollback()
    assert not part.exists() and rows(install.db) == [("sample",)]


@pytest.mark.parametrize("sample", ["killed-first", "killed-wal"])
def test_partial_restore_puts_back_database_and_logs_before_restart(install, sample):
    install.run()
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("DELETE FROM sample")
    original = install.db.read_bytes()
    for suffix in ("-wal", "-shm", "-journal"):
        (install.data / ("odin.db" + suffix)).write_text(suffix)
    install.rollback(sample=sample, code=1)
    assert_helper_removed(install.calls, "restore")
    assert install.calls.index(" - undo ") < install.calls.index("start sample")
    assert COMPOSE not in install.calls and "Rollback not applied" in install.out
    assert install.container.read_text().strip() == f"running {NEW_ID}"
    assert install.db.read_bytes() == original and rows(install.copy) == [("sample",)]
    for suffix in ("-wal", "-shm", "-journal"):
        assert (install.data / ("odin.db" + suffix)).read_text() == suffix
    assert not list(install.folder.glob("odin_failed*"))
    install.rollback()
    assert rows(install.db) == [("sample",)] and not (install.data / "odin.db-wal").exists()
    assert f"{COMPOSE} image={IMAGE_ID}" in install.calls


def test_undo_failure_names_every_file_and_starts_nothing(install):
    install.run()
    for suffix in ("-wal", "-shm", "-journal"):
        (install.data / ("odin.db" + suffix)).write_text(suffix)
    install.rollback(sample="undo-fails", code=1)
    saved, = install.folder.glob("odin_failed_update_*.db")
    for suffix in ("", "-wal", "-shm", "-journal"):
        assert Path(str(saved) + suffix).is_file()
        assert f"/data/pre-update/{saved.name}{suffix} back to /data/odin.db{suffix}" in install.out
    assert "sample undo failed" in install.out and not install.db.exists()
    assert_helper_removed(install.calls, "undo")
    assert "start sample" not in install.calls and install.calls.count(COMPOSE) == 1
    assert install.container.read_text().strip() == f"stopped {NEW_ID}"


def test_failed_undo_manual_recovery_order(install):
    install.run()
    (install.data / "odin.db-wal").write_text("sample")
    install.rollback(sample="undo-fails", code=1)
    saved, = install.folder.glob("odin_failed_update_*.db")
    out = install.out
    stop = out.index("Stop the container")
    start = out.index("Start O.D.I.N.")
    assert "earlier" in out and "/data/pre-update/odin_failed_update_*" in out
    assert "If /data/odin.db is missing" in out and "keep its side files" in out
    for suffix in ("", "-wal", "-shm", "-journal"):
        remove = out.index(f"Remove /data/odin.db{suffix} if present")
        move = out.index(f"Move /data/pre-update/{saved.name}{suffix} back to /data/odin.db{suffix}")
        assert stop < remove < out.index("Move /data/pre-update/") <= move < start


def test_failed_undo_stop_warns_against_moving_live_database(install):
    install.run()
    install.rollback(sample="undo-stop", code=1)
    assert install.container.read_text().strip() == f"running {IMAGE_ID}"
    assert " - undo " not in install.calls and "start sample" not in install.calls
    assert "O.D.I.N. was not started" not in install.out
    assert "Could not stop the container" in install.out
    assert "may still be running on the restored pre-update copy" in install.out
    assert "Do not move any files while it runs" in install.out


def test_missing_original_never_starts_newer_version_on_restored_copy(install):
    install.run()
    install.rollback(sample="missing-original", code=1)
    assert_helper_removed(install.calls, "undo")
    assert "start sample" not in install.calls and install.calls.count(COMPOSE) == 1
    assert install.container.read_text().strip() == f"stopped {IMAGE_ID}"


def test_old_inspect_short_environment_entry(install):
    install.run(sample="short")
    assert rows(install.copy) == [("sample",)]


@pytest.mark.parametrize("args", [("--rollbak",), ("value",), ("--rollback", "--no-backup"),
                                  ("--force", "--rollback"), ("--rollback", "-f")])
def test_invalid_usage_before_docker_or_self_update(install, args):
    install.source = install.root / "value"
    install.source.write_text("exit 1\n")
    install.run(*args, code=2)
    assert not install.calls and install.out.startswith("Usage:") and len(install.out.splitlines()) == 1
    assert (install.root / "update.sh").read_bytes() == UPDATE.read_bytes()


def test_other_container_name_preserves_state(install):
    install.state.write_text("sample")
    install.run(sample="renamed", code=1)
    assert COMPOSE.removesuffix("up -d") + "ps -aq" in install.calls
    assert COMPOSE not in install.calls and "stop sample" not in install.calls
    assert install.state.read_text() == "sample" and "ODIN_CONTAINER_NAME" in install.out


@pytest.mark.parametrize("url", ["sqlite:////data/db/farm.db", POSTGRES, "sample://value"])
def test_refuse_changed_database(install, url):
    install.run()
    original = install.db.read_bytes()
    install.rollback(url=url, code=1)
    assert "database path" in install.out
    assert "stop sample" not in install.calls and "run --rm" not in install.calls
    assert install.db.read_bytes() == original


def test_restore_preserves_live_permissions(install):
    install.run()
    install.db.chmod(0o660)
    install.rollback()
    assert stat.S_IMODE(install.db.stat().st_mode) == 0o660
    assert stat.S_IMODE(install.copy.stat().st_mode) == 0o600


def test_interrupt_during_health_wait_does_not_restart(install):
    (install.root / "sleep").write_text('#!/bin/sh\nkill -INT "$PPID"\n')
    install.run(sample="health", code=130)
    assert not install.lock.exists()
    assert "Interrupted." in install.out and "Update failed." not in install.out
    assert COMPOSE in install.calls and "start sample" not in install.calls
    assert install.container.read_text().strip() == f"running {NEW_ID}"


def test_stand_in_refuses_live_backup_and_reports_stopped_unready(install, server):
    install.run()
    env = {"SAMPLE": "", "SAMPLE_ID": NEW_ID, "PATH": os.environ["PATH"]}
    docker = [str(install.root / "docker")]
    backup = subprocess.run(docker + ["run", NEW_ID, "-", "backup"], cwd=install.root,
                            env=env, stdin=subprocess.DEVNULL)
    assert backup.returncode == 1
    subprocess.run(docker + ["stop", "sample"], cwd=install.root, env=env, check=True)
    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=2)) as client:
        client.request("GET", "/health/ready")
        assert json.load(client.getresponse()) == {"ready": False}


@pytest.mark.parametrize("sample,reason", [
    ("unchanged", "could not start"), ("partial-start", "could not start"),
    ("restart", "could not start"), ("unready", "did not become ready"), ("wrong", "does not match"),
])
def test_failed_rollback_undoes_restore_before_restart(install, server, sample, reason):
    install.run()
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("INSERT INTO sample VALUES ('value')")
    if sample == "unready":
        server.unready = f"running {IMAGE_ID}"
    install.rollback(sample=sample, code=1)
    calls = install.calls
    assert "Rollback not applied" in install.out and reason in install.out
    assert "O.D.I.N. is healthy" in install.out
    assert calls.index(f"{COMPOSE} image={IMAGE_ID}") < calls.index(" - undo ")
    if sample == "unchanged":
        assert calls.index(" - undo ") < calls.index("start sample")
    elif sample == "restart":
        assert "up --no-start" in calls and calls.index(" - undo ") < calls.index("start sample")
    else:
        assert calls.index(COMPOSE) < calls.rindex("stop sample") < calls.index(" - undo ")
        assert calls.index(" - undo ") < calls.index(f"{COMPOSE} image={NEW_ID}")
    assert install.container.read_text().strip() == f"running {NEW_ID}"
    assert not (install.data / "odin.db-wal").exists()
    assert rows(install.db) == [("sample",), ("value",)] and rows(install.copy) == [("sample",)]
    assert not list(install.folder.glob("odin_failed*"))


@pytest.mark.parametrize("sample", ["create-fails", "declined", "missing-copy", "damage", "unready"])
def test_incomplete_rollback_removes_created_container(install, server, sample):
    install.run(sample="restart", code=1)
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("DELETE FROM sample")
    if sample == "missing-copy":
        install.copy.unlink()
    elif sample == "damage":
        damage(install.copy)
    elif sample == "unready":
        server.unready = f"running {IMAGE_ID}"
    if sample == "declined":
        install.run("--rollback", code=1)
    else:
        install.rollback(sample=sample, code=1)
    assert "up --no-start" in install.calls and "start sample" not in install.calls
    assert install.calls.count(COMPOSE) == int(sample == "unready")
    assert "rm sample" in install.calls and "Removed the rollback container" in install.out
    assert install.container.read_text().strip() == "absent -"
    assert rows(install.db) == []


def test_declined_rollback_container_already_gone(install):
    install.run(sample="restart", code=1)
    install.run("--rollback", answer="", sample="gone")
    assert "up --no-start" in install.calls and install.container.read_text().strip() == "absent -"
    assert "rm sample" not in install.calls and "stop sample" not in install.calls
    assert "No such container" not in install.out and "Could not remove" not in install.out
    assert "Update failed." not in install.out and not install.lock.exists()


def test_removal_failure_after_decline_finishes_cleanup_and_fails(install):
    install.run(sample="restart", code=1)
    install.run("--rollback", answer="", sample="remove-fails", code=1)
    assert "Could not remove the rollback container" in install.out
    assert not (install.root / "tmp_self").exists() and not (install.root / "tmp_state").exists()
    assert "Update failed." in install.out and not install.lock.exists()


def test_rollback_ignores_signal_while_waiting_for_readiness(install, server):
    install.run()
    server.unready = f"running {IMAGE_ID}"
    (install.root / "sleep").write_text('#!/bin/sh\nkill -TERM "$SAMPLE_UPDATER"\n')
    install.rollback(code=1)
    assert "did not become ready" in install.out and " - undo " in install.calls
    assert install.container.read_text().strip() == f"running {NEW_ID}"


def test_rollback_ignores_signal_during_version_check(install):
    install.run()
    install.rollback(sample="signal-version-HUP")
    assert "finished version" in install.calls and "Restored v1.0.0" in install.out


def test_runbook_update_precautions():
    guide = (UPDATE.parents[1] / "docs/BACKUP_RESTORE_RUNBOOK.md").read_text()
    updates = guide.split("## Updates\n", 1)[1].split("\n## ", 1)[0]
    assert "one update or rollback at a time" in updates
    assert "Do not change `docker-compose.yml`, `.env` or the data folder between an update and its rollback" in updates


def test_rollback_recreates_absent_container_without_starting(install):
    install.run(sample="restart", code=1)
    with closing(sqlite3.connect(install.db)) as db, db:
        db.execute("DELETE FROM sample")
    install.rollback()
    create = COMPOSE.removesuffix("-d") + f"--no-start image={IMAGE_ID}"
    calls = install.calls
    assert calls.index(create) < calls.index(" - present ") < calls.index("stop sample")
    assert calls.index(" - restore ") < calls.index(f"{COMPOSE} image={IMAGE_ID}")
    assert install.container.read_text().strip() == f"running {IMAGE_ID}"
    assert rows(install.db) == rows(install.copy) == [("sample",)]


@pytest.mark.parametrize("sample", ["one-off", "other"])
def test_unrelated_project_container_does_not_block_update(install, sample):
    install.run(sample=sample)
    assert COMPOSE in install.calls and "no database to copy" in install.out


def test_backup_cleans_stale_parts_before_space_check(install):
    install.folder.mkdir()
    stale = install.folder / "odin_pre_update_sample.db.part"
    other = install.folder / "sample.db.part"
    stale.touch()
    other.touch()
    install.run(sample="space", code=1)
    assert not stale.exists() and other.exists()
