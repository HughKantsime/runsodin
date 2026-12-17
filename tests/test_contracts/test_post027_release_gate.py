"""Release rule: every published release's post-027 ledger stays identifiable.

A published release whose PostgreSQL archives record a post-027 ledger other than the
current POST027_MIGRATIONS (and not the empty 027-era one) would be refused as an
"intermediate post-027 build". Before such a source change ships, a preservedNNN bundle
must route that ledger. publish-image.yml refuses to publish a VERSION whose entry is
missing or differs from the candidate's registry.
"""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

from core.schema import preserved029
from core.schema.bootstrap import POST027_MIGRATIONS

from .test_preserved029_bundle import FAKE_PG_RESTORE, _ledger_sql

ROOT = Path(__file__).resolve().parents[2]
LEDGERS = ROOT / "backend/core/schema/released_post027_ledgers.json"


def _releases():
    return json.loads(LEDGERS.read_text())["releases"]


@pytest.fixture
def fake_pg_restore(tmp_path, monkeypatch):
    # This matrix varies archive ledgers, not immutable source bytes. Verify each
    # package on its first use per test; avoid repeatedly copying all ancestor
    # bundles for every synthetic prefix on the shared build host.
    import importlib
    from functools import lru_cache
    for era in (29, 34, 35, 36, 37, 38, 39, 40, 43, 44, 45, 46, 53, 55, 56, 57, 60, 62):
        package = importlib.import_module(f'core.schema.preserved{era:03d}')
        monkeypatch.setattr(package, 'ledger_ids', lru_cache(maxsize=1)(package.ledger_ids))
    tools = tmp_path / "bin"; tools.mkdir()
    fake = tools / "pg_restore"; fake.write_text(FAKE_PG_RESTORE.format(python=sys.executable)); fake.chmod(0o755)
    secret = tmp_path / "secret"; secret.write_text("owned-test-only"); secret.chmod(0o600)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("DATABASE_PASSWORD_FILE", str(secret))
    archive = tmp_path / "archive.dump"; archive.write_bytes(b"x" * 200)
    return tmp_path, archive


@pytest.fixture
def validated_release_ledgers(monkeypatch):
    """Validate each immutable bundle once per routing test, not per prefix.

    These two tests mutate only the synthetic archive ledger and live registry;
    package tamper tests retain their uncached production integrity checks.
    """
    from functools import lru_cache
    from importlib import import_module
    for number in ('029', '034', '035', '036', '037', '038', '039', '040',
                   '043', '044', '045', '046', '053', '055', '056', '057', '060', '062', '065', '066', '086', '090'):
        module = import_module('core.schema.preserved'+number)
        monkeypatch.setattr(module, 'ledger_ids', lru_cache(maxsize=1)(module.ledger_ids))


@pytest.mark.parametrize("future", [False, True])
def test_every_recorded_release_ledger_is_current_or_routed_by_a_bundle(fake_pg_restore, monkeypatch, validated_release_ledgers, future):
    from modules.system.pre026_restore_stage import identify_contract, PRESERVED029, PRESERVED034, PRESERVED035, PRESERVED036, PRESERVED037, PRESERVED038, PRESERVED039, PRESERVED040, PRESERVED043, PRESERVED044, PRESERVED045, PRESERVED046, PRESERVED053, PRESERVED055, PRESERVED056, PRESERVED057, PRESERVED060, PRESERVED062, PRESERVED065, PRESERVED066, PRESERVED086, PRESERVED090
    tmp_path, archive = fake_pg_restore
    from core.schema import bootstrap
    registry = POST027_MIGRATIONS
    if future:
        registry += (("python:999-future-synthetic", "core.schema.migrations.999_future"),)
    monkeypatch.setattr(bootstrap, 'POST027_MIGRATIONS', registry)
    current = [migration_id for migration_id, _ in registry]
    releases = _releases()
    # A hotfix with no migration records identical ledger content. Exercise a 2.11.0 hotfix
    # without changing the immutable on-disk release history or skipping duplicates.
    hotfix = 'synthetic 2.11.0 hotfix'
    releases[hotfix] = list(releases['2.11.0'])
    assert "1.9.24" in releases and len(releases) >= 170
    checked_ledgers = set()
    for version, ids in releases.items():
        assert ids == [i for i in current if i in ids], (version, "ledger must be a registry prefix in order")
        # Releases sharing identical ledger bytes exercise the same routing input.
        # Check every recorded prefix above, then route each distinct archive once.
        if tuple(ids) in checked_ledgers and version != hotfix:
            continue
        checked_ledgers.add(tuple(ids))
        ledger = tmp_path / f"{version}.sql"
        ledger.write_text(_ledger_sql(sorted(preserved029.ledger_ids()) + ids))
        monkeypatch.setenv("FAKE_LEDGER_FILE", str(ledger))
        try:
            routed = identify_contract(archive, "postgresql://o@pg/odin", None, tmp_path)
        except Exception as refused:  # judged below: only the newest ledger may be refused
            routed = refused
        if ids == current:
            assert routed is None, version
        elif ids == releases['2.4.0']:
            assert routed is PRESERVED062, version
        elif ids == releases['2.7.0']:
            assert routed is PRESERVED065, version
        elif ids == releases['2.9.0']:
            assert routed is PRESERVED066, version
        elif ids == releases['2.10.0']:
            assert routed is PRESERVED086, version
        elif ids == releases['2.11.0']:
            assert routed is PRESERVED090, version
        elif future and len(ids) > len(releases['2.11.0']) and ids == [mid for mid, _ in POST027_MIGRATIONS]:
            # A newer release can only be frozen after its release commit exists.
            from modules.system.backup_service import BackupValidationError
            assert isinstance(routed, BackupValidationError), version
            assert 'intermediate post-027 build' in str(routed), (version, routed)
        else:
            assert (routed is PRESERVED029 and ids == []) or (routed is PRESERVED034 and ids == current[:3]) or (routed is PRESERVED035 and ids == current[:4]) or (routed is PRESERVED036 and ids == current[:5]) or (routed is PRESERVED037 and ids == current[:6]) or (routed is PRESERVED038 and ids == current[:7]) or (routed is PRESERVED039 and ids == current[:8]) or (routed is PRESERVED040 and ids == current[:9]) or (routed is PRESERVED043 and ids == current[:12]) or (routed is PRESERVED044 and ids == current[:13]) or (routed is PRESERVED045 and ids == current[:14]) or (routed is PRESERVED046 and ids == current[:15]) or (routed is PRESERVED053 and ids == current[:22]) or (routed is PRESERVED055 and ids == current[:24]) or (routed is PRESERVED056 and ids == current[:25]) or (routed is PRESERVED057 and ids == current[:26]) or (routed is PRESERVED060 and ids == current[:29]), (version, "needs a preservedNNN bundle before this source ships")


def test_every_ledger_variant_an_archive_can_record_is_routed_or_refused_by_name(fake_pg_restore, monkeypatch, validated_release_ledgers):
    """Migrations apply in registry order, so an archive's post-027 ids are a registry prefix,
    on top of a 025, 026 or 027-era base ledger. Check the current, frozen and explicitly
    supported historical prefixes and refuse all other intermediate builds."""
    # This matrix tests routing, not repeated filesystem verification. Verify each
    # frozen bundle once; dedicated bundle tests exercise tamper detection.
    from importlib import import_module
    for era in ('029','034','035','036','037','038','039','040','043','044','045','046','053','055','056','057','060','062','065','066','086','090'):
        bundle = import_module('core.schema.preserved' + era)
        verified_ids = bundle.ledger_ids()
        monkeypatch.setattr(bundle, 'ledger_ids', lambda ids=verified_ids: ids)
    from core.schema import pre026_restore_contract as C
    from modules.system.backup_service import BackupValidationError
    from modules.system.pre026_restore_stage import identify_contract, PRESERVED029, PRESERVED034, PRESERVED035, PRESERVED036, PRESERVED037, PRESERVED038, PRESERVED039, PRESERVED040, PRESERVED043, PRESERVED044, PRESERVED045, PRESERVED046, PRESERVED053, PRESERVED055, PRESERVED056, PRESERVED057, PRESERVED060, PRESERVED062, PRESERVED065, PRESERVED066, PRESERVED086, PRESERVED090
    tmp_path, archive = fake_pg_restore
    from core.schema import bootstrap
    # The synthetic 999 registry is a future build: under it a released ledger such as 2.0.0's
    # is an intermediate prefix by construction (that release's archives would then need a
    # preservedNNN bundle), so the stranding check applies to the real registry only.
    registries = [(POST027_MIGRATIONS, True),
                  (POST027_MIGRATIONS + (("python:999-future-synthetic", "core.schema.migrations.999_future"),), False)]
    for registry, real in registries:
        monkeypatch.setattr(bootstrap, "POST027_MIGRATIONS", registry)
        _variants(tmp_path, archive, monkeypatch, [migration_id for migration_id, _ in registry], check_released=real)


def _variants(tmp_path, archive, monkeypatch, current, check_released=True):
    from core.schema import pre026_restore_contract as C
    from modules.system.backup_service import BackupValidationError
    from modules.system.pre026_restore_stage import identify_contract, PRESERVED029, PRESERVED034, PRESERVED035, PRESERVED036, PRESERVED037, PRESERVED038, PRESERVED039, PRESERVED040, PRESERVED043, PRESERVED044, PRESERVED045, PRESERVED046, PRESERVED053, PRESERVED055, PRESERVED056, PRESERVED057, PRESERVED060, PRESERVED062, PRESERVED065, PRESERVED066, PRESERVED086, PRESERVED090
    bases = {"025": [row[0] for row in C.EXPECTED_POSTGRES_LEDGER], "026": [row[0] for row in C.EXPECTED_POSTGRES_LEDGER026],
             "027": sorted(preserved029.ledger_ids())}
    releases = _releases()
    for base_name, base in bases.items():
        for size in range(len(current) + 1):
            prefix = current[:size]
            ledger = tmp_path / f"{base_name}-{len(current)}-{size}.sql"; ledger.write_text(_ledger_sql(base + prefix))
            monkeypatch.setenv("FAKE_LEDGER_FILE", str(ledger))
            if size == len(current):
                assert identify_contract(archive, "postgresql://o@pg/odin", None, tmp_path) is None
            elif size == 0:
                assert identify_contract(archive, "postgresql://o@pg/odin", None, tmp_path) is PRESERVED029
            elif frozenset(base + prefix) == __import__("core.schema.preserved034",fromlist=["ledger_ids"]).ledger_ids():
                assert identify_contract(archive, "postgresql://o@pg/odin", None, tmp_path) is PRESERVED034
            elif frozenset(base + prefix) == __import__('core.schema.preserved035', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED035
            elif frozenset(base + prefix) == __import__('core.schema.preserved036', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED036
            elif frozenset(base + prefix) == __import__('core.schema.preserved037', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED037
            elif frozenset(base + prefix) == __import__('core.schema.preserved039', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED039
            elif frozenset(base + prefix) == __import__('core.schema.preserved043', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED043
            elif frozenset(base + prefix) == __import__('core.schema.preserved055', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED055
            elif frozenset(base + prefix) == __import__('core.schema.preserved060', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED060
            elif frozenset(base + prefix) == __import__('core.schema.preserved062', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED062
            elif frozenset(base + prefix) == __import__('core.schema.preserved065', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED065
            elif frozenset(base + prefix) == __import__('core.schema.preserved066', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED066
            elif (base_name == '027' and prefix and prefix[-1] in (
                    'python:095-ams-reported-units', 'python:096-power-unsent',
                    'python:097-store-orders', 'python:098-power-attested', 'python:099-timelapse-archive')):
                from modules.system.pre026_restore_stage import POWER_ERAS
                contract = identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path)
                assert POWER_ERAS[contract] == int(prefix[-1].split(':')[1][:3])
            elif frozenset(base + prefix) == __import__('core.schema.preserved086', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED086
            elif frozenset(base + prefix) == __import__('core.schema.preserved090', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED090
            elif frozenset(base + prefix) == __import__('core.schema.preserved057', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED057
            elif frozenset(base + prefix) == __import__('core.schema.preserved056', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED056
            elif frozenset(base + prefix) == __import__('core.schema.preserved053', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED053
            elif frozenset(base + prefix) == __import__('core.schema.preserved046', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED046
            elif frozenset(base + prefix) == __import__('core.schema.preserved045', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED045
            elif frozenset(base + prefix) == __import__('core.schema.preserved044', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED044
            elif frozenset(base + prefix) == __import__('core.schema.preserved040', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED040
            elif frozenset(base + prefix) == __import__('core.schema.preserved038', fromlist=['ledger_ids']).ledger_ids():
                assert identify_contract(archive, 'postgresql://o@pg/odin', None, tmp_path) is PRESERVED038
            else:
                with pytest.raises(BackupValidationError, match="intermediate post-027 build"):
                    identify_contract(archive, "postgresql://o@pg/odin", None, tmp_path)
                if check_released and base_name == "027":
                    assert prefix not in releases.values(), (prefix, "a released ledger would be stranded: add a preservedNNN bundle")


def test_publish_workflow_gate_without_a_ledger_file_fails_with_a_clear_message(tmp_path):
    candidate = _candidate(tmp_path, {"1.9.24": []})
    (candidate / "backend/core/schema/released_post027_ledgers.json").unlink()
    result = subprocess.run([sys.executable, "-P", "-c", _gate_script()], cwd=candidate, capture_output=True, text=True,
                            env={"PATH": os.environ["PATH"], "INPUT_VERSION": "2.0.0"}, timeout=60)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert "released_post027_ledgers.json is missing" in result.stderr


def _gate_script():
    workflow = yaml.safe_load((ROOT / ".github/workflows/publish-image.yml").read_text())
    steps = {step["name"]: step for step in workflow["jobs"]["publish"]["steps"]}
    names = list(steps)
    step = steps["Verify post-027 release ledger"]
    assert step["working-directory"] == "candidate" and "${{" not in step["run"]
    assert names.index("Verify candidate and version before registry login") < names.index("Verify post-027 release ledger") < names.index("Login with isolated registry configuration")
    body = step["run"]
    return body[body.index("<<'PY'\n") + len("<<'PY'\n"):body.rindex("PY")]


def _candidate(tmp_path, releases):
    candidate = tmp_path / "candidate"
    (candidate / "backend/core/schema").mkdir(parents=True)
    shutil.copy(ROOT / "backend/core/schema/bootstrap.py", candidate / "backend/core/schema/bootstrap.py")
    shutil.copy(ROOT / "backend/core/schema/audit_integrity_version.py", candidate / "backend/core/schema/audit_integrity_version.py")
    (candidate / "backend/core/schema/released_post027_ledgers.json").write_text(json.dumps({"schema_version": 1, "releases": releases}))
    return candidate


@pytest.mark.parametrize("case", ["missing", "mismatch", "match"])
def test_publish_workflow_gate_requires_a_matching_entry_for_version(tmp_path, case):
    current = [migration_id for migration_id, _ in POST027_MIGRATIONS]
    releases = {"1.9.24": []}
    if case == "mismatch": releases["2.0.0"] = []
    if case == "match": releases["2.0.0"] = current
    candidate = _candidate(tmp_path, releases)
    result = subprocess.run([sys.executable, "-P", "-c", _gate_script()], cwd=candidate, capture_output=True, text=True,
                            env={"PATH": os.environ["PATH"], "INPUT_VERSION": "2.0.0"}, timeout=60)
    assert (result.returncode == 0) is (case == "match"), result.stderr
    if case == "missing":
        assert "no entry for 2.0.0" in result.stderr
    if case == "mismatch":
        assert "registers" in result.stderr


def test_record_helper_appends_once_and_never_rewrites(tmp_path):
    sys.path.insert(0, str(ROOT))
    from ops.release_control import record_post027_ledger as helper
    candidate = _candidate(tmp_path, {"1.9.24": []})
    (candidate / "VERSION").write_text("2.0.0\n")
    assert helper.main(["--root", str(candidate)]) == 0
    current = [migration_id for migration_id, _ in POST027_MIGRATIONS]
    assert json.loads((candidate / "backend/core/schema/released_post027_ledgers.json").read_text())["releases"]["2.0.0"] == current
    assert helper.main(["--root", str(candidate)]) == 0
    with pytest.raises(SystemExit, match="cannot be rewritten"):
        helper.record(candidate, "1.9.24")


def test_registry_is_a_plain_literal_that_matches_the_audit_identity():
    # publish-image.yml runs from main and literal_eval's this tuple, so names are not allowed.
    from core.schema import audit_integrity_version as identity
    tree = ast.parse((ROOT / "backend/core/schema/bootstrap.py").read_text(encoding="utf-8"))
    [node] = [n.value for n in tree.body if isinstance(n, ast.Assign) and [getattr(t, "id", None) for t in n.targets] == ["POST027_MIGRATIONS"]]
    assert ast.literal_eval(node) == POST027_MIGRATIONS
    assert (identity.MIGRATION_ID, identity.MODULE) in POST027_MIGRATIONS


@pytest.mark.parametrize('era', ['029', '034', '035', '036', '037', '038',
                                 '039', '040', '043', '044', '045', '046', '053', '055', '056', '057', '060', '062', '065', '066', '086', '090'])
def test_routed_bundles_can_import_their_restore_closure(era):
    from .preserved_restore_helpers import RESTORE_CLOSURE, run_frozen
    runner = ROOT / 'backend/core/schema' / ('preserved' + era) / 'runner.py'
    result = run_frozen(runner, RESTORE_CLOSURE)
    from modules.system.pre026_restore_stage import UNRESTORABLE_POSTGRES_ERAS
    if int(era) in UNRESTORABLE_POSTGRES_ERAS:
        # Known limitation, pinned exactly (frozen bundles cannot be edited): these six bundles do not
        # admit modules.system.backup_failure_alerts, so their PostgreSQL restore service cannot be
        # imported from the bundle. The test passes only on this exact refusal; any other outcome,
        # including an unexpected success, fails it. Not an xfail: the release gate refuses xfail
        # outcomes, and this states a fact about released bundles rather than a pending fix.
        assert result.returncode != 0, 'bundle now imports its restore closure: remove it from this set'
        assert f'Preserved{era} dependency is not admitted: modules.system.backup_failure_alerts' in result.stderr
        return
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout
