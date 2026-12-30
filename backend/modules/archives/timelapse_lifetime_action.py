"""Internal sealed023 physical retirement. Routes remain separately contained."""
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from itertools import groupby
from .timelapse_removal import confirmation, pins, release_refused, restore_pins
from .timelapse_recovery_evidence import validate_evidence
from datetime import datetime,timezone
import time,os,copy,errno
import resource
import sys
from sqlalchemy import text,select
from sqlalchemy.orm import Session
from sqlalchemy.engine import Engine
from core.timelapse_manifest import root_relative_facts,_root,_parts,_facts,_stable,MAX_OBJECTS
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_quarantine import quarantine_directory
from core.timelapse_staging_fs import StageFilesystem,StagingFilesystemUnavailable
from core.timelapse_drain_fs import DrainFilesystem
from core.timelapse_action_fs import verify_action,apply_verified_action,descriptor_bound
from core.timelapse_retirement_schema import intent,objects
from core.timelapse_recovery_schema import parents,moves,quarantine
from core.timelapse_unlink_schema import unlinks
from core.timelapse_retirement_membership_schema import bindings,members,receipts as containers
from core.timelapse_retirement_membership_validation import static_binding_proof
from core.timelapse_publication_recovery import seal_proof,leftovers
from core.timelapse_publication_schema import lifetimes,versions,namespaces,publications,facts,retained,bindings as frame_bindings
from modules.archives.timelapse_retirement import _owned,_snapshot,_refuse,RetirementUnavailable
from modules.archives.timelapse_stage_transactions import directory_identity
from modules.archives.timelapse_action_authority import fence_authorization,fresh_action_principal
from modules.archives.timelapse_drain import RetiredMedia


BATCH_SIZE = 256
DESCRIPTOR_RESERVE = 128
APPLY_RESERVE_SECONDS = 10
BATCH_RESERVE_SECONDS = 3


def _indexed(plan, key):
    rows = {r['object_index']: r for r in plan[key]}
    if len(rows) != len(plan[key]):
        _refuse('phase_uncertain')
    return rows


def _rows(db,table,condition,*,lock=False):
    query=select(table).where(condition).order_by(*table.primary_key.columns).limit(MAX_OBJECTS+1)
    if lock:query=query.with_for_update(nowait=True)
    result=[dict(row) for row in db.execute(query).mappings()]
    if len(result)>MAX_OBJECTS:_refuse('manifest_limit')
    return result


def _load(db,tid,principal,nonce,root,*,lock=False,graph_scope=None,budget=None):
    media,owner=_owned(db,tid,principal)
    if media.status!='deleting' or media.retirement_operation_id!=nonce or media.ownership_operation_id!=nonce:_refuse('ownership_changed')
    b=_rows(db,bindings,bindings.c.operation_id==nonce,lock=lock)
    i=_rows(db,intent,intent.c.operation_id==nonce,lock=lock)
    if len(b)!=1 or len(i)!=1 or b[0]['phase']!='sealed' or i[0]['state'] not in ('pending','in_flight'):_refuse('phase_uncertain')
    # static_binding_proof binds the intent's stored device to its lifetime below.
    if not db.execute(text('SELECT 1 FROM '+bindings.name+' n WHERE operation_id=:op AND '+static_binding_proof('n')+' AND '+seal_proof('n',db.get_bind().dialect.name=='sqlite',admission=False)),{'op':nonce}).first():_refuse('phase_uncertain')  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments: bindings.name table constant and static_binding_proof()/seal_proof() constant builders over a literal alias; values are bound
    lifetime=b[0]['lifetime_nonce']
    tables={
      'objects':(objects,objects.c.operation_id==nonce),'members':(members,members.c.operation_id==nonce),
      'parents':(parents,parents.c.operation_id==nonce),'moves':(moves,moves.c.operation_id==nonce),
      'quarantine':(quarantine,quarantine.c.operation_id==nonce),'unlinks':(unlinks,unlinks.c.operation_id==nonce),
      'containers':(containers,containers.c.operation_id==nonce),
      'lifetimes':(lifetimes,lifetimes.c.lifetime_nonce==lifetime),
      'versions':(versions,versions.c.lifetime_nonce==lifetime),
      'frame_bindings':(frame_bindings,frame_bindings.c.lifetime_nonce==lifetime),
      'namespaces':(namespaces,namespaces.c.lifetime_nonce==lifetime),
      'retained':(retained,retained.c.lifetime_nonce==lifetime),
      'publications':(publications,(publications.c.source_lifetime==lifetime)|(publications.c.result_lifetime==lifetime))}
    result={'snapshot':_snapshot(media),'owner':owner,'binding':b[0],'intent':i[0]}
    for key,(table,condition) in sorted(tables.items(),key=lambda pair:pair[1][0].name):result[key]=_rows(db,table,condition,lock=lock)
    opids=[r['operation_id'] for r in result['publications']]
    result['facts']=_rows(db,facts,facts.c.operation_id.in_(opids),lock=lock)
    if len(result['objects'])!=b[0]['object_count']:_refuse('phase_uncertain')
    if len(result['lifetimes'])!=1:_refuse('phase_uncertain')
    life=result['lifetimes'][0]
    confirmed=confirmation(db,life,graph_scope,operation=nonce,mismatch='ownership_changed',exact_root=root)
    result['confirmation']=confirmed
    # Validate the journal against its original root, never the copy's inode.
    journal_root=replace(root,inode=life['root_inode']) if confirmed else root
    validate_evidence(db,nonce,result['objects'],journal_root,stored_device=i[0]['root_device'])
    if confirmed:
        if 'retry' in confirmed:
            if i[0]['reason_code']!='object_changed' or any(u['phase']!='unlink_pending' for u in result['unlinks']):
                _refuse('phase_uncertain')
        elif set(pins(confirmed))!={r['relative_path'] for r in result['objects'] if r['state']!='originally_absent'}:
            _refuse('phase_uncertain')
        from .timelapse_lifetime_prepare import _sealed_links
        _sealed_links(result)
        if not any(m['role']=='current_video' for m in result['members']):_refuse('phase_uncertain')
    from modules.archives.timelapse_speed_dependencies import physical_partition
    owned,outgoing=physical_partition(db,lifetime,result['publications'],scope=graph_scope,bulk=True)
    result['owned_publications']=owned;result['outgoing_speed']=outgoing
    referenced={m['publication_id'] for m in result['members'] if m['publication_id'] is not None}
    if not referenced.issubset(p['operation_id'] for p in owned):_refuse('shared_workspace')
    missing=[p for p in owned if p['operation_id'] not in referenced and not (p['phase']=='admitted' and p['state']=='blocked')]
    if missing:
        released=set(db.execute(select(leftovers.c.relative_path).where(leftovers.c.version_nonce==nonce,leftovers.c.state=='released')).scalars())
        if any(p['state']!='complete' or p['private_directory'] not in released for p in missing):_refuse('writer_active')
    _sharing(db,result,partition=(owned,outgoing),graph_scope=graph_scope,budget=budget)
    return result


def _foreign_collisions(db, identities, lifetime, operations, rows, scope):
    """Compare inodes within one stored root. A device renumber is still the same root."""
    inodes = {inode for _, inode in identities}
    candidates = [row for row in rows if row['inode'] in inodes]
    if not candidates:
        return []
    if scope is None:
        if any((r['device'], r['inode']) not in identities for r in candidates):
            _refuse('shared_workspace')
        return candidates
    owners = {op['operation_id']: op['result_lifetime'] for op in operations}
    if all((r['device'], r['inode']) in identities for r in candidates):
        from .timelapse_removal import confirmed_lifetimes
        relevant = {owners.get(r['operation_id']) for r in candidates} | {lifetime}
        if not confirmed_lifetimes(db, relevant).first():
            return candidates
    required = {owners[row['operation_id']] for row in candidates} | {lifetime}
    roots = {r['lifetime_nonce']: r for r in _rows(db, lifetimes, lifetimes.c.lifetime_nonce.in_(required))}
    if len(roots) != len(required):
        _refuse('shared_workspace')
    scope.check(db)
    current = roots[lifetime]
    live = scope.identity
    # Many lifetimes can share a root. Check each distinct set of stored facts once.
    confirmed = {}
    def copied(life):
        key = tuple(life['root_' + k] for k in ('device', 'inode', 'uid', 'gid', 'mode'))
        if key not in confirmed:
            confirmed[key] = confirmation(db, life, scope, mismatch='shared_workspace') is not None
        return confirmed[key]

    selected = None
    collisions = []
    for row in candidates:
        other = roots[owners[row['operation_id']]]
        if copied(current) or copied(other):
            if other['root_inode'] != current['root_inode']:
                continue
            if (row['device'] != other['root_device'] or
                    (other['root_device'] != current['root_device'] and current['root_inode'] != live.inode)):
                _refuse('shared_workspace')
            collisions.append(row)
            continue
        # Without confirmation, keep exact aliases and require a proven common
        # live root before interpreting any device number as a renumbering.
        if (row['device'], row['inode']) in identities:
            collisions.append(row)
            continue
        if any(life['root_' + k] != getattr(live, k) for life in (current, other)
               for k in ('inode', 'uid', 'gid', 'mode')):
            _refuse('shared_workspace')
        if selected is None:
            selected = {(root_relative_facts({'device': dev}, current['root_device'], live.device)['device'], inode)
                        for dev, inode in identities}
        projected = root_relative_facts(row, other['root_device'], live.device)
        if (projected['device'], row['inode']) in selected:
            collisions.append(row)
    return collisions


def _sharing(db,plan,*,partition=None,graph_scope=None,budget=None):
    """Conservative global-history bound: each relation overMAX_OBJECTS refuses.

    This can refuse a small retirement in a large installation. No truncated
    scan grants safety; a relevant-overlap query is a later optimization.
    """
    lifetime=plan['binding']['lifetime_nonce'];paths={r['relative_path'] for r in plan['objects']}
    opids={r['operation_id'] for r in plan['publications']}
    from modules.archives.timelapse_speed_dependencies import physical_partition
    owned,outgoing=partition if partition is not None else physical_partition(db,lifetime,plan['publications'])
    def overlaps(path):
        return path is not None and any(path==value or path.startswith(value+'/') or value.startswith(path+'/') for value in paths)
    # Related rows are not omitted from global sharing checks. Outgoing speed
    # has exactly one proven readonly source edge; all physical paths still
    # fence both lifetimes. Incoming source must be outside owned membership.
    for row in outgoing:
        if any(overlaps(row[key]) for key in ('private_directory','destination_path')):_refuse('shared_workspace')
    for row in owned:
        if row['kind']=='speed' and any(overlaps(row[key]) for key in ('source_filename',)):_refuse('shared_workspace')
    for table,condition in (
      (publications,~publications.c.operation_id.in_(opids)),
      (retained,retained.c.lifetime_nonce!=lifetime),
      (namespaces,namespaces.c.lifetime_nonce!=lifetime)):
        for row in _rows(db,table,condition):
            candidates=[row.get(k) for k in ('private_directory','destination_path','source_filename','filename','relative_path')]
            if any(path is not None and any(path==owned or path.startswith(owned+'/') or owned.startswith(path+'/') for owned in paths) for path in candidates):_refuse('shared_workspace')
    # Path checks cannot bless physical aliases under different names. Exclude
    # already retired/absent members so legitimate inode reuse after deletion
    # is not reinterpreted as ownership of a new lifetime's bytes.
    identities={(row.get('device'),row.get('inode')) for row in plan['objects']
                if row.get('state') not in ('retired','originally_absent') and row.get('inode') is not None}
    foreign=_rows(db,publications,(publications.c.result_lifetime!=lifetime)&(publications.c.state!='abandoned'))
    foreign_ids=[row['operation_id'] for row in foreign]
    if foreign_ids:
        foreign_facts=_rows(db,facts,facts.c.operation_id.in_(foreign_ids)&facts.c.role.in_(('output','private_creation','private_root')))
        collisions=_foreign_collisions(db, identities, lifetime, foreign, foreign_facts, graph_scope)
        if collisions:
            from modules.archives.timelapse_retired_fact_proof import retired_fact_exemptions
            proved=retired_fact_exemptions(db,collisions,foreign,scope=graph_scope,budget=budget)
            if any((row['operation_id'],row['role'],row['relative_path']) not in proved for row in collisions):_refuse('shared_workspace')
    selected_spaces={r['namespace_id'] for r in plan['namespaces']}
    if _rows(db,frame_bindings,(frame_bindings.c.lifetime_nonce!=lifetime)&frame_bindings.c.namespace_id.in_(selected_spaces)):_refuse('shared_workspace')
    duplicates=db.execute(text('SELECT filename FROM timelapses WHERE id<>:id LIMIT :limit'),{'id':plan['intent']['timelapse_id'],'limit':MAX_OBJECTS+1}).scalars().all()
    if len(duplicates)>MAX_OBJECTS:_refuse('manifest_limit')
    if any(path in paths for path in duplicates):_refuse('shared_workspace')


@contextmanager
def _transaction(engine,evidence,tid,nonce,identity,expected=None,*,guard,handoff=None,budget=None):
    if getattr(engine,'_odin_timelapse_transaction_cleanup_blocked',False):_refuse('phase_uncertain')
    if handoff is not None and (type(handoff) is not list or handoff):_refuse('phase_uncertain')
    db=None;owned_connection=None;lease=None;original_connection=None;original_proxy=None;original_driver=None
    committing=False;failure=None;uncertain=False
    try:
        # Retain this exact checkout before authority/graph work or yielding.
        from modules.archives.timelapse_action_authority import _admit_action_lease,_mint_action_lease,_expire_action_lease
        owned_connection=engine.connect();db=Session(bind=owned_connection)
        lease=_admit_action_lease(db,evidence,owned_connection)
        original_connection=db.connection()
        original_proxy=original_connection.connection
        original_driver=original_proxy.driver_connection
        from modules.archives.timelapse_snapshot_graph import fence_graph_scope
        scope=fence_graph_scope(db,guard,identity,retirement_proofs=True);_mint_action_lease(lease);principal=fresh_action_principal(db,evidence)
        actual=_load(db,tid,principal,nonce,identity,lock=True,graph_scope=scope,budget=budget)
        if expected is not None and actual!=expected:_refuse('phase_uncertain')
        yield db,principal,actual
        sealed=copy.deepcopy(actual) if handoff is not None else None
        _expire_action_lease(db,lease);committing=True
        db.commit()
        if handoff is not None:
            if budget is not None:
                budget.progress_committed = True
            if handoff:_refuse('phase_uncertain')
            handoff.append(_CommittedPlan(sealed,guard,tid,nonce,identity,_HANDOFF))
    except BaseException as error:
        failure=error;rollback_failed=False
        if db is not None and lease is not None:_expire_action_lease(db,lease)
        if original_driver is not None:
            try:original_driver.rollback()
            except BaseException:rollback_failed=True;uncertain=True
        # A failed COMMIT can deactivate SQLAlchemy's transaction while leaving
        # the physical driver in a transaction. Never return that checkout.
        if original_connection is not None and (committing or rollback_failed):
            discarded=False
            try:original_connection.invalidate();discarded=True
            except BaseException:uncertain=True
            if not discarded and original_proxy is not None:
                try:original_proxy.invalidate();discarded=True
                except BaseException:uncertain=True
            if not discarded and original_proxy is not None:
                try:
                    original_proxy.detach()
                    discarded=original_proxy.is_detached
                except BaseException:
                    uncertain=True
                    try:discarded=original_proxy.is_detached
                    except BaseException:pass
            if not discarded:
                # Public API replaces this engine's pool without reconnecting.
                # No claim about independently retained aliases to the old pool.
                old_pool=engine.pool
                try:engine.dispose(close=False)
                except BaseException:uncertain=True
                if engine.pool is old_pool:uncertain=True
                # Original checkout isolation was not confirmed. This engine
                # cannot admit another media mutation until independently replaced.
                engine._odin_timelapse_transaction_cleanup_blocked=True
                uncertain=True
        if uncertain:error.add_note('Timelapse transaction cleanup could not be confirmed')
        raise
    finally:
        if db is not None and lease is not None:_expire_action_lease(db,lease)
        try:
            if db is not None:db.close()
        except BaseException as close_error:
            if failure is None:
                failure=close_error
                raise
            failure.add_note('Timelapse Session cleanup could not be confirmed')
        finally:
            try:
                if owned_connection is not None:owned_connection.close()
            except BaseException:
                if failure is None:raise
                failure.add_note('Timelapse connection lease cleanup could not be confirmed')


_HANDOFF=object()

class _CommittedPlan:
    def __init__(self,plan,guard,tid,nonce,identity,proof):
        if proof is not _HANDOFF:_refuse('phase_uncertain')
        self.plan=plan;self.guard=guard;self.tid=tid;self.nonce=nonce;self.identity=identity

def _take_handoff(handoff,guard,tid,nonce,identity):
    if len(handoff)!=1:_refuse('phase_uncertain')
    item=handoff.pop()
    if type(item) is not _CommittedPlan or item.guard is not guard or item.tid!=tid or item.nonce!=nonce or item.identity!=identity:_refuse('phase_uncertain')
    plan=item.plan;item.plan=None
    if plan is None:_refuse('phase_uncertain')
    guard.assert_root_identity(identity)
    return plan

def _journal_delta(db,plan,key,values,*,index=None,insert=False,indexed=None):
    # Closed raw schemas have no server-generated columns or mutating triggers.
    tables={'moves':moves,'objects':objects,'unlinks':unlinks,'quarantine':quarantine}
    allowed={'moves':{'phase','verified_ctime_ns'},'objects':{'state'},'unlinks':{'phase'},'quarantine':{'device','inode','uid','gid','mode'}}
    if key not in tables or not values or not set(values)<=allowed[key]:_refuse('phase_uncertain')
    if key!='quarantine' and (type(index) is not int or index<0):_refuse('phase_uncertain')
    if key=='quarantine' and (index is not None or not insert or set(values)!=allowed[key] or any(type(v) is not int or v<0 for v in values.values()) or values['inode']<=0 or values['mode']!=16832):_refuse('phase_uncertain')
    op=plan['intent']['operation_id'];table=tables[key]
    if index is not None and indexed is None:indexed=_indexed(plan,key)
    prior=indexed.get(index) if index is not None else None
    if insert:
        if prior is not None or key not in ('unlinks','quarantine') or (key=='quarantine' and plan[key]):_refuse('phase_uncertain')
        if key=='unlinks' and values!={'phase':'unlink_pending'}:_refuse('phase_uncertain')
        row={'operation_id':op,**values}
        if index is not None:row['object_index']=index
        if set(row)!=set(table.c.keys()):_refuse('phase_uncertain')
        result=db.execute(table.insert().returning(*table.c),row)
        returned=result.mappings().fetchmany(2)
        if len(returned)!=1:_refuse('phase_uncertain')
        confirmed=dict(returned[0])
        if set(confirmed)!=set(row) or any(type(confirmed[k]) is not type(v) or confirmed[k]!=v for k,v in row.items()):_refuse('phase_uncertain')
        plan[key].append(row)
        if index is not None:indexed[index]=row
    else:
        if prior is None or prior['object_index']!=index or prior['operation_id']!=op or key not in ('moves','objects','unlinks'):_refuse('phase_uncertain')
        row=prior
        transitions={'moves':{'planned':'rename_pending','rename_pending':'staged'},'objects':{'planned':'staged','staged':'unlink_confirmed','unlink_confirmed':'fsync_confirmed','fsync_confirmed':'retired'},'unlinks':{'unlink_pending':'unlink_confirmed','unlink_confirmed':'fsync_confirmed','fsync_confirmed':'retired'}}
        field='state' if key=='objects' else 'phase'
        target=values.get(field)
        if transitions[key].get(row[field])!=target and not (key=='moves' and row[field]==target=='rename_pending'):_refuse('phase_uncertain')
        if key=='moves' and target=='staged':
            if set(values)!={'phase','verified_ctime_ns'} or type(values['verified_ctime_ns']) is not int or values['verified_ctime_ns']<0:_refuse('phase_uncertain')
        elif set(values)!={field}:_refuse('phase_uncertain')
        condition=table.c.operation_id==op
        for column in table.primary_key.columns:
            condition=condition & (column==row[column.name])
        # Compare the entire prior row, including nullable immutable facts.
        for column in table.c:
            condition=condition & (column.is_(None) if row[column.name] is None else column==row[column.name])
        result=db.execute(table.update().where(condition).values(**values))
        if result.rowcount!=1:_refuse('phase_uncertain')
        row.update(values)

def _admit_batch(db,plan,kind,budget):
    movement=_indexed(plan,'moves')
    if kind=='files':
        candidates=[r for r in plan['objects'] if r['kind']=='file' and r['state']=='planned' and movement[r['object_index']]['phase']=='planned']
    elif kind=='unlinks':
        existing=_indexed(plan,'unlinks')
        candidates=[r for r in plan['objects'] if r['state']!='originally_absent' and r['object_index'] not in existing]
        if any(r['state']!='staged' or movement[r['object_index']]['phase']!='staged' for r in candidates):_refuse('phase_uncertain')
    else:_refuse('phase_uncertain')
    if not 1<=len(candidates)<=MAX_OBJECTS:_refuse('phase_uncertain')
    for count,row in enumerate(candidates[:BATCH_SIZE],1):
        if kind=='files':_journal_delta(db,plan,'moves',{'phase':'rename_pending'},index=row['object_index'],indexed=movement)
        else:_journal_delta(db,plan,'unlinks',{'phase':'unlink_pending'},index=row['object_index'],insert=True,indexed=existing)
        _progress(db,plan)
        if _nearly_spent(budget):break
    if kind=='unlinks':plan['unlinks'].sort(key=lambda row:row['object_index'])
    return count


def _refresh(engine,evidence,tid,nonce,identity,*,guard,budget=None):
    with Session(engine) as db:
        from modules.archives.timelapse_snapshot_graph import fence_graph_scope
        scope=fence_graph_scope(db,guard,identity,retirement_proofs=True)
        return _load(db,tid,fresh_action_principal(db,evidence),nonce,identity,graph_scope=scope,budget=budget)


def _progress(db,plan,*,state=None):
    row=plan['intent']
    update=db.execute(intent.update().where(intent.c.operation_id==row['operation_id'],intent.c.revision==row['revision'],intent.c.state==row['state']).values(state=state or row['state'],revision=row['revision']+1,reason_code=None))
    if update.rowcount!=1:_refuse('phase_uncertain')
    row.update(state=state or row['state'],revision=row['revision']+1,reason_code=None)


def _absence(root_fd,identity,plan):
    """Root-local absent plans only; nested absence needs staged lineage below."""
    for row in plan['objects']:
        if row['state']!='originally_absent':continue
        if '/' in row['relative_path']:_refuse('phase_uncertain')
        try:os.stat(row['relative_path'],dir_fd=root_fd,follow_symlinks=False)
        except FileNotFoundError:pass
        else:_refuse('object_changed')
    if _stable(_facts('',os.fstat(root_fd)))!=_stable(identity):_refuse('ownership_changed')


class LifetimeDrainFilesystem(DrainFilesystem):
    def __init__(self,*args,membership,**kwargs):
        plan=args[4];by_index={m['object_index']:m for m in membership}
        absent=[r for r in plan if r['state']=='originally_absent' and '/' in r['relative_path']]
        nested={r['relative_path'] for r in absent}
        physical=[r for r in plan if r['relative_path'] not in nested]
        paths={r['relative_path']:r for r in physical}
        for row in absent:
            member=by_index.get(row['object_index']);parent_path=row['relative_path'].rpartition('/')[0]
            parent=paths.get(parent_path)
            if parent is None or parent['kind']!='directory' or parent['state']=='originally_absent':_refuse('phase_uncertain')
            pm=by_index.get(parent['object_index'])
            if member is None or member['role']!='private_output' or pm is None or pm['role']!='private_directory' or member['publication_id']!=pm['publication_id']:_refuse('phase_uncertain')
        amended=list(args);amended[4]=physical
        super().__init__(*amended,**kwargs)
        # Preflight's destination() already checks every such parent for
        # emptiness and exact ctime, or requires its durable unlink receipt.


def _complete(db,principal,plan):
    nonce=plan['binding']['operation_id'];stamp=datetime.now(timezone.utc)
    by_index=_indexed(plan,'objects')
    receipts=_indexed(plan,'unlinks')
    existing=_indexed(plan,'containers')
    for row in plan['objects']:
        if row['state']=='originally_absent':continue
        if row['state']!='retired' or receipts.get(row['object_index'],{}).get('phase')!='retired':_refuse('phase_uncertain')
    for member in plan['members']:
        row=by_index[member['object_index']]
        if member['role'] in ('frame_namespace','private_directory') and row['state']=='retired':
            if row['object_index'] not in existing:
                db.execute(containers.insert(),{'operation_id':nonce,'object_index':row['object_index'],'role':member['role'],'phase':'complete','completed_at':stamp})
        if member['role']=='frame_namespace' and row['state']=='retired':
            db.execute(namespaces.update().where(namespaces.c.namespace_id==member['namespace_id'],namespaces.c.phase=='bound').values(phase='retiring'))
        if member['role']=='retained_video':
            db.execute(retained.update().where(retained.c.version_nonce==member['retained_version_nonce'],retained.c.state=='retained').values(state='retired',retire_operation_id=nonce))
    # Released paths close the recording without claiming an unlink receipt.
    released_paths=select(leftovers.c.relative_path).where(leftovers.c.version_nonce==nonce,
        leftovers.c.state=='released',leftovers.c.actor_id.is_not(None))
    lifetime=plan['binding']['lifetime_nonce']
    db.execute(retained.update().where(retained.c.lifetime_nonce==lifetime,retained.c.state=='retained',
        retained.c.filename.in_(released_paths)).values(state='retired',retire_operation_id=nonce))
    db.execute(namespaces.update().where(namespaces.c.lifetime_nonce==lifetime,namespaces.c.phase=='bound',
        namespaces.c.relative_path.in_(released_paths)).values(phase='retiring'))
    abandoned_spaces=select(publications.c.frame_namespace_id).join(leftovers,
        (leftovers.c.version_nonce==publications.c.source_nonce)&
        (leftovers.c.relative_path==publications.c.destination_path)).where(
        publications.c.source_lifetime==lifetime,publications.c.kind=='frame',publications.c.state=='abandoned',
        publications.c.phase.in_(('publish_pending','published')),leftovers.c.state=='abandoned')
    db.execute(namespaces.update().where(namespaces.c.lifetime_nonce==lifetime,namespaces.c.phase=='bound',
        namespaces.c.namespace_id.in_(abandoned_spaces)).values(phase='retiring'))
    # A removal interrupted after rmdir has no physical directory member.
    from core.timelapse_frame_retirement import namespaces as spaces
    db.execute(spaces.update().where(spaces.c.lifetime_nonce==plan['binding']['lifetime_nonce'],
        spaces.c.phase=='retiring').values(phase='retired',retiring_reason=None))
    db.execute(leftovers.update().where(leftovers.c.timelapse_id==plan['intent']['timelapse_id'],
        leftovers.c.version_nonce.in_([v['version_nonce'] for v in plan['versions']])).values(timelapse_id=None))
    changed=db.execute(text("DELETE FROM timelapses WHERE id=:id AND status='deleting' AND ownership_operation_id=:op AND retirement_operation_id=:op"),{'id':plan['intent']['timelapse_id'],'op':nonce})
    if changed.rowcount!=1:_refuse('ownership_changed')
    db.execute(intent.update().where(intent.c.operation_id==nonce,intent.c.revision==plan['intent']['revision']).values(state='complete',completed_at=stamp,revision=plan['intent']['revision']+1,reason_code=None))
    from core.audit import log_audit
    from .timelapse_archive import copies, now
    checking=(copies.c.phase=='claimed') & copies.c.reason.is_not(None)
    db.execute(copies.update().where(copies.c.nonce==nonce,(copies.c.original=='removed') | checking,
        copies.c.timelapse_id==plan['intent']['timelapse_id']).values(
        phase='delete_pending',next_attempt_at=None,attempts=0,reason=None,updated_at=now()))
    log_audit(db,'retirement_complete','timelapse',plan['intent']['timelapse_id'],{'operation_id':nonce,'actor_id':principal['id']})
    from core.controlled_retention import RetentionPrincipal
    released=db.execute(select(leftovers.c.relative_path,leftovers.c.byte_count,leftovers.c.reason,leftovers.c.actor_id)
        .where(leftovers.c.version_nonce==nonce,leftovers.c.state=='released').order_by(leftovers.c.relative_path)).mappings().all()
    if released:
        log_audit(db,'timelapse_released','timelapse',plan['intent']['timelapse_id'],{
            'operation_id':nonce,'actor_id':released[0]['actor_id'],
            'leftovers':[{k:v for k,v in item.items() if k!='actor_id'} for item in released]})
    if type(principal) is RetentionPrincipal:
        log_audit(db,'controlled_part.timelapse_purged','timelapse',principal.identifier,{'operation_id':nonce})


def _staged_stat(qfd, row):
    from core.timelapse_rename import _component
    _component(row['quarantine_name'])
    return os.stat(row['quarantine_name'], dir_fd=qfd, follow_symlinks=False)


def _retry_members(plan, identity, root_fd, qfd):
    """Read only sealed paths. Normal staging still checks every digest and rename receipt."""
    from core.timelapse_manifest import _parent, _owned
    result = {}
    parents = {}
    for row in plan['objects']:
        if row['state'] == 'originally_absent':
            continue
        path = row['relative_path']
        try:
            info = _staged_stat(qfd, row)
        except FileNotFoundError:
            if row['state'] != 'planned':
                _refuse('removal_unverified')
            try:
                with _parent(root_fd, _parts(path), identity, parents) as (parent, name):
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                _refuse('removal_unverified')
        value = _facts(path, info)
        _owned(value, identity)
        if value.kind != row['kind'] or value.mode != row['mode']:
            _refuse('removal_unverified')
        result[path] = [value.inode, value.mtime_ns, value.ctime_ns]
    return result


@contextmanager
def _copy_refusal(engine, evidence, tid, nonce, identity, guard, qfd, initial):
    from core.timelapse_manifest import ManifestUnavailable
    try:
        yield
    except (StagingFilesystemUnavailable, ManifestUnavailable) as error:
        confirmed = initial['confirmation']
        if not confirmed or getattr(error, 'reason', None) != 'object_changed':
            raise
        if 'retry' not in confirmed:
            with _transaction(engine, evidence, tid, nonce, identity, guard=guard) as (db, _, actual):
                if actual['confirmation'] != confirmed:
                    _refuse('ownership_changed')
                # An unlink may have succeeded just before a crash. Keep the original
                # pins unless every admitted name is demonstrably still present.
                if not actual['unlinks'] or _all_staged_present(actual, qfd):
                    release_refused(db, actual)
        if isinstance(error, StagingFilesystemUnavailable):
            error.reason = 'removal_unverified'
            raise
        _refuse('removal_unverified')


def _all_staged_present(plan, qfd):
    if any(u['phase'] != 'unlink_pending' for u in plan['unlinks']):
        return False
    try:
        for row in plan['objects']:
            if row['state'] != 'originally_absent':
                _staged_stat(qfd, row)
    except OSError:
        return False
    return True


def _nearly_spent(budget):
    return time.monotonic() >= budget.deadline - BATCH_RESERVE_SECONDS


def _confirm(db, plan, index, rows, journal, state, stamp=None):
    if state == 'staged':
        _journal_delta(db, plan, 'moves', {'phase': state, 'verified_ctime_ns': stamp}, index=index, indexed=journal)
    else:
        _journal_delta(db, plan, 'unlinks', {'phase': state}, index=index, indexed=journal)
    _journal_delta(db, plan, 'objects', {'state': state}, index=index, indexed=rows)
    _progress(db, plan)


def _descriptor_budget():
    limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    if limit == resource.RLIM_INFINITY:
        limit = sys.maxsize
    for path in ('/proc/self/fd', '/dev/fd'):
        try:
            free = limit - len(os.listdir(path))
            break
        except OSError:
            continue
    else:
        free = min(limit, 256)
    return max(0, min(free // 2, free - DESCRIPTOR_RESERVE))


def _apply_batch(batch, plan, fs, indices, action, budget):
    # Hash outside the transaction. Retain the descriptors until each syscall
    # has rechecked its exact target under fresh database authority.
    start = time.monotonic()
    halfway = start + (budget.deadline - start) / 2
    collect_until = min(halfway, budget.deadline - APPLY_RESERVE_SECONDS)
    rows = _indexed(plan, 'objects')
    staging = action == 'rename'
    available = _descriptor_budget()
    tokens = []
    hard_deadline = fs.deadline
    with ExitStack() as stack:
        for index in indices:
            row = rows[index]
            if tokens and (time.monotonic() >= collect_until or
                           descriptor_bound(fs, row, action) > available or
                           (row['kind'] == 'file' and row['byte_count'] > fs.remaining)):
                break
            if tokens:
                # One slow object must not carry the verified ones past the
                # deadline. It is verified first, with more time, next batch.
                fs.deadline = min(hard_deadline, budget.deadline - APPLY_RESERVE_SECONDS)
            try:
                token = verify_action(fs, row, action=action, snapshot={'intent': plan['intent'], 'object': row})
            except StagingFilesystemUnavailable as error:
                if not tokens or error.reason != 'manifest_limit' or time.monotonic() < fs.deadline:
                    raise
                budget.remaining = fs.remaining
                break
            except OSError as error:
                if error.errno not in (errno.EMFILE, errno.ENFILE):
                    raise
                # verify_action closed its own partial stack. Release the
                # newest quarter and retry that suffix in the next batch.
                for _ in range((len(tokens) + 3) // 4):
                    tokens.pop().close()
                if not tokens:
                    _refuse('manifest_limit')
                break
            tokens.append(stack.enter_context(token))
            available -= token.descriptor_count
            budget.remaining = fs.remaining
        fs.deadline = hard_deadline
        with batch(verified=True) as (db, actual):
            # _transaction has compared the entire plan. Each token only
            # needs the initial revision and its own still-unchanged row.
            initial = dict(actual['intent'])
            current = _indexed(actual, 'objects')
            journal = _indexed(actual, 'moves' if staging else 'unlinks')
            for count, token in enumerate(tokens, 1):
                index = token.row['object_index']
                stamp = apply_verified_action(token, snapshot={'intent': initial, 'object': current[index]})
                _confirm(db, actual, index, current, journal, 'staged' if staging else 'unlink_confirmed', stamp)
                if _nearly_spent(budget):
                    break
        return count


def retire_sealed_lifetime(engine,root,tid,evidence,*,expected_nonce,budget=None):
    """Own fixture-capable service; explicit nonce and actual request evidence."""
    if not isinstance(engine,Engine) or type(tid) is not int or tid<=0 or type(expected_nonce) is not str:_refuse('unknown_authority')
    from modules.archives.timelapse_action_authority import ActionCredential
    if type(evidence) is not ActionCredential or evidence.purpose!='retire':_refuse('unknown_authority')
    from core.timelapse_request_budget import VerificationBudget
    budget=budget or VerificationBudget();budget.check()
    with acquire_media_guard(root,tid,wait_seconds=budget.media_wait_seconds,
                             wait_deadline=budget.deadline) as guard,_root(root) as (root_fd,identity):
        guard.assert_root_identity(identity)
        plan=_refresh(engine,evidence,tid,expected_nonce,identity,guard=guard,budget=budget)
        handoff=[]
        physical=[r for r in plan['objects'] if r['state']!='originally_absent']
        if not physical:
            _absence(root_fd,identity,plan)
            if plan['intent']['state']=='pending':
                with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,handoff=handoff,budget=budget) as (db,_,actual):
                    guard.assert_root_identity(identity);_absence(root_fd,identity,actual)
                    _progress(db,actual,state='in_flight')
                plan=_take_handoff(handoff,guard,tid,expected_nonce,identity)
            with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,budget=budget) as (db,principal,actual):
                guard.assert_root_identity(identity);_absence(root_fd,identity,actual)
                budget.check();_complete(db,principal,actual)
            return RetiredMedia(expected_nonce)
        original=plan['quarantine'][0] if plan['quarantine'] else None
        device=plan['intent']['root_device']
        devices=dict(stored_device=device,live_device=identity.device)
        expected=directory_identity('.retirement',original,**devices) if original else None
        with quarantine_directory(root,identity,expected,create=original is None) as (qfd,qidentity), \
             _copy_refusal(engine,evidence,tid,expected_nonce,identity,guard,qfd,plan):
            if plan['confirmation'] and 'retry' in plan['confirmation']:
                proposed=_retry_members(plan,identity,root_fd,qfd)
                with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,handoff=handoff,budget=budget) as (db,_,actual):
                    confirmed=actual['confirmation']
                    restore_pins(db,confirmed,expected_nonce,proposed)
                    del confirmed['retry']
                    confirmed['plan']=proposed
                plan['confirmation']=confirmed
                plan=_take_handoff(handoff,guard,tid,expected_nonce,identity)
            copy_pins=pins(plan['confirmation'])
            if original is None:
                with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,handoff=handoff,budget=budget) as (db,_,actual):
                    guard.assert_root_identity(identity)
                    binding={k:getattr(qidentity,k) for k in ('device','inode','uid','gid','mode')}
                    _journal_delta(db,actual,'quarantine',root_relative_facts(binding,device,identity.device,to_storage=True),insert=True)
                    _progress(db,actual,state='in_flight')
                plan=_take_handoff(handoff,guard,tid,expected_nonce,identity)
            elif plan['intent']['state']=='pending':
                with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,handoff=handoff,budget=budget) as (db,_,actual):_progress(db,actual,state='in_flight')
                plan=_take_handoff(handoff,guard,tid,expected_nonce,identity)
            parent_ids={r['relative_path']:directory_identity(r['relative_path'],r,**devices) for r in plan['parents']}
            if copy_pins is not None:
                parent_ids={path:replace(value,inode=copy_pins[path][0]) if path else identity
                            for path,value in parent_ids.items()}
            @contextmanager
            def batch(*, verified=False):
                nonlocal plan
                # Work already verified may use the reserve, never the hard deadline.
                if verified:budget.check()
                else:check_time()
                with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,
                                  handoff=handoff,budget=budget) as (db,_,actual):
                    budget.check()
                    yield db,actual
                plan=_take_handoff(handoff,guard,tid,expected_nonce,identity)
                check_time()

            def checker(staging):
                args=(root_fd,qfd,identity,qidentity,plan['objects'],parent_ids,_indexed(plan,'moves'))
                options=dict(stored_device=device,copy_pins=copy_pins)
                if staging:
                    fs=StageFilesystem(*args,guard,**options)
                else:
                    fs=LifetimeDrainFilesystem(*args,_indexed(plan,'unlinks'),guard,membership=plan['members'],**options)
                fs.deadline=min(fs.deadline,budget.deadline)
                fs.remaining=min(fs.remaining,budget.remaining)
                return fs

            def check_time():
                # Leave room for the fenced reload and commit. Never start
                # another batch with only the end of the allowance left.
                if _nearly_spent(budget):
                    budget.batch_time_spent = True
                    _refuse('manifest_limit')

            ordered=sorted(physical,key=lambda r:(r['kind']=='directory',-r['relative_path'].count('/'),r['object_index']))
            movement=_indexed(plan,'moves')
            pending=sum(r['kind']=='file' and movement[r['object_index']]['phase']=='planned' for r in ordered)
            while pending:
                with batch() as (db,actual):pending-=_admit_batch(db,actual,'files',budget)

            # Directory admission must itself commit after its children have
            # been staged. Never verify a parent in its children's batch.
            for _,group in groupby(ordered,key=lambda r:(r['kind'],r['relative_path'].count('/'))):
                indices=[r['object_index'] for r in group if movement[r['object_index']]['phase']!='staged']
                while indices:
                    check_time()
                    selected=indices[:BATCH_SIZE]
                    moves_by_id=_indexed(plan,'moves')
                    planned=[i for i in selected if moves_by_id[i]['phase']=='planned']
                    if planned:
                        with batch() as (db,actual):
                            journal=_indexed(actual,'moves')
                            for index in planned:
                                _journal_delta(db,actual,'moves',{'phase':'rename_pending'},index=index,indexed=journal)
                                _progress(db,actual)
                                if _nearly_spent(budget):break
                    fs=checker(True)
                    if any(fs.moves[i]['phase']!='rename_pending' for i in selected):_refuse('phase_uncertain')
                    for child in plan['objects']:
                        if child['state']=='originally_absent':fs.verify(child)
                    count=_apply_batch(batch,plan,fs,selected,'rename',budget)
                    del indices[:count]

            physical_ids={r['object_index'] for r in physical}
            if not physical_ids.issuperset(_indexed(plan,'unlinks')):_refuse('phase_uncertain')
            pending=len(physical)-len(plan['unlinks'])
            while pending:
                with batch() as (db,actual):pending-=_admit_batch(db,actual,'unlinks',budget)
            receipts=_indexed(plan,'unlinks')
            indices=[r['object_index'] for r in ordered if receipts[r['object_index']]['phase']!='retired']
            while indices:
                check_time()
                selected=indices[:BATCH_SIZE]
                fs=checker(False)
                fs.preflight()
                pending=[i for i in selected if fs.unlinks[i]['phase']=='unlink_pending']
                if pending:
                    count=_apply_batch(batch,plan,fs,pending,'unlink',budget)
                    if count<len(pending):selected=selected[:selected.index(pending[count])]
                for before,after in (('unlink_confirmed','fsync_confirmed'),('fsync_confirmed','retired')):
                    receipts=_indexed(plan,'unlinks')
                    syncing=[i for i in selected if receipts[i]['phase']==before]
                    if not syncing:continue
                    with batch() as (db,actual):
                        rows=_indexed(actual,'objects')
                        journal=_indexed(actual,'unlinks')
                        for index in syncing:fs.assert_absent(rows[index],target_only=True)
                        os.fsync(qfd)
                        for index in syncing:
                            fs.assert_absent(rows[index],target_only=True)
                            _confirm(db,actual,index,rows,journal,after)
                            if _nearly_spent(budget):break
                del indices[:len(selected)]

            check_time()
            fs=checker(False)
            with _transaction(engine,evidence,tid,expected_nonce,identity,plan,guard=guard,budget=budget) as (db,principal,actual):
                budget.check();fs.preflight()
                if actual['confirmation']:
                    from .timelapse_removal import bind_plan
                    bind_plan(db,actual['confirmation'],expected_nonce)
                # A resumed removal can bypass preparation's notice cleanup.
                if original is not None:
                    from core.timelapse_removal_facts import REMOVAL_NOTICES
                    db.execute(leftovers.delete().where(leftovers.c.version_nonce==expected_nonce,
                        leftovers.c.state=='attention',leftovers.c.reason.in_(REMOVAL_NOTICES)))
                _complete(db,principal,actual)
            return RetiredMedia(expected_nonce)


from core.timelapse_media_errors import NoCompletedReceiptYet

def sealed_lifetime_receipt(engine,evidence,*,operation_id,original_id=None):
    """Current-authorized immutable replay; never act on a reused live ID."""
    from core.timelapse_frame_retirement import completion_proof
    from core.timelapse_access import immutable_timelapse_policy,_PROJECTION
    from modules.archives.timelapse_action_authority import ActionCredential
    if type(evidence) is not ActionCredential or evidence.purpose!='retire':_refuse('unknown_authority')
    with Session(engine) as db:
        fence_authorization(db);principal=fresh_action_principal(db,evidence)
        selected=_rows(db,intent,intent.c.operation_id==operation_id,lock=True)
        if selected and original_id is not None and selected[0]['timelapse_id']!=original_id:_refuse('unknown_authority')
        if not selected or selected[0]['state']!='complete':raise NoCompletedReceiptYet()
        policy,parameters=immutable_timelapse_policy(principal,mutation=True)
        if not db.execute(text('SELECT a.operation_id FROM '+_PROJECTION+' WHERE a.operation_id=:op AND '+policy),dict(parameters,op=operation_id)).first():_refuse('unknown_authority')  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- trusted-plugin SQL from EducationPolicyProvider.archive_audience_sql() (constant per its interface contract) plus module-constant fragments; principal values are bound
        if not db.execute(text('SELECT 1 FROM timelapse_retirements n WHERE operation_id=:op AND '+completion_proof('n')),{'op':operation_id}).first():_refuse('phase_uncertain')  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: completion_proof() constant builder over a literal alias; values are bound
        db.rollback()
    return RetiredMedia(operation_id)
