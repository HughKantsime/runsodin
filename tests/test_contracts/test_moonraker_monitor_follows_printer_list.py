"""Run the real lock-off Moonraker daemon against idle loopback printers and file-based SQLite only."""
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import ExitStack, closing
from http.server import HTTPServer
from importlib import import_module
from pathlib import Path

from sqlalchemy import text

from modules.printers.monitors.moonraker_monitor import RECONNECT_INTERVAL
from tests.support.loopback_devices import SITE_DIR
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401

sim = import_module('tests.fixtures.certification.cert-B.sim.moonraker_sim')
BACKEND = Path(__file__).resolve().parents[2] / 'backend'
HOST = '127.0.0.1'
STATUS = ('/printer/objects/query?heater_bed&extruder&print_stats&display_status&idle_timeout'
          '&mmu&virtual_sdcard&gcode_move&webhooks&fan')


class _IdlePrinter(sim.Handler):
    timeout = 2

    def do_GET(self):
        self.server.counts[self.path] += 1
        if self.path == '/server/webcams/list':
            # No camera to probe or register with go2rtc.
            return self._json({'result': {'webcams': []}})
        if self.path in ('/server/info', '/printer/info', '/printer/objects/list',
                         '/printer/objects/query?configfile', STATUS):
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        self.send_error(404)


class _Printer(HTTPServer):
    def __init__(self):
        # Reserve the address without listening. C must refuse connections until start().
        super().__init__((HOST, 0), _IdlePrinter, bind_and_activate=False)
        self.server_bind()
        self.counts = Counter()
        self.thread = None
        self.stopped = threading.Event()

    @property
    def address(self):
        return f'{HOST}:{self.server_port}'

    @property
    def polls(self):
        return self.counts[STATUS]

    def start(self):
        self.server_activate()
        self.timeout = 0.05
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stopped.is_set():
            self.handle_request()

    def __exit__(self, *args):
        self.stopped.set()
        try:
            if self.thread is not None:
                self.thread.join(timeout=3)
                assert not self.thread.is_alive(), 'Loopback printer did not stop'
        finally:
            super().__exit__(*args)


class _Child:
    def __init__(self, tmp_path, db, deadline):
        self.deadline = deadline
        # A private environment also leaves ODIN_LICENSE_FLEET_LOCK_ENABLED unset.
        env = dict(PYTHONPATH=os.pathsep.join(map(str, (SITE_DIR, BACKEND))),
                   DATABASE_URL=str(db.get_bind().url), JWT_SECRET_KEY='test-key-for-contract-tests-only',
                   HOME=str(tmp_path), TMPDIR=str(tmp_path), LICENSE_DIR=str(tmp_path),
                   GO2RTC_CONFIG=str(tmp_path / 'go2rtc.yaml'), GO2RTC_LOCKFILE=str(tmp_path / 'go2rtc.lock'))
        self.proc = subprocess.Popen(
            [sys.executable, '-B', '-m', 'modules.printers.monitors.moonraker_monitor'],
            env=env, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self.lines = []
        self.reader = threading.Thread(target=self.lines.extend, args=(self.proc.stdout,), daemon=True)
        self.reader.start()

    def output(self):
        return ''.join(self.lines)

    def wait_for(self, condition, seconds, description):
        deadline = min(self.deadline, time.monotonic() + seconds)
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.reader.join(timeout=1)
                break
            if condition():
                return
            time.sleep(0.05)
        raise AssertionError(f'{description} (exit {self.proc.poll()})\n{self.output()}')

    def wait_exit(self, seconds):
        try:
            return self.proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            raise AssertionError(f'Monitor did not exit\n{self.output()}') from None

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.wait_exit(2)  # Reap even if the assertion deadline has passed.
        self.reader.join(timeout=2)
        self.proc.stdout.close()


def test_moonraker_monitor_follows_printer_list(tmp_path, review_db):
    """File-based SQLite only. Each restart runs the same module supervisord launches."""
    deadline = time.monotonic() + 85

    def add(name, printer):
        review_db.execute(text("INSERT INTO printers(name,api_type,api_host,is_active) "
                               "VALUES (:name,'moonraker',:host,TRUE)"),
                          {'name': name, 'host': printer.address})
        review_db.commit()

    with ExitStack() as stack:
        a, b, c, moved = [stack.enter_context(_Printer()) for _ in range(4)]
        a.start()
        b.start()
        add('Klipper A', a)
        with closing(_Child(tmp_path, review_db, deadline)) as child:
            pid = child.proc.pid
            child.wait_for(lambda: a.polls > 0, 15, 'A was not polled')

            add('Klipper B', b)
            before = a.polls
            child.wait_for(lambda: b.polls > 0 and a.polls > before, 30, 'Expected polls of A and B')
            assert child.proc.pid == pid and child.proc.poll() is None, child.output()

            add('Klipper C', c)

            def retries():
                return [line for line in child.lines
                        if 'Klipper C' in line and 'fail' in line.lower() and 'retry' in line.lower()]

            child.wait_for(retries, 20, 'No connection retry for C')
            failed_at = time.monotonic()
            assert all(HOST not in line and str(c.server_port) not in line for line in retries()), child.output()
            a_before, b_before = a.polls, b.polls
            child.wait_for(lambda: a.polls > a_before and b.polls > b_before, 10,
                           'A or B stopped polling while C was unreachable')

            c.start()
            child.wait_for(lambda: c.polls > 0, RECONNECT_INTERVAL + 5, 'C was not polled on retry')
            assert child.proc.pid == pid and child.proc.poll() is None, child.output()

            # Allow for delivery of the failure message to the parent.
            assert time.monotonic() - failed_at >= RECONNECT_INTERVAL - 1, child.output()

            moved.start()
            review_db.execute(text("UPDATE printers SET api_host=:host WHERE name='Klipper A'"),
                              {'host': moved.address})
            review_db.commit()
            # One 10 s inventory poll, up to 5 s for _stop_all, plus process exit as in PrusaLink.
            assert child.wait_exit(min(21, max(0, deadline - time.monotonic()))) == 0, child.output()

        a_before, b_before, c_before = moved.polls, b.polls, c.polls
        with closing(_Child(tmp_path, review_db, deadline)) as restarted:
            restarted.wait_for(lambda: moved.polls > a_before and b.polls > b_before and c.polls > c_before,
                               15, 'Restart did not poll the new address of A, B and C')
