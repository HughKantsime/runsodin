"""091 extensions to the source-pinned 019 and 023 contracts.

Keep the old table projection for the snapshot graph and pre-091 databases.
Only the migration, cleanup and storage report need the extra column.
"""
from types import FunctionType

from sqlalchemy import CheckConstraint, Column, MetaData, Text, inspect, text

from core import timelapse_publication_schema as original
from core import timelapse_retirement_membership_validation as membership


SETTING = 'timelapse_remove_frames'


def enabled(db, *, lock=False):
    from core.system_config_values import config_text
    # SQLite already holds the writer lock when marking a recording ready.
    locked = lock and db.get_bind().dialect.name == 'postgresql'
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- adds only a literal lock clause; the key is bound
    query = text('SELECT value FROM system_config WHERE key=:key' + (' FOR SHARE' if locked else ''))
    row = db.execute(query, {'key': SETTING}).first()
    if locked and row is None:
        # Before the first save there is no row to lock. Fence an insert and reread.
        db.execute(text('LOCK TABLE system_config IN SHARE MODE'))
        row = db.execute(query, {'key': SETTING}).first()
    return row is not None and config_text(row[0]) == 'true'


metadata = MetaData()
original.lifetimes.to_metadata(metadata)
namespaces = original.namespaces.to_metadata(metadata)
namespaces.append_column(Column('retiring_reason', Text))
prior = next(c for c in namespaces.constraints if c.name == 'tn_binding')
namespaces.constraints.remove(prior)
binding_check = CheckConstraint(str(prior.sqltext).replace(
    "'bound','retired'", "'bound','retiring','retired'"), name='tn_binding')
namespaces.append_constraint(binding_check)


def expanded(db):
    return any(c['name'] == 'retiring_reason' for c in inspect(db).get_columns(namespaces.name))


def bind(db, record):
    from core import timelapse_publication_validation as publication
    publication.number(record['next_number'], 1)
    target = publication.one(db, original.namespaces, 'namespace_id', record['namespace_id'])
    publication.namespace(db, target)
    if target['lifetime_nonce'] != record['lifetime_nonce'] or target['phase'] not in ('bound', 'retiring', 'retired'):
        publication.refuse()
    return target


def _extend(function, overrides):
    # As in education_archive_validation, reuse the pinned checks without
    # patching module globals or changing a released migration checksum.
    return FunctionType(function.__code__, {**function.__globals__, **overrides},
                        function.__name__, function.__defaults__)


def operation(db, row):
    from core.timelapse_publication_validation import operation as validate
    _extend(validate, {'bind': bind})(db, row)


def member_proof(n='NEW'):
    return membership.member_proof(n).replace("s.phase='bound'", "s.phase IN ('bound','retiring')")


seal_proof = _extend(membership.seal_proof, {'member_proof': member_proof})
completion_proof = _extend(membership.completion_proof, {'member_proof': member_proof})
_proofs = dict(seal_proof=seal_proof, completion_proof=completion_proof, member_proof=member_proof)
validate_retained = _extend(membership.validate_retained, _proofs)

def _conditions(sqlite=False):
    conditions = _extend(membership.conditions, _proofs)(sqlite)
    conditions[namespaces.name] = {'UPDATE': (
        "OLD.phase<>NEW.phase AND ("
        "(OLD.phase='bound' AND NEW.phase<>'retiring') OR "
        "(OLD.phase='retiring' AND NEW.phase<>'retired') OR OLD.phase='retired' OR "
        "(OLD.phase NOT IN ('bound','retiring') AND NEW.phase IN ('retiring','retired')))"
    )}
    return conditions


sqlite_triggers = _extend(membership.sqlite_triggers, {'conditions': _conditions})
pg_functions = _extend(membership.pg_functions, {'conditions': _conditions})
pg_triggers = _extend(membership.pg_triggers, {'conditions': _conditions})
