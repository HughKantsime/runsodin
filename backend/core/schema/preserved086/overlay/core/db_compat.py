"""
O.D.I.N. — Database compatibility layer.

Provides dialect-aware SQL helpers so module code works on both SQLite and PostgreSQL
without scattering if/else checks everywhere.

Usage:
    from core.db_compat import sql

    # Instead of: datetime('now')
    sql.now()  # Returns "datetime('now')" for SQLite, "NOW()" for PostgreSQL

    # Instead of: strftime('%Y-%m-%d', timestamp)
    sql.date_format(column, '%Y-%m-%d')

    # Instead of: INSERT OR REPLACE
    sql.upsert_sql(table, columns, conflict_column)

    # Instead of: LIKE (case-insensitive)
    sql.ilike(column, pattern)
"""

from core.db import IS_SQLITE, IS_POSTGRES
from sqlalchemy import text


def as_utc_datetime(value):
    """Normalize database timestamps from SQLite strings or PostgreSQL objects."""
    from datetime import datetime, timezone
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def sqlite_utc_timestamp(value):
    """SQL for a sortable UTC timestamp, retaining all six stored fractional digits."""
    # SQLite's date functions accept offsets and either separator, but round
    # fractional seconds to milliseconds. Convert only the whole seconds.
    zone = (f"CASE WHEN substr({value},-6,1) IN ('+','-') AND substr({value},-3,1)=':' "
            f"THEN substr({value},-6) ELSE '' END")
    seconds = f"strftime('%Y-%m-%d %H:%M:%S', substr({value},1,19) || {zone})"
    micros = (f"CASE WHEN substr({value},20,1)='.' THEN "
              f"round(CAST('0.' || substr({value},21,6) AS REAL) * 1000000) ELSE 0 END")
    return f"({seconds} || printf('.%06d', {micros}))"


def execute_insert_returning_id(executor, statement: str, parameters: dict) -> int:
    """Execute an INSERT and return its integer identity on either dialect."""
    dialect = (executor.dialect.name if hasattr(executor, "dialect")
               else executor.get_bind().dialect.name)
    sql_text = statement.strip().rstrip(";")
    if dialect == "postgresql":
        value = executor.execute(
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- statement is an internal route constant; values remain bound parameters
            text(sql_text + " RETURNING id"),
            parameters,
        ).scalar_one()
        return int(value)
    result = executor.execute(text(sql_text), parameters)  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- statement is an internal route constant; values remain bound parameters
    if result.lastrowid is None:
        raise RuntimeError("Database did not return an inserted row identity")
    return int(result.lastrowid)


class _SQLCompat:
    """Dialect-aware SQL fragment generator."""

    @staticmethod
    def now() -> str:
        """Current timestamp expression."""
        return "datetime('now')" if IS_SQLITE else "NOW()"

    @staticmethod
    def now_local() -> str:
        """Current local timestamp expression."""
        return "datetime('now', 'localtime')" if IS_SQLITE else "NOW()"

    @staticmethod
    def now_offset(offset: str, local: bool = False) -> str:
        """Current timestamp with an offset.

        Args:
            offset: SQLite modifier string, e.g. '-5 minutes', '-90 days', '-24 hours'.
            local: If True, use localtime (SQLite: datetime('now', 'localtime', offset)).

        SQLite:  datetime('now', '-5 minutes') or datetime('now', 'localtime', '-2 hours')
        PostgreSQL: NOW() + INTERVAL '-5 minutes'
        """
        if IS_SQLITE:
            if local:
                return f"datetime('now', 'localtime', '{offset}')"
            return f"datetime('now', '{offset}')"
        return f"NOW() + INTERVAL '{offset}'"

    @staticmethod
    def date_format(column: str, fmt: str) -> str:
        """Format a timestamp column as a date string.

        SQLite: strftime('%Y-%m-%d', column)
        PostgreSQL: TO_CHAR(column, 'YYYY-MM-DD')
        """
        if IS_SQLITE:
            return f"strftime('{fmt}', {column})"

        # Convert SQLite format codes to PostgreSQL
        pg_fmt = (
            fmt.replace("%Y", "YYYY")
            .replace("%m", "MM")
            .replace("%d", "DD")
            .replace("%H", "HH24")
            .replace("%M", "MI")
            .replace("%S", "SS")
            .replace("%w", "D")
        )
        return f"TO_CHAR({column}, '{pg_fmt}')"

    @staticmethod
    def date_trunc(unit: str, column: str) -> str:
        """Truncate a timestamp to a given unit (day, hour, month, etc.).

        SQLite: date(column) for day, strftime('%Y-%m', column) for month
        PostgreSQL: DATE_TRUNC('day', column)
        """
        if IS_SQLITE:
            if unit == "day":
                return f"date({column})"
            elif unit == "month":
                return f"strftime('%Y-%m', {column})"
            elif unit == "year":
                return f"strftime('%Y', {column})"
            elif unit == "hour":
                return f"strftime('%Y-%m-%d %H:00:00', {column})"
            return f"date({column})"
        return f"DATE_TRUNC('{unit}', {column})"

    @staticmethod
    def ilike(column: str, pattern: str) -> str:
        """Case-insensitive LIKE.

        SQLite: LIKE is already case-insensitive for ASCII
        PostgreSQL: Must use ILIKE
        """
        if IS_SQLITE:
            return f"{column} LIKE {pattern}"
        return f"{column} ILIKE {pattern}"

    @staticmethod
    def upsert_prefix() -> str:
        """INSERT OR REPLACE / INSERT ... ON CONFLICT prefix.

        Returns the dialect-appropriate upsert syntax.
        For PostgreSQL, use with on_conflict_suffix().
        """
        if IS_SQLITE:
            return "INSERT OR REPLACE INTO"
        return "INSERT INTO"

    @staticmethod
    def on_conflict_suffix(conflict_column: str, update_columns: list[str]) -> str:
        """ON CONFLICT clause for PostgreSQL upsert.

        SQLite uses INSERT OR REPLACE which handles this automatically.
        PostgreSQL needs an explicit ON CONFLICT DO UPDATE clause.
        """
        if IS_SQLITE:
            return ""
        updates = ", ".join(f"{col} = EXCLUDED.{col}" for col in update_columns)
        return f" ON CONFLICT ({conflict_column}) DO UPDATE SET {updates}"

    @staticmethod
    def insert_or_ignore_prefix() -> str:
        """INSERT OR IGNORE / INSERT ... ON CONFLICT DO NOTHING."""
        if IS_SQLITE:
            return "INSERT OR IGNORE INTO"
        return "INSERT INTO"

    @staticmethod
    def on_conflict_ignore(conflict_column: str) -> str:
        """ON CONFLICT DO NOTHING clause for PostgreSQL."""
        if IS_SQLITE:
            return ""
        return f" ON CONFLICT ({conflict_column}) DO NOTHING"

    @staticmethod
    def boolean(value: bool) -> str:
        """Boolean literal."""
        if IS_SQLITE:
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"

    @staticmethod
    def returning_id() -> str:
        """Return an identity clause for cursor-style INSERT statements."""
        return "" if IS_SQLITE else " RETURNING id"

    @staticmethod
    def json_extract(column: str, path: str) -> str:
        """Extract a value from a JSON column.

        SQLite: json_extract(column, '$.path')
        PostgreSQL: column->>'path'
        """
        if IS_SQLITE:
            return f"json_extract({column}, '$.{path}')"
        return f"{column}->>'{path}'"

    @staticmethod
    def pragma_integrity_check() -> str | None:
        """Return PRAGMA integrity_check SQL or None for non-SQLite."""
        if IS_SQLITE:
            return "PRAGMA integrity_check"
        return None

    @property
    def is_sqlite(self) -> bool:
        return IS_SQLITE

    @property
    def is_postgres(self) -> bool:
        return IS_POSTGRES


# Singleton instance — import as: from core.db_compat import sql
sql = _SQLCompat()
