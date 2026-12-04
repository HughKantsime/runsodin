"""Retain the destination, time and operator for a packed piece."""
from importlib import import_module

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, MetaData, Table, UniqueConstraint, inspect, text
from sqlalchemy.schema import CreateColumn

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:084-serial-packing"
original = import_module("core.schema.migrations.081_serial_sequences")
parents = MetaData()
targets = {name: Table(name, parents, Column("id", Integer, primary_key=True))
           for name in ("orders", "order_items", "users")}


def tables(metadata):
    sequence, piece = original.tables(metadata)

    def reference(name, target):
        piece.append_column(Column(name, Integer, ForeignKey(targets[target].c.id, ondelete="SET NULL")))

    reference("packed_order_id", "orders")
    reference("packed_order_item_id", "order_items")
    piece.append_column(Column("packed_at", DateTime(timezone=True)))
    reference("packed_by", "users")
    Index("ix_piece_serials_packed_order_id", piece.c.packed_order_id)
    return sequence, piece


# The parent, FK column and trigger name are shared with the restore inventories.
DESTINATIONS = (("orders", "packed_order_id", "clear_packing_on_delete_orders"),
                ("order_items", "packed_order_item_id", "clear_packing_on_delete_order_items"))


def cleanup_sql(column):
    return ("UPDATE piece_serials SET packed_order_id=NULL, packed_order_item_id=NULL, "
            f"packed_at=NULL, packed_by=NULL WHERE {column}=OLD.id")


def pg_functions():
    return {name: f"BEGIN {cleanup_sql(column)}; RETURN OLD; END;" for _, column, name in DESTINATIONS}


def pg_triggers():
    return {(table, name): f"CREATE TRIGGER {name} BEFORE DELETE ON public.{table} FOR EACH ROW EXECUTE FUNCTION {name}()"
            for table, _, name in DESTINATIONS}


def sqlite_triggers():
    return {name: f"CREATE TRIGGER {name} BEFORE DELETE ON {table} BEGIN {cleanup_sql(column)}; END"
            for table, column, name in DESTINATIONS}


def apply(connection):
    piece = tables(MetaData())[1]
    columns = {c["name"] for c in inspect(connection).get_columns(piece.name)}
    for column in piece.columns:
        if column.name.startswith("packed_") and column.name not in columns:
            definition = str(CreateColumn(column).compile(dialect=connection.dialect))
            for fk in column.foreign_keys:
                definition += f" REFERENCES {fk.column.table.name}(id) ON DELETE SET NULL"
            connection.exec_driver_sql(f"ALTER TABLE piece_serials ADD COLUMN {definition}")
    for index in sorted(piece.indexes, key=lambda i: i.name):
        index.create(connection, checkfirst=True)
    # Clear the whole assignment even when an order line is deleted independently.
    if connection.dialect.name == "sqlite":
        for ddl in sqlite_triggers().values():
            connection.exec_driver_sql(ddl.replace("CREATE TRIGGER ", "CREATE TRIGGER IF NOT EXISTS "))
    else:
        for name, body in pg_functions().items():
            connection.exec_driver_sql(f"CREATE OR REPLACE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql "
                                       f"SET search_path TO pg_catalog, public AS $${body}$$")
        for (table, name), ddl in pg_triggers().items():
            connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name} ON public.{table}")
            connection.exec_driver_sql(ddl.replace("EXECUTE FUNCTION ", "EXECUTE FUNCTION public."))
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    for table in tables(MetaData()):
        columns = schema.get_columns(table.name)
        if ([(c["name"], c["type"].compile(dialect=connection.dialect), c["nullable"]) for c in columns]
                != [(c.name, c.type.compile(dialect=connection.dialect), c.nullable) for c in table.columns]
                or schema.get_pk_constraint(table.name)["constrained_columns"] != ["id"]):
            raise MigrationError("Serial packing columns differ")
        if ({tuple(c["column_names"]) for c in schema.get_unique_constraints(table.name)}
                != {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, UniqueConstraint)}
                or {c["name"] for c in schema.get_check_constraints(table.name)}
                != {c.name for c in table.constraints if isinstance(c, CheckConstraint)}):
            raise MigrationError("Serial packing constraints differ")
        indexes = {i["name"]: i for i in schema.get_indexes(table.name)}
        where = connection.dialect.name + "_where"
        for idx in table.indexes:
            val = indexes.get(idx.name, {})
            if (val.get("column_names") != list(idx.columns.keys()) or bool(val.get("unique")) != idx.unique
                    or original._condition(val.get("dialect_options", {}).get(where)) != original._condition(idx.kwargs.get(where))):
                raise MigrationError("Serial packing index differs")
        if connection.dialect.name == "sqlite":
            keys = {(f[3], f[2], f[4], f[6]) for f in connection.exec_driver_sql(f"PRAGMA foreign_key_list({table.name})")}
        else:
            keys = {(f["constrained_columns"][0], f["referred_table"], f["referred_columns"][0], f["options"]["ondelete"])
                    for f in schema.get_foreign_keys(table.name)}
        if keys != {(f.parent.name, f.column.table.name, f.column.name, f.ondelete) for f in table.foreign_keys}:
            raise MigrationError("Serial packing foreign keys differ")
    if connection.dialect.name == "sqlite":
        actual = dict(connection.exec_driver_sql("SELECT name,sql FROM sqlite_master WHERE type='trigger'").all())
        if any(actual.get(name) != ddl for name, ddl in sqlite_triggers().items()):
            raise MigrationError("Serial packing cleanup trigger differs")
    else:
        for name, body in pg_functions().items():
            found = connection.execute(text("SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(:name) "
                                            "AND NOT prosecdef AND proconfig=ARRAY['search_path=pg_catalog, public']"),
                                       {"name": f"public.{name}()"}).scalar()
            if found != body:
                raise MigrationError("Serial packing cleanup function differs")
        for (table, name), ddl in pg_triggers().items():
            found = connection.execute(text("SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname=:name "
                                            "AND tgrelid=to_regclass(:parent) AND tgenabled='O'"),
                                       {"name": name, "parent": "public." + table}).scalar()
            if not found or found.replace("EXECUTE FUNCTION public.", "EXECUTE FUNCTION ") != ddl:
                raise MigrationError("Serial packing cleanup trigger differs")
