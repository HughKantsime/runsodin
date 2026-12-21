"""Global invoice tax settings and the customer's PDF, through real HTTP routes."""
from io import BytesIO

import pytest
from pypdf import PdfReader
from sqlalchemy import text

from tests.test_contracts.test_api_token_delegation_behavior import token_client, review_db
from tests.test_contracts.test_finance_currency_authority import finance_client, signed
from tests.test_contracts.test_cert_D_orders_invoice_pdf import api_client

PATH = '/api/orders/invoice-tax'
OFF = {'label': '', 'rate_percent': None}
VAT = {'label': 'VAT', 'rate_percent': 20}


@pytest.fixture
def platform_headers(review_db):
    review_db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    review_db.commit()
    return signed('admin')


@pytest.mark.parametrize('role', ['viewer', 'operator'])
def test_tax_setting_denies_non_admins(finance_client, review_db, role):
    client, _ = finance_client
    review_db.execute(text('UPDATE users SET role=:role WHERE id=2'), {'role': role})
    review_db.commit()
    headers = signed('manager')
    assert client.get(PATH, headers=headers).status_code == 403
    assert client.put(PATH, headers=headers, json=VAT).status_code == 403


@pytest.mark.parametrize('method,body,action', [
    ('GET', None, 'view'),
    ('PUT', {**VAT, 'rate_percent': 10}, 'change'),
    ('PUT', OFF, 'change'),
])
def test_org_admin_cannot_read_or_change_tax(finance_client, platform_headers, method, body, action):
    client, _ = finance_client
    assert client.put(PATH, headers=platform_headers, json=VAT).status_code == 200
    result = client.request(method, PATH, headers=signed('foreign'), json=body)
    assert result.status_code == 403
    assert result.json()['detail'] == f'Only the platform administrator can {action} the invoice tax.'
    assert client.get(PATH, headers=platform_headers).json() == VAT


def test_delegated_settings_access_cannot_change_tax(finance_client, review_db):
    from core.models import SystemConfig
    client, _ = finance_client
    review_db.execute(text("UPDATE users SET group_id=NULL, role='operator' WHERE id=2"))
    review_db.merge(SystemConfig(key='rbac_permissions', value={'action_access': {'settings.edit': ['operator']}}))
    review_db.commit()
    result = client.put(PATH, headers=signed('manager'), json=VAT)
    assert result.status_code == 403


def test_tax_setting_is_global_and_audited(finance_client, review_db, platform_headers):
    client, issue = finance_client
    headers = platform_headers
    reader = issue(['read'])
    assert client.get(PATH, headers=reader).json() == OFF
    assert client.put(PATH, headers=reader, json=VAT).status_code == 403
    saved = {'label': 'VAT', 'rate_percent': 8.125}
    assert client.put(PATH, headers=headers, json={**saved, 'label': ' VAT '}).json() == saved
    assert client.get('/api/v1/orders/invoice-tax', headers=headers).json() == saved
    assert client.put(PATH, headers=headers, json=OFF).json() == OFF
    assert client.get(PATH, headers=headers).json() == OFF
    assert review_db.execute(text("SELECT count(*) FROM system_config WHERE key='invoice_tax'")).scalar() == 0
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='finance.invoice_tax_updated'")).scalar() == 2


@pytest.mark.parametrize('changes', [
    {'rate_percent': rate} for rate in [0, -1, 51, 8.1234, 'abc', '20', True, None]
] + [
    {'label': label} for label in ['', '  ', 'x' * 21, 'V\nAT', 'VAT\r', 'V\x00AT', 'VAT \U0001F9D1']
] + [{'extra': True}])
def test_invalid_tax_refused_without_changing_setting(finance_client, platform_headers, changes):
    client, _ = finance_client
    headers = platform_headers
    assert client.put(PATH, headers=headers, json=VAT).status_code == 200
    result = client.put(PATH, headers=headers, json={**VAT, **changes})
    assert result.status_code == 422
    assert isinstance(result.json()['detail'], str)
    assert client.get(PATH, headers=headers).json() == VAT


def invoice_text(client, **order):
    response = client.post('/api/orders', json={'order_number': 'Tax example', 'platform_fees': 9,
                                              'payment_fees': 3, 'shipping_cost': 7, **order})
    assert response.status_code == 200, response.text
    response = client.get(f"/api/orders/{response.json()['id']}/invoice.pdf")
    assert response.status_code == 200, response.text
    content = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
    assert content.count('Invoice Total:') == 1
    assert 'Page 1/1' in content
    assert all(label not in content for label in ('Platform Fees', 'Payment Fees', 'Shipping (cost)', 'Cost', 'Profit'))
    return ' '.join(content.split())


@pytest.mark.usefixtures('pro_license')
def test_no_tax_line_by_default(api_client):
    client, _ = api_client
    assert 'Includes' not in invoice_text(client, revenue=120)


@pytest.mark.usefixtures('pro_license')
@pytest.mark.parametrize('label,rate,currency,order,tax,total', [
    ('VAT', 20, None, {'revenue': 120, 'shipping_charged': 5}, '20.00', '120.00'),
    ('Sales tax', 8.25, 'USD', {'revenue': 108.25}, 'USD 8.25', 'USD 108.25'),
    ('消費税', 10, 'JPY', {'revenue': 1100}, 'JPY 100', 'JPY 1,100'),
    ('VAT', 20, None, {'revenue': None}, 'Not recorded', 'Not recorded'),
    ('VAT', 20, None, {'revenue': 0}, '0.00', '0.00'),
    ('VAT', 20, None, {'items': [{'product_id': 101, 'quantity': 9}], 'shipping_charged': 7.5}, '20.00', '120.00'),
    ('VAT', 20, None, {'revenue': 0.025}, '0.01', '0.03'),
    ('W' * 20, 50, None, {'revenue': 150}, '50.00', '150.00'),
    ('Tax {nb}', 8.125, None, {'revenue': 120}, '9.02', '120.00'),
    # One rounding only: the division keeps the cents on a very large total.
    ('VAT', 50, None, {'revenue': 1e27}, '333,333,333,333,333,333,333,333,333.33', '1,000,000,000,000,000,000,000,000,000.00'),
])
def test_pdf_included_tax(api_client, review_db, label, rate, currency, order, tax, total):
    client, identity = api_client
    if currency:
        review_db.execute(text("INSERT INTO finance_currency_settings(owner_scope,owner_key,currency) "
                               "VALUES ('org',1,:currency)"), {'currency': currency})
        review_db.commit()
    identity.update(role='admin', group_id=None)
    assert client.put(PATH, json={'label': label, 'rate_percent': rate}).status_code == 200
    identity.update(role='operator', group_id=1)
    content = invoice_text(client, **order)
    assert content.count('Includes') == 1
    # A very wide amount touches its label in the extracted text: compare without spaces.
    expected = f'Includes {label} ({rate}%): {tax} Invoice Total: {total}'
    assert expected.replace(' ', '') in content.replace(' ', '')
