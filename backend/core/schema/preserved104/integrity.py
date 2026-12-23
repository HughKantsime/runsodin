"""Closed 104 restore sources: verified 090 base plus the complete released inventory.

Materialize an isolated private bundle; never import current runtime sources.
Written by ops/database_parity/freeze_preserved_bundle.py.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile

MANIFEST_SHA256 = 'c87e7423fd2a4025e445c97abafb53ac730797a1fbc337ac6c483f50a0add2f0'
PROFILE = 'restore-104'
SOURCE_COMMIT = 'f4e33a4b02633a4613cd3e3932da22b8c9f5b693'
ERA_MIGRATION = 'python:104-timelapse-removal'
_MATERIALIZED = None


class Preserved104Error(RuntimeError):
    pass


def _check_metadata(manifest, base_manifest):
    """The pin proves these bytes; this states what the bytes must mean."""
    if manifest.get('profile') != PROFILE or manifest.get('source_commit') != SOURCE_COMMIT:
        raise Preserved104Error('Preserved104 manifest provenance differs')
    if set(manifest.get('ledger_ids') or ()) != set(base_manifest['ledger_ids']) | {'python:091-timelapse-frame-retirement', 'python:092-timelapse-publication-recovery', 'python:093-print-started-alert', 'python:094-plug-energy-open', 'python:095-ams-reported-units', 'python:096-power-unsent', 'python:097-store-orders', 'python:098-power-attested', 'python:099-timelapse-archive', 'python:100-library-folders', 'python:101-ams-drying', 'python:102-timelapse-original', 'python:103-printer-firmware', 'python:104-timelapse-removal'}:
        raise Preserved104Error('Preserved104 manifest ledger differs')
    if manifest.get('sql_paths') != sorted(n for n in manifest['sources'] if n.endswith('.sql')):
        raise Preserved104Error('Preserved104 manifest SQL inventory differs')


def check_package(base=None):
    global _MATERIALIZED
    base = Path(base) if base is not None else Path(__file__).resolve().parent
    if base.is_symlink() or not base.is_dir():
        raise Preserved104Error('Preserved104 package directory is unsafe')
    raw = (base / 'manifest.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise Preserved104Error('Preserved104 manifest differs')
    manifest = json.loads(raw)
    source = base.parent / 'preserved090' / 'integrity.py'
    spec = importlib.util.spec_from_file_location('_odin_preserved090_integrity', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        original, original_manifest = module.check_package()
    except Exception as exc:
        raise Preserved104Error('Preserved104 base integrity differs') from exc
    _check_metadata(manifest, original_manifest)
    overlay = base / 'overlay'
    expected_overlay = set(manifest['sources']) - set(original_manifest['sources'])
    expected_overlay.update(n for n, h in manifest['sources'].items()
                            if original_manifest['sources'].get(n) != h)
    actual = {p.relative_to(overlay).as_posix() for p in overlay.rglob('*') if p.is_file()}
    if actual != expected_overlay:
        raise Preserved104Error('Preserved104 overlay inventory differs')
    for name in actual:
        path = overlay / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != manifest['sources'][name]:
            raise Preserved104Error('Preserved104 overlay integrity differs')
    if _MATERIALIZED is None:
        _MATERIALIZED = tempfile.TemporaryDirectory(prefix='odin-preserved104-sources-')
        bundle = Path(_MATERIALIZED.name) / 'bundle'
        shutil.copytree(original, bundle)
        shutil.copytree(overlay, bundle, dirs_exist_ok=True)
    bundle = Path(_MATERIALIZED.name) / 'bundle'
    for name, digest in manifest['sources'].items():
        path = bundle / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise Preserved104Error('Preserved104 materialized source differs')
    return bundle, manifest
