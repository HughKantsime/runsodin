"""Owned multi-pending retirement admission boundaries, actual database and FS."""
import pytest
from sqlalchemy import text,event
from sqlalchemy.orm import Session
from tests.test_contracts.test_timelapse_lifetime_action import credential
from tests.test_contracts.test_timelapse_lifetime_membership import prepared_source,prepare,encoder,frame_writer,owned_runtime
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_device_renumber import review_db
from modules.archives import timelapse_lifetime_action as service


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


@pytest.fixture(autouse=True)
def reconnects_keep_foreign_keys(prepared_source):
    engine=prepared_source[0]
    if engine.dialect.name != 'sqlite':
        yield
        return
    def enable(connection,record):connection.execute('PRAGMA foreign_keys=ON')
    event.listen(engine,'connect',enable)
    try:
        with engine.connect() as db:assert db.exec_driver_sql('PRAGMA foreign_keys').scalar_one()==1
        yield
    finally:event.remove(engine,'connect',enable)


@pytest.mark.parametrize('kind',['files','unlinks'])
@pytest.mark.parametrize('position',['first','middle','last'])
def test_any_batch_row_failure_rolls_back_every_row_and_revision(prepared_source,monkeypatch,kind,position):
    engine,root,tid,_,nonce=prepared_source;prepare(prepared_source);batch=service._admit_batch;delta=service._journal_delta;active=[];baseline=[];fired=[]
    def wrapped(db,plan,actual_kind,budget):
        if actual_kind==kind:
            rows=[r for r in plan['objects'] if r['kind']=='file' and r['state']=='planned'] if kind=='files' else [r for r in plan['objects'] if r['state']=='staged' and r['object_index'] not in {u['object_index'] for u in plan['unlinks']}]
            indices=sorted(r['object_index'] for r in rows);assert len(indices)>=3
            active.append(indices[{'first':0,'middle':len(indices)//2,'last':len(indices)-1}[position]])
            baseline.append(plan['intent']['revision'])
        return batch(db,plan,actual_kind,budget)
    def failed(db,plan,key,values,**kwargs):
        result=delta(db,plan,key,values,**kwargs)
        if active and kwargs.get('index')==active[0] and key==('moves' if kind=='files' else 'unlinks'):
            fired.append(True);raise RuntimeError('owned batch row fault')
        return result
    monkeypatch.setattr(service,'_admit_batch',wrapped);monkeypatch.setattr(service,'_journal_delta',failed)
    with pytest.raises(RuntimeError,match='batch row fault'):service.retire_sealed_lifetime(engine,root,tid,credential(engine),expected_nonce=nonce)
    assert fired
    with Session(engine) as db:
        assert db.execute(text('SELECT revision FROM timelapse_retirements')).scalar_one()==baseline[0]
        if kind=='files':assert db.execute(text("SELECT count(*) FROM timelapse_retirement_moves WHERE phase<>'planned'")).scalar_one()==0
        else:assert db.execute(text('SELECT count(*) FROM timelapse_retirement_unlinks')).scalar_one()==0


@pytest.mark.parametrize('kind',['files','unlinks'])
def test_durable_multiple_pending_restart_keeps_directory_dependencies(prepared_source,monkeypatch,kind):
    engine,root,tid,_,nonce=prepared_source;prepare(prepared_source);batch=service._admit_batch;take=service._take_handoff;stop=[]
    def wrapped(db,plan,actual_kind,budget):
        result=batch(db,plan,actual_kind,budget)
        if actual_kind=='files':
            for row in plan['objects']:
                if row['kind']=='directory':assert next(m for m in plan['moves'] if m['object_index']==row['object_index'])['phase']=='planned'
        if actual_kind==kind:stop.append(True)
        return result
    def crash(*args,**kwargs):
        result=take(*args,**kwargs)
        if stop:raise RuntimeError('owned after batch commit crash')
        return result
    monkeypatch.setattr(service,'_admit_batch',wrapped);monkeypatch.setattr(service,'_take_handoff',crash)
    evidence=credential(engine)
    with pytest.raises(RuntimeError,match='batch commit crash'):service.retire_sealed_lifetime(engine,root,tid,evidence,expected_nonce=nonce)
    with Session(engine) as db:
        table='timelapse_retirement_moves' if kind=='files' else 'timelapse_retirement_unlinks';phase='rename_pending' if kind=='files' else 'unlink_pending'
        assert db.execute(text('SELECT count(*) FROM '+table+' WHERE phase=:phase'),{'phase':phase}).scalar_one()>=3
    monkeypatch.setattr(service,'_admit_batch',batch);monkeypatch.setattr(service,'_take_handoff',take)
    assert service.retire_sealed_lifetime(engine,root,tid,evidence,expected_nonce=nonce).state=='complete'


@pytest.mark.parametrize('position',['first','middle','last'])
def test_fresh_authority_before_first_middle_last_file_apply(prepared_source,monkeypatch,position):
    # Two batches of frames (2 + 1), then the top-level video.
    monkeypatch.setattr(service,'BATCH_SIZE',2)
    engine,root,tid,_,nonce=prepared_source;prepare(prepared_source)
    target={'first':1,'middle':2,'last':3}[position]
    apply=service._apply_batch;verify=service.verify_action;seen=[];fired=[]
    def count(batch,plan,fs,indices,action,budget):
        if action=='rename':seen.append(indices)
        return apply(batch,plan,fs,indices,action,budget)
    def changed(fs,row,**kwargs):
        token=verify(fs,row,**kwargs)
        if len(seen)==target and row['object_index']==seen[-1][-1]:
            with engine.begin() as c:c.execute(text('UPDATE timelapse_retirements SET revision=revision+1'))
            fired.append(row['object_index'])
        return token
    monkeypatch.setattr(service,'_apply_batch',count)
    monkeypatch.setattr(service,'verify_action',changed)
    with pytest.raises(service.RetirementUnavailable):service.retire_sealed_lifetime(engine,root,tid,credential(engine),expected_nonce=nonce)
    assert len(seen)==target and fired
    with Session(engine) as db:
        phases=dict(db.execute(text('SELECT object_index,phase FROM timelapse_retirement_moves')).all())
    assert all(phases[i]=='rename_pending' for i in seen[-1])
    assert all(phases[i]=='staged' for group in seen[:-1] for i in group)


@pytest.mark.parametrize('kind',['files','unlinks'])
@pytest.mark.parametrize('fault',['commit','ack'])
def test_batch_commit_uncertainty_emits_no_handoff_and_restarts(prepared_source,monkeypatch,kind,fault):
    engine,root,tid,_,nonce=prepared_source;prepare(prepared_source);batch=service._admit_batch;take=service._take_handoff;commit=Session.commit;armed=[];consumed=[];before=[]
    def wrapped(db,plan,actual_kind,budget):
        result=batch(db,plan,actual_kind,budget)
        if actual_kind==kind:armed.append(True);before.append(len(consumed))
        return result
    def counted(*args,**kwargs):consumed.append(True);return take(*args,**kwargs)
    def failed(db):
        if armed:
            if fault=='ack':commit(db)
            raise RuntimeError('owned batch '+fault+' uncertainty')
        return commit(db)
    monkeypatch.setattr(service,'_admit_batch',wrapped);monkeypatch.setattr(service,'_take_handoff',counted);monkeypatch.setattr(Session,'commit',failed)
    evidence=credential(engine)
    with pytest.raises(RuntimeError,match='uncertainty'):service.retire_sealed_lifetime(engine,root,tid,evidence,expected_nonce=nonce)
    assert len(consumed)==before[0]
    with Session(engine) as db:
        table='timelapse_retirement_moves' if kind=='files' else 'timelapse_retirement_unlinks';phase='rename_pending' if kind=='files' else 'unlink_pending'
        count=db.execute(text('SELECT count(*) FROM '+table+' WHERE phase=:phase'),{'phase':phase}).scalar_one()
        assert count>=3 if fault=='ack' else count==0
    monkeypatch.setattr(service,'_admit_batch',batch);monkeypatch.setattr(service,'_take_handoff',take);monkeypatch.setattr(Session,'commit',commit)
    assert service.retire_sealed_lifetime(engine,root,tid,evidence,expected_nonce=nonce).state=='complete'


def test_admission_reduction_matches_actual_sealed_object_counts(prepared_source,monkeypatch):
    monkeypatch.setattr(service,'BATCH_SIZE',2)
    engine,root,tid,_,nonce=prepared_source;prepare(prepared_source)
    with Session(engine) as db:
        physical=db.execute(text("SELECT count(*) FROM timelapse_retirement_objects WHERE state<>'originally_absent'")).scalar_one()
        directories=db.execute(text("SELECT count(*) FROM timelapse_retirement_objects WHERE state<>'originally_absent' AND kind='directory'")).scalar_one()
    load=service._load;calls=[]
    def counted(*args,**kwargs):calls.append(bool(kwargs.get('lock')));return load(*args,**kwargs)
    monkeypatch.setattr(service,'_load',counted)
    assert service.retire_sealed_lifetime(engine,root,tid,credential(engine),expected_nonce=nonce).state=='complete'
    from math import ceil
    batches=lambda count:ceil(count/service.BATCH_SIZE)
    # Files are admitted together. Frame files and video have different
    # depths, directories need admission after children, then three drain steps.
    files=physical-directories
    expected=3+batches(files)+batches(files-1)+batches(1)+2*batches(directories)+4*batches(physical)
    assert len(calls)==expected<4*physical+directories+5
    assert calls.count(False)==1
