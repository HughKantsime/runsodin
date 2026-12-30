"""Only dedicated processes and lifespan tasks can declare their audit origin."""
import ast
from pathlib import Path

from tests.test_contracts.test_job_create_connection_budget import _measure

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'backend'


def test_supervised_workers_declare_only_in_main_guard():
    workers = {line.split()[2] for config in (ROOT / 'docker').glob('supervisord*.conf')
               for line in config.read_text().splitlines()
               if line.startswith('command=python3 -m ') and line.split()[2] != 'uvicorn'}
    assert workers
    for module in workers:
        path = BACKEND.joinpath(*module.split('.')).with_suffix('.py')
        tree = ast.parse(path.read_text())
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and ast.unparse(node.func) == 'declare_background_process']
        assert len(calls) == 1, module
        assert any(isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"
                   and any(isinstance(stmt, ast.Expr) and stmt.value is calls[0] for stmt in node.body)
                   for node in tree.body), module


def test_server_tool_mains_are_isolated():
    tools = {BACKEND / 'scripts/itar_printer_addresses.py', BACKEND / 'modules/system/allowlist_recovery.py'}
    names = {path.stem for path in tools}
    decorated = set()
    for path in BACKEND.rglob('*.py'):
        source = path.read_text()
        if not any(name in source for name in (*names, 'server_tool')):
            continue
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                # Reject importing even the module, including relative and aliased imports.
                imports = [alias.name for alias in node.names] + [getattr(node, 'module', '') or '']
                assert all(names.isdisjoint(name.split('.')) for name in imports), path
                if 'server_tool' in imports:
                    assert path in tools, path
            if isinstance(node, ast.Attribute):
                assert node.attr not in names, path
            if isinstance(node, ast.Call) and ast.unparse(node.func).split('.')[-1] == 'server_tool':
                assert path in tools and path not in decorated, path
                assert any(isinstance(fn, ast.FunctionDef) and fn.name == 'main' and node in fn.decorator_list
                           for fn in tree.body), path
                decorated.add(path)
    assert decorated == tools


def test_web_lifespan_declares_only_its_own_work(tmp_path):
    result = _measure(tmp_path, r'''
import asyncio, json
from pathlib import Path
from ops.edu_readiness.api_load import _prepare_database
app, _ = _prepare_database(Path.home() / 'odin.db')
from core import audit_writer, app as application
from modules.orders import shopify_import
from modules.models_library import services

async def exercise():
    seen = {}
    def observe():
        return audit_writer.system_details({})
    def startup(engine):
        seen['startup'] = observe()
    async def poll():
        seen[asyncio.current_task().get_name()] = await asyncio.to_thread(observe)
    application._check_signing_secret = startup
    shopify_import.run = services.poll_drop_folders = poll
    seen['import'] = observe()
    async with app.router.lifespan_context(app):
        seen['web'] = observe()
        await asyncio.gather(*(task for task in asyncio.all_tasks()
                               if task.get_name() in ('shopify', 'drop folders')))
    return seen

print(json.dumps(asyncio.run(exercise())))
''')
    assert result == {'import': {}, 'web': {}, 'startup': {'_writer': 'system'},
                      'shopify': {'_writer': 'system'}, 'drop folders': {'_writer': 'system'}}


def test_raw_helper_never_keeps_a_supplied_writer():
    from core import audit_writer
    supplied = {'spool_id': 7, '_writer': 'server_tool'}
    assert audit_writer.system_details(supplied) == {'spool_id': 7}
    assert supplied == {'spool_id': 7, '_writer': 'server_tool'}
    assert audit_writer.system_details(None) is None
    with audit_writer.background_section():
        assert audit_writer.system_details(supplied) == {'spool_id': 7, '_writer': 'system'}
        assert audit_writer.system_details(None) == {'_writer': 'system'}
