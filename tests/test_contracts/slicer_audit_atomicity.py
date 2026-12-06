"""Caller-owned audit boundaries for both web and slicer scheduling."""
import ast

MODEL = "modules/models_library/routes/models_crud.py"
FILES = "modules/models_library/routes/print_files.py"
SLICER = "modules/models_library/routes/slicer.py"
TOKENS = "core/slicer_tokens.py"
GRAPH = "modules/organizations/education_submission_graph.py"
EDUCATION = "modules/organizations/education_submission_service.py"
SOURCES = (MODEL, FILES, SLICER, TOKENS, GRAPH, EDUCATION)


def slicer_audits_are_atomic(sources):
    def function(path, name):
        return next(n for n in ast.walk(ast.parse(sources[path]))
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)

    def source(path, name):
        return ast.unparse(function(path, name))

    def calls(fn, name):
        return [n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == name]

    # The staging helpers must always use the caller's session, never end its transaction.
    for path, name, forwarded in [
        (MODEL, "stage_model_schedule", "log_audit"), (TOKENS, "audit", "log_audit"),
        (TOKENS, "admit_job", "audit"), (SLICER, "queue_upload", "stage_model_schedule"),
        (SLICER, "queue_upload", "admit_job"), (GRAPH, "_commit_submission_graph", "admit_job"),
    ]:
        fn = function(path, name)
        edges = calls(fn, forwarded)
        if (not edges or any(ast.unparse(call.args[0]) != "db" for call in edges)
                or calls(fn, "db.commit") or calls(fn, "db.rollback")):
            return False

    # Refusals, ordinary model scheduling and Education finalization each commit
    # the same session immediately after the staged operation succeeds.
    web = source(MODEL, "schedule_from_model")
    refused = source(SLICER, "record_refusal")
    edu = function(EDUCATION, "finalize_staged_3mf_submission")
    graph_and_commit = any(
        isinstance(first, ast.Try) and calls(first.body[0], "_commit_submission_graph")
        and ast.unparse(calls(first.body[0], "_commit_submission_graph")[0].args[0]) == "db"
        and all(isinstance(h.body[-1], ast.Raise) for h in first.handlers)
        and isinstance(second, ast.Try) and ast.unparse(second.body[0]) == "db.commit()"
        for outer in ast.walk(edu) if isinstance(outer, ast.Try)
        for first, second in zip(outer.body, outer.body[1:])
    )
    if ("stage_model_schedule(db, model_id, printer_id, options, current_user)\n    db.commit()" not in web
            or "audit(db, actor, 'refused', stored['id'] if stored else None, reason=reason)\n        db.commit()" not in refused
            or not graph_and_commit):
        return False

    # Both file-format branches stage the library audit or queue callback before
    # committing the file. A failed job rolls back its savepoint first.
    store = source(FILES, "store_print_file")
    protocol = """if stage_job is not None:
                stage_job(file_id, model_id, file_hash)
            log_audit(db, 'print_file_uploaded', 'print_file', file_id, {'target_printer_id': target_printer_id})
            if current_user.get('_slicer', {}).get('arrival') == 'library':
                from core.slicer_tokens import audit
                audit(db, current_user, 'stored', file_id)
            db.flush()
            commit_started = True
            db.commit()"""
    receive = source(SLICER, "receive")
    return (store.count(protocol) == 2
            and "stage_job(retained['id'], retained['model_id'], file_hash)\n                commit_started = True\n                db.commit()" in store
            and len(calls(function(FILES, "store_print_file"), "db.commit")) == 3
            and "with db.begin_nested():\n                        schedule, alert_plan = queue_upload(db," in receive
            and "stage_job=stage_job if mode == 'queue' else None" in receive)
