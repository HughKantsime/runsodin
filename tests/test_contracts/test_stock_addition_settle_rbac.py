import pytest
from sqlalchemy.orm import Session
from core.models import SystemConfig
from modules.orders import square_delivery_client as wire, stock_recovery as recovery
from tests.test_contracts.test_batch_acceptance import batch
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_square_readonly_workflow import shop
from tests.test_contracts.test_stock_addition_settle import audits, unknown, post


@pytest.mark.parametrize('role,kind', [('viewer', 'jwt'), ('operator', 'jwt'), ('admin', 'user_api_token'),
                                       ('admin', 'api_key')])
def test_only_interactive_admin_can_settle(shop, role, kind):
    shop[1].update(role=role, _auth_kind=kind)
    assert post(shop, {'id': 'missing'}).status_code == 403


def test_wrong_tenant_gets_same_404_as_missing(batch):
    row = unknown(batch)
    batch[1].update(group_id=2, id=5)
    for target in (row, {'id': 'missing'}):
        response = post(batch, target)
        assert response.status_code == 404 and response.json()['detail'] == 'Stock addition not found'


def test_education_refused_before_square_read(batch):
    row = unknown(batch)
    batch[3].merge(SystemConfig(key='education_mode', value=True))
    batch[3].commit()
    batch[2].clear()
    response = post(batch, row)
    assert response.status_code == 403 and 'Education mode' in response.json()['detail']
    assert batch[2] == []


def test_education_enabled_during_read_refuses_settlement(batch, monkeypatch):
    row = unknown(batch)
    db = batch[3]
    engine = db.get_bind()

    def flip_education_during_read(_env, _token, req_path, _raw):
        assert req_path.endswith('/batch-retrieve')
        with Session(engine) as other:
            other.merge(SystemConfig(key='education_mode', value=True))
            other.commit()
        return {'changes': []}

    monkeypatch.setattr(wire, 'exchange', flip_education_during_read)
    response = post(batch, row)
    assert response.status_code == 403 and 'Education mode' in response.json()['detail']
    assert recovery.operation(db, 1, row['id'])['state'] == 'unknown'
    assert audits(db) == []
