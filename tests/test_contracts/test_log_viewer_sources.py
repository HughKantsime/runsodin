"""Keep Supervisor, the log API and the Settings picker in sync."""
import json
from configparser import ConfigParser
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
from core.schema import bootstrap_database
from modules.system import routes_admin
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

ROOT = Path(__file__).resolve().parents[2]
SOURCES = json.loads((ROOT / 'tests/fixtures/log_sources.json').read_text())


def test_log_sources_match_supervisor_and_picker():
    # Supervisor allows a trailing ' ; comment' on a value; without this such a program would be skipped.
    config = ConfigParser(interpolation=None, inline_comment_prefixes=(';',))
    config.read(ROOT / 'docker/supervisord.conf')
    logs = {config['supervisord']['logfile']}
    for section in config.sections():
        if section.startswith('program:'):
            path = config[section].get('stdout_logfile', '')
            if path.startswith('/data/') and path.endswith('.log'):
                logs.add(path)
    assert set(routes_admin._LOG_FILES.values()) == logs
    assert routes_admin._LOG_FILES == SOURCES


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)],
                         indirect=True)
@pytest.mark.parametrize('source', ['octoprint', 'ultimaker', 'raise3d', 'elegoo_cc2', 'db_guardian'])
def test_superadmin_only_log_source(source, native_engine, tmp_path, monkeypatch):
    bootstrap_database(native_engine)
    # Redirect only configured sources, keeping the API's actual filename choices.
    paths = {key: str(tmp_path / Path(path).name) for key, path in routes_admin._LOG_FILES.items()}
    monkeypatch.setattr(routes_admin, '_LOG_FILES', paths)
    (tmp_path / Path(SOURCES[source]).name).write_text(f'{source} older\n{source} latest\n')
    app = FastAPI()
    app.include_router(routes_admin.router, prefix='/api')
    params = {'source': source, 'lines': 1}
    with Session(native_engine) as db, TestClient(app) as http:
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: principal
        principal = {'role': 'admin', 'group_id': None}
        response = http.post('/api/admin/logs', params=params)
        assert response.status_code == 200
        page = response.json()
        assert page['lines'] == [f'{source} latest']
        older = http.post('/api/admin/logs', params={**params, 'cursor': page['next_cursor']})
        assert older.json()['lines'] == [f'{source} older']
        for principal in ({'role': 'viewer'}, {'role': 'operator'}, {'role': 'admin', 'group_id': 3}, None):
            assert http.post('/api/admin/logs', params=params).status_code == (403 if principal else 401)
