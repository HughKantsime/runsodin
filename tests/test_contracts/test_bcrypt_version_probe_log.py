"""Only Passlib's harmless bcrypt version probe should be silent."""
import logging
import subprocess
import sys
from pathlib import Path

import core.auth  # Install the filter in this process for the logging checks.


def test_first_hash_and_verification_do_not_log_version_probe(caplog):
    # Passlib caches its backend across contexts, so start a fresh interpreter.
    with caplog.at_level(logging.WARNING):
        result = subprocess.run(
            [sys.executable, "-c", """
import logging
logging.basicConfig(level=logging.WARNING)
from core.auth import pwd_context

sample = "made-up-bcrypt-probe-text"
if not pwd_context.verify(sample, pwd_context.hash(sample)):
    raise SystemExit("Password verification failed")
"""],
            cwd=Path(__file__).resolve().parents[2] / "backend",
            capture_output=True,
            text=True,
        )
    assert result.returncode == 0, result.stderr
    output = result.stderr + caplog.text
    assert "error reading bcrypt version" not in output
    assert "__about__" not in output


def test_other_bcrypt_warnings_are_emitted(caplog):
    logger = logging.getLogger("passlib.handlers.bcrypt")
    with caplog.at_level(logging.WARNING):
        logger.warning("Unrelated test warning")
    assert (logger.name, logging.WARNING, "Unrelated test warning") in caplog.record_tuples


def test_same_warning_on_another_logger_is_emitted(caplog):
    logger = logging.getLogger("passlib.handlers.other")
    message = "(trapped) error reading bcrypt version"
    with caplog.at_level(logging.WARNING):
        logger.warning(message)
    assert (logger.name, logging.WARNING, message) in caplog.record_tuples
    # The installed filter itself must pass the same message under another logger name,
    # and must not format a record to decide (a record with bad arguments must not raise here).
    probe = core.auth._BcryptVersionProbeFilter()
    assert probe.filter(logging.LogRecord(logger.name, logging.WARNING, __file__, 0, message, None, None)) is True
    assert probe.filter(logging.LogRecord("passlib.handlers.bcrypt", logging.WARNING, __file__, 0, message, None, None)) is False
    assert probe.filter(logging.LogRecord("passlib.handlers.bcrypt", logging.WARNING, __file__, 0, "x %d", ("abc",), None)) is True
