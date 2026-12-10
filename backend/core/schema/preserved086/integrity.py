"""Closed 086 restore sources: verified 066 base plus the complete released inventory.

Materialize an isolated private bundle; never import current runtime sources.
Written by ops/database_parity/freeze_preserved_bundle.py.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile

MANIFEST_SHA256 = 'a9b090aafdce8a000fc648ef4e6c4f2afa5cde415c5c8b96759c05503dd0ad4c'
PROFILE = 'restore-086'
SOURCE_COMMIT = '0a36ed934a0f0072fedf380558a114e9b49802f9'
ERA_MIGRATION = 'python:086-plate-clear-gate'
_MATERIALIZED = None


class Preserved086Error(RuntimeError):
    pass


def _check_metadata(manifest, base_manifest):
    """The pin proves these bytes; this states what the bytes must mean."""
    if manifest.get('profile') != PROFILE or manifest.get('source_commit') != SOURCE_COMMIT:
        raise Preserved086Error('Preserved086 manifest provenance differs')
    if set(manifest.get('ledger_ids') or ()) != set(base_manifest['ledger_ids']) | {'python:067-printer-offline-alert', 'python:068-maintenance-intervals', 'python:069-alert-send-claims', 'python:070-printer-delete-history', 'python:071-spool-weight-readings', 'python:072-filament-record', 'python:073-spoolman-filament-id', 'python:074-open-catalogue', 'python:075-custom-fields', 'python:076-spool-tags', 'python:077-label-designs', 'python:078-job-not-before-printer-bed-clear', 'python:079-slicer-arrival', 'python:080-first-layer-done-alert', 'python:081-serial-sequences', 'python:082-automation-hooks', 'python:083-label-subject', 'python:084-serial-packing', 'python:085-printer-reservations', 'python:086-plate-clear-gate'}:
        raise Preserved086Error('Preserved086 manifest ledger differs')
    if manifest.get('sql_paths') != sorted(n for n in manifest['sources'] if n.endswith('.sql')):
        raise Preserved086Error('Preserved086 manifest SQL inventory differs')


def check_package(base=None):
    global _MATERIALIZED
    base = Path(base) if base is not None else Path(__file__).resolve().parent
    if base.is_symlink() or not base.is_dir():
        raise Preserved086Error('Preserved086 package directory is unsafe')
    raw = (base / 'manifest.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise Preserved086Error('Preserved086 manifest differs')
    manifest = json.loads(raw)
    source = base.parent / 'preserved066' / 'integrity.py'
    spec = importlib.util.spec_from_file_location('_odin_preserved066_integrity', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        original, original_manifest = module.check_package()
    except Exception as exc:
        raise Preserved086Error('Preserved086 base integrity differs') from exc
    _check_metadata(manifest, original_manifest)
    overlay = base / 'overlay'
    expected_overlay = set(manifest['sources']) - set(original_manifest['sources'])
    expected_overlay.update(n for n, h in manifest['sources'].items()
                            if original_manifest['sources'].get(n) != h)
    actual = {p.relative_to(overlay).as_posix() for p in overlay.rglob('*') if p.is_file()}
    if actual != expected_overlay:
        raise Preserved086Error('Preserved086 overlay inventory differs')
    for name in actual:
        path = overlay / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != manifest['sources'][name]:
            raise Preserved086Error('Preserved086 overlay integrity differs')
    if _MATERIALIZED is None:
        _MATERIALIZED = tempfile.TemporaryDirectory(prefix='odin-preserved086-sources-')
        bundle = Path(_MATERIALIZED.name) / 'bundle'
        shutil.copytree(original, bundle)
        shutil.copytree(overlay, bundle, dirs_exist_ok=True)
    bundle = Path(_MATERIALIZED.name) / 'bundle'
    for name, digest in manifest['sources'].items():
        path = bundle / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise Preserved086Error('Preserved086 materialized source differs')
    return bundle, manifest
