"""Find file history candidates without reading inline meshes and thumbnails."""
from sqlalchemy import Column, Index, Integer, MetaData, Table, Text, func, inspect, text
from sqlalchemy.schema import CreateIndex

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:121-file-print-record"
metadata = MetaData()
files = Table("print_files", metadata, Column("file_hash", Text), Column("job_id", Integer),
              Column("model_id", Integer))
archives = Table("print_archives", metadata, Column("print_file_id", Integer), Column("print_job_id", Integer))
hash_links = Index("ix_print_files_hash_links", func.lower(func.trim(files.c.file_hash)), files.c.job_id, files.c.model_id)
file_job = Index("ix_print_archives_file_job", archives.c.print_file_id, archives.c.print_job_id)
# PostgreSQL 14 and newer print TRIM as it was written, PostgreSQL 13 as btrim().
HASH_EXPRESSIONS = ("lower(TRIM(BOTH FROM file_hash))", "lower(btrim(file_hash))")


def apply(connection):
    for index in (hash_links, file_job):
        connection.execute(CreateIndex(index, if_not_exists=True))
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    for index in (hash_links, file_job):
        if connection.dialect.name == "sqlite":
            # SQLite reflection omits expression indexes.
            actual = connection.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=:name"),
                {"name": index.name}).scalar()
            if actual != str(CreateIndex(index).compile(dialect=connection.dialect)):
                raise MigrationError(f"File history index {index.name} differs")
            continue
        found = next((i for i in schema.get_indexes(index.table.name) if i["name"] == index.name), None)
        options = (found or {}).get("dialect_options", {})
        if (not found or found["unique"] or found.get("column_sorting") or found.get("include_columns")
                or options.get("postgresql_where") or options.get("postgresql_ops")
                or options.get("postgresql_using", "btree") != "btree"
                or (found.get("expressions") not in [[digest, "job_id", "model_id"] for digest in HASH_EXPRESSIONS]
                    if index is hash_links else found["column_names"] != ["print_file_id", "print_job_id"])):
            raise MigrationError(f"File history index {index.name} differs")
