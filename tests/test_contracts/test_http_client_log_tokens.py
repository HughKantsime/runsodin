"""Notification credentials stay out of new requests and previously written logs."""
import ast
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import pytest


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
SCRUB = "scripts.scrub_http_client_log_lines"
MARKER = ".http_client_log_scrub_done"

DESTINATIONS = {
    "telegram": "123:synthetic-telegram|12345",
    "discord": "https://discord.com/api/webhooks/123/synthetic-discord",
    "slack": "https://hooks.slack.com/services/T/B/synthetic-slack",
    "generic": "https://example.test/custom/synthetic-generic",
}


@pytest.mark.parametrize("kind,install_first", [
    ("telegram", False), ("discord", False), ("slack", False), ("generic", False),
    ("generic", True),
])
def test_delivery_omits_http_request_lines(tmp_path, kind, install_first):
    log = tmp_path / "monitor.log"
    subprocess.run([sys.executable, "-c", """
import logging
import socket
import sys
from unittest.mock import patch

import httpx
from core.log_redaction import install_log_redaction
from modules.notifications.webhook_payloads import post_typed_webhook

kind, url, log, order = sys.argv[1:]
if order == "first":
    install_log_redaction()
logging.basicConfig(filename=log, level=logging.INFO)
if order == "last":
    install_log_redaction()

answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
def respond(self, request):
    return httpx.Response(200, json={}, request=request)

with patch("socket.getaddrinfo", return_value=answer), patch.object(httpx.HTTPTransport, "handle_request", respond):
    assert post_typed_webhook(url, kind, event="test", title="Test", message="Test") is True
logging.info("Delivery finished")
for name in ("httpx", "httpcore"):
    assert logging.getLogger(name).level == logging.WARNING
    logging.getLogger(name).setLevel(logging.DEBUG)
install_log_redaction()
for name in ("httpx", "httpcore"):
    assert logging.getLogger(name).level == logging.WARNING
""", kind, DESTINATIONS[kind], str(log), "first" if install_first else "last"],
                   cwd=BACKEND, env={**os.environ, "ODIN_ITAR_MODE": "0"}, check=True)
    output = log.read_text()
    assert "Delivery finished" in output
    assert "synthetic" not in output
    assert "HTTP Request:" not in output


@pytest.mark.parametrize("method,url,expected_url", [
    ("POST", "https://api.telegram.org/bot123:synthetic-telegram/sendMessage", "https://api.telegram.org/[REDACTED]"),
    ("POST", DESTINATIONS["discord"], "https://discord.com/[REDACTED]"),
    ("POST", "https://example.test/run?api-version=1&sv=1.0&sig=synthetic-value", "https://example.test/[REDACTED]"),
    ("GET", "https://example.test?sig=synthetic-value", "https://example.test/[REDACTED]"),
    ("PUT", "http://example.test:8443#synthetic-value", "http://example.test:8443/[REDACTED]"),
    ("PATCH", "https://synthetic-user@example.test/path", "https://example.test/[REDACTED]"),
    ("HEAD", "https://example.test:8443", "https://example.test:8443"),
])
def test_sanitize_stored_request(method, url, expected_url):
    from modules.system.sanitize import sanitize_log_lines
    [line] = sanitize_log_lines([f'HTTP Request: {method} {url} "HTTP/1.1 200 OK"'])
    assert line == f'HTTP Request: {method} {expected_url} "HTTP/1.1 200 OK"'


def test_redact_long_http_request_line():
    from core.log_redaction import redact_text
    path = "/hook" * ((1024 * 1024) // 5 + 1)
    line = f'HTTP Request: GET https://example.test{path}?sig=synthetic-value "HTTP/1.1 200 OK"'
    start = perf_counter()
    clean = redact_text(line)
    assert perf_counter() - start < 2
    assert clean == 'HTTP Request: GET https://example.test/[REDACTED] "HTTP/1.1 200 OK"'


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _block_directly_calls(statements: list[ast.stmt], name: str) -> bool:
    for stmt in statements:
        if isinstance(stmt, (ast.Return, ast.Raise)):
            return False
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            func = stmt.value.func
            if (isinstance(func, ast.Name) and func.id == name) or (
                isinstance(func, ast.Attribute) and func.attr == name
            ):
                return True
    return False


def _module_installs_redaction_on_startup(source_text: str, *, entry_function: str | None = None) -> bool:
    tree = ast.parse(source_text)
    if entry_function is not None:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == entry_function:
                return _block_directly_calls(node.body, "install_log_redaction")
        return False
    if _block_directly_calls(tree.body, "install_log_redaction"):
        return True
    for node in tree.body:
        if _is_main_guard(node) and _block_directly_calls(node.body, "install_log_redaction"):
            return True
    return False


@pytest.mark.parametrize("exit_statement", ["return", "raise RuntimeError()"])
def test_create_app_must_install_redaction_before_exit(exit_statement):
    source = f"def create_app():\n    {exit_statement}\n    install_log_redaction()"
    assert not _module_installs_redaction_on_startup(source, entry_function="create_app")


def _supervised_program_targets(conf_text: str) -> list[tuple[str, str | None]]:
    import configparser
    import shlex

    NON_PYTHON_ALLOWLIST = {"/usr/local/bin/go2rtc"}
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(conf_text)
    targets = []
    for section in parser.sections():
        if not section.startswith("program:"):
            continue
        command = parser.get(section, "command").strip()
        argv = shlex.split(command)
        assert argv, f"Empty command in {section}"
        exe = Path(argv[0]).name
        if argv[0] in NON_PYTHON_ALLOWLIST:
            continue
        if exe.startswith("python"):
            if len(argv) >= 3 and argv[1] == "-m":
                module, *rest = argv[2:]
                if module == "uvicorn":
                    assert "main:app" in rest, f"Unexpected uvicorn target in {section}: {command}"
                    assert "--log-config" in rest and "core/uvicorn_logging.yaml" in rest, (
                        f"uvicorn missing redacting log-config in {section}"
                    )
                    targets.append(("core.app", "create_app"))
                else:
                    targets.append((module, None))
            elif len(argv) >= 2 and not argv[1].startswith("-"):
                script_path = Path(argv[1])
                rel = script_path.relative_to("/app/backend") if script_path.is_absolute() else script_path
                targets.append((".".join(rel.with_suffix("").parts), None))
            else:
                pytest.fail(f"Unsupported python command in {section}: {command}")
        else:
            pytest.fail(f"Unrecognized non-allowlisted supervised command in {section}: {command}")
    return targets


def test_supervised_python_modules_install_redaction():
    targets = set()
    for conf in sorted((ROOT / "docker").glob("supervisord*.conf")):
        targets.update(_supervised_program_targets(conf.read_text()))
    assert ("core.app", "create_app") in targets
    for module, entry_fn in sorted(targets):
        source = BACKEND.joinpath(*module.split(".")).with_suffix(".py")
        assert _module_installs_redaction_on_startup(source.read_text(), entry_function=entry_fn), (
            f"{module} does not call install_log_redaction() unconditionally at startup"
        )
    # Guard must reject dead code and uncalled helpers.
    assert not _module_installs_redaction_on_startup("if False:\n    install_log_redaction()\n")
    assert not _module_installs_redaction_on_startup("def dead():\n    install_log_redaction()\n")
    assert not _module_installs_redaction_on_startup(
        'if __name__ == "__main__":\n    if False:\n        install_log_redaction()\n'
    )
    # Guard must not skip non-`python3 -m` Python script commands or unknown binaries.
    assert _supervised_program_targets("[program:x]\ncommand=python3 /app/backend/scripts/foo.py\n") == [
        ("scripts.foo", None)
    ]
    with pytest.raises(pytest.fail.Exception):
        _supervised_program_targets("[program:x]\ncommand=/usr/bin/unknown_daemon --run\n")


def _scrub(data):
    return subprocess.run([sys.executable, "-m", SCRUB, str(data)], cwd=BACKEND,
                          capture_output=True, text=True, check=True)


def test_scrub_current_and_rotated_logs_once(tmp_path):
    request = b'HTTP Request: POST https://example.test/custom/synthetic-value "HTTP/1.1 200 OK"'
    clean = request.replace(b"custom/synthetic-value", b"[REDACTED]")
    query = b'HTTP Request: GET https://example.test:8443?auth=synthetic-value "HTTP/1.1 200 OK"'
    clean_query = query.replace(b"?auth=synthetic-value", b"/[REDACTED]")
    ordinary = b"\xffordinary\r\nhttps://example.test/hooks/synthetic-ordinary\n"
    long_prefix = b" " * (1024 * 1024) + b"\xfe"
    for name in ("monitor.log", "monitor.log.12"):
        path = tmp_path / name
        path.write_bytes(ordinary + request + b"\r\n" + long_prefix + query)
        path.chmod(0o640)
    unchanged = tmp_path / "backend.log"
    unchanged.write_bytes(ordinary + b"HTTP Request: GET https://example.test\n")
    before = unchanged.stat()
    (tmp_path / "ignored.log.gz").write_bytes(request)
    (tmp_path / "x.log").symlink_to(tmp_path / "ignored.log.gz")
    (tmp_path / "directory.log").mkdir()
    (tmp_path / "directory.log" / "nested.log").write_bytes(request)
    os.mkfifo(tmp_path / "pipe.log")

    result = _scrub(tmp_path)
    assert result.stdout.splitlines() == ["Log cleanup: 3 files examined, 2 files rewritten, 4 lines redacted."]
    assert result.stderr == ""
    assert (tmp_path / MARKER).read_bytes() == b""
    for name in ("monitor.log", "monitor.log.12"):
        path = tmp_path / name
        assert path.read_bytes() == ordinary + clean + b"\r\n" + long_prefix + clean_query
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert (tmp_path / "x.log").is_symlink()
    assert (tmp_path / "ignored.log.gz").read_bytes() == request
    assert (tmp_path / "directory.log" / "nested.log").read_bytes() == request
    assert (unchanged.stat().st_ino, unchanged.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    late = tmp_path / "monitor.log.1"
    late.write_bytes(request)
    assert "0 files examined" in _scrub(tmp_path).stdout
    assert late.read_bytes() == request


def test_scrub_unreadable_log_warns_and_retries(tmp_path):
    request = b"HTTP Request: POST https://example.test/custom/synthetic-value\n"
    blocked = tmp_path / "blocked.log"
    blocked.write_bytes(request)
    blocked.chmod(0)
    other = tmp_path / "other.log.1"
    other.write_bytes(request)
    try:
        if os.access(blocked, os.R_OK):
            # Root can read mode 000. Reproduce odin's open failure in that case.
            result = subprocess.run([sys.executable, "-c", """
import runpy, sys
def deny_open(event, args):
    if event == "open" and args[0] == sys.argv[1] + "/blocked.log":
        raise PermissionError
sys.addaudithook(deny_open)
runpy.run_module("scripts.scrub_http_client_log_lines", run_name="__main__")
""", str(tmp_path)], cwd=BACKEND, capture_output=True, text=True, check=True)
        else:
            result = _scrub(tmp_path)
    finally:
        blocked.chmod(0o600)
    assert result.stderr.splitlines() == ["WARNING: log scrub failed for blocked.log: PermissionError"]
    assert "synthetic" not in result.stdout
    assert blocked.read_bytes() == request
    assert b"synthetic" not in other.read_bytes()
    assert not (tmp_path / MARKER).exists()
    assert _scrub(tmp_path).stderr == ""
    assert b"synthetic" not in blocked.read_bytes()
    assert (tmp_path / MARKER).is_file()


def test_scrub_write_failure_keeps_original(tmp_path, monkeypatch, capsys):
    from scripts import scrub_http_client_log_lines
    path = tmp_path / "monitor.log"
    original = b"HTTP Request: POST https://example.test/custom/synthetic-value\n"
    path.write_bytes(original)
    inode = path.stat().st_ino

    def fail_sync(fd):
        raise OSError("synthetic failure detail")

    monkeypatch.setattr(os, "fsync", fail_sync)
    scrub_http_client_log_lines.main(tmp_path)
    output = capsys.readouterr()
    assert output.err.splitlines() == ["WARNING: log scrub failed for monitor.log: OSError"]
    assert "0 files rewritten, 0 lines redacted" in output.out
    assert list(tmp_path.iterdir()) == [path]
    assert path.stat().st_ino == inode
    assert path.read_bytes() == original


def test_entrypoint_scrubs_as_odin_before_supervisor(tmp_path):
    """Execute docker/entrypoint.sh under bash with stubbed shell functions and check runtime order."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / ".encryption_key").write_text("synthetic-enc-key\n")
    (data_dir / ".jwt_secret").write_text("synthetic-jwt-secret\n")
    (data_dir / ".odin-install-id").write_text("00000000-0000-0000-0000-000000000000\n")
    (data_dir / "static" / "branding").mkdir(parents=True)
    app_backend = tmp_path / "app" / "backend"
    (app_backend / "static").mkdir(parents=True)
    (app_backend / "static" / "branding").symlink_to(data_dir / "static" / "branding")
    (tmp_path / "app" / "seed_edu_if_enabled.sh").write_text("#!/bin/sh\nexit 0\n")
    (tmp_path / "var" / "run").mkdir(parents=True)
    (tmp_path / "uuid").write_text("00000000-0000-4000-8000-000000000001\n")
    trace = tmp_path / "trace.log"

    # Define stub shell functions so the real entrypoint control flow runs under /bin/bash
    # without requiring root, container paths, or executable shebang stubs in tmp_path.
    prelude = f"""
runuser_stub() {{
    printf "runuser %s\\n" "$*" >> "{trace}"
    if [ "${{FAIL_SCRUB:-0}}" = "1" ] && [[ "$*" == *"{SCRUB}"* ]]; then return 1; fi
    return 0
}}
supervisord_stub() {{
    printf "supervisord %s\\n" "$*" >> "{trace}"
    return 0
}}
find() {{
    printf "find %s\\n" "$*" >> "{trace}"
    return 0
}}
chown() {{
    printf "chown %s\\n" "$*" >> "{trace}"
    return 0
}}
python3_stub() {{
    printf "python3_stub %s\\n" "$*" >> "{trace}"
    return 0
}}
"""
    raw_script = (ROOT / "docker" / "entrypoint.sh").read_text()
    body = raw_script.removeprefix("#!/bin/bash\n")
    rewritten = (
        "#!/bin/bash\n"
        + prelude
        + body
        .replace("/proc/sys/kernel/random/uuid", str(tmp_path / "uuid"))
        .replace("/usr/sbin/runuser", "runuser_stub")
        .replace("/usr/bin/supervisord", "supervisord_stub")
        .replace("/usr/local/bin/python3", "python3_stub")
        .replace("/data", str(data_dir))
        .replace("/app", str(tmp_path / "app"))
        .replace("/var/run", str(tmp_path / "var" / "run"))
        .replace('exec "$@"', '"$@"')
    )
    runner = tmp_path / "entrypoint_sandbox.sh"
    runner.write_text(rewritten)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "ODIN_ITAR_MODE": "0",
        "DATABASE_URL": f"sqlite:////{data_dir}/odin.db",
    }

    # 1. Bootstrap owner: chown -> scrub as odin -> restore/bootstrap -> supervisord.
    res = subprocess.run(["/bin/bash", str(runner)], env={**env, "ODIN_DB_BOOTSTRAP_OWNER": "1"},
                         capture_output=True, text=True, check=True)
    events = trace.read_text().splitlines()
    chown_idx = next(i for i, e in enumerate(events) if e.startswith("find ") and "chown odin:odin" in e)
    scrub_idx = next(i for i, e in enumerate(events) if e == f"runuser -u odin -- python3 -m {SCRUB}")
    restore_idx = next(i for i, e in enumerate(events) if "modules.system.restore_coordinator" in e)
    sup_idx = next(i for i, e in enumerate(events) if e.startswith("supervisord "))
    assert chown_idx < scrub_idx < restore_idx < sup_idx
    assert res.stderr == ""

    # 2. Scrub failure warns on stderr without aborting startup before supervisord.
    trace.unlink()
    res_fail = subprocess.run(["/bin/bash", str(runner)],
                              env={**env, "ODIN_DB_BOOTSTRAP_OWNER": "1", "FAIL_SCRUB": "1"},
                              capture_output=True, text=True, check=True)
    assert "WARNING: Could not finish cleaning HTTP request logs." in res_fail.stderr
    assert any(e.startswith("supervisord ") for e in trace.read_text().splitlines())

    # 3. Non-owner split container skips scrub and waits for schema before supervisord.
    trace.unlink()
    subprocess.run(["/bin/bash", str(runner)], env={**env, "ODIN_DB_BOOTSTRAP_OWNER": "0"},
                   capture_output=True, text=True, check=True)
    split_events = trace.read_text().splitlines()
    assert not any(SCRUB in e for e in split_events)
    assert any("scripts.wait_for_database_schema" in e for e in split_events)
    assert any(e.startswith("supervisord ") for e in split_events)


def test_spawn_acquisition_workers_install_log_redaction(tmp_path):
    """B87(b): spawn child processes in dispatch_acquisition and ams_acquisition_session install redaction."""
    probe = """
import io
import logging
import multiprocessing
import queue
import sys
from types import SimpleNamespace

from modules.printers import dispatch_acquisition
from modules.printers.telemetry.bambu import ams_acquisition_session

def check_dispatch_worker(kind, result_queue):
    receiver, sender = multiprocessing.Pipe(duplex=False)
    worker = getattr(dispatch_acquisition, kind)
    # Run the worker with invalid/minimal creds so it installs redaction immediately and exits cleanly.
    worker(sender, {}, 0.0)
    receiver.close()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("spawn_probe")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    secret = "synthetic-spawn-secret-999"
    logger.info("notify https://hooks.slack.com/workflows/T1/A2/3/" + secret)
    result_queue.put({
        "patched": getattr(logging.Handler.format, "_odin_redacting", False),
        "httpx_level": logging.getLogger("httpx").level,
        "httpcore_level": logging.getLogger("httpcore").level,
        "leaked": secret in stream.getvalue(),
        "redacted": "[REDACTED]" in stream.getvalue(),
    })

def check_ams_worker(result_queue):
    ch = queue.Queue(maxsize=1)
    ams_acquisition_session._network_worker(ch, SimpleNamespace(host="127.0.0.1"), "k", 1, (1,), "i", 0.0)
    logging.disable(logging.NOTSET)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("spawn_probe_ams")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    secret = "synthetic-ams-spawn-secret-999"
    logger.info("notify https://hooks.slack.com/triggers/T1/9/" + secret)
    result_queue.put({
        "patched": getattr(logging.Handler.format, "_odin_redacting", False),
        "httpx_level": logging.getLogger("httpx").level,
        "httpcore_level": logging.getLogger("httpcore").level,
        "leaked": secret in stream.getvalue(),
        "redacted": "[REDACTED]" in stream.getvalue(),
    })

if __name__ == "__main__":
    ctx = multiprocessing.get_context("spawn")
    for kind in ("_http_worker", "_bambu_worker", "_bambu_report_worker"):
        q = ctx.Queue(maxsize=1)
        p = ctx.Process(target=check_dispatch_worker, args=(kind, q))
        p.start()
        p.join(15)
        assert p.exitcode == 0, kind
        res = q.get(timeout=5)
        assert res["patched"] is True, kind
        assert res["httpx_level"] == logging.WARNING, kind
        assert res["httpcore_level"] == logging.WARNING, kind
        assert res["leaked"] is False and res["redacted"] is True, kind
    q = ctx.Queue(maxsize=1)
    p = ctx.Process(target=check_ams_worker, args=(q,))
    p.start()
    p.join(15)
    assert p.exitcode == 0
    res = q.get(timeout=5)
    assert res["patched"] is True
    assert res["httpx_level"] == logging.WARNING
    assert res["httpcore_level"] == logging.WARNING
    assert res["leaked"] is False and res["redacted"] is True
"""
    script = tmp_path / "spawn_probe.py"
    script.write_text(probe)
    subprocess.run(
        [sys.executable, str(script)],
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        check=True,
    )


WEBHOOK_CANARY = "synthetic-webhook-canary"


@pytest.mark.parametrize("template", [
    "Slack workflow failed: https://hooks.slack.com/workflows/T01/A02/333/{s}",
    "Slack trigger failed: https://hooks.slack.com/triggers/T01/444/{s}",
    "Slack gov workflow: https://hooks.slack-gov.com/workflows/T01/A02/333/{s}",
    "Slack gov trigger: https://hooks.slack-gov.com/triggers/T01/444/{s}",
    "Webhook error on https://discord.com/api/webhooks/12345/{s}?wait=true",
    "Teams hook https://tenant.webhook.office.com/webhookb2/org/IncomingWebhook/id/{s}",
    "Logic App https://prod-01.westus.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?api-version=1&sig={s}",
    "Generic webhook query https://example.test/notify?sig={s}&ok=1",
    "Generic auth query https://example.test/notify?auth={s}",
    "Generic hook query https://example.test/notify?webhook_secret={s}",
    "Path webhook with query https://example.test/custom/webhooks/{s}?extra=1",
], ids=["slack-workflow", "slack-trigger", "gov-workflow", "gov-trigger", "discord", "teams",
        "azure-signature", "query-signature", "query-auth", "query-webhook", "webhook-path"])
def test_redact_slack_workflows_triggers_and_webhook_urls_outside_http_request(template):
    """B87(c): Slack workflow/trigger and webhook path/query secrets redact outside HTTP Request lines."""
    from core.log_redaction import redact_text

    cleaned = redact_text(template.format(s=WEBHOOK_CANARY))
    leaked = WEBHOOK_CANARY in cleaned
    assert not leaked, "webhook secret remained after redaction"
    marked = "[REDACTED]" in cleaned
    assert marked, "redaction marker missing"


def test_webhook_redaction_failure_keeps_canary_out_of_assertion(monkeypatch):
    monkeypatch.setattr("core.log_redaction.redact_text", lambda value: value)
    with pytest.raises(AssertionError, match="webhook secret remained") as failure:
        test_redact_slack_workflows_triggers_and_webhook_urls_outside_http_request("https://example.test/hooks/{s}")
    leaked = WEBHOOK_CANARY in str(failure.value)
    assert not leaked, "redaction failure exposed the webhook canary"


def test_azure_workflow_redacts_the_entire_path_without_a_secret_query_parameter():
    from core.log_redaction import REDACTED, redact_text

    prefix = "Posting to https://prod-01.westus.logic.azure.com/workflows/"
    cleaned = redact_text(f"{prefix}abc/triggers/manual/paths/invoke/{WEBHOOK_CANARY}?api-version=1&sv=1.0")
    matches = cleaned == prefix + REDACTED
    assert matches, "workflow path or query survived redaction"


@pytest.mark.parametrize("line,expected", [
    ("GET /api/webhooks/3/test HTTP/1.1", "GET /api/webhooks/3/test HTTP/1.1"),
    ("GET http://host/api/webhooks/3/test?page=2 HTTP/1.1",
     "GET http://host/api/webhooks/[REDACTED]?page=2 HTTP/1.1"),
    ("GET https://docs.test/guides/hooks/reference?lang=en#examples HTTP/1.1",
     "GET https://docs.test/guides/hooks/[REDACTED]?lang=en#examples HTTP/1.1"),
], ids=["relative-route", "absolute-route", "documentation"])
def test_access_log_webhook_paths_preserve_base_route_and_query(line, expected):
    from core.log_redaction import redact_text

    matches = redact_text(line) == expected
    assert matches, "unexpected access-log redaction"


def test_generic_hook_redacts_path_and_signature_but_keeps_ordinary_query_fields():
    from core.log_redaction import redact_text

    cleaned = redact_text(f"Callback https://example.test/hooks/{WEBHOOK_CANARY}?sig={WEBHOOK_CANARY}&attempt=2")
    matches = cleaned == "Callback https://example.test/hooks/[REDACTED]?sig=[REDACTED]&attempt=2"
    assert matches, "unexpected webhook path or query redaction"


def test_scrub_redacts_matching_line_once_and_removes_temp_on_interrupt(tmp_path, monkeypatch):
    """B87(e): each matching line is redacted once and interrupted writes remove their temp file."""
    from scripts import scrub_http_client_log_lines

    path = tmp_path / "monitor.log"
    line1 = f'HTTP Request: POST https://example.test/custom/{WEBHOOK_CANARY} "HTTP/1.1 200 OK"\n'.encode()
    line2 = f'HTTP Request: GET https://example.test/custom/{WEBHOOK_CANARY} "HTTP/1.1 200 OK"\n'.encode()
    plain = b"ordinary info line\n"
    path.write_bytes(plain + line1 + plain + line2)

    redact_calls = 0
    real_redact_text = scrub_http_client_log_lines.redact_text

    def counting_redact(text):
        nonlocal redact_calls
        redact_calls += 1
        return real_redact_text(text)

    monkeypatch.setattr(scrub_http_client_log_lines, "redact_text", counting_redact)
    changed = scrub_http_client_log_lines._scrub_file(path)
    assert changed == 2
    assert redact_calls == 2

    # Simulated interruption between write/fsync and os.replace removes the temp file and preserves original.
    original = plain + line1
    path.write_bytes(original)
    inode = path.stat().st_ino
    seen_replace = []

    def interrupt_replace(src, dst):
        seen_replace.append(Path(src))
        assert Path(src).exists()
        raise KeyboardInterrupt("simulated interrupt before replace")

    monkeypatch.setattr(os, "replace", interrupt_replace)
    with pytest.raises(KeyboardInterrupt):
        scrub_http_client_log_lines._scrub_file(path)
    assert len(seen_replace) == 1
    assert not seen_replace[0].exists()
    assert list(tmp_path.iterdir()) == [path]
    assert path.stat().st_ino == inode
    preserved = path.read_bytes() == original
    assert preserved, "interrupted scrub changed the original file"
