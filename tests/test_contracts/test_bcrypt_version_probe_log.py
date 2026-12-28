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

password = "made-up-bcrypt-probe-password"
if not pwd_context.verify(password, pwd_context.hash(password)):
    raise SystemExit("Password verification failed")
"""],
            cwd=Path(__file__).resolve().parents[2] / "backend",
            capture_output=True,
            text=True,
            check=True,
        )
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
