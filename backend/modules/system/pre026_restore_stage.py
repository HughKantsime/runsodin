"""Historical PostgreSQL archives: preserved029 stage, then the ordinary current upgrade.

An archive is *current* when its ledger records every post-027 migration; the
ordinary path then validates it exactly. Any archive that records none of them (025, 026 or
027-era) is validated and imported by the preserved029 sources in an isolated child,
into a fresh stage database this process owns. Live sources then upgrade the stage
to the current schema and the resulting dump takes the ordinary current restore path.
Archives from an intermediate post-027 build are refused.
"""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import fcntl
import logging
import sys
import weakref
import json,os,re,tempfile,uuid
from time import monotonic
from sqlalchemy import inspect,text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

PRESERVED029=object()
PRESERVED034=object()
PRESERVED035=object()
PRESERVED036=object()
PRESERVED037=object()
PRESERVED038=object()
PRESERVED039=object()
PRESERVED040=object()
PRESERVED043=object()
PRESERVED044=object()
PRESERVED045=object()
PRESERVED046=object()
PRESERVED053=object()
PRESERVED055=object()
PRESERVED056=object()
PRESERVED057=object()
PRESERVED060=object()
PRESERVED062=object()
PRESERVED065=object()
PRESERVED066=object()
PRESERVED086=object()
PRESERVED090=object()
POWER_GUARD_PRE096=object()
POWER_GUARD_PRE097=object()
POWER_GUARD_PRE098=object()
ARCHIVE_PRE099=object()
LIBRARY_PRE100=object()
POWER_ERAS = {POWER_GUARD_PRE096: 95, POWER_GUARD_PRE097: 96, POWER_GUARD_PRE098: 97, ARCHIVE_PRE099: 98, LIBRARY_PRE100: 99}
UNRESTORABLE_POSTGRES_ERAS=(39,40,43,44,45,46)
_CONTRACT_ERAS={PRESERVED039:39,PRESERVED040:40,PRESERVED043:43,
                PRESERVED044:44,PRESERVED045:45,PRESERVED046:46}
_RELEASE_LEDGERS=Path(__file__).resolve().parents[2]/'core/schema/released_post027_ledgers.json'
STAGE_SECONDS=3600
_LEDGER_COPY='COPY public.odin_schema_migrations (migration_id, checksum, dialect, applied_at) FROM stdin;'
_LEDGER_ROW=re.compile(r'([A-Za-z0-9_:./-]{1,255})\t([0-9a-f]{64})\t(sqlite|postgresql)\t[0-9: .+-]{10,40}')


def post027_migration_ids():
    from core.schema.bootstrap import POST027_MIGRATIONS
    return tuple(migration_id for migration_id,_module in POST027_MIGRATIONS)


def current_schema_version():
    ids=post027_migration_ids()
    return int(ids[-1].split(':')[1][:3]) if ids else 27


LEDGER_BYTE_CAP=4*1024*1024
LEDGER_SECONDS=300


def _pg_restore_lines(arguments,url,password_file,directory,*,limit):
    """Stream one pg_restore's stdout line by line; kill it past ``limit`` bytes or LEDGER_SECONDS."""
    import shutil,subprocess,threading
    from modules.system import postgres_backup_service as b
    executable=shutil.which('pg_restore')
    if not executable:raise b.RestoreEnvironmentError('Required PostgreSQL client is unavailable: pg_restore')
    environment=os.environ.copy();environment.pop('PGPASSFILE',None)
    environment['PGPASSWORD']=b._postgres_password(password_file)
    process=subprocess.Popen([executable,*arguments],env=environment,cwd=directory,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    expired=threading.Event()
    def expire():
        expired.set()
        try:process.kill()
        except OSError:pass
    timer=threading.Timer(LEDGER_SECONDS,expire);timer.daemon=True;timer.start()
    total=0;complete=False
    try:
        for raw in process.stdout:
            total+=len(raw)
            if total>limit:raise b.BackupValidationError('PostgreSQL archive migration ledger exceeds the supported size')
            try:yield raw.decode('utf-8','strict').rstrip('\n')
            except UnicodeDecodeError:raise b.BackupValidationError('PostgreSQL archive migration ledger is missing or malformed') from None
        complete=True
    finally:
        timer.cancel()
        if not complete and process.poll() is None:process.kill()
        process.stdout.close()
        try:returncode=process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill();returncode=process.wait()
    # A timeout is not a judgement of the archive: classify it as retryable.
    if expired.is_set():raise b.PostgreSQLClientFailed('PostgreSQL client operation timed out: pg_restore',retryable=True)
    if returncode:raise b.PostgreSQLClientFailed('PostgreSQL client operation failed: pg_restore',retryable=False)


def archive_ledger_ids(archive,url,password_file,directory):
    """Recorded migration ids from the archive's ledger data; strict streamed COPY parse, never executed."""
    from modules.system import postgres_backup_service as b
    malformed=b.BackupValidationError('PostgreSQL archive migration ledger is missing or malformed')
    ids=set();state='before'
    from contextlib import closing
    # closing(): an early refusal stops (kills) pg_restore at once, not when the generator is collected.
    with closing(_pg_restore_lines(['--data-only','--table=odin_schema_migrations','--file','-',str(archive)],url,password_file,directory,limit=LEDGER_BYTE_CAP)) as lines:
        for line in lines:
            if state=='before':
                if line.startswith('COPY '):
                    if line!=_LEDGER_COPY:raise malformed
                    state='rows'
            elif state=='rows':
                if line=='\\.':state='after';continue
                match=_LEDGER_ROW.fullmatch(line)
                if not match or match.group(1) in ids:raise malformed
                ids.add(match.group(1))
            elif line.startswith('COPY '):raise malformed
    if state!='after':raise malformed
    return frozenset(ids)


_locked_caches = weakref.WeakSet()
_MAX_CACHE_REBUILDS = 3
logger = logging.getLogger(__name__)


def _hold_parent_cache(cache):
    """Return False if the current cache directory cannot be locked and verified."""
    with ExitStack() as release:
        try:
            fd = os.open(cache.name, os.O_DIRECTORY | os.O_NOFOLLOW)
            release.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_SH)
            if not os.path.samestat(os.fstat(fd), os.stat(cache.name, follow_symlinks=False)):
                return False
        except OSError:
            return False
        weakref.finalize(cache, release.pop_all().close)
        _locked_caches.add(cache)
        return True


def _lock_parent_caches():
    for name, module in sys.modules.copy().items():
        try:
            if not re.fullmatch(r"core\.schema\.preserved[0-9]{3}\.integrity", name):
                continue
            for attempt in range(_MAX_CACHE_REBUILDS + 1):
                cache = getattr(module, "_MATERIALIZED", None)
                if cache is None or cache in _locked_caches or _hold_parent_cache(cache):
                    break
                if module._MATERIALIZED is cache:
                    module._MATERIALIZED = None
                    if attempt < _MAX_CACHE_REBUILDS:
                        sys.modules[name.rpartition(".")[0]].ledger_ids()
            else:
                logger.warning("Could not lock restore cache for %s after %d retries", name, _MAX_CACHE_REBUILDS)
        except Exception as exc:
            logger.warning("Could not protect restore cache for %s (%s)", name, type(exc).__name__)


def identify_contract(archive,url,password_file,directory):
    """None for a current archive, PRESERVED029 for a 025/026/027-era archive; else refuse."""
    from modules.system import postgres_backup_service as b
    if not archive.is_file() or not 100<=archive.stat().st_size<=b.MAX_BACKUP_BYTES:raise b.BackupValidationError('PostgreSQL backup size is outside the supported range')
    toc=b._run_pg_tool(['pg_restore','--list',str(archive)],url,password_file,directory)
    b._toc_inventory(toc)
    ids=archive_ledger_ids(archive,url,password_file,directory)
    # Repair pre-existing caches before a frozen ledger reader touches their files.
    _lock_parent_caches()
    try:
        return _contract_for_ledger(ids)
    finally:
        _lock_parent_caches()


def _contract_for_ledger(ids):
    from modules.system import postgres_backup_service as b
    from core.schema.preserved029 import ledger_ids
    post=set(post027_migration_ids())
    if post<=ids:return None # Current path validates tables, structure and schema exactly.
    from core.schema import preserved034, preserved035, preserved036, preserved037, preserved038, preserved039, preserved040, preserved043, preserved044, preserved045, preserved046, preserved053, preserved055, preserved056, preserved057, preserved060, preserved062, preserved065, preserved066, preserved086, preserved090
    # Compare exact released prefixes, including the 098 guard without archive receipts.
    if current_schema_version() >= 98:
        base = preserved086.ledger_ids()
        for contract, era in POWER_ERAS.items():
            if era < current_schema_version() and ids == base | {
                    key for key in post if int(key.split(':')[1][:3]) <= era}:
                return contract
    for package, contract in (
        (preserved034, PRESERVED034), (preserved035, PRESERVED035), (preserved036, PRESERVED036),
        (preserved037, PRESERVED037), (preserved038, PRESERVED038), (preserved039, PRESERVED039),
        (preserved040, PRESERVED040), (preserved043, PRESERVED043), (preserved044, PRESERVED044),
        (preserved045, PRESERVED045), (preserved046, PRESERVED046), (preserved053, PRESERVED053),
        (preserved055, PRESERVED055), (preserved056, PRESERVED056), (preserved057, PRESERVED057),
        (preserved060, PRESERVED060), (preserved062, PRESERVED062), (preserved065, PRESERVED065),
        (preserved066, PRESERVED066), (preserved086, PRESERVED086), (preserved090, PRESERVED090),
    ):
        if ids == package.ledger_ids():
            return contract
    if ids&post:
        raise b.BackupValidationError('PostgreSQL archive is from an intermediate post-027 build; restore it on that build or a matching release')
    if not ids<=ledger_ids():raise b.BackupValidationError('Unsupported PostgreSQL archive schema version or partial table inventory')
    return PRESERVED029


def archive_metadata(archive):
    from modules.system import postgres_backup_service as b
    return {'size_bytes':archive.stat().st_size,'sha256':b._sha256(archive)}


def historical_release_range(era):
    """First and last numeric release whose ordered post-027 ledger ends at this era."""
    from modules.system import postgres_backup_service as b
    releases=json.loads(_RELEASE_LEDGERS.read_text())['releases']
    versions=sorted((version for version,ids in releases.items()
                     if ids and int(ids[-1].split(':')[1][:3])==era),
                    key=lambda version:tuple(map(int,version.split('.'))))
    if not versions:
        raise b.RestoreEnvironmentError('This ODIN installation is missing backup compatibility information. Reinstall this ODIN version and try again.')
    return versions[0]+' to '+versions[-1]


def _restore029_into_stage(*args, **kwargs):
    """Keep the frozen supervisor, changing only its isolated child entry point."""
    from types import FunctionType
    from core.schema import preserved029

    # _BASE is used only for runner.py. Rebind the call chain in a private
    # namespace so concurrent restores and the package integrity root are untouched.
    namespace = dict(vars(preserved029), _BASE=Path(__file__).resolve().parent / 'historical029')
    for function in (preserved029._bounded_child, preserved029._supervised, preserved029.restore_into_stage):
        namespace[function.__name__] = FunctionType(function.__code__, namespace, function.__name__)
    return namespace['restore_into_stage'](*args, **kwargs)


@contextmanager
def prepared_archive(archive,target_url,maintenance_url,password_file,maintenance_password_file,directory,*,_era=None):
    """Yield a current-format archive: the original, or a live-upgraded preserved029 stage dump."""
    from modules.system import postgres_backup_service as b
    from modules.system.postgres_canonical_executables import validate_executables
    from core.database_config import create_database_engine
    from core.schema import bootstrap_database
    from core.schema import preserved029, preserved034, preserved035, preserved036, preserved037, preserved038, preserved039, preserved040, preserved043, preserved044, preserved045, preserved046, preserved053, preserved055, preserved056, preserved057, preserved060, preserved062, preserved065, preserved066, preserved086, preserved090
    contract=identify_contract(archive,target_url,password_file,directory)
    if contract is None or contract in POWER_ERAS:
        yield archive
        return
    era=_CONTRACT_ERAS.get(contract)
    if era in UNRESTORABLE_POSTGRES_ERAS:
        raise b.UnsupportedHistoricalArchive(
            'This backup was made by ODIN '+historical_release_range(era)+' on PostgreSQL. '
            'This ODIN version cannot read it. Restore it on the ODIN version that made it, '
            'upgrade that install to this version, then take a new backup. '
            'Or keep running your current install and take a new backup. Nothing was changed. '
            'See "PostgreSQL backups from 2.0.16 to 2.0.44" in the backup guide.')
    preserved = preserved090 if contract is PRESERVED090 else preserved086 if contract is PRESERVED086 else preserved066 if contract is PRESERVED066 else preserved065 if contract is PRESERVED065 else preserved062 if contract is PRESERVED062 else preserved060 if contract is PRESERVED060 else preserved057 if contract is PRESERVED057 else preserved056 if contract is PRESERVED056 else preserved055 if contract is PRESERVED055 else preserved053 if contract is PRESERVED053 else preserved046 if contract is PRESERVED046 else preserved045 if contract is PRESERVED045 else preserved044 if contract is PRESERVED044 else preserved043 if contract is PRESERVED043 else preserved040 if contract is PRESERVED040 else preserved039 if contract is PRESERVED039 else preserved038 if contract is PRESERVED038 else preserved037 if contract is PRESERVED037 else preserved036 if contract is PRESERVED036 else preserved035 if contract is PRESERVED035 else preserved034 if contract is PRESERVED034 else preserved029
    maintenance_password_file=b._require_distinct_maintenance_secret(password_file,maintenance_password_file)
    original_sha=b._sha256(archive);original_size=archive.stat().st_size
    name='odin_validate_'+uuid.uuid4().hex[:20]
    target_name = make_url(target_url).database if preserved is preserved029 else None
    if name == target_name:
        raise b.RestoreEnvironmentError('ODIN could not start checking this old backup. Try again.')
    _,cli=b._maintenance_urls(maintenance_url,target_url,name)
    from modules.system import restore_artifacts as artifacts
    artifacts.sweep_stale(directory,maintenance_url,maintenance_password_file)
    maintenance=create_database_engine(maintenance_url,role='restore',password_file=maintenance_password_file).execution_options(isolation_level='AUTOCOMMIT')
    child_databases = set()

    def defer_child_drop(names):
        # The supervisor has excluded pre-existing and unrelated names. Persist that
        # ownership so a failed drop can be retried even for an intent-only entry.
        names = set(names) - {target_name, name}
        child_databases.update(names)
        for child_name in names:
            artifacts.record(directory, child_name, parent=name)
        return []  # Keep the child's entries until the databases are actually dropped.

    engine=None;created=False;temporary=[]
    failed=False
    try:
        artifacts.record(directory,name)
        with maintenance.connect() as c:c.exec_driver_sql('CREATE DATABASE "'+name+'"');created=True
        url=make_url(maintenance_url).set(database=name).render_as_string(hide_password=True)
        engine=create_database_engine(url,role='restore',password_file=maintenance_password_file)
        try:
            stage_connection = engine.connect()
        except DBAPIError:
            raise b.PostgreSQLClientFailed(
                'The PostgreSQL maintenance role could not connect to the new validation database. '
                'Check its connection access to odin_validate_* databases.', retryable=True) from None
        with stage_connection as c:identity=tuple(c.execute(text('SELECT oid,datdba FROM pg_database WHERE datname=current_database()')).one())
        try:
            restore = _restore029_into_stage if preserved is preserved029 else preserved.restore_into_stage
            era=restore(engine,name,archive=archive,archive_sha256=original_sha,target_url=target_url,
                password_file=password_file,maintenance_url=url,maintenance_password_file=maintenance_password_file,
                directory=directory,journal=artifacts.journal_dir(directory),
                drop=defer_child_drop,
                existing=lambda:artifacts.existing_databases(maintenance_url,maintenance_password_file),
                deadline=monotonic()+STAGE_SECONDS)
        except (preserved029.Preserved029Refused, preserved034.Preserved034Refused, preserved035.Preserved035Refused, preserved036.Preserved036Refused, preserved037.Preserved037Refused, preserved038.Preserved038Refused, preserved039.Preserved039Refused, preserved040.Preserved040Refused, preserved043.Preserved043Refused, preserved044.Preserved044Refused, preserved045.Preserved045Refused, preserved046.Preserved046Refused, preserved053.Preserved053Refused, preserved055.Preserved055Refused, preserved056.Preserved056Refused, preserved057.Preserved057Refused, preserved060.Preserved060Refused, preserved062.Preserved062Refused, preserved065.Preserved065Refused, preserved066.Preserved066Refused, preserved086.Preserved086Refused, preserved090.Preserved090Refused) as refusal:
            # The child's exit code says whether the preserved sources judged the archive.
            if isinstance(refusal, preserved029.Preserved029Refused) and refusal.kind == 'HistoricalCleanupFailed':
                kind = refusal.detail if re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', refusal.detail or '') else 'DBAPIError'
                logger.warning('Old backup validation database cleanup failed (%s)', kind)
                raise b.PostgreSQLClientFailed(
                    'ODIN could not finish checking this old backup. Your data was not changed. Try again.',
                    retryable=True) from None
            detail=(refusal.detail or '')[:300]
            if refusal.category=='archive':raise b.ArchiveRefused(detail or 'Historical PostgreSQL archive refused ('+refusal.kind+')') from None
            if refusal.category=='retry':raise b.PostgreSQLClientFailed('Historical PostgreSQL archive stage hit a retryable failure'+(': '+detail if detail else ''),retryable=True) from None
            raise b.RestoreEnvironmentError('Historical PostgreSQL archive stage could not run ('+refusal.kind+(': '+detail if detail else '')+')') from None
        except (preserved029.Preserved029Error, preserved034.Preserved034Error, preserved035.Preserved035Error, preserved036.Preserved036Error, preserved037.Preserved037Error, preserved038.Preserved038Error, preserved039.Preserved039Error, preserved040.Preserved040Error, preserved043.Preserved043Error, preserved044.Preserved044Error, preserved045.Preserved045Error, preserved046.Preserved046Error, preserved053.Preserved053Error, preserved055.Preserved055Error, preserved056.Preserved056Error, preserved057.Preserved057Error, preserved060.Preserved060Error, preserved062.Preserved062Error, preserved065.Preserved065Error, preserved066.Preserved066Error, preserved086.Preserved086Error, preserved090.Preserved090Error) as error:
            # Parent-side refusals are source-authored text (never driver output).
            if str(error).startswith(('Preserved029 stage ledger differs','Preserved034 stage ledger differs','Preserved035 stage ledger differs','Preserved036 stage ledger differs','Preserved037 stage ledger differs','Preserved038 stage ledger differs','Preserved039 stage ledger differs','Preserved040 stage ledger differs','Preserved043 stage ledger differs','Preserved044 stage ledger differs','Preserved045 stage ledger differs','Preserved046 stage ledger differs','Preserved053 stage ledger differs','Preserved055 stage ledger differs','Preserved056 stage ledger differs','Preserved057 stage ledger differs','Preserved060 stage ledger differs','Preserved062 stage ledger differs','Preserved065 stage ledger differs','Preserved066 stage ledger differs','Preserved086 stage ledger differs','Preserved090 stage ledger differs')):raise b.ArchiveRefused(str(error)) from None
            raise b.RestoreEnvironmentError('Historical PostgreSQL archive stage did not validate: '+str(error)[:200]) from None
        with engine.connect() as c:
            if tuple(c.execute(text('SELECT oid,datdba FROM pg_database WHERE datname=current_database()')).one())!=identity:raise b.BackupValidationError('Historical stage identity differs')
        bootstrap_database(engine) # Live sources: 027-era stage -> current schema.
        with engine.connect() as c:
            validate_executables(c)
            if set(inspect(c).get_table_names(schema='public'))!=set(b.canonical_tables()):raise b.BackupValidationError('Upgraded historical stage tables differ')
            ids={row[0] for row in c.execute(text('SELECT migration_id FROM odin_schema_migrations'))}
            if not set(post027_migration_ids())<=ids:raise b.BackupValidationError('Upgraded historical stage ledger differs')
        if _era is not None:_era.append(era)
        descriptor,path=tempfile.mkstemp(prefix='.odin-upgraded029-',suffix='.dump',dir=directory);os.close(descriptor);candidate=Path(path);temporary.append(candidate)
        b._run_pg_tool(['pg_dump','--format=custom','--schema','public','--no-owner','--no-privileges','--no-comments','--file',str(candidate),'--dbname',cli],maintenance_url,maintenance_password_file,directory)
        if b._sha256(archive)!=original_sha or archive.stat().st_size!=original_size:raise b.BackupValidationError('Original historical archive changed during preparation')
        yield candidate
    except BaseException:
        failed=True
        raise
    finally:
        if engine is not None:engine.dispose()
        try:
            if created:  # Only a database this code created.
                with maintenance.connect() as c:artifacts.drop_database(c,name)
            artifacts.forget(directory,name)
            # The child issues CREATE DATABASE from the owned stage. Once its stage
            # is dropped, no server session can still be finishing one of those CREATEs.
            if child_databases:
                artifacts.drop_and_forget(directory,maintenance_url,maintenance_password_file,child_databases)
        except Exception as cleanup_error:
            if not failed:
                raise
            b.logger.warning("Historical validation cleanup deferred to the stale sweep (%s) stage=%s children=%s",
                             type(cleanup_error).__name__, name, sorted(child_databases))
        finally:
            maintenance.dispose()
            for path in temporary:path.unlink(missing_ok=True)
