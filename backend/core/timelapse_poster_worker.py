"""Fixed Linux MP4 to single JPEG worker. No path or codec options from callers."""
from pathlib import Path
import resource
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.media_poster_capability import MAX_BYTES, TIMEOUT, validate
from core.media_process_capability import identity
from core.timelapse_derivative_worker import stop
from core.timelapse_media_worker import read_message


def limits():
    for kind, value in ((resource.RLIMIT_FSIZE, MAX_BYTES), (resource.RLIMIT_AS, 1024**3),
                        (resource.RLIMIT_CPU, TIMEOUT), (resource.RLIMIT_NOFILE, 64), (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(kind, (value, value))


def command(source):
    return ['/usr/bin/ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-threads', '2', '-filter_threads', '2',
            '-protocol_whitelist', 'file', '-f', 'mov', '-enable_drefs', '0', '-use_absolute_path', '0',
            '-sseof', '-0.5', '-i', '/proc/self/fd/' + str(source), '-map', '0:v:0', '-frames:v', '1',
            '-an', '-map_metadata', '-1', '-vf', r'scale=min(640\,iw):-1', '-threads', '2',
            '-c:v', 'mjpeg', '-q:v', '4', '-flags:v', '+bitexact', '-f', 'image2pipe', 'pipe:1']


def launch(argv, *, source, result):
    # Inherit the poster worker's tighter file size and CPU limits.
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=result, stderr=subprocess.DEVNULL,
                            pass_fds=(source,))


def run(request, result, source):
    if sys.platform != 'linux':
        raise ValueError('Unsupported poster platform')
    limits()
    validate(source, identity(source))
    deadline = read_message(request, time.monotonic() + 2, 64)
    remaining = deadline - time.monotonic()
    if not 0 < remaining <= TIMEOUT:
        raise ValueError('Poster deadline')
    process = launch(command(source), source=source, result=result)
    try:
        if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            raise ValueError('Poster codec failed')
    finally:
        stop(process)


if __name__ == '__main__':
    try:
        run(*(int(value) for value in sys.argv[1:]))
    except Exception:
        sys.exit(1)
