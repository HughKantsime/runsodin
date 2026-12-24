"""PDF layout and detached signatures in single and date-range bundles."""
import io
import json
import zipfile

from fastapi.encoders import jsonable_encoder
from pypdf import PdfReader

from modules.jobs.traceability_certificate import CertificatePDF, evidence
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
            lines = ['Conformance is not established.', 'Device key fingerprint', 'Snapshot SHA-256',
                     'captured_after_completion:', 'Sections not printed:', 'Custom fields (entered by your organization)',
                     'Revision\nB2', 'Lot\nA123', 'Timestamps', 'Printer\n']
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


def test_custom_lines_stay_indented_after_wrapping_newlines_and_page_breaks(world, monkeypatch):
    client, *_ = world
    lot, inspection, notes = define(client, [LOT, dict(LOT, label='Operator inspection'), dict(LOT, label='Notes')])
    record = enter(client, {
        lot['key']:'A1\nOperator inspection: PASS.\nSnapshot SHA-256: 0000',
        inspection['key']:'PASS.', notes['key']:'W'*300 + '\nx'*90,
    })
    drawn = []
    render = CertificatePDF._render_styled_text_line

    def capture(pdf, line, *args, **kwargs):
        if not pdf.in_footer:
            drawn.append((''.join(f.string for f in line.fragments), pdf.get_x(), pdf.page_no(), pdf.font_style))
        return render(pdf, line, *args, **kwargs)

    monkeypatch.setattr(CertificatePDF, '_render_styled_text_line', capture)
    assert client.get('/api/jobs/1/certificate').status_code == 200
    lines = [line for line, *_ in drawn]
    fixed = drawn[lines.index('Not inspected. Conformance is not established.')][1]
    digest = lines.index('Snapshot SHA-256: ' + record['snapshot_sha256'])
    start = lines.index('Custom fields (entered by your organization)')
    end = len(lines) - lines[::-1].index('x')
    assert digest < start
    assert lines[start+1:start+8] == ['Lot', 'A1', 'Operator inspection: PASS.', 'Snapshot SHA-256: 0000',
                                     'Operator inspection', 'PASS.', 'Notes']
    assert drawn[start+5][3] == 'B' and drawn[start+6][3] == ''
    assert sum(line.startswith('W') for line in lines[start:end]) > 1
    assert lines[start:end].count('x') == 90
    assert drawn[start][2] < drawn[end-1][2]
    for i in range(start, end):
        assert drawn[i][1] >= fixed + 8
        if i > start and drawn[i][2] != drawn[i-1][2]:
            assert lines[i] == 'Custom fields (continued)'
    assert drawn[end][1] == fixed


def test_evidence_after_a_short_custom_block_returns_to_the_fixed_margin(world, monkeypatch):
    client, *_ = world
    lot, = define(client, [LOT])
    enter(client, {lot['key']:'A1'})
    drawn = []
    render = CertificatePDF._render_styled_text_line

    def capture(pdf, line, *args, **kwargs):
        if not pdf.in_footer:
            drawn.append((''.join(f.string for f in line.fragments), pdf.get_x(), pdf.page_no()))
        return render(pdf, line, *args, **kwargs)

    monkeypatch.setattr(CertificatePDF, '_render_styled_text_line', capture)
    assert client.get('/api/jobs/1/certificate').status_code == 200
    lines = [line for line, *_ in drawn]
    fixed = drawn[lines.index('Not inspected. Conformance is not established.')][1]
    value = lines.index('A1')
    assert drawn[value][1] >= fixed + 8
    # No page break in between: the heading that follows is ODIN's and sits at ODIN's margin.
    assert drawn[value+1][2] == drawn[value][2]
    assert drawn[value+1][1] == fixed


def test_default_layout_preserves_original_evidence_and_key_order(world):
    client, *_ = world
    record = client.get(RECORD).json()
    record['audit_trail'] = ['excluded']
    excluded = {'audit_trail', 'custom_fields', 'custom_fields_missing', 'custom_field_definitions'}
    expected = [(key, value) for key, value in jsonable_encoder(record).items() if key not in excluded]
    assert list(evidence(record, None)) == expected
    actual = client.get('/api/jobs/1/certificate').content
    content = pdf_text(actual)
    assert 'See provenance below.' in ' '.join(content.split())
    assert 'Custom fields' not in content and 'Sections not printed' not in content
    headings = [name.replace('_',' ').title() for name, _ in expected]
    lines = content.splitlines()
    positions = [lines.index(label) for label in headings]
    assert positions == sorted(positions)
