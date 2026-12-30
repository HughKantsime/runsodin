"""Container-safe ODIN database bootstrap command."""

from __future__ import annotations

import json
import os
import sys
import warnings
from pathlib import Path
from time import sleep

from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, SAWarning

from core.database_config import create_database_engine, database_identity
from core.db_integrity import DAMAGED, boot_refusal, check_database
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from core.schema.postgres_version import UnsupportedPostgresVersion
from core.filament_evidence_backfill import FilamentEvidenceBackfillError

RETRY_DELAYS = (2, 4, 6, 8)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1

# Migration 121 owns an index on an expression. SQLAlchemy cannot reflect one on SQLite and says so at
# every start; the migrations check that index by its own SQL.
warnings.filterwarnings("ignore", "Skipped unsupported reflection of expression-based index", SAWarning)


def _lock_unavailable(error: BaseException | None) -> bool:
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, MigrationError) and str(error) == "AMS validation authority busy":
            return True
        if isinstance(error, DBAPIError):
            state = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
            if state in ("55P03", "40P01"):
                return True
        # Validators replace driver errors with "raise ... from None": only the context still has them.
        error = error.__cause__ or error.__context__
    return False


def _bootstrap_with_retry(engine: Engine) -> dict[str, object] | None:
    if engine.dialect.name != "postgresql":
        return bootstrap_database(engine)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return bootstrap_database(engine)
        except Exception as exc:
            if not _lock_unavailable(exc):
                raise
        # Start the entire check again without reusing an aborted transaction.
        engine.dispose()
        if attempt == MAX_ATTEMPTS:
            break
        print(f"O.D.I.N. is waiting for the database: a table was busy (attempt {attempt} of {MAX_ATTEMPTS}).",
              file=sys.stderr, flush=True)
        sleep(RETRY_DELAYS[attempt - 1])
    print("O.D.I.N. could not start: the database stayed busy. It will try again on the next restart.",
          file=sys.stderr, flush=True)
    return None


def _refuse_damaged_sqlite(database_url: str) -> bool:
    """Say plainly why a damaged database stops startup, before anything writes to it.

    Migration 016's validator makes the same check on every start, but it comes after earlier
    migrations and its wording ("Media ownership database integrity differs") misleads. Its source
    is checksummed in the migration ledger, so it can't be reworded. A check that couldn't finish
    goes on to the migrations, which fail closed by themselves.
    """
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return False
    path = Path(url.database)
    if not path.is_file():
        return False
    report = check_database(path)
    if report.state != DAMAGED:
        return False
    print(boot_refusal(path, report), file=sys.stderr, flush=True)
    return True


def main() -> int:
    database_url = os.getenv("DATABASE_URL", "sqlite:////data/odin.db")
    if _refuse_damaged_sqlite(database_url):
        return 1
    engine = create_database_engine(
        database_url,
        role="bootstrap",
        password_file=os.getenv("DATABASE_PASSWORD_FILE"),
    )
    import core.filament_evidence_backfill as evidence_backfill
    evidence_backfill.announce = lambda done, total: print(
        f"ODIN is checking past filament use: {done} of {total} prints.", file=sys.stderr, flush=True)
    try:
        result = _bootstrap_with_retry(engine)
        if result is None:
            return 1
    except (UnsupportedPostgresVersion, FilamentEvidenceBackfillError) as exc:
        print(str(exc), file=sys.stderr, flush=True)
        cause = exc.__cause__ if isinstance(exc, FilamentEvidenceBackfillError) else None
        if cause is not None:
            # One plain line for support: the driver's own first line. The statement and its
            # parameters are on later lines of the error and are not printed.
            first = (str(cause).splitlines() or [""])[0][:300]
            print(f"Cause: {type(cause).__name__}: {first}", file=sys.stderr, flush=True)
        engine.dispose()
        return 1
    # The entrypoint has copied bundled models; only the boot schema owner seeds
    # the registry, before API/vision workers start (also on PostgreSQL).
    from modules.vision.default_model import register_default_model
    register_default_model(engine)
    print(json.dumps({**database_identity(database_url), **result}, sort_keys=True))
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
