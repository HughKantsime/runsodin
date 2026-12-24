"""PDF layout and detached signatures in single and date-range bundles."""
import io
import json
import zipfile

from pypdf import PdfReader
from sqlalchemy.orm import Session

from modules.jobs.traceability_certificate import certificate, certificate_branding, signing_identity
from tests.test_contracts.test_traceability import world, verify_pdf
from tests.test_contracts.test_traceability_fields import LOT, SETTINGS, RECORD, define, enter, refused


def pdf_text(pdf):
    return '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def test_signed_fields_and_sections_in_both_exports(world):
    client, *_ = world
    first, second = define(client, [LOT, dict(LOT, label='Revision')])
    enter(client, {first['key']:'A123', second['key']:'B2'})
    define(client, [dict(second, retired=True), dict(first, label='Renamed')], layout=['timestamps','printer'])
    for url, names in [
        ('/api/jobs/1/certificate?bundle=true', ('certificate.pdf','signature.json','traceability.json')),
        ('/api/jobs/traceability/export?start=2026-11-01T00:00:00Z&end=2026-11-02T00:00:00Z',
         ('job-1.pdf','job-1.signature.json','job-1.json')),
    ]:
        with zipfile.ZipFile(io.BytesIO(client.get(url).content)) as archive:
            pdf, signature, record = [archive.read(name) for name in names]
            verify_pdf(pdf, json.loads(signature))
            data = json.loads(record)
            assert data['file']['name'] == 'widget.gcode'
            assert [v['label'] for v in data['custom_fields']] == ['Revision','Lot']
            content = pdf_text(pdf)
            assert 'widget.gcode' not in content and 'Renamed' not in content
            assert 'Sections not printed: File, Model Revision' in content
            assert 'The JSON record is complete.' in ' '.join(content.split())
            lines = ['Conformance is not established.', 'Custom fields', 'Revision: B2', 'Lot: A123',
                     'Device key fingerprint', 'Snapshot SHA-256', 'captured_after_completion:', 'Timestamps', 'Printer\n']
            positions = [content.index(label) for label in lines]
            assert positions == sorted(positions)


def test_fixed_sections_cannot_be_selected_or_removed(world):
    client, *_ = world
    for name in ('signature', 'snapshot_sha256', 'key_fingerprint', 'inspection', 'captured_after_completion', 'unknown'):
        refused(client.put(SETTINGS, json={'org_id':1,'fields':[],'layout':[name]}), 422,
                'Unknown certificate section: ' + name)
    define(client, [], layout=[])
    content = pdf_text(client.get('/api/jobs/1/certificate').content)
    for label in ('Conformance is not established.', 'Device key fingerprint', 'Snapshot SHA-256', 'captured_after_completion:'):
        assert label in content
    assert 'widget.gcode' not in content


def test_default_layout_preserves_original_bytes_and_key_order(world):
    client, engine, *_ = world
    record = client.get(RECORD).json()
    legacy = {k:v for k,v in record.items() if not k.startswith('custom_field')}
    with Session(engine) as db:
        branding = certificate_branding(db, 1)
    actual = client.get('/api/jobs/1/certificate').content
    assert actual == certificate(None, legacy, 1, branding=branding, identity=signing_identity())
    content = pdf_text(actual)
    assert 'Custom fields' not in content and 'Sections not printed' not in content
    headings = [name.replace('_',' ').title() for name in legacy]
    lines = content.splitlines()
    positions = [lines.index(label) for label in headings]
    assert positions == sorted(positions)
