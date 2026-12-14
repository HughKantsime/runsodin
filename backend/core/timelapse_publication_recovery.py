"""092 journal extensions. Keep the original projection for historical proofs."""
from sqlalchemy import (BigInteger, CheckConstraint, Column, DateTime, Integer, MetaData,
                        String, Table, Text, UniqueConstraint, inspect)

from core import timelapse_frame_retirement as prior
from core import timelapse_publication_schema as original
from core import timelapse_retirement_membership_validation as membership

metadata = MetaData()
for table in (original.versions, prior.namespaces):
    table.to_metadata(metadata)
publications = original.publications.to_metadata(metadata)
publications.append_column(Column('abandoned_reason', Text))
publications.append_column(Column('abandoned_at', DateTime(timezone=True)))
old = next(c for c in publications.constraints if c.name == 'tp_state')
publications.constraints.remove(old)
state_check = CheckConstraint(
    "(abandoned_reason IS NULL AND abandoned_at IS NULL AND (" + str(old.sqltext) + ")) OR "
    "(state='abandoned' AND phase<>'complete' AND completed_at IS NULL AND abandoned_at IS NOT NULL "
    "AND abandoned_reason IS NOT NULL AND length(abandoned_reason)>0)", name='tp_state')
publications.append_constraint(state_check)

leftovers = Table('timelapse_leftovers', metadata,
    Column('id', String(32), primary_key=True, nullable=False),
    Column('timelapse_id', Integer), Column('version_nonce', String(64)),
    Column('relative_path', Text, nullable=False), Column('byte_count', BigInteger),
    Column('reason', Text, nullable=False), Column('state', String(16), nullable=False),
    Column('actor_id', Integer), original.created(),
    UniqueConstraint('version_nonce', 'relative_path', 'state', name='tl_leftover_path'),
    CheckConstraint("state IN ('attention','released','abandoned','orphan') AND length(relative_path)>0 "
                    "AND (byte_count IS NULL OR byte_count>=0)", name='tl_leftover_state'))


def expanded(db):
    schema = inspect(db)
    return schema.has_table(publications.name) and any(
        c['name'] == 'abandoned_at' for c in schema.get_columns(publications.name))


def seal_proof(n='NEW', sqlite=False, admission=True):
    # No fabricated object receipts for an empty failed speed copy or a
    # release with no surviving verified objects. Keep all count checks.
    sql = prior.seal_proof(n, sqlite, admission)
    empty = (
        f"EXISTS(SELECT 1 FROM timelapse_publications p WHERE p.result_nonce={n}.version_nonce "
        f"AND p.result_lifetime={n}.lifetime_nonce AND p.kind='speed' AND p.state='abandoned') OR "
        f"EXISTS(SELECT 1 FROM timelapse_leftovers l WHERE l.version_nonce={n}.version_nonce "
        "AND l.state='released' AND l.actor_id IS NOT NULL) OR "
        "EXISTS(SELECT 1 FROM timelapse_publications p JOIN timelapse_leftovers l "
        "ON l.version_nonce=p.source_nonce AND l.relative_path=p.destination_path "
        f"WHERE p.source_lifetime={n}.lifetime_nonce AND p.kind='frame' AND p.state='abandoned' "
        "AND p.phase IN ('publish_pending','published') AND l.state='abandoned')"
    )
    return sql.replace(f'{n}.object_count>0 OR', f'{n}.object_count>0 OR {empty} OR')


def _conditions(sqlite=False):
    conditions = prior._conditions(sqlite)
    guard = conditions[membership.B]
    guard['UPDATE'] = guard['UPDATE'].replace(prior.seal_proof(sqlite=sqlite), seal_proof(sqlite=sqlite))
    # An admin release may shrink an untouched plan. Rebuilding and sealing
    # still require the original binding authority and every member proof.
    reopen = (
        "OLD.phase='sealed' AND NEW.phase='building' AND NEW.object_count<OLD.object_count "
        "AND NEW.operation_id=OLD.operation_id AND NEW.version_nonce=OLD.version_nonce "
        "AND NEW.lifetime_nonce=OLD.lifetime_nonce AND NEW.created_at=OLD.created_at "
        "AND " + membership.binding_proof() +
        " AND NOT EXISTS(SELECT 1 FROM timelapse_retirement_moves WHERE operation_id=OLD.operation_id AND phase<>'planned') "
        "AND NOT EXISTS(SELECT 1 FROM timelapse_retirement_objects WHERE operation_id=OLD.operation_id "
        "AND state NOT IN ('planned','originally_absent')) "
        "AND NOT EXISTS(SELECT 1 FROM timelapse_retirement_quarantine WHERE operation_id=OLD.operation_id) "
        "AND NOT EXISTS(SELECT 1 FROM timelapse_retirement_unlinks WHERE operation_id=OLD.operation_id) "
        "AND OLD.object_count-NEW.object_count=(SELECT count(*) FROM timelapse_retirement_objects o "
        "JOIN timelapse_leftovers l ON l.relative_path=o.relative_path AND l.version_nonce=OLD.operation_id "
        "WHERE o.operation_id=OLD.operation_id "
        "AND l.state='released' AND l.actor_id>0)"
    )
    guard['UPDATE'] = f"({guard['UPDATE']}) AND NOT ({reopen})"
    conditions[membership.M]['DELETE'] = (
        f"NOT EXISTS(SELECT 1 FROM {membership.B} b WHERE b.operation_id=OLD.operation_id AND b.phase='building')"
    )
    conditions[publications.name] = {
        'INSERT': "NEW.state='abandoned'",
        'UPDATE': "OLD.state='abandoned' OR (NEW.state='abandoned' AND OLD.state NOT IN ('active','blocked'))",
    }
    return conditions


validate_retained = prior._extend(prior.validate_retained, {'seal_proof': seal_proof})
sqlite_triggers = prior._extend(membership.sqlite_triggers, {'conditions': _conditions})
pg_functions = prior._extend(membership.pg_functions, {'conditions': _conditions})
pg_triggers = prior._extend(membership.pg_triggers, {'conditions': _conditions})
