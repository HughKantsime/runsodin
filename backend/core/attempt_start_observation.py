"""Observed-start callback transaction work; never commits or emits events."""
from dataclasses import dataclass
import logging
from sqlalchemy import text
from core.attempt_start_transaction import start_transaction
from core.attempt_start_plan import prepare_start,create_start,finalize_start
from core.dispatch_observation_executor import TransactionView
from core.interfaces.education_policy import education_sensitive_start, is_education_reserved_filename
from core.order_production import prepare_job_write


def _reserved_row(row):
    """A reserved name never enters the name or job-id match: its owner decides what it was."""
    return any(is_education_reserved_filename(value) or (isinstance(value,str) and 'odin-dispatch-' in value.lower())
               for value in (row['filename'],row['job_name']))


@dataclass(frozen=True)
class ObservedStart:
    id:int
    linked_job_id:int|None
    fresh:bool
    education_sensitive:bool
    reserved:bool
    candidate_ids:tuple=()
    production_orders:tuple=()


def _record_witnessed_start(view, printer_id, print_job_id, started_at):
    """Keep the marker atomic with the print, even on daemon DBAPI connections."""
    from core.job_timeline import PAUSE_LOG_PROCESS, utc
    view.execute(text('SAVEPOINT pause_start'))
    try:
        view.execute(text("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,print_job_id,process) "
                          "VALUES(:printer,'started',:at,:record,:process)"),
                     {'printer': printer_id, 'at': utc(started_at).replace(tzinfo=None),
                      'record': print_job_id, 'process': PAUSE_LOG_PROCESS})
    except Exception as exc:
        view.execute(text('ROLLBACK TO SAVEPOINT pause_start'))
        logging.getLogger('odin.job_faults').warning('Pause start observation failed (%s)', type(exc).__name__)
    finally:
        view.execute(text('RELEASE SAVEPOINT pause_start'))


def observe_start(executor,*,printer_id,filename,job_name,physical_values,source,witnessed=False,
                  protocol=None,prepare_operational=False,allow_physical_resume=False,observed_elapsed=None,observed_job_id=None,observed_at=None):
    """Prepare/create/capture/finalize in caller's existing outer transaction.

    Operational matching parents can be preheld before printer/attempt locks.
    They never supply a financially authorized scheduled_job_id to the factory.
    """
    from core import auth
    from modules.archives.services import capture_attempt_spools
    with start_transaction(executor) as scope:
        scope.fence_dispatch_membership(executor,education=True)
        view=TransactionView(executor)
        if protocol is None:
            protocol=view.execute(text('SELECT api_type FROM printers WHERE id=:id'),{'id':printer_id}).scalar_one()
        transport=job_name if protocol=='bambu' else filename
        education_sensitive=education_sensitive_start(filename,job_name)
        claim_held=view.execute(text('SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:id'),{'id':printer_id}).first() is not None
        reserved=claim_held or (isinstance(transport,str) and 'odin-dispatch-' in transport.lower())
        candidates=parents=()
        if prepare_operational and not reserved and not education_sensitive:
            candidates=tuple(row[0] for row in view.execute(text("SELECT id FROM jobs WHERE printer_id=:id AND status IN ('scheduled','pending') AND NOT EXISTS(SELECT 1 FROM education_submissions s WHERE s.job_id=jobs.id) ORDER BY id"),{'id':printer_id}).all())
            parents=tuple(prepare_job_write(executor,candidates))
        plan=prepare_start(executor,scope,printer_id=printer_id,observed_filename=transport,
            protocol=protocol,observation_fields={'filename':filename,'job_name':job_name,'dispatch_key':auth.SECRET_KEY.encode()},capture_required=True)
        reserved=reserved or plan.reserved
        if plan.branch in ('resume','legacy_resume'):
            identifier=finalize_start(executor,scope,plan)
            return ObservedStart(identifier,plan.job_id,False,education_sensitive,reserved,candidates,parents)
        if allow_physical_resume:
            from core.physical_print import continues_print, CLOSED_UNKNOWN
            from modules.printers.dispatch_admission import _lock
            rows=view.execute(text("SELECT id,scheduled_job_id,job_id,filename,job_name,started_at FROM print_jobs WHERE printer_id=:id AND status='running' ORDER BY id DESC"),{'id':printer_id}).mappings().all()
            plausible=[row for row in rows if not reserved and not education_sensitive and not _reserved_row(row)
                and continues_print(row,filename,observed_elapsed,observed_job_id,now=observed_at)
                and not view.execute(text('SELECT 1 FROM education_submissions WHERE job_id=:id'),{'id':row['scheduled_job_id']}).first()]
            resume_id=plausible[0]['id'] if len(plausible)==1 else None
            # An attempt under a held claim cannot be closed from an unrelated task: its receipt and
            # claim have no other way to finish. Without a claim, a row left running blocks dispatch
            # and pause alerts for good, because no API can close it, so a reserved name is no shelter.
            for row in (rows if not claim_held and not education_sensitive else ()):
                if row['id'] != resume_id and view.execute(text('SELECT 1 FROM education_submissions WHERE job_id=:id'),{'id':row['scheduled_job_id']}).first():
                    continue  # Education owns its rows' terminal state; never close them here.
                _lock(view,'print_jobs',row['id'],'status')
                if row['id'] != resume_id and any(is_education_reserved_filename(value) for value in (row['filename'],row['job_name'])):
                    # A quarantined observation ends through Education's own terminal path. Its end
                    # time is just as unknown, and a made-up one would be archived as a real duration.
                    from core.registry import registry
                    policy=registry.get_provider('EducationPolicyProvider')
                    if policy and policy.terminal_monitor_observation(view.executor,print_job_id=row['id'],printer_id=printer_id,terminal_status='cancelled',error_code=CLOSED_UNKNOWN).get('transitioned'):
                        view.execute(text('UPDATE print_jobs SET ended_at=NULL WHERE id=:id'),{'id':row['id']})
                elif row['id'] != resume_id:
                    # Physical bookkeeping only: no scheduled-job transition,
                    # accounting, archive or alert for an unknown historical end.
                    view.execute(text("UPDATE print_jobs SET status='cancelled',ended_at=NULL,error_code=:reason WHERE id=:id AND status='running'"),{'id':row['id'],'reason':CLOSED_UNKNOWN})
            if resume_id is not None:
                return ObservedStart(resume_id,None,False,False,False,candidates,parents)
        identifier=create_start(executor,scope,plan,physical_values)
        if not capture_attempt_spools(executor,identifier,printer_id,source=source,start_scope=scope,start_plan=plan):
            raise RuntimeError('Fresh observed-start snapshot refused')
        if plan.job_id is not None:
            # Bind the new print to its job's current attempt (filament ledger).
            from core.print_attempts import bind_print_attempt
            bind_print_attempt(lambda statement,params:view.execute(text(statement),params),identifier,plan.job_id)
        finalize_start(executor,scope,plan)
        linked_job_id = plan.job_id
        if linked_job_id is None and not education_sensitive:
            from core.controlled_reprint import bind_reprint
            linked_job_id = bind_reprint(view, identifier, printer_id, protocol,
                                        (job_name, filename), auth.SECRET_KEY.encode())
            reserved = reserved or linked_job_id is not None
        # Moonraker passes the raw timer through. Bad telemetry must not abort a start.
        if witnessed and (observed_elapsed is None or
                          (type(observed_elapsed) in (int, float) and 0 <= observed_elapsed <= 120)):
            _record_witnessed_start(view, printer_id, identifier, physical_values['started_at'])
        return ObservedStart(identifier,linked_job_id,True,education_sensitive,reserved,candidates,parents)


def start_writer(begin, logger, **observation):
    """Keep the exact result across an ambiguous commit, before any start effects run."""
    from core import attempt_start_transaction
    from core.datetime_wire import to_storage_utc
    from core.order_production import ProductionLinkageChanged

    printer_id = observation['printer_id']
    values = observation['physical_values']
    candidate = None

    def record(conn):
        nonlocal candidate
        if candidate and candidate.fresh:
            # Only this INSERT's identity can prove that the commit succeeded.
            # Elapsed time from the first reading cannot identify a late retry.
            row = TransactionView(conn).execute(text(
                'SELECT started_at,job_id,filename FROM print_jobs WHERE printer_id=:pid AND id=:id'
            ), {'pid': printer_id, 'id': candidate.id}).first()
            if (row and to_storage_utc(row[0]) == values['started_at']
                    and row[1] == values.get('job_id') and row[2] == observation['filename']):
                return candidate
        candidate = observe_start(conn, **observation)
        return candidate

    def write():
        for attempt in range(3):
            try:
                return attempt_start_transaction.retry_start_transaction(printer_id, logger, begin, record)
            except ProductionLinkageChanged:
                if attempt == 2:
                    raise

    return write
