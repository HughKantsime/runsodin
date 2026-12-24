"""HTTP contracts for Enterprise traceability fields and frozen attempt values."""
import json
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_controlled_traceability_merge import mark_file
from tests.test_contracts.test_traceability import world

SETTINGS = '/api/jobs/traceability/fields'
VALUES = '/api/jobs/1/traceability/fields'
RECORD = '/api/jobs/1/traceability'
LOT = {'label':'Lot', 'kind':'text', 'required':True}
CHOICE = {'label':'Finish', 'kind':'choice', 'choices':['Matte', 'Gloss']}


def define(client, fields, **options):
    response = client.put(SETTINGS, json={'org_id':1, 'fields':fields, **options})
    assert response.status_code == 200, response.text
    return response.json()['fields']


def enter(client, values, **options):
    response = client.put(VALUES, json={'values':values, **options})
    assert response.status_code == 200, response.text
    return response.json()


def refused(response, code, message):
    assert response.status_code == code, response.text
    assert response.json()['detail'] == message


def test_attempt_values_freeze_identity_and_preserve_inspection(world):
    client, engine, user, *_ = world
    lot, finish = define(client, [LOT, CHOICE], layout=['file'])
    a, b = lot['key'], finish['key']
    assert a != b and len(a) == 32
    user.update(role='operator', group_id=1)
    inspected = client.put('/api/jobs/1/inspection', json={'result':'pass'}).json()
    assert inspected['custom_field_definitions'] == [lot, finish]
    record = enter(client, {a:'secret-lot', b:'Matte'}, attempt=0)
    assert record['inspection'] == inspected['inspection']
    assert record['snapshot_sha256'] == inspected['snapshot_sha256']
    saved = record['custom_fields'][0]
    assert saved == dict(key=a, label='Lot', type='text', value='secret-lot', entered_by=1, entered_at=saved['entered_at'])
    user['role'] = 'admin'
    define(client, [finish, dict(lot, label='Batch')])
    assert client.get(SETTINGS+'?org_id=1').json()['layout'] == ['file']
    assert client.get(RECORD).json()['custom_fields'] == record['custom_fields'][::-1]
    define(client, [finish, dict(lot, retired=True)])
    response = client.get(RECORD).json()
    assert response['custom_field_definitions'] == [finish] and response['custom_fields'][1] == saved
    for key in (a, 'unknown'):
        refused(client.put(VALUES, json={'values':{key:None}}), 404, 'This field is no longer in use')
    with engine.connect() as db:
        details = db.exec_driver_sql("SELECT details FROM audit_logs WHERE action='traceability.fields_entered'").scalar_one()
        assert 'secret-lot' not in details and json.loads(details)['keys'] == [a, b]
        edits = db.exec_driver_sql("SELECT details FROM audit_logs WHERE action='traceability.fields_changed' ORDER BY id").all()
        assert json.loads(edits[1].details)['before']['fields'][0] == lot
        assert json.loads(edits[1].details)['after']['fields'][1]['label'] == 'Batch'


def test_field_constraints_and_removal(world):
    client, *_ = world
    for fields, message in [
        ([dict(LOT, label=s)], 'A field needs a label of 1 to 80 characters') for s in ('', '  ', 'a'*81)
    ] + [
        ([dict(CHOICE, choices=options)], 'A choice field needs 2 to 30 options')
        for options in ([], ['a'], ['a','a'], list(map(str, range(31))))
    ] + [([dict(CHOICE, choices=['a', 'b'*81])], 'Each option needs 1 to 80 characters'),
         ([LOT]*31, 'At most 30 fields in use'),
         ([dict(LOT, retired=True)]*201, 'At most 200 fields including retired ones')]:
        refused(client.put(SETTINGS, json={'org_id':1, 'fields':fields}), 422, message)
    lot, unused = define(client, [LOT, CHOICE])
    enter(client, {lot['key']:'1234'})
    refused(client.put(SETTINGS, json={'org_id':1, 'fields':[]}), 409,
            'A field that has values cannot be removed. Retire it instead.')
    refused(client.put(SETTINGS, json={'org_id':1, 'fields':[dict(lot, kind='date')]}), 409,
            'The type of a field that already has values cannot be changed. Retire it and add a new field.')
    define(client, [lot])
    assert define(client, [lot, CHOICE])[1]['key'] != unused['key']


def test_retired_fields_only_count_towards_total(world):
    client, *_ = world
    fields = define(client, [LOT]*30 + [dict(LOT, retired=True)]*170)
    assert len(fields) == 200
    assert client.get(RECORD).json()['custom_field_definitions'] == fields[:30]


def test_reset_layout_is_scoped_and_audited(world):
    client, engine, *_ = world
    define(client, [], org_id=0, layout=['file'])
    fields = define(client, [LOT], layout=['printer'])
    body = {'org_id':1, 'fields':fields, 'reset_layout':True}
    assert client.put(SETTINGS, json=dict(body, layout=[])).status_code == 422
    assert client.put(SETTINGS, json=body).json() == {'org_id':1, 'fields':fields, 'layout':None}
    assert client.get(SETTINGS+'?org_id=0').json()['layout'] == ['file']
    with engine.connect() as db:
        assert not db.exec_driver_sql('SELECT 1 FROM traceability_certificate_layouts WHERE owner_id=1').first()
        details = json.loads(db.exec_driver_sql(
            "SELECT details FROM audit_logs WHERE action='traceability.fields_changed' ORDER BY id DESC LIMIT 1"
        ).scalar_one())
        assert details['before']['layout'] == ['printer'] and details['after']['layout'] is None


def test_unicode_spaces_and_control_characters(world):
    client, *_ = world
    name = 'Batch\u00a0A\u3000B'
    lot, finish = define(client, [dict(LOT, label=name), dict(CHOICE, choices=[name, 'Gloss'])])
    values = enter(client, {lot['key']:name+'\n42', finish['key']:name})['custom_fields']
    assert values[0]['label'] == name and [v['value'] for v in values] == [name+'\n42', name]
    def put(path, body):
        # Escaped JSON also lets us exercise lone surrogates.
        return client.put(path, content=json.dumps(body), headers={'Content-Type':'application/json'})

    for char in ('\t', '\u202e', '\ue000', '\ud800', '\u0378', '\u2028', '\u2029'):
        refused(put(SETTINGS, {'org_id':1, 'fields':[dict(LOT, label=name+char)]}),
                422, 'A label cannot contain control characters')
        refused(put(SETTINGS, {'org_id':1, 'fields':[dict(CHOICE, choices=['a', char+'b'])]}),
                422, 'An option cannot contain control characters')
        refused(put(VALUES, {'values':{lot['key']:char+'x'}}), 422, name+': remove control characters')
    refused(client.put(VALUES, json={'values':{finish['key']:'Gloss\n'}}), 422, 'Finish: remove control characters')


def test_validation_and_partial_updates(world):
    client, *_ = world
    fields = define(client, [LOT, CHOICE, dict(LOT,label='Weight',kind='number'), dict(LOT,label='Due',kind='date')])
    a,b,c,d = [field['key'] for field in fields]
    for key, value, message in [
        (a, 'x'*501, 'Lot: at most 500 characters'), (a, '   ', 'Lot: enter text or clear the field'),
        (b, 'Other', 'Finish: choose one of the listed options'), (c, True, 'Weight: enter a number'),
        (c, 'NaN', 'Weight: enter a number'), (c, '3 mm', 'Weight: enter a number'),
        (c, '1'*41, 'Weight: enter a number of at most 40 characters'),
        (c, '1\n', 'Weight: remove control characters'), (d, '2024-02-29\t', 'Due: remove control characters'),
        (d, '2025-02-29', 'Due: enter a date as YYYY-MM-DD'), (d, '20260225', 'Due: enter a date as YYYY-MM-DD'),
    ]:
        refused(client.put(VALUES, json={'values':{a:'first', key:value}}), 422, message)
    assert client.get(RECORD).json()['custom_fields'] == []
    result = enter(client, {a:'x'*500, b:'Gloss', c:0, d:'2024-02-29'})
    assert [v['value'] for v in result['custom_fields']] == ['x'*500, 'Gloss', '0', '2024-02-29']
    assert result['custom_fields_missing'] == []
    assert enter(client, {c:'1'*40})['custom_fields'][2]['value'] == '1'*40
    updated = enter(client, {c:'-3.5', d:None})
    assert updated['custom_fields_missing'] == ['Due'] and updated['custom_fields'][-1]['value'] == '-3.5'


def test_attempt_isolation_and_delivery_lock(world):
    from core.print_attempts import bump_print_attempt, sqlalchemy_runner
    client, engine, *_ = world
    key = define(client, [LOT])[0]['key']
    enter(client, {key:'first'})
    assert client.post('/api/jobs/1/deliver').status_code == 200
    with Session(engine) as db:
        bump_print_attempt(sqlalchemy_runner(db), 1)
        db.commit()
    assert client.get(RECORD).json()['custom_fields_missing'] == ['Lot']
    refused(client.put(VALUES, json={'attempt':0, 'values':{key:None}}), 409, 'Delivered record is locked')
    assert enter(client, {key:'next'}, attempt=1)['attempt'] == 1
    assert client.get(RECORD+'?attempt=0').json()['custom_fields'][0]['value'] == 'first'


def test_organization_platform_and_authorization(world):
    client, engine, user, license, policy = world
    platform = define(client, [LOT], org_id=0)[0]
    assert client.get('/api/v1/jobs/traceability/fields?org_id=0').json()['fields'] == [platform]
    user.update(group_id=1)
    for owner in (0, 2, 33):
        refused(client.get(SETTINGS+f'?org_id={owner}'), 404, 'Organization not found')
        refused(client.put(SETTINGS, json={'org_id':owner, 'fields':[]}), 404, 'Organization not found')
    refused(client.put(SETTINGS, json={'org_id':1, 'fields':[platform]}), 404, 'This field is no longer in use')
    refused(client.put(VALUES, json={'values':{platform['key']:'x'}}), 404, 'This field is no longer in use')
    assert client.put('/api/jobs/2/traceability/fields', json={'values':{}}).status_code == 404
    policy.assert_generic_job_mutation_allowed.side_effect = HTTPException(409, 'Education workflow required')
    assert client.put(VALUES, json={'values':{}}).status_code == 409
    policy.assert_generic_job_mutation_allowed.side_effect = None
    mark_file(engine)
    assert client.put(VALUES, json={'values':{}}).status_code == 403


def test_denied_roles_tokens_and_license(world):
    client, _, user, license, _ = world
    writes = [(SETTINGS, {'org_id':1, 'fields':[]}), (VALUES, {'values':{}})]
    user.update(role='viewer', group_id=1)
    for path, body in writes:
        assert client.put(path, json=body).status_code == 403
    user['role'] = 'operator'
    assert client.get(SETTINGS+'?org_id=1').status_code == 403
    assert client.put(SETTINGS, json=writes[0][1]).status_code == 403
    user.update(role='admin', _auth_kind='user_api_token', _token_scopes=['read:jobs'])
    assert client.get(SETTINGS+'?org_id=1').status_code == 200
    for path, body in writes:
        assert client.put(path, json=body).status_code == 403
    user['_token_scopes'].append('write:jobs')
    license.has_feature.return_value = False
    responses = [client.get(SETTINGS+'?org_id=1')] + [client.put(path,json=body) for path,body in writes]
    assert all(r.status_code == 403 and 'traceability' in r.text for r in responses)


def test_audit_failure_rolls_back_both_writes(world, monkeypatch):
    client, *_ = world
    lot = define(client, [LOT])[0]
    def fail(*args, **kwargs):
        raise RuntimeError('audit failure')
    with monkeypatch.context() as patch:
        patch.setattr('modules.jobs.routes.traceability_fields.log_audit', fail)
        with pytest.raises(RuntimeError):
            enter(client, {lot['key']:'1234'})
        with pytest.raises(RuntimeError):
            define(client, [])
    assert client.get(SETTINGS+'?org_id=1').json()['fields'] == [lot]
    assert client.get(RECORD).json()['custom_fields'] == []
