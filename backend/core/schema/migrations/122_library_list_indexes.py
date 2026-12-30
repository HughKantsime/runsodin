"""Index library list candidates and archive lookups by print job."""
from sqlalchemy import Column, DateTime, Index, Integer, MetaData, Table, inspect, text
from sqlalchemy.schema import CreateIndex

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:122-library-list-indexes"
metadata = MetaData()
files = Table("print_files", metadata, Column("uploaded_at", DateTime), Column("job_id", Integer),
              Column("org_id", Integer))
archives = Table("print_archives", metadata, Column("print_job_id", Integer))
indexes = (
    Index("ix_print_files_uploaded", files.c.uploaded_at, files.c.job_id, files.c.org_id),
    Index("ix_print_archives_print_job", archives.c.print_job_id),
)


def apply(connection):
    for index in indexes:
        connection.execute(CreateIndex(index, if_not_exists=True))
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    for index in indexes:
        if connection.dialect.name == "sqlite":
            actual = connection.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=:name"),
                {"name": index.name}).scalar()
            if actual != str(CreateIndex(index).compile(dialect=connection.dialect)):
                raise MigrationError(f"Library index {index.name} differs")
            continue
        found = next((i for i in schema.get_indexes(index.table.name) if i["name"] == index.name), None)
        options = (found or {}).get("dialect_options", {})
        if (not found or found["unique"] or found.get("column_sorting") or found.get("include_columns")
                or options.get("postgresql_where") or options.get("postgresql_ops")
                or options.get("postgresql_using", "btree") != "btree"
                or found["column_names"] != list(index.columns.keys())):
            raise MigrationError(f"Library index {index.name} differs")
