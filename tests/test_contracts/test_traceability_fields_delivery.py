"""The standalone and all order delivery paths share the same field gate."""
import pytest
from sqlalchemy import text

from core import traceability as service
from core.traceability_fields import enter_values
from tests.test_contracts.test_traceability import world
from tests.test_contracts.test_traceability_fields import LOT, define, enter, refused
from tests.test_contracts.test_traceability_shipping import (
    show, save, produced, handoff, bom_client, review_db, traceability_license,
)


def test_standalone_delivery(world):
    client, engine, *_ = world
    a, b = define(client, [LOT, dict(LOT, label='Revision')])
    deliver = '/api/jobs/1/deliver'
    refused(client.post(deliver), 409, 'traceability_fields_required: fill in Lot, Revision before delivery')
    enter(client, {a['key']:'A', b['key']:'1'})
    delivered = client.post(deliver).json()
    assert delivered['delivery']['delivered_at']
    define(client, [a, b, dict(LOT, label='Later')])
    assert client.post(deliver).json() == delivered
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT count(*) FROM audit_logs WHERE action='traceability.delivery_refused'").scalar() == 1


@pytest.mark.parametrize('path', ['patch', 'ship', 'handoff'])
@pytest.mark.parametrize('licensed', [True, False])
def test_order_gate_and_rollback(show, path, licensed, traceability_license):
    client, user, oid, db = show
    saved = save(show) if path == 'handoff' else None
    produced(show)
    item = client.get(f'/orders/{oid}').json()['items'][0]['id']
    db.execute(text("INSERT INTO traceability_field_definitions VALUES(1,1,'a','Lot','text',NULL,1,0,0)"))
    jobs = []
    for index in range(2):
        jid = db.scalar(text("INSERT INTO jobs(item_name,status,order_item_id,charged_to_org_id) "
                             "VALUES('Part','completed',:item,1) RETURNING id"), {'item':item})
        job = service.one(db, 'SELECT * FROM jobs WHERE id=:id', id=jid)
        jobs.append((job, service.record(db, job)))
    enter_values(db, *jobs[0], user['id'], {'a':'first'})
    db.commit()
    traceability_license.has_feature.return_value = licensed

    def ship():
        if path == 'patch':
            return client.patch(f'/orders/{oid}', json={'status':'shipped'})
        if path == 'ship':
            return client.patch(f'/orders/{oid}/ship', json={'tracking_number':'test'})
        return client.post(f'/orders/{oid}/show-fulfillment/dispatch', json=handoff(saved['revision']))

    if licensed:
        refused(ship(), 409, 'traceability_fields_required: fill in Lot before delivery')
        db.rollback()
        assert db.scalar(text('SELECT status FROM orders WHERE id=:id'), {'id':oid}) == 'fulfilled'
        assert db.scalar(text('SELECT count(delivered_at) FROM traceability_records')) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='traceability.delivery_refused'")) == 1
        enter_values(db, *jobs[1], user['id'], {'a':'second'})
        db.commit()
    response = ship()
    assert response.status_code == 200, response.text
    assert db.scalar(text('SELECT count(delivered_at) FROM traceability_records')) == (2 if licensed else 0)
