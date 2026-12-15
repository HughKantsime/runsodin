"""Exercise the dedicated subprocess only, with local socket pairs."""
import multiprocessing
import os
import signal
import socket
import time

import pytest

from core.power_sender_deadline import SenderDeadline


def _silent(channel, deadline, parent):
    from modules.printers.plug_power_acquisition import arm_sender_deadline
    arm_sender_deadline(deadline, parent)
    channel.sendall(b'R')
    channel.recv(1)


@pytest.mark.parametrize('masked', [False, True])
def test_silent_sender_dies(masked):
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.settimeout(5)
        deadline = time.monotonic() + 2
        child = multiprocessing.get_context('spawn').Process(target=_silent, args=(writer, SenderDeadline.capture(deadline), os.getpid()))
        if masked:
            old_handler = signal.signal(signal.SIGALRM, signal.SIG_IGN)
            old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        try:
            child.start()
        finally:
            if masked:
                signal.signal(signal.SIGALRM, old_handler)
                signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        writer.close()
        try:
            assert reader.recv(1) == b'R'
            child.join(4)
            assert child.exitcode in (-signal.SIGALRM, 3)
            assert deadline - .05 <= time.monotonic() < deadline + 1
        finally:
            if child.is_alive():
                child.kill()
            child.join()


def _launcher(channel):
    child = multiprocessing.get_context('spawn').Process(target=_silent,
        args=(channel, SenderDeadline.capture(time.monotonic()+30), os.getpid()))
    child.start()
    channel.close()
    child.join()


def test_orphan_loses_parent():
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.settimeout(5)
        owner = multiprocessing.get_context('spawn').Process(target=_launcher, args=(writer,))
        owner.start()
        writer.close()
        try:
            assert reader.recv(1) == b'R'
        finally:
            if owner.is_alive():
                owner.kill()
            owner.join()
        assert reader.recv(1) == b''


def test_jump_rearms_and_never_uses_zero(monkeypatch):
    from modules.printers import plug_power_acquisition as workers
    samples = iter([1, 1.9, 1.99999, 1.99999])
    intervals = []
    monkeypatch.setattr(SenderDeadline, 'remaining', lambda self: 2 - next(samples))
    monkeypatch.setattr(signal, 'setitimer', lambda _, seconds: intervals.append(seconds))
    workers._arm_timer(SenderDeadline.capture(2))
    assert intervals == [1, .001]


def test_api_cannot_arm_sender_timer():
    from modules.printers.plug_power_acquisition import arm_sender_deadline
    with pytest.raises(RuntimeError, match='dedicated'):
        arm_sender_deadline(time.monotonic()+30, os.getppid())


def test_expired_launch_never_enters_protocol():
    from modules.printers.plug_power_acquisition import _http_power_worker
    context = multiprocessing.get_context('spawn')
    reader, writer = context.Pipe(duplex=False)
    child = context.Process(target=_http_power_worker,
                            args=(writer, {}, SenderDeadline.capture(time.monotonic()-1)), kwargs={'parent_pid': os.getpid()})
    with reader, writer:
        child.start()
        writer.close()
        child.join(5)
        try:
            assert child.exitcode == 3
            with pytest.raises(EOFError):
                reader.recv()
        finally:
            if child.is_alive():
                child.kill()
                child.join()


@pytest.mark.parametrize('transport', ['http', 'partial', 'mqtt'])
@pytest.mark.parametrize('clock,jump', [('boot', 301), ('wall', 6), ('wall', -6)])
def test_suspended_sender_checks_each_socket_write(monkeypatch, transport, clock, jump):
    """Pause after connection or after a partial write, without running the watchdog."""
    from http.client import HTTPConnection
    from unittest.mock import Mock
    from core import itar_connect
    from core.mqtt_connection_snapshot import MqttConnectionSnapshot
    from modules.printers import plug_power_acquisition as workers

    now = [1000.]
    if clock == 'boot':
        monkeypatch.setattr(time, 'CLOCK_BOOTTIME', 7, raising=False)
        monkeypatch.setattr(time, 'clock_gettime', lambda _: now[0])
    else:
        monkeypatch.setattr('core.power_sender_deadline._suspend_time', lambda: None)
        monkeypatch.setattr(time, 'time', lambda: now[0])
    def pause():
        now[0] += jump
    def stop(code):
        raise SystemExit(code)
    monkeypatch.setattr(os, '_exit', stop)
    monkeypatch.setattr(os, 'getppid', os.getpid)
    monkeypatch.setattr(workers, 'arm_sender_deadline', lambda *args: None)
    writes = []
    if transport == 'mqtt':
        client = Mock()
        client.connect.return_value = 0
        def start():
            client.on_connect(client, None, None, 0)
            return 0
        client.loop_start.side_effect = start
        def publish(*args, **kwargs):
            pause()  # The broker loop dequeues the packet after resume.
            client._sock_send(b'ON')
        client.publish.side_effect = publish
        client._sock_send.side_effect = writes.append
        monkeypatch.setattr(itar_connect, 'mqtt_client', lambda *a, **kw: client)
        connection = MqttConnectionSnapshot('localhost', 1883, '', '', False)
        config = dict(type='mqtt', entity_id='test/power')
    else:
        class Socket:
            timeout = 30
            def gettimeout(self):
                return self.timeout
            def settimeout(self, timeout):
                self.timeout = timeout
            def send(self, data):
                # A timeout socket may poll for writability inside send().
                assert self.timeout == 0
                writes.append(bytes(data[:1]))
                pause()
                return 1
            def sendall(self, data):
                writes.append(bytes(data))
            def close(self):
                pass
        def connect(conn):
            conn.sock = Socket()
            if transport != 'partial':
                pause()
        monkeypatch.setattr(HTTPConnection, 'connect', connect)
        config = dict(type='tasmota', host='192.0.2.13')
        connection = None
    # Run the exact arguments prepared in the parent. Never start a real child.
    context = Mock()
    context.Pipe.return_value = (Mock(), Mock())
    monkeypatch.setattr(workers, '_spawn_context', lambda: context)
    monkeypatch.setattr(workers, '_cleanup_owned_process', lambda process: True)
    context.Process.return_value.start.side_effect = RuntimeError()
    workers.bounded_power_on(config, time.monotonic() + 30, connection)
    launch = context.Process.call_args.kwargs
    with pytest.raises(SystemExit) as stopped:
        launch['target'](*launch['args'])
    assert stopped.value.code == 3
    assert writes == ([b'G'] if transport == 'partial' else [])


def test_darwin_deadline_counts_sleep_even_if_wall_clock_is_corrected(monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.delattr(time, 'CLOCK_BOOTTIME', raising=False)
    clock = [100.]
    def elapsed(clock_id):
        assert clock_id == time.CLOCK_MONOTONIC
        return clock[0]
    monkeypatch.setattr(time, 'clock_gettime', elapsed)
    deadline = SenderDeadline.capture(time.monotonic() + 30)
    assert 0 < deadline.remaining() <= 30
    clock[0] += 301
    assert deadline.remaining() <= 0
