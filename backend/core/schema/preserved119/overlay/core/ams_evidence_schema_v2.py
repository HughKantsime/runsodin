"""Revision 114 changes only the reported material check on the tray table."""
from importlib import import_module

from sqlalchemy import (CheckConstraint, Column, ForeignKeyConstraint, Integer,
                        MetaData, String, Table, UniqueConstraint, inspect)

from core.ams_evidence_schema import SCHEMA_MATERIALS, generations, current_reads, packets, trays as original_trays

SCHEMA_MATERIALS_V2 = SCHEMA_MATERIALS + (
    'ASA-AERO', 'ASA-CF', 'PET-CF', 'PPA-CF', 'PPS-CF', 'TPU-AMS', 'PCTG',
)
CHECK_NAME = 'ck_ams_tray_material'
metadata = MetaData()
# Reference only. Creation still uses 020's packet table and sequence.
Table(packets.name, metadata, Column('packet_sequence', Integer, primary_key=True))
trays = Table(
    'ams_report_trays', metadata,
    Column('packet_sequence', Integer, primary_key=True, nullable=False),
    Column('slot_number', Integer, primary_key=True, nullable=False),
    Column('unit_id', Integer, nullable=False),
    Column('tray_id', Integer, nullable=False),
    Column('material', String(32)),
    Column('material_state', String(16), nullable=False),
    Column('mechanically_ready', Integer),
    ForeignKeyConstraint(['packet_sequence'], ['ams_report_packets.packet_sequence'],
                         name='fk_ams_tray_packet'),
    UniqueConstraint('packet_sequence', 'unit_id', 'tray_id', name='uq_ams_tray_physical'),
    CheckConstraint('unit_id BETWEEN 0 AND 3 AND tray_id BETWEEN 0 AND 3 AND '
                    'slot_number=unit_id*4+tray_id+1', name='ck_ams_tray_identity'),
    CheckConstraint('mechanically_ready IS NULL', name='ck_ams_tray_readiness'),
    CheckConstraint(
        "(material_state='reported' AND material IS NOT NULL AND material IN (" +
        ','.join("'%s'" % item for item in SCHEMA_MATERIALS_V2) + ")) OR "
        "(material_state IN ('explicit_empty','unknown','invalid') AND material IS NULL)",
        name=CHECK_NAME),
)
EVIDENCE_TABLES = (generations, current_reads, packets, trays)


def materials_for_check(sql, dialect):
    """Compare the complete check without creating temporary tables during a read."""
    from core.schema.bootstrap import _normalize_check_definition
    normalize = import_module('core.schema.migrations.020_ams_evidence')._normalize
    actual = normalize(_normalize_check_definition(sql, dialect))
    for table, labels in ((original_trays, SCHEMA_MATERIALS), (trays, SCHEMA_MATERIALS_V2)):
        if dialect == 'sqlite':
            expected = next(c.sqltext for c in table.constraints if c.name == CHECK_NAME)
        elif dialect == 'postgresql':
            # pg_get_constraintdef renders IN as ANY. The schema fingerprint
            # normalizer accounts for the casts added by a dump/restore.
            expected = (
                "material_state::text = 'reported'::text AND material IS NOT NULL AND "
                "(material::text = ANY (ARRAY[" +
                ', '.join("'%s'::character varying" % label for label in labels) +
                "])) OR (material_state::text = ANY (ARRAY['explicit_empty'::character varying, "
                "'unknown'::character varying, 'invalid'::character varying])) AND material IS NULL"
            )
        else:
            break
        if actual == normalize(expected):
            return labels
    raise ValueError('Unknown ck_ams_tray_material')


def installed_materials(connection):
    checks = inspect(connection).get_check_constraints(trays.name)
    matches = [c for c in checks if c['name'] == CHECK_NAME]
    if len(matches) != 1 or matches[0].get('dialect_options'):
        raise ValueError('Unknown ck_ams_tray_material')
    return materials_for_check(matches[0]['sqltext'], connection.dialect.name)
