"""Organization settings and attempt values. Callers own authorization and locks."""
import json
import re
import unicodedata
from datetime import date
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

from core.traceability import now, one, rows

# A section includes its related evidence, e.g. hiding operators also hides IDs.
SECTIONS = {
    'file': ('file',),
    'model_revision': ('model_revision',),
    'printer': ('printer', 'printer_serial'),
    'nozzle': ('nozzle',),
    'filament': ('filament', 'attempt_material_evidence'),
    'slicer_settings': ('slicer_settings', 'slicer_filaments'),
    'timestamps': ('timestamps',),
    'operators': ('operators', 'operator_ids'),
    'timelapses': ('timelapses',),
    'provenance': ('provenance',),
}


def layout(db, owner):
    row = one(db, 'SELECT sections FROM traceability_certificate_layouts WHERE owner_id=:owner', owner=owner)
    return json.loads(row['sections']) if row else None


def definitions(db, owner):
    fields = rows(db, '''SELECT field_key AS key,label,kind,choices,required,retired
        FROM traceability_field_definitions WHERE owner_id=:owner ORDER BY position''', owner=owner)
    for field in fields:
        field['choices'] = json.loads(field['choices']) if field['choices'] else None
        field['required'] = bool(field['required'])
        field['retired'] = bool(field['retired'])
    return fields


def settings(db, owner):
    return {'org_id': owner, 'fields': definitions(db, owner), 'layout': layout(db, owner)}


def _check_characters(value, message, *, multiline=False):
    for char in value:
        if multiline and char == '\n':
            continue
        category = unicodedata.category(char)
        if category.startswith('C') or category in ('Zl', 'Zp'):
            raise HTTPException(422, message)


def _label(value):
    _check_characters(value, 'A label cannot contain control characters')
    value = value.strip()
    if not 1 <= len(value) <= 80:
        raise HTTPException(422, 'A field needs a label of 1 to 80 characters')
    return value


def update_settings(db, before, fields, sections, reset_layout=False):
    owner = before['org_id']
    if len(fields) > 200:
        raise HTTPException(422, 'At most 200 fields including retired ones')
    if sum(not f.retired for f in fields) > 30:
        raise HTTPException(422, 'At most 30 fields in use')
    if sections is not None:
        if reset_layout:
            raise HTTPException(422, 'Choose a layout or reset it, not both')
        for section in sections:
            if section not in SECTIONS:
                raise HTTPException(422, 'Unknown certificate section: ' + section)
        if len(set(sections)) != len(sections):
            raise HTTPException(422, 'Choose each certificate section only once')
    previous = {f['key']: f for f in before['fields']}
    used = {r['field_key'] for r in rows(db,
        'SELECT DISTINCT field_key FROM traceability_field_values WHERE owner_id=:owner', owner=owner)}
    params = {'owner': owner, 'org': owner or None}
    for position, field in enumerate(fields):
        key = field.key
        if key is not None:
            old = previous.pop(key, None)
            if not old:
                raise HTTPException(404, 'This field is no longer in use')
            if key in used and field.kind != old['kind']:
                raise HTTPException(409, 'The type of a field that already has values cannot be changed. Retire it and add a new field.')
        else:
            key = uuid4().hex
        label = _label(field.label)
        choices = None
        if field.kind == 'choice':
            for option in field.choices or []:
                _check_characters(option, 'An option cannot contain control characters')
            options = [v.strip() for v in field.choices or []]
            if not 2 <= len(options) <= 30 or len(set(options)) != len(options):
                raise HTTPException(422, 'A choice field needs 2 to 30 options')
            if any(not 1 <= len(v) <= 80 for v in options):
                raise HTTPException(422, 'Each option needs 1 to 80 characters')
            choices = json.dumps(options, ensure_ascii=False)
        db.execute(text('''INSERT INTO traceability_field_definitions
            (owner_id,org_id,field_key,label,kind,choices,required,position,retired)
            VALUES(:owner,:org,:key,:label,:kind,:choices,:required,:position,:retired)
            ON CONFLICT(owner_id,field_key) DO UPDATE SET label=excluded.label,kind=excluded.kind,
            choices=excluded.choices,required=excluded.required,position=excluded.position,retired=excluded.retired'''),
            {**params, 'key':key, 'label':label, 'kind':field.kind, 'choices':choices, 'required':int(field.required),
             'position':position, 'retired':int(field.retired)})
    if used.intersection(previous):
        raise HTTPException(409, 'A field that has values cannot be removed. Retire it instead.')
    for key in previous:
        db.execute(text('DELETE FROM traceability_field_definitions WHERE owner_id=:owner AND field_key=:key'),
                   {'owner':owner, 'key':key})
    if reset_layout:
        db.execute(text('DELETE FROM traceability_certificate_layouts WHERE owner_id=:owner'), {'owner':owner})
    elif sections is not None:
        db.execute(text('''INSERT INTO traceability_certificate_layouts(owner_id,org_id,sections)
            VALUES(:owner,:org,:sections) ON CONFLICT(owner_id) DO UPDATE SET sections=excluded.sections'''),
            {**params, 'sections':json.dumps(sections)})
    return settings(db, owner)


def record_fields(db, job, retained):
    owner = job['charged_to_org_id'] or 0
    active = [] if retained['delivered_at'] else [f for f in definitions(db, owner) if not f['retired']]
    values = rows(db, '''SELECT v.field_key AS key,v.label,v.kind AS type,v.value,v.entered_by,v.entered_at
        FROM traceability_field_values v LEFT JOIN traceability_field_definitions d
        ON d.owner_id=v.owner_id AND d.field_key=v.field_key
        WHERE v.job_id=:job AND v.attempt=:attempt AND v.owner_id=:owner ORDER BY d.position,v.field_key''',
        job=job['id'], attempt=retained['attempt'], owner=owner)
    filled = {v['key'] for v in values}
    missing = [f['label'] for f in active if f['required'] and f['key'] not in filled]
    return {'custom_fields':values, 'custom_fields_missing':missing, 'custom_field_definitions':active}


def _validate(field, value):
    kind = field['kind']
    prefix = field['label'] + ': '
    if isinstance(value, str):
        _check_characters(value, prefix + 'remove control characters', multiline=kind == 'text')
    if kind == 'number':
        number = str(value)
        if len(number) > 40:
            raise HTTPException(422, prefix + 'enter a number of at most 40 characters')
        if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', number):
            raise HTTPException(422, prefix + 'enter a number')
        return number
    if kind == 'date':
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(422, prefix + 'enter a date as YYYY-MM-DD') from None
    if kind == 'choice' and value not in field['choices']:
        raise HTTPException(422, prefix + 'choose one of the listed options')
    if kind == 'text':
        if not isinstance(value, str) or len(value) > 500:
            raise HTTPException(422, prefix + 'at most 500 characters')
        if not value.strip():
            raise HTTPException(422, prefix + 'enter text or clear the field')
    return value


def enter_values(db, job, retained, user_id, values):
    if retained['delivered_at']:
        raise HTTPException(409, 'Delivered record is locked')
    current = record_fields(db, job, retained)
    active = {f['key']:f for f in current['custom_field_definitions']}
    saved = {v['key']:v['value'] for v in current['custom_fields']}
    params = {'job':job['id'], 'attempt':retained['attempt'], 'owner':job['charged_to_org_id'] or 0}
    changed = []
    for key, value in values.items():
        if key not in active:
            raise HTTPException(404, 'This field is no longer in use')
        field = active[key]
        value = _validate(field, value) if value is not None else None
        if value == saved.get(key):
            continue
        changed.append(key)
        if value is None:
            db.execute(text('''DELETE FROM traceability_field_values
                WHERE job_id=:job AND attempt=:attempt AND field_key=:key AND owner_id=:owner'''), {**params, 'key':key})
        else:
            db.execute(text('''INSERT INTO traceability_field_values
                (job_id,attempt,owner_id,field_key,label,kind,value,entered_by,entered_at)
                VALUES(:job,:attempt,:owner,:key,:label,:kind,:value,:user,:at)
                ON CONFLICT(job_id,attempt,field_key) DO UPDATE SET label=excluded.label,kind=excluded.kind,
                value=excluded.value,entered_by=excluded.entered_by,entered_at=excluded.entered_at'''),
                {**params, 'key':key, 'label':field['label'], 'kind':field['kind'], 'value':value, 'user':user_id, 'at':now()})
    return changed
