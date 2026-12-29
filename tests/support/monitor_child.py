"""Run a monitor script with an environment supplied by its test."""
import subprocess
import sys
import time
from pathlib import Path


class MonitorChild:
    def __init__(self, script, env, output_path):
        self.output_path = output_path
        backend = Path(__file__).resolve().parents[2] / 'backend'
        with output_path.open('w') as out:
            self.proc = subprocess.Popen([sys.executable, str(script)], env=env, cwd=backend,
                                         stdout=out, stderr=subprocess.STDOUT)

    def output(self):
        return self.output_path.read_text()[-3000:]

    def wait_for(self, predicate, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.05)
        return False

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired as error:
                raise AssertionError(self.output()) from error
