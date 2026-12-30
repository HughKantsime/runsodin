"""Prepare-only exact lifetime membership. Never stage, unlink or activate API."""
from dataclasses import asdict
from datetime import datetime,timezone
import os
from core.audit_writer import matches_system_receipt
from sqlalchemy import select,text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from core.timelapse_removal_facts import removal_facts
from .timelapse_history import evidence_limit, frame_names, matching_filenames, overlaps_any
from .timelapse_removal import confirmation, saved_root, bind_plan, pins, release_refused, restore_pins
from core.timelapse_media_lock import MediaGuardBusy, MediaGuardUnavailable, acquire_media_guard
from core.timelapse_media_errors import RecordingConflict
from core.timelapse_manifest import ManifestUnavailable
from .timelapse_recovery import record, leftover, attention_changed
from core.timelapse_manifest import root_relative_facts,_root,_parent,_parts,_facts,_owned as owned_object,_names,MediaManifest,ObjectIdentity,MAX_OBJECTS,MAX_DEPTH
from core.timelapse_publication_schema import lifetimes,versions,namespaces,bindings as frame_bindings,publications,facts as publication_facts,retained
from core.timelapse_retirement_membership_schema import bindings,members
from core.timelapse_publication_recovery import validate_retained,leftovers
from core.timelapse_retirement_schema import intent,objects,facts as object_facts
from core.timelapse_recovery_schema import parents,moves
from modules.archives.timelapse_retirement import _floor,_actor,_owned,_snapshot,_write_boundary,_quarantine,_refuse,PreparedRetirement,RetirementUnavailable
from modules.archives.timelapse_recovery_evidence import begin_capture_deadline,check_deadline,capture_evidence
from modules.archives.timelapse_action_authority import fence_authorization,fresh_action_principal,lock_media_sources
STABLE=('device','inode','uid','gid','mode')
FILE=STABLE+('link_count','byte_count','mtime_ns')

def _bounded(db,table,condition=None):
 q=select(table)
 if condition is not None:q=q.where(condition)
 limit=evidence_limit(table)
 rows=[dict(r) for r in db.execute(q.limit(limit+1)).mappings()]
 if len(rows)>limit:_refuse('manifest_limit')
 return sorted(rows,key=lambda r:tuple(str(r[k]) for k in table.primary_key.columns.keys()))
def _archive_digest(receipt, fact, deadline):
 if not receipt:return fact['digest_sha256']
 if receipt['digest']!=fact['digest_sha256'] or receipt['byte_count']!=fact['byte_count']:_refuse('object_changed')
 # capture_evidence hashes every byte. Keep the real digest of the zero-filled file
 # in the movement journal so staging and unlink verify exactly those bytes again.
 import hashlib
 from core.timelapse_digest import MAX_BYTES
 remaining=fact['byte_count']
 if not 0<=remaining<=MAX_BYTES:_refuse('manifest_limit')
 digest=hashlib.sha256();block=bytes(1<<20)
 while remaining:
  check_deadline(deadline)
  length=min(remaining,len(block));digest.update(block[:length]);remaining-=length
 return digest.hexdigest()


def _inventory(db,media,owner,*,root_fd,graph_scope=None):
 nonce=media.ownership_operation_id
 from .timelapse_archive import copies
 receipt=db.execute(select(copies.c.timelapse_id,copies.c.original,copies.c.digest,copies.c.byte_count).where(
     copies.c.nonce==nonce,copies.c.original!='present')).mappings().first()
 if receipt:
  if receipt['original']!='removed':_refuse('writer_active')
  if receipt['timelapse_id']!=media.id:_refuse('object_changed')
 version=db.execute(select(versions).where(versions.c.version_nonce==nonce)).mappings().first()
 life=dict(db.execute(select(lifetimes).where(lifetimes.c.lifetime_nonce==version['lifetime_nonce'])).mappings().one()) if version else None
 lifetime=life['lifetime_nonce'] if life else nonce
 ops=_bounded(db,publications,(publications.c.source_lifetime==lifetime)|(publications.c.result_lifetime==lifetime))
 opids=[r['operation_id'] for r in ops]
 abandoned=set(db.scalars(select(publications.c.destination_path).join(leftovers,
     (leftovers.c.version_nonce==publications.c.source_nonce)&
     (leftovers.c.relative_path==publications.c.destination_path)).where(
     publications.c.source_lifetime==lifetime,publications.c.kind=='frame',publications.c.state=='abandoned',
     publications.c.phase.in_(('publish_pending','published')),leftovers.c.state=='abandoned')))
 selected_facts=_bounded(db,publication_facts,publication_facts.c.operation_id.in_(opids))
 if any(f['kind']=='file' and not f.get('digest_sha256') for f in selected_facts) and confirmation(db,life,graph_scope):
  _refuse('removal_unverified')
 from modules.archives.timelapse_speed_dependencies import physical_partition
 owned_ops,outgoing_speed=physical_partition(db,lifetime,ops,scope=graph_scope,bulk=True)
 # Project possible membership paths before the foreign filename reads.
 paths={media.filename}
 for op in owned_ops:
  paths.update((op['private_directory'],op['destination_path']))
 extra=select(namespaces.c.relative_path).where(namespaces.c.lifetime_nonce==lifetime).union_all(
     select(retained.c.filename).where(retained.c.lifetime_nonce==lifetime))
 names=db.scalars(extra.limit(2*MAX_OBJECTS+1)).all()
 if len(names)>2*MAX_OBJECTS:_refuse('manifest_limit')
 paths.update(names)
 overlaps=overlaps_any(paths)
 other_live=matching_filenames(db,text('SELECT id,filename,ownership_operation_id FROM timelapses WHERE id<>:id ORDER BY id')
                               .bindparams(id=media.id),overlaps)
 zero=media.status=='failed' and type(media.frame_count) is int and media.frame_count==0 and not ops
 if life is None and not zero:_refuse('phase_uncertain')
 if life and (life['original_timelapse_id'],life['original_printer_id'])!=(owner['timelapse_id'],owner['printer_id']):_refuse('ownership_changed')
 # A failed zero result must have the encoder's exact original audited terminal authority.
 if zero:
  if media.completed_at is None or media.duration_seconds is not None or media.file_size_mb is not None:_refuse('phase_uncertain')
  expected={'reason':'insufficient_frames','ownership_nonce':nonce,'frame_count':0}
  audited=db.execute(text("SELECT details FROM audit_logs WHERE action='timelapse_encode_failed' AND entity_type='timelapse' AND entity_id=:id LIMIT :limit"),{'id':media.id,'limit':MAX_OBJECTS+1}).scalars().all()
  if len(audited)>MAX_OBJECTS:_refuse('manifest_limit')
  if sum(matches_system_receipt(x, expected) for x in audited)!=1:_refuse('phase_uncertain')
 inv=dict(archive=receipt,lifetime_versions=_bounded(db,versions,versions.c.lifetime_nonce==lifetime),snapshot=_snapshot(media),owner=owner,version=dict(version) if version else None,life=life,lifetime=lifetime,zero=zero,ops=ops,owned_ops=owned_ops,outgoing_speed=outgoing_speed,facts=selected_facts,
  abandoned_frames=abandoned,spaces=_bounded(db,namespaces,namespaces.c.lifetime_nonce==lifetime),binding=_bounded(db,frame_bindings,frame_bindings.c.lifetime_nonce==lifetime),retained=_bounded(db,retained,retained.c.lifetime_nonce==lifetime),other_live=other_live)
 if zero:
  names=frame_names(root_fd,MAX_OBJECTS,lambda:_refuse('phase_uncertain'))
  inv['frame_names']=names
  inv['orphans']=set(db.scalars(select(leftovers.c.relative_path).where(leftovers.c.state.in_(('orphan','released')),
      leftovers.c.relative_path.in_(names))))
  spaces=_bounded(db,namespaces,namespaces.c.relative_path.in_(names))
  inv['all_spaces']=spaces
  inv['all_lifetimes']=_bounded(db,lifetimes,lifetimes.c.lifetime_nonce.in_({s['lifetime_nonce'] for s in spaces}))
  inv['all_bindings']=_bounded(db,frame_bindings,frame_bindings.c.namespace_id.in_({s['namespace_id'] for s in spaces}))
 inv['other_retained']=matching_filenames(db,select(retained).where(retained.c.lifetime_nonce!=lifetime)
                                          .order_by(retained.c.version_nonce),overlaps)
 return inv

def _links(inv):
 links={};expected={}
 grouped={}
 for f in inv['facts']:grouped.setdefault(f['operation_id'],{}).setdefault(f['role'],[]).append(f)
 def add(path,role,*,version=None,old=None,space=None,op=None,fact=None,absent=False,kind=None):
  _parts(path)
  if path in links:_refuse('object_changed')
  links[path]=dict(role=role,version_nonce=version,retained_version_nonce=old,namespace_id=space,publication_id=op['operation_id'] if op else None,fact_role=fact['role'] if fact else None,fact_path=fact['relative_path'] if fact else None)
  expected[path]=dict(fact=fact,op=op,absent=absent,kind=kind)
 def one(op,role):
  values=grouped.get(op['operation_id'],{}).get(role,[])
  if len(values)!=1:_refuse('phase_uncertain')
  return values[0]
 current=[p for p in inv['ops'] if p['state']!='abandoned' and p['result_nonce']==inv['snapshot'][6] and p['kind']!='frame']
 if inv['snapshot'][4]=='ready':
  if len(current)!=1 or current[0]['phase']!='complete' or current[0]['state']!='complete':_refuse('writer_active')
  p=current[0]
  if p['destination_path']!=inv['snapshot'][3]:_refuse('ownership_changed')
  add(p['destination_path'],'current_video',version=p['result_nonce'],op=p,fact=one(p,'output'),kind='file')
 elif current:_refuse('phase_uncertain')
 for r in inv['retained']:
  if r['state']!='retained':_refuse('phase_uncertain')
  p=next((p for p in inv['ops'] if p['operation_id']==r['retained_by_operation']),None)
  if p is None or p['phase']!='complete' or p['kind']!='trim':_refuse('phase_uncertain')
  add(r['filename'],'retained_video',version=r['version_nonce'],old=r['version_nonce'],op=p,fact=one(p,'source'),kind='file')
 for s in inv['spaces']:
  if s['relative_path']!='frames_'+s['namespace_id']:_refuse('phase_uncertain')
  if s['phase']=='retired':continue
  if s['phase'] not in ('bound','retiring','planned','blocked'):_refuse('phase_uncertain')
  if s['inode'] is not None and s['phase'] not in ('bound','retiring'):_refuse('phase_uncertain')
  add(s['relative_path'],'frame_namespace',space=s['namespace_id'],fact=None,absent=s['inode'] is None,kind='directory')
  expected[s['relative_path']]['space']=s
 for p in inv.get('owned_ops',inv['ops']):
  if p['private_directory']!='publish_'+p['operation_id'] or p['private_name']!=('output.jpg' if p['kind']=='frame' else 'output.mp4'):_refuse('phase_uncertain')
  if p['phase']!='complete' or p['state']!='complete':
   # Never-created blocked attempts may leave a counter gap, but no private evidence may be adopted.
   if p['phase']=='admitted' and p['state']=='blocked' and not grouped.get(p['operation_id'],{}).get('private_root'):
    expected[p['private_directory']]=dict(check_only_absent=True)
    continue
   _refuse('writer_active')
  if p['kind']=='frame':
   space=next((v for v in inv['spaces'] if v['namespace_id']==p['frame_namespace_id']),None)
   binding=next((v for v in inv['binding'] if v['namespace_id']==p['frame_namespace_id']),None)
   number=p['frame_number']
   if space is None or binding is None or type(number) is not int or not 1<=number<binding['next_number'] or p['destination_path']!=space['relative_path']+'/frame_'+str(number).zfill(6)+'.jpg':_refuse('phase_uncertain')
   output=one(p,'output')
   if p['payload_byte_count']!=output['byte_count'] or p['payload_digest_sha256']!=output['digest_sha256']:_refuse('phase_uncertain')
   if space['phase']!='retired':
    add(p['destination_path'],'completed_frame',space=p['frame_namespace_id'],op=p,fact=output,kind='file')
    expected[p['destination_path']]['optional']=space['phase']=='retiring'
  add(p['private_directory'],'private_directory',op=p,fact=one(p,'private_root'),kind='directory')
  add(p['private_directory']+'/'+p['private_name'],'private_output',op=p,fact=one(p,'output'),absent=True,kind='file')
 return links,expected

def _capture(root,identity,inv,links,expected,deadline,issues=None,*,confirmed=None,copy_pins=None):
 results={};parent_facts={}
 with _root(root) as (fd,again):
  if tuple(getattr(again,k) for k in STABLE)!=tuple(getattr(identity,k) for k in STABLE):_refuse('object_changed')
  def check_root(life):
   saved={k:life['root_'+k] for k in STABLE}
   live=root_relative_facts(saved,saved['device'],identity.device)
   if any(live[k]!=getattr(identity,k) for k in STABLE):_refuse('object_changed')
  if inv['life'] and not confirmed:check_root(inv['life'])
  if inv['zero']:
   recorded={s['relative_path']:s for s in inv['all_spaces']}
   names=frame_names(fd,MAX_OBJECTS,lambda:_refuse('phase_uncertain'))
   if names!=inv['frame_names']:_refuse('phase_uncertain')
   lives={l['lifetime_nonce']:l for l in inv['all_lifetimes']}
   bindings_by_id={b['namespace_id']:b for b in inv['all_bindings']}
   for name in names:
    s=recorded.get(name)
    if (s is None or s['phase']=='retired') and name in inv['orphans']:continue
    if s is None or s['inode'] is None or s['phase'] not in ('bound','retiring'):_refuse('phase_uncertain')
    life=lives.get(s['lifetime_nonce'])
    binding=bindings_by_id.get(s['namespace_id'])
    if life is None or binding is None or binding['lifetime_nonce']!=s['lifetime_nonce']:_refuse('object_changed')
    check_root(life)
    s=root_relative_facts(s,life['root_device'],identity.device)
    st=_facts(name,os.stat(name,dir_fd=fd,follow_symlinks=False))
    if st.kind!='directory' or any(getattr(st,k)!=s[k] for k in STABLE):_refuse('object_changed')
  try:os.stat(str(inv['snapshot'][0]),dir_fd=fd,follow_symlinks=False)
  except FileNotFoundError:pass
  else:_refuse('phase_uncertain')
  abandoned_copy=any(p['state']=='abandoned' and p['kind']=='speed' and p['result_nonce']==inv['snapshot'][6]
                     and p['destination_path']==inv['snapshot'][3] for p in inv['ops'])
  if inv['snapshot'][4]=='failed' and inv['snapshot'][3] not in links and not abandoned_copy:
   opened=[];current=fd
   try:
    parts=_parts(inv['snapshot'][3])
    for index,part in enumerate(parts):
     try:st=os.stat(part,dir_fd=current,follow_symlinks=False)
     except FileNotFoundError:break
     if index==len(parts)-1:_refuse('phase_uncertain')
     saved=_facts('/'.join(parts[:index+1]),st);owned_object(saved,identity)
     child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=current);opened.append(child)
     if _facts(saved.relative_path,os.fstat(child))!=saved:_refuse('object_changed')
     current=child
   finally:
    for child in reversed(opened):os.close(child)
  def exclude(path,size,reason):
   if confirmed:_refuse('removal_unverified')
   if issues is None:_refuse('object_changed')
   issues[path]=leftover(path,size,reason)
   links.pop(path,None)
   results.pop(path,None)

  def visit(path):
   check_deadline(deadline)
   if path in results or path in (issues or {}):return
   parent_path=path.rpartition('/')[0]
   if parent_path in (issues or {}):
    links.pop(path,None)
    return
   e=expected.get(path)
   with _parent(fd,_parts(path),identity,parent_facts) as (parent,name):
    try:info=os.stat(name,dir_fd=parent,follow_symlinks=False)
    except FileNotFoundError:
     if e is None:_refuse('object_changed')
     if e.get('space',{}).get('phase')=='retiring':
      del links[path]
      return
     if not e.get('absent') and not e.get('check_only_absent'):
      return exclude(path,None,'missing')
     if not e.get('check_only_absent'):results[path]=ObjectIdentity(path,'absent')
     return
    if e is None or e.get('absent') or e.get('check_only_absent'):
     return exclude(path,info.st_size,'unverified')
    try:
     before=_facts(path,info)
     owned_object(before,identity)
    except ManifestUnavailable:
     return exclude(path,info.st_size,'object_changed')
    saved=e.get('space') or e.get('fact')
    fields=STABLE if before.kind=='directory' else FILE
    pin=None
    if confirmed:
     pin=copy_pins[path] if copy_pins is not None else (before.inode,before.mtime_ns,before.ctime_ns)
    if saved is not None:saved=removal_facts(saved,inv['life']['root_device'],identity.device,pin)
    if before.kind!=e['kind'] or saved is None or any(getattr(before,k)!=saved[k] for k in fields):
     return exclude(path,info.st_size,'object_changed')
    if before.kind=='file':
     stamp=e['fact']['ctime_ns'] if links[path]['role']=='retained_video' else e['op']['published_ctime_ns']
     if before.ctime_ns!=(pin[2] if pin else stamp):return exclude(path,info.st_size,'object_changed')
    child=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|(os.O_DIRECTORY if before.kind=='directory' else 0),dir_fd=parent)
    try:
     if _facts(path,os.fstat(child))!=before:_refuse('object_changed')
     results[path]=before
     if len(results)>MAX_OBJECTS:_refuse('manifest_limit')
     if before.kind=='directory':
      names=_names(child,MAX_OBJECTS-len(results))
      for n in names:
       entry=path+'/'+n
       if not confirmed and entry not in expected and entry in inv.get('abandoned_frames',()):
        # Recovery already recorded this JPEG. Leave its parent in place,
        # while still checking every sibling and its parent evidence.
        results.pop(path,None)
        links.pop(path,None)
       else:visit(entry)
      if _names(child,MAX_OBJECTS)!=names:_refuse('object_changed')
     if _facts(path,os.fstat(child))!=before or _facts(path,os.stat(name,dir_fd=parent,follow_symlinks=False))!=before:_refuse('object_changed')
    finally:os.close(child)
  for path in sorted(expected):
   # The parent walk has already checked every present entry and
   # re-listed the directory. Missing JPEGs are outside this plan.
   if expected[path].get('optional') and path not in results:
    links.pop(path,None)
   else:visit(path)
  # A directory containing an unverified file must stay. Its verified
  # siblings still have their exact parent evidence for staging.
  for path,item in list((issues or {}).items()):
   parent=path.rpartition('/')[0]
   if parent in results and item['reason']!='missing':
    exclude(parent,None,'contains_unverified')
  for path,v in list(results.items()):
   if v.kind=='absent' and path.rpartition('/')[0] in (issues or {}):
    del results[path],links[path]
    continue
   with _parent(fd,_parts(path),identity,parent_facts) as (parent,name):
    try:now=_facts(path,os.stat(name,dir_fd=parent,follow_symlinks=False))
    except FileNotFoundError:
     if v.kind!='absent':_refuse('object_changed')
    else:
     if now!=v:_refuse('object_changed')
  if set(results)!=set(links):_refuse('phase_uncertain')
  overlaps=overlaps_any(links)
  if any(overlaps(r['filename']) for r in inv['other_live']+inv['other_retained']):_refuse('object_changed')
  from .timelapse_recovery_evidence import _required
  required=_required(results)
  manifest=MediaManifest(identity,tuple(parent_facts[k] for k in sorted(parent_facts) if k in required),tuple(results[k] for k in sorted(results)))
 return manifest

def _sealed_links(plan,receipt=None,deadline=None):
 """Recheck only original members. Never adopt a newly discovered file or identity."""
 links={};expected={}
 membership={r['object_index']:r for r in plan['members']}
 movement={r['object_index']:r for r in plan['moves']}
 facts={(r['operation_id'],r['role'],r['relative_path']):r for r in plan['facts']}
 for row in plan['objects']:
  index=row['object_index'];path=row['relative_path']
  member=membership[index]
  links[path]={k:v for k,v in member.items() if k not in ('operation_id','object_index')}
  absent=row['state']=='originally_absent'
  fact=row
  if not absent and row['kind']=='file':
   digest=movement[index]['digest_sha256']
   key=member['publication_id'],member['fact_role'],member['fact_path']
   if plan.get('confirmation') and not facts.get(key,{}).get('digest_sha256'):_refuse('removal_unverified')
   if _archive_digest(receipt if member['role']=='current_video' else None,facts[key],deadline)!=digest:_refuse('phase_uncertain')
   fact=dict(row,digest_sha256=digest)
  expected[path]=dict(kind=row['kind'],absent=absent,fact=fact,op=dict(published_ctime_ns=row['ctime_ns']))
 return links,expected


def _reopen(db,plan,count):
 nonce=plan['binding']['operation_id']
 if count>=len(plan['objects']):_refuse('phase_uncertain')
 changed=db.execute(bindings.update().where(bindings.c.operation_id==nonce,bindings.c.phase=='sealed')
                    .values(phase='building',sealed_at=None,object_count=count))
 if changed.rowcount!=1:_refuse('phase_uncertain')
 for table in (members,moves,objects,parents):
  db.execute(table.delete().where(table.c.operation_id==nonce))
 from .timelapse_lifetime_action import _progress
 _progress(db,plan)


def _attention(db,pending):
 rows=db.execute(select(leftovers).where(pending).order_by(leftovers.c.relative_path)).mappings().all()
 return rows,[leftover(r['relative_path'],r['byte_count'],r['reason']) for r in rows]


def prepare_lifetime_retirement(engine,root,tid,principal,*,expected_nonce,_evidence=None,_budget=None,release=False):
 """Own one preparation transaction/guard; no filesystem mutation beyond existing guard."""
 if not isinstance(engine,Engine) or type(tid) is not int or tid<=0 or type(expected_nonce) is not str:_refuse('unknown_authority')
 _floor(principal)
 if release and (_evidence is None or principal['id']<=0):_refuse('unknown_authority')
 pending=(leftovers.c.version_nonce==expected_nonce)&(leftovers.c.state=='attention')
 sealed=None
 wait = _budget.media_wait_seconds if _budget else 0
 try:
  if wait: _budget.check()
  with acquire_media_guard(root,tid,wait_seconds=wait,
                           wait_deadline=_budget.deadline if wait else None) as guard,_root(root) as (root_fd,identity):
   with Session(engine) as db:
    from modules.archives.timelapse_snapshot_graph import fence_graph_scope
    graph_scope=fence_graph_scope(db,guard,identity,preparation=True,retirement_proofs=True)
    if _evidence is not None:
     principal=fresh_action_principal(db,_evidence)
    _actor(db,principal);media,owner=_owned(db,tid,principal)
    if media.ownership_operation_id!=expected_nonce:_refuse('ownership_changed')
    if _evidence is None:
     saved,previous=_attention(db,pending)
     if saved and not attention_changed(root,saved):raise RecordingConflict(previous)
    if media.retirement_operation_id is not None:
     b=db.execute(select(bindings).where(bindings.c.operation_id==expected_nonce)).mappings().first()
     if b is None:_refuse('phase_uncertain') # explicit legacy dispatch; never reinterpret old plans
     validate_retained(db.connection())
     rows=_bounded(db,objects,objects.c.operation_id==expected_nonce)
     from .timelapse_lifetime_action import _load
     sealed=_load(db,tid,principal,expected_nonce,identity,graph_scope=graph_scope,budget=_budget)
     if (sealed['intent']['state']!='pending' or sealed['quarantine'] or sealed['unlinks']
         or any(m['phase']!='planned' for m in sealed['moves'])
         or any(r['state'] not in ('planned','originally_absent') for r in rows)):
      return PreparedRetirement(expected_nonce,'pending',False)
    inv=_inventory(db,media,owner,graph_scope=graph_scope,root_fd=root_fd)
    confirmed=sealed['confirmation'] if sealed else confirmation(db,inv['life'],graph_scope)
    if confirmed and (inv['archive'] or (not sealed and media.status!='ready')
                      or any(s['phase'] not in ('bound','retired') for s in inv['spaces'])):
     _refuse('object_changed')
    if not sealed and _evidence is not None and not any(s['phase']=='retiring' for s in inv['spaces']):
     _preparation_sharing(db,inv,tid,graph_scope=graph_scope,budget=_budget)
   deadline=_budget.deadline if _budget else begin_capture_deadline()
   links,expected=_sealed_links(sealed,inv['archive'],deadline) if sealed else _links(inv)
   if confirmed and any(e.get('kind')=='file' and not e.get('absent') and not (e.get('fact') or {}).get('digest_sha256')
                        for e in expected.values()):_refuse('removal_unverified')
   retry=sealed and confirmed and 'retry' in confirmed
   issues={}
   manifest=_capture(root,identity,inv,links,expected,deadline,issues,confirmed=confirmed,
                     copy_pins=pins(confirmed) if sealed and not retry else None)
   if confirmed and not any(m['role']=='current_video' for m in links.values()):_refuse('object_changed')
   if _budget:_budget.consume(sum(v.byte_count for v in manifest.objects if v.kind=='file'))
   directory_rows,movement=capture_evidence(root,manifest,expected_nonce,deadline)
   for row in movement:
    path=manifest.objects[row['object_index']].relative_path
    f=expected[path].get('fact')
    receipt=inv['archive'] if not sealed and links[path]['role']=='current_video' else None
    if f and row['kind']=='file' and row['digest_sha256']!=_archive_digest(receipt,f,deadline):
     if confirmed:_refuse('removal_unverified')
     issues[path]=leftover(path,f['byte_count'],'object_changed')
   if any(path in links for path in issues):
    manifest,directory_rows,movement=_exclude_digests(manifest,links,issues,directory_rows,movement)
   if sealed:
    # An inaccessible parent also excludes its children. Account for every
    # omitted sealed member without walking through an unverified directory.
    for path in expected.keys()-links.keys()-issues.keys():
     parent=issues[path.rpartition('/')[0]]
     issues[path]=leftover(path,None,'missing' if parent['reason']=='missing' else 'unverified')
   with Session(engine) as db:
    from modules.archives.timelapse_snapshot_graph import fence_graph_scope
    graph_scope=fence_graph_scope(db,guard,identity,preparation=True,retirement_proofs=True)
    if _evidence is not None:
     principal=fresh_action_principal(db,_evidence)
    _actor(db,principal,lock=True);media,owner=_owned(db,tid,principal,lock=True)
    if media.ownership_operation_id!=expected_nonce or _inventory(db,media,owner,graph_scope=graph_scope,root_fd=root_fd)!=inv:_refuse('ownership_changed')
    if not sealed and confirmation(db,inv['life'],graph_scope)!=confirmed:_refuse('ownership_changed')
    if sealed and _load(db,tid,principal,expected_nonce,identity,lock=True,graph_scope=graph_scope,budget=_budget)!=sealed:
     _refuse('phase_uncertain')
    if _evidence is not None:
     lock_media_sources(db,((lifetimes,[inv['life']] if inv['life'] else []),(versions,inv['lifetime_versions']),(publications,inv['ops']),(publication_facts,inv['facts'])))
     _preparation_sharing(db,inv,tid,graph_scope=graph_scope,budget=_budget,links=links,expected=expected)
    guard.assert_root_identity(manifest.root)
    files=[issues[k] for k in sorted(issues)]
    if files and not release:
     # The enclosing folder stays in the release plan, but isn't a second
     # identity failure. Keep one attention row per affected object.
     attention=[f for f in files if f['reason']!='contains_unverified']
     saved,previous=_attention(db,pending)
     if previous!=attention or attention_changed(root,saved):
      db.execute(leftovers.delete().where(pending))
      record(db,'attention',attention,tid,expected_nonce)
      db.commit()
     raise RecordingConflict(files)
    db.execute(leftovers.delete().where(pending))
    if confirmed and (not sealed or retry):
     plan={v.relative_path:[v.inode,v.mtime_ns,v.ctime_ns] for v in manifest.objects if v.kind!='absent'}
     if retry:restore_pins(db,confirmed,expected_nonce,plan)
     else:bind_plan(db,confirmed,expected_nonce,plan)
    if sealed and not files:
     db.commit()
     if retry and _budget: _budget.progress_committed = True
     return PreparedRetirement(expected_nonce,'pending',False)
    if files:
     record(db,'released',files,tid,expected_nonce,principal['id'])
    if inv['life'] is None:
     db.execute(lifetimes.insert(),dict(lifetime_nonce=expected_nonce,original_timelapse_id=tid,original_printer_id=media.printer_id,**{'root_'+k:getattr(identity,k) for k in STABLE}))
     db.execute(versions.insert(),dict(version_nonce=expected_nonce,lifetime_nonce=expected_nonce))
    stored_device=inv['life']['root_device'] if inv['life'] else identity.device
    def stored(row):return root_relative_facts(row,stored_device,identity.device,to_storage=True)
    if sealed:
     _reopen(db,sealed,len(manifest.objects))
    else:
     media.status='deleting';media.retirement_operation_id=expected_nonce;db.flush()
     db.execute(intent.insert(),dict(operation_id=expected_nonce,timelapse_id=tid,printer_id=media.printer_id,owner_state=owner['owner_state'],owner_org_id=owner['owner_org_id'],filename=media.filename,root_device=stored_device,root_inode=inv['life']['root_inode'] if inv['life'] else identity.inode,state='pending',revision=1))
     db.execute(bindings.insert(),dict(operation_id=expected_nonce,version_nonce=expected_nonce,lifetime_nonce=inv['lifetime'],phase='building',object_count=len(manifest.objects),created_at=datetime.now(timezone.utc)))
    payload=[];membership=[]
    for index,value in enumerate(manifest.objects):
     absent=value.kind=='absent';path=value.relative_path
     captured={k:getattr(value,k) for k in object_facts}
     if not absent:
      captured=stored(captured)
      if confirmed:
       # Directory publications have stable fields only. The journal also
       # requires non-null directory sizes, link counts and clocks.
       item=expected[path]
       original=item.get('space') or item['fact']
       captured.update({k:original[k] for k in (STABLE if value.kind=='directory' else FILE)})
       if value.kind=='file':
        captured['ctime_ns']=original['ctime_ns'] if links[path]['role']=='retained_video' else item['op']['published_ctime_ns']
     payload.append(dict(operation_id=expected_nonce,object_index=index,relative_path=path,kind=expected[path]['kind'] if absent else value.kind,**captured,state='originally_absent' if absent else 'planned',quarantine_name=None if absent else _quarantine(expected_nonce,index)))
     membership.append(dict(operation_id=expected_nonce,object_index=index,**links[path]))
    if payload:db.execute(objects.insert(),payload)
    saved_parents=[stored(row) for row in directory_rows]
    if confirmed:
     for row in saved_parents:
      path=row['relative_path']
      parent=(expected[path].get('space') or expected[path]['fact']) if path else saved_root(inv['life'])
      row.update({k:parent[k] for k in STABLE})
    db.execute(parents.insert(),saved_parents)
    if movement:db.execute(moves.insert(),movement)
    if membership:db.execute(members.insert(),membership)
    db.execute(bindings.update().where(bindings.c.operation_id==expected_nonce,bindings.c.phase=='building').values(phase='sealed',sealed_at=datetime.now(timezone.utc)))
    validate_retained(db.connection())
    from core.audit import log_audit
    if sealed:
     log_audit(db,'retirement_revised','timelapse',tid,{'operation_id':expected_nonce,'actor_id':principal['id'],'leftovers':files})
    else:
     log_audit(db,'retirement_prepare','timelapse',tid,{'operation_id':expected_nonce,'actor_id':principal['id'],'lifetime_nonce':inv['lifetime']})
    check_deadline(deadline);db.commit()
    if _budget: _budget.progress_committed = True
    return PreparedRetirement(expected_nonce,'pending',True)
 except RetirementUnavailable as error:
  if (error.reason=='removal_unverified' and sealed and sealed['confirmation']
      and 'retry' not in sealed['confirmation'] and sealed['intent']['state']=='pending'
      and not sealed['quarantine'] and not sealed['unlinks']):
   with Session(engine) as db:
    release_refused(db,sealed)
    db.commit()
  raise
 except MediaGuardUnavailable as error:
  if not wait: _refuse('phase_uncertain')
  if not isinstance(error, MediaGuardBusy):
   # The guard also rejects unsafe roots. Preserve that refusal without retrying the lock.
   try:
    with _root(root): pass
   except (ManifestUnavailable, OSError):
    _refuse('phase_uncertain')
  raise
 except Exception as error:_refuse(getattr(error,'reason','phase_uncertain'))


def prepare_request_lifetime_retirement(engine,root,tid,evidence,*,expected_nonce,budget,release=False):
 from modules.archives.timelapse_action_authority import ActionCredential
 if type(evidence) is not ActionCredential or evidence.purpose!='retire':_refuse('unknown_authority')
 with Session(engine) as db:
  fence_authorization(db,preparation=True);principal=fresh_action_principal(db,evidence)
 return prepare_lifetime_retirement(engine,root,tid,principal,expected_nonce=expected_nonce,_evidence=evidence,_budget=budget,release=release)


def _preparation_sharing(db,inv,tid,*,graph_scope=None,budget=None,links=None,expected=None):
 from modules.archives.timelapse_lifetime_action import _sharing
 if links is None:links,expected=_links(inv)
 selected=[]
 for path in links:
  value=expected[path]
  physical=value.get('fact') or value.get('space') or {}
  selected.append(dict(physical,relative_path=path,state='originally_absent' if value.get('absent') else 'planned'))
 _sharing(db,{'binding':{'lifetime_nonce':inv['lifetime']},'objects':selected,
 'publications':inv['ops'],'namespaces':inv['spaces'],'intent':{'timelapse_id':tid}},partition=(inv['owned_ops'],inv['outgoing_speed']),graph_scope=graph_scope,budget=budget)


def _exclude_digests(manifest,links,issues,parents,moves):
 from .timelapse_recovery_evidence import _required
 values={v.relative_path:v for v in manifest.objects}
 for path in list(issues):
  parent=path.rpartition('/')[0]
  if parent in values and issues[path]['reason']!='missing':
   issues[parent]=leftover(parent,None,'contains_unverified')
 for path in issues:links.pop(path,None)
 kept=tuple(v for v in manifest.objects if v.relative_path in links)
 indices={v.relative_path:i for i,v in enumerate(kept)}
 required=_required(indices)
 selected=[]
 for move in moves:
  path=manifest.objects[move['object_index']].relative_path
  if path in indices:selected.append(dict(move,object_index=indices[path]))
 return (MediaManifest(manifest.root,tuple(p for p in manifest.parents if p.relative_path in required),kept),
         [p for p in parents if p['relative_path'] in required],selected)
