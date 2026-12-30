"""Ready publication admission to a single owned readonly descriptor."""
import os,hashlib,errno,fcntl,time
from contextlib import ExitStack
from sqlalchemy import select,text
from sqlalchemy.orm import Session
from core.timelapse_manifest import ManifestUnavailable,root_relative_facts,_root,_parts,_parent,_facts
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_publication_schema import versions,lifetimes,publications,facts
from core.timelapse_access import assert_timelapse_access
from core.timelapse_request_budget import VerificationBudget
from core.timelapse_fd_response import AdmittedFDResponse
from modules.archives.models import Timelapse
from modules.archives.timelapse_retirement import _refuse
from modules.archives.timelapse_action_authority import fence_authorization,fresh_action_principal,lock_media_sources

def _snapshot(db,evidence,tid,*,lock=False):
    principal=fresh_action_principal(db,evidence)
    media=db.get(Timelapse,tid)
    if media is None:_refuse('unknown_authority')
    assert_timelapse_access(db,media,principal,mutation=evidence.purpose=='edit')
    return _publication_snapshot(db,media,lock=lock)

def _publication_snapshot(db,media,*,lock=False):
    tid=media.id
    if media.status!='ready' or media.retirement_operation_id is not None or not media.ownership_operation_id:_refuse('writer_active')
    nonce=media.ownership_operation_id
    anchor=db.execute(text("SELECT timelapse_id,printer_id,filename,scheduled_job_id FROM timelapse_ownership_anchors WHERE operation_id=:n"),{"n":nonce}).first()
    if anchor is None or tuple(anchor)!=(media.id,media.printer_id,media.filename,media.print_job_id):_refuse("ownership_changed")
    version=db.execute(select(versions).where(versions.c.version_nonce==nonce)).mappings().one_or_none()
    if version is None:_refuse('phase_uncertain')
    life=dict(db.execute(select(lifetimes).where(lifetimes.c.lifetime_nonce==version['lifetime_nonce'])).mappings().one())
    ops=db.execute(select(publications).where(publications.c.result_nonce==nonce,publications.c.kind!='frame').limit(2)).mappings().all()
    if len(ops)!=1:_refuse('phase_uncertain')
    op=dict(ops[0])
    if op['phase']!='complete' or op['state']!='complete' or op['result_tid']!=tid or op['destination_path']!=media.filename:_refuse('phase_uncertain')
    values=[dict(r) for r in db.execute(select(facts).where(facts.c.operation_id==op['operation_id']).order_by(*facts.primary_key.columns).limit(16385)).mappings()]
    if len(values)>16384:_refuse('manifest_limit')
    output=[r for r in values if r['role']=='output' and r['relative_path']==op['private_name']]
    if len(output)!=1:_refuse('phase_uncertain')
    if lock:lock_media_sources(db,((lifetimes,[life]),(versions,[dict(version)]),(publications,[op]),(facts,values)))
    return {'media':(media.id,media.printer_id,media.print_job_id,media.filename,nonce),'life':life,'version':dict(version),'op':op,'facts':values,'output':output[0]}

def _missing():
    # Nothing was served and nothing is audited; the fixed body names no path.
    from fastapi import HTTPException
    raise HTTPException(404,'Timelapse not found') from None

def _admitted_file(engine,root,tid,snapshot,expected_nonce):
    """Check authority on both sides of hashing. Transfer the fd only after releasing the guard."""
    budget=VerificationBudget();fd=None
    try:
        with ExitStack() as stack:
            with acquire_media_guard(root,tid,wait_seconds=2) as guard:
                root_fd,identity=stack.enter_context(_root(root))
                with Session(engine) as db:
                    fence_authorization(db);before=snapshot(db)
                    if expected_nonce is not None and before['media'][4]!=expected_nonce:
                        from fastapi import HTTPException
                        raise HTTPException(412,'Recording version changed')
                stored_device = before['life']['root_device']
                def live(row):
                    try:return root_relative_facts(row, stored_device, identity.device)
                    except ManifestUnavailable:_refuse('object_changed')
                root_facts = live({k: before['life']['root_' + k] for k in ('device','inode','uid','gid','mode')})
                # Reads are admitted by content: the digest below is taken from the served descriptor,
                # so stored inode, mtime and ctime are not required here. Every writer still requires them.
                if any(getattr(identity,k)!=root_facts[k] for k in ('device','uid','gid','mode')):_refuse('object_changed')
                guard.assert_root_identity(identity)
                path=before['media'][3];parts=_parts(path)
                known={}
                for row in before['facts']:
                    if row['role']=='output_parent':known[row['relative_path']]=live(row)
                for i in range(1,len(parts)):
                    if '/'.join(parts[:i]) not in known:_refuse('phase_uncertain')
                parents={}
                try:parent,name=stack.enter_context(_parent(root_fd,parts,identity,parents))
                except FileNotFoundError:_missing()
                for p,value in parents.items():
                    if any(getattr(value,k)!=known[p][k] for k in ('device','uid','gid','mode')):_refuse('object_changed')
                try:fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
                except FileNotFoundError:_missing()
                except OSError as error:
                    # A symlink at the stored name is never followed and never served.
                    if error.errno!=errno.ELOOP:raise
                    _refuse('object_changed')
                os.set_inheritable(fd,False)
                # In-place release would change even an already admitted descriptor.
                try:fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except OSError:_refuse('writer_active')
                output=live(before['output']);value=_facts(path,os.fstat(fd))
                keys=('device','uid','gid','mode','link_count','byte_count')
                if any(getattr(value,k)!=output[k] for k in keys):_refuse('object_changed')
            budget.consume(value.byte_count);digest=hashlib.sha256();position=0
            while position<value.byte_count:
                budget.check();chunk=os.pread(fd,min(1<<20,value.byte_count-position),position)
                if not chunk:_refuse('object_changed')
                digest.update(chunk);position+=len(chunk)
            if digest.hexdigest()!=output['digest_sha256']:_refuse('object_changed')
            remaining=budget.deadline-time.monotonic()
            if remaining<=0:budget.check()
            with acquire_media_guard(root,tid,wait_seconds=min(2,remaining)) as guard, Session(engine) as db:
                fence_authorization(db)
                if snapshot(db,lock=True)!=before:_refuse('ownership_changed')
                budget.check();guard.assert_root_identity(identity)
                if _facts(path,os.fstat(fd))!=value or _facts(path,os.stat(name,dir_fd=parent,follow_symlinks=False))!=value:_refuse('object_changed')
                # Rewalk the original chain while authorization fences are held.
                with _parent(root_fd,parts,identity,dict(parents)) as (check_parent,check_name):
                    if _facts(path,os.stat(check_name,dir_fd=check_parent,follow_symlinks=False))!=value:_refuse('object_changed')
                db.rollback()
        owned,fd=fd,None
        return owned,value.byte_count
    finally:
        if fd is not None:os.close(fd)

def _admitted_source(engine, root, tid, snapshot, expected_nonce, *, evidence=None):
    """Share local and archive admission. Only an authenticated request can initiate repair."""
    from .timelapse_archive import location, policy
    from .timelapse_archive_read import admit
    from core.timelapse_media_errors import RetirementUnavailable
    from fastapi import HTTPException
    with Session(engine) as db:
        fence_authorization(db)
        before = snapshot(db)
        nonce = before['media'][4]
        if expected_nonce is not None and nonce != expected_nonce:
            raise HTTPException(412, 'Recording version changed')
        row = location(db, before, include_check=True)
        marker = policy(db)[2] if row else None
    remote = None
    if not row or row['original'] == 'present':
        try:
            owned, size = _admitted_file(engine, root, tid, snapshot, nonce)
        except RetirementUnavailable as error:
            if not row or error.reason != 'object_changed':
                raise
        else:
            # Let the worker check the share later, even if it is offline now.
            row = None
    if row:
        try:
            owned, remote = admit(engine, root, snapshot, before, row, marker)
            size = remote.st_size
        except HTTPException as error:
            if not error.headers or error.headers.get('X-Archive-Error') != 'changed':
                raise
            if row['phase'] == 'claimed' and row['reason']:
                if evidence is None:
                    raise
                from .timelapse_original import transition
                try:
                    transition(engine, root, row, marker, None, None, action='check', evidence=evidence)
                except (OSError, ValueError, RuntimeError):
                    raise error from None
            elif row['original'] not in ('restoring', 'removing'):
                raise
            try:
                owned, size = _admitted_file(engine, root, tid, snapshot, nonce)
            except HTTPException as refused:
                if refused.status_code != 404:
                    raise
                raise error from None
            except (OSError, RetirementUnavailable):
                raise error from None
    return owned, size, remote, nonce


def admitted_poster_source(engine, root, tid, nonce):
    """Daemon only. Verify the exact ready publication without minting a request credential."""
    def snapshot(db, *, lock=False):
        media = db.get(Timelapse, tid)
        if media is None:
            _missing()
        return _publication_snapshot(db, media, lock=lock)
    return _admitted_source(engine, root, tid, snapshot, nonce)[0]


def admitted_response(engine,root,tid,evidence,*,range_header=None,head=False,filename=None,expected_nonce=None):
    if evidence.purpose!='read':_refuse('unknown_authority')
    def snapshot(db,*,lock=False):
        return _snapshot(db,evidence,tid,lock=lock)
    owned, size, remote, nonce = _admitted_source(engine, root, tid, snapshot, expected_nonce, evidence=evidence)
    from core.license_lock import enabled, authorize_user
    authorize = None
    if enabled():
        user_id = evidence.user_id
        def authorize():
            with Session(engine) as current:
                authorize_user(current, user_id)
    response=AdmittedFDResponse(owned,size=size,range_header=range_header,head=head,filename=filename,authorize=authorize,remote=remote)
    response.headers["ETag"] = f'"{nonce}"'
    return response
