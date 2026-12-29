"""Completed physical print reviews through the real routes on disposable SQLite."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from tests.test_contracts.test_mark_print_failed import (
    BODY, URL, client, correction_client, review_db, snapshot, tables, token_client,
)
from tests.test_contracts.test_license_user_limits import signed_license


@pytest.fixture
def completed(client, review_db):
    from modules.printers.routes_crud import router
    http, issue = client
    http.app.include_router(router)
    review_db.execute(text("UPDATE printers SET slot_count=1"))
    for table in ('jobs', 'print_jobs', 'print_archives'):
        review_db.execute(text(f"UPDATE {table} SET status='completed' WHERE id IN (901,902,903)"))
    review_db.execute(text("INSERT INTO quota_usage(user_id,period_key,jobs_used,grams_used,hours_used) VALUES(3,'fixture',1,50,1)"))
    review_db.commit()
    return http, issue(['read:jobs', 'write:jobs', 'read:printers'])


def post(completed, answer, **fields):
    http, headers = completed
    return http.post(URL + '/outcome', headers=headers, json=dict(answer=answer, **fields))


def effects(db):
    from modules.notifications.send_claims import WEBHOOK_CLAIM_PREFIX
    hooks = db.execute(text("SELECT key,value,updated_at FROM system_config WHERE substr(key,1,length(:p))=:p ORDER BY key"),
                       {'p': WEBHOOK_CLAIM_PREFIX}).all()
    return {**snapshot(db), 'webhook_claims': hooks, **{name: list(db.execute(text('SELECT * FROM ' + name))) for name in
            ('orders', 'order_items', 'quota_usage', 'filament_delivery_outbox', 'audit_siem_outbox', 'ws_events',
             'alert_send_claims', 'quiet_hours_deferred_deliveries')}}


def audits(db):
    return [(action, json.loads(details)) for action, details in db.execute(text(
        "SELECT action,details FROM audit_logs WHERE entity_type='print_job' AND entity_id=902 ORDER BY id"))]


def test_good_changes_only_provenance_and_audit(completed, review_db):
    before = tables(review_db), effects(review_db)
    r = post(completed, 'good')
    assert r.status_code == 200, r.text
    saved = json.loads(review_db.execute(text("SELECT value FROM system_config WHERE key='print_outcome:902'")).scalar_one())
    assert saved['user_id'] == 3 and saved['by'] == 'admin' and saved['at']
    assert r.json() == dict(id=902, status='completed', outcome_answer={k: saved[k] for k in ('answer', 'by', 'at')}, warnings=[])
    assert audits(review_db) == [('print.confirmed_good', {**saved, '_writer': 'system'})]
    assert (tables(review_db), effects(review_db)) == before


@pytest.fixture
def order(completed, review_db, monkeypatch):
    from core.registry import registry
    from modules.orders import assortment
    from modules.orders.production import OrderFulfillmentService
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    for query in (
        "INSERT INTO products(id,name,org_id) VALUES(901,'Bracket',1)",
        "INSERT INTO models(id,name,org_id) VALUES(901,'Bracket',1)",
        "INSERT INTO orders(id,status,org_id) VALUES(901,'fulfilled',1)",
        "INSERT INTO order_items(id,order_id,product_id,quantity,fulfilled_quantity) VALUES(901,901,901,4,4)",
        "UPDATE jobs SET model_id=901,order_item_id=901,quantity_on_bed=4,quantity=1 WHERE id=901",
        "INSERT INTO order_production_items(order_item_id,order_id,product_id,ordered_quantity,mode,confirmed_quantity) VALUES(901,901,901,4,'printed',0)",
        "INSERT INTO order_production_components(order_item_id,model_id,pieces_per_unit) VALUES(901,901,1)",
        "INSERT INTO order_production_jobs(job_id,order_item_id,model_id,piece_count) VALUES(901,901,901,4)",
    ):
        review_db.execute(text(query))
    policy, previous = assortment.load(review_db, 1)
    policy['products']['901'] = dict(assortment='active', reorder_point=0, target=0, minimum_batch=1)
    assortment.save(review_db, 1, policy, previous)
    review_db.commit()


def test_reject_and_undo_four_pieces(order, completed, review_db):
    from modules.orders.replenishment import listing

    def demand():
        rows = listing(review_db, {'role': 'admin', 'id': 3, 'group_id': 1}, remote=False)['rows']
        return next(row['open_orders'] for row in rows if row['product_id'] == 901)

    before = tables(review_db), effects(review_db)
    assert demand() is None
    assert post(completed, 'good').status_code == 200
    assert (tables(review_db), effects(review_db)) == before
    r = post(completed, 'reject', **BODY)
    assert r.status_code == 200, r.text
    assert [tuple(review_db.execute(text(q)).one()) for q in (
        'SELECT status,fail_notes,fail_reason,actual_end FROM jobs WHERE id=901',
        'SELECT status,filament_used_g FROM print_jobs WHERE id=902',
        'SELECT status,cost_estimate,filament_used_grams FROM print_archives WHERE id=903',
        'SELECT status,fulfilled_quantity FROM orders JOIN order_items ON order_id=orders.id',
    )] == [('failed', BODY['note'], 'No filament fed / printed air', '2026-11-14 11:00:00'),
           ('failed', 50), ('failed', 4.25, 50), ('in_progress', 0)]
    action, details = audits(review_db)[-1]
    assert action == 'print.marked_failed' and details['before']['print']['status'] == 'completed'
    for name, rows in effects(review_db).items():
        if name not in ('orders', 'order_items'):
            assert rows == before[1][name], name
    assert demand()['pieces'] == 4
    assert post(completed, 'none').status_code == 200
    assert (tables(review_db), effects(review_db)) == before
    assert demand() is None


def test_changes_queue_each_audit_for_siem_without_notification_delivery(completed, review_db):
    review_db.execute(text("INSERT INTO audit_siem_destinations(id,name,kind,endpoint,enabled,tls) VALUES('fixture','Test','syslog','syslog://192.0.2.10:514',1,0)"))
    review_db.execute(text('UPDATE audit_chain_state SET siem_until=9999999999'))
    review_db.commit()
    before = effects(review_db)
    assert before.pop('audit_siem_outbox') == []
    for answer in ('good', 'reject', 'good', 'none', 'reject', 'none'):
        result = post(completed, answer, **(BODY if answer == 'reject' else {}))
        assert result.status_code == 200, result.text
        public = result.json()['outcome_answer']
        assert (public['answer'] if public else 'none') == answer
        after = effects(review_db)
        queued = after.pop('audit_siem_outbox')
        audit_ids = review_db.execute(text(
            "SELECT id FROM audit_logs WHERE entity_type='print_job' AND entity_id=902 ORDER BY id"
        )).scalars().all()
        assert sorted((row.destination_id, row.audit_id) for row in queued) == [('fixture', aid) for aid in audit_ids]
        assert after == before
    assert [action for action, _ in audits(review_db)] == [
        'print.confirmed_good', 'print.good_cleared', 'print.marked_failed', 'print.failure_undone',
        'print.confirmed_good', 'print.good_cleared', 'print.marked_failed', 'print.failure_undone']


def test_concurrent_answers(completed, review_db):
    from modules.jobs.print_failure import record
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda a: post(completed, a, **(BODY if a == 'reject' else {})), ['good', 'reject']))
    assert all(r.status_code in (200, 409) for r in results) and any(r.status_code == 200 for r in results)
    good = review_db.execute(text("SELECT 1 FROM system_config WHERE key='print_outcome:902'")).scalar()
    rejected = (record(review_db, 902) or {}).get('active')
    assert bool(good) != bool(rejected)
    assert review_db.execute(text('SELECT status FROM jobs WHERE id=901')).scalar_one() == ('completed' if good else 'failed')


@pytest.mark.parametrize('cutoff', ['shipped', 'cancelled', 'reset', 'queued', 'later'])
def test_cutoff_for_reads_and_writes(order, completed, review_db, cutoff):
    from core.print_attempts import bump_print_attempt, sqlalchemy_runner
    assert post(completed, 'reject', **BODY).status_code == 200
    if cutoff in ('shipped', 'cancelled'):
        review_db.execute(text('UPDATE orders SET status=:status WHERE id=901'), {'status': cutoff})
        message = "This print's order has shipped." if cutoff == 'shipped' else "This print's order was cancelled."
    elif cutoff in ('reset', 'queued'):
        bump_print_attempt(sqlalchemy_runner(review_db), 901)
        if cutoff == 'queued':
            review_db.execute(text("UPDATE jobs SET status='pending' WHERE id=901"))
        message = 'This job has been queued again. Answer the newer print when it finishes.'
    else:
        review_db.execute(text("INSERT INTO print_jobs(id,scheduled_job_id,printer_id,status,started_at) VALUES(905,901,10,'running',CURRENT_TIMESTAMP)"))
        message = 'This job has been printed again. Answer the newer print instead.'
    review_db.commit()
    before = tables(review_db), effects(review_db), audits(review_db)
    for answer in ('good', 'reject', 'none'):
        r = post(completed, answer, **(BODY if answer == 'reject' else {}))
        assert (r.status_code, r.json()['detail']) == (409, message)
    http, headers = completed
    undo = http.post(URL + '/undo-failure', headers=headers)
    assert (undo.status_code, undo.json()['detail']) == (409, "Change this print's answer under How did the print come out?")
    assert (tables(review_db), effects(review_db), audits(review_db)) == before
    for path in (URL, '/archives/903'):
        row = http.get(path, headers=headers).json()
        assert row['outcome_answer']['answer'] == 'reject' and not row['outcome_answer_allowed']


@pytest.mark.parametrize('status', ['running', 'cancelled', 'failed'])
def test_only_completed(completed, review_db, status):
    review_db.execute(text('UPDATE print_jobs SET status=:s WHERE id=902'), {'s': status})
    review_db.commit()
    assert post(completed, 'good').status_code == 409


@pytest.mark.parametrize('body', [{'answer': 'reject'}, {'answer': 'good', 'reason': 'other'},
                                  {'answer': 'reject', 'reason': 'unknown'}, {'answer': 'none', 'extra': 0}])
def test_invalid_answers(completed, body):
    assert completed[0].post(URL + '/outcome', headers=completed[1], json=body).status_code == 422


@pytest.mark.parametrize('role,org,scope,status', [('viewer', 1, 'write:jobs', 403), ('operator', 2, 'write:jobs', 404),
                                                  ('admin', 1, 'read:jobs', 403)])
def test_permission_and_scope(completed, client, review_db, role, org, scope, status):
    review_db.execute(text('UPDATE users SET role=:role,group_id=:org WHERE id=3'), {'role': role, 'org': org})
    review_db.commit()
    assert post((client[0], client[1]([scope])), 'good').status_code == status


@pytest.mark.parametrize('tier', ['community', 'pro', 'education', 'enterprise'])
def test_all_tiers(completed, signed_license, tier):
    signed_license(tier=tier)
    assert post(completed, 'good').status_code == 200


def test_education(completed, review_db):
    review_db.execute(text('UPDATE print_jobs SET scheduled_job_id=13 WHERE id=902'))
    review_db.commit()
    assert post(completed, 'good').status_code == 409


def test_reads_and_next_print(completed, review_db):
    http, headers = completed

    def last():
        r = http.get('/printers/9', headers=headers)
        assert r.status_code == 200, r.text
        return r.json()['last_print_outcome']

    assert last() == dict(print_id=902, answer=None, by=None, at=None, allowed=True, reason_label=None)
    answer = post(completed, 'good').json()['outcome_answer']
    assert last() == dict(print_id=902, **answer, allowed=True, reason_label=None)
    for path in (URL, '/archives/903'):
        row = http.get(path, headers=headers).json()
        assert row['outcome_answer_allowed'] and row['outcome_answer'] == answer
    review_db.execute(text("INSERT INTO jobs(id,printer_id,status,item_name,charged_to_org_id) VALUES(905,9,'printing','Next',1)"))
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) VALUES(906,9,905,'running',CURRENT_TIMESTAMP)"))
    review_db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,owner_org_id,state,token,physical_key,configuration_key,payload_sha256) VALUES(9,905,1,'accepted',:t,:k,:k,:k)"), {'t': 'a'*32, 'k': 'b'*64})
    review_db.commit()
    assert last() is None
    assert post(completed, 'reject', **BODY).status_code == 200
    assert http.get(URL, headers=headers).json()['outcome_answer']['answer'] == 'reject'


def test_shared_printer_redaction(completed, review_db):
    http, headers = completed
    assert post(completed, 'reject', **BODY).status_code == 200
    outcome = http.get('/printers/9', headers=headers).json()['last_print_outcome']
    assert outcome['answer'] == 'reject' and outcome['reason_label'] == 'No filament fed / printed air'
    review_db.execute(text('UPDATE users SET group_id=2 WHERE id=3'))
    review_db.execute(text('UPDATE printers SET shared=1 WHERE id=9'))
    review_db.commit()
    assert http.get('/printers/9', headers=headers).json()['last_print_outcome'] is None
    row = http.get(URL, headers=headers).json()
    assert row['outcome_answer'] is None and row['outcome_answer_allowed'] is False


def test_manual_start_retires_card_even_after_it_finishes(completed, review_db):
    http, headers = completed
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status,actual_start,actual_end) "
                           "VALUES(905,'Manual print',9,'completed','2026-11-14T15:00:00+01:00','2026-11-14T16:00:00+01:00')"))
    review_db.commit()
    assert http.get('/printers/9', headers=headers).json()['last_print_outcome'] is None
    assert http.get(URL, headers=headers).json()['outcome_answer_allowed'] is True


def test_reprint_has_its_own_question(completed, review_db):
    from core.print_attempts import bind_print_attempt, bump_print_attempt, sqlalchemy_runner
    http, headers = completed
    assert post(completed, 'good').status_code == 200
    run = sqlalchemy_runner(review_db)
    bump_print_attempt(run, 901)
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) "
                           "VALUES(905,9,901,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    bind_print_attempt(run, 905, 901)
    review_db.commit()
    last = http.get('/printers/9', headers=headers).json()['last_print_outcome']
    assert last['print_id'] == 905 and last['answer'] is None and last['allowed']
    history = {row['id']: row for row in http.get('/print-jobs', headers=headers).json()}
    assert history[902]['outcome_answer']['answer'] == 'good' and not history[902]['outcome_answer_allowed']
    assert history[905]['outcome_answer'] is None and history[905]['outcome_answer_allowed']


def test_failed_reconciliation_restores_original_answer(order, completed, review_db, monkeypatch):
    from modules.jobs import print_failure
    assert post(completed, 'good').status_code == 200
    before = tables(review_db), effects(review_db), audits(review_db)

    def failed(*args):
        raise RuntimeError('Could not update order')

    monkeypatch.setattr(print_failure, 'reconcile_job_write', failed)
    with pytest.raises(RuntimeError, match='Could not update order'):
        post(completed, 'reject', **BODY)
    assert (tables(review_db), effects(review_db), audits(review_db)) == before
    assert completed[0].get(URL, headers=completed[1]).json()['outcome_answer']['answer'] == 'good'


def test_support_bundle_omits_answer(completed, review_db):
    import io
    import zipfile
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    from modules.system.routes_admin import router
    assert post(completed, 'good').status_code == 200
    review_db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    review_db.commit()
    http, _ = completed
    http.app.include_router(router)
    response = http.get('/admin/support-bundle', headers=interactive_headers())
    assert response.status_code == 200, response.text[:120] if response.status_code != 200 else ''
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        assert 'print_outcome:902' not in json.loads(bundle.read('settings_safe.json'))


@pytest.mark.parametrize('path,body', [
    (URL + '/undo-failure', None),
    (URL + '/mark-failed', BODY),
    ('/jobs/901/outcome', {'from_status': 'failed', 'status': 'cancelled', 'print_id': 902}),
])
def test_completed_reject_requires_print_outcome_route(completed, review_db, path, body):
    assert post(completed, 'reject', **BODY).status_code == 200
    before = tables(review_db), effects(review_db), audits(review_db)
    response = completed[0].post(path, headers=completed[1], json=body)
    assert response.status_code == 409
    assert response.json()['detail'] == "Change this print's answer under How did the print come out?"
    assert (tables(review_db), effects(review_db), audits(review_db)) == before


def test_jobs_identify_a_reject_only_while_it_is_the_latest_print(completed, review_db):
    from modules.jobs.routes.jobs_crud import router
    http, headers = completed
    http.app.include_router(router)
    assert post(completed, 'reject', **BODY).status_code == 200

    def latest_rejected():
        rows = http.get('/jobs', params={'status': 'failed'}, headers=headers)
        assert rows.status_code == 200, rows.text
        return next(job for job in rows.json() if job['id'] == 901).get('outcome_correction_blocked', False)

    assert latest_rejected()
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) VALUES(905,9,901,'failed',CURRENT_TIMESTAMP)"))
    review_db.commit()
    assert not latest_rejected()


@pytest.mark.parametrize('invalid', ['unparseable', '0001-01-01T00:00:00+01:00'])
def test_unbound_invalid_start_refuses_only_that_print(completed, review_db, invalid):
    from core.print_attempts import bump_print_attempt, sqlalchemy_runner
    bump_print_attempt(sqlalchemy_runner(review_db), 901)
    review_db.execute(text("UPDATE print_jobs SET started_at=:value WHERE id=902"), {'value': invalid})
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) "
                           "VALUES(905,9,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    review_db.commit()
    http, headers = completed
    history = http.get('/print-jobs', headers=headers)
    assert history.status_code == 200
    allowed = {row['id']: row['outcome_answer_allowed'] for row in history.json()}
    assert not allowed[902] and allowed[905]
    response = post(completed, 'good')
    assert (response.status_code, response.json()['detail']) == (409, 'The print attempt could not be verified.')


@pytest.mark.parametrize('channel', ['push', 'webhook'])
def test_effects_detects_deferred_delivery(review_db, channel):
    before = effects(review_db)
    review_db.execute(text("INSERT INTO quiet_hours_deferred_deliveries(id,channel,user_id,scope_key,alert_type,severity,title) "
                           "VALUES('queued',:channel,:user,'system','print_complete','info','Print complete')"),
                      {'channel': channel, 'user': 3 if channel == 'push' else None})
    assert effects(review_db) != before


@pytest.mark.parametrize('stage', [
    "INSERT INTO alert_outbox(job_id,alert_kind,actor_user_id) VALUES(901,'queue_added',3)",
    "INSERT INTO alert_send_claims(user_id,channel,alert_key,claimed_at) VALUES(3,'push',:digest,CURRENT_TIMESTAMP)",
    "INSERT INTO system_config(key,value) VALUES('alert_webhook_claim:fixture','true')",
], ids=['alert', 'push', 'webhook'])
def test_effects_detects_immediate_delivery(completed, review_db, stage):
    before = effects(review_db)
    review_db.execute(text(stage), {'digest': '0' * 64})
    assert effects(review_db) != before
