import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def assert_stale_restore_cleanup(era, backups, temp_root):
    from modules.system import restore_artifacts

    work_name = f".odin-preserved{era}-" + "a" * 20
    child = restore_artifacts.journal_dir(backups) / work_name
    child.mkdir(mode=0o700)
    confirmed = "odin_validate_" + "b" * 20
    intent = child / ("odin_validate_" + "c" * 20 + ".intent")
    (child / confirmed).touch()
    intent.touch()

    # A different name from the journal child: an orphaned work folder must be found on its own.
    work = backups / (f".odin-preserved{era}-" + "d" * 20)
    child_temp = temp_root / f"preserved{era}-child-abcdefgh"
    disposable = [work, child_temp]
    if era != "029":  # 029 runs its sources in place.
        disposable.append(temp_root / f"odin-preserved{era}-sources-abcdefgh")
    # Wrong-root decoys: each stale name in the root where production never puts that kind.
    wrong_journal = restore_artifacts.journal_dir(temp_root) / work_name
    keep = [backups / "keep-me", temp_root / "keep-me", temp_root / work.name, backups / child_temp.name,
            backups / f"odin-preserved{era}-sources-abcdefgh", wrong_journal]
    for folder in disposable + keep:
        folder.mkdir()
    (wrong_journal / ("odin_validate_" + "e" * 20)).touch()
    # Seven hours: just past the six-hour stale cutoff, so a longer cutoff fails these tests.
    old = time.time() - 7 * 3600
    for path in [child / confirmed, intent, child, *disposable, *keep, *wrong_journal.iterdir()]:
        os.utime(path, (old, old))

    asked = []

    def drop(names):
        asked.extend(names)
        return names

    result = restore_artifacts.sweep_stale(backups, "unused", None, drop=drop)
    assert asked == result["databases"] == [confirmed]
    for path in [child, *disposable]:
        assert not path.exists(), path
    for folder in keep:
        assert folder.is_dir(), folder


def run_frozen(runner, body, *args, timeout=120):
    """Run ``body`` in the bundle's isolated interpreter, with its closed-source importer active."""
    return subprocess.run([sys.executable, '-I', '-c', RESTORE_ENV_PROGRAM + body, str(runner), *map(str, args)],
                          capture_output=True, text=True, timeout=timeout, cwd=tempfile.gettempdir())

RESTORE_CLOSURE = '''
from core.database_config import create_database_engine
from core.schema import bootstrap_database,validate_schema
from modules.system import postgres_backup_service as b
from modules.system.postgres_canonical_executables import validate_executables
assert b.__file__.startswith(str(bundle)),b.__file__
assert callable(b._validate_current_postgres_restore) and callable(b._restore_postgres_archive) and callable(validate_executables)
print('closure-imported',len(b.canonical_tables()))
'''

RESTORE_ENV_PROGRAM = '''
import os,runpy,sys,tempfile
folder=tempfile.mkdtemp(prefix='frozen-child-')
os.environ.update(DATABASE_URL='postgresql://owned@127.0.0.1:1/odin_validate_'+'a'*20,DATABASE_PASSWORD_FILE='/dev/null',
                  ODIN_DATA_DIR=folder,ODIN_DB_ROLE='restore',JWT_SECRET_KEY='k'*64,LANG='C.UTF-8',PYTHONWARNINGS='ignore')
namespace=runpy.run_path(sys.argv[1],run_name='frozen')
bundle,manifest=namespace['prepare_sources']()
'''
