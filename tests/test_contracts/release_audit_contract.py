"""Closed caller-owned audit protocols for the merged D3, D4 and E4 features."""
import ast

ORG = 'modules/organizations/'
SQUARE = ORG + 'square_setup_grants.py'
BIOMETRIC = 'modules/push/routes/biometric.py'
RECOVERY = 'modules/system/allowlist_recovery.py'
STARTUP = 'core/app_maintenance.py'
MOONRAKER = 'modules/printers/monitors/moonraker_job_tracking.py'
MQTT = 'modules/printers/monitors/mqtt_job_lifecycle.py'
NOTIFICATIONS = 'modules/notifications/job_events.py'
PROTOCOLS = {
    ('core/license_lock.py', '_reconcile'): {
        'modules/system/routes_health.py': ('reconcile', {'audit_installation', 'publish_activation'}),
        'modules/system/routes_license.py': ('reconcile', {'audit_refresh'}),
    },
    (MOONRAKER, '_job_ended'): {MOONRAKER: ('engine.begin()', {'_job_ended'})},
    (MQTT, 'record_job_ended'): {MQTT: ('get_db()', {'record_job_ended'})},
    (NOTIFICATIONS, 'job_completed'): {NOTIFICATIONS: ('get_db()', {'job_completed'})},
    ('modules/orders/stock_settlement.py', 'record'): {
        'modules/orders/stock_recovery.py': ('record', {'reconcile_unknown'}),
    },
    (SQUARE, 'set_scopes'): {
        ORG + 'routes_sessions.py': ('set_scopes', {'set_square_setup_grant'}),
        ORG + 'routes_users.py': (('apply_user_updates', 'revoke_owner_grants'), {'update_user', 'delete_user'}),
        ORG + 'routes_oidc.py': ('_resolve_oidc_user', {'_oidc_callback'}),
        ORG + 'gdpr_erasure.py': ('revoke_owner_grants', {'erase_user_data_sync'}),
    },
    (BIOMETRIC, '_audit'): {BIOMETRIC: ('_audit', {'_retry'})},
    (RECOVERY, '_run'): {RECOVERY: ('_run', {'main'})},
    (STARTUP, '_check_signing_secret'): {STARTUP: ('log_audit', {'_check_signing_secret'})},
    ('modules/archives/filament_correction.py', 'change'): {
        'modules/archives/routes/filament_correction.py': ('change', {'_save'}),
    },
    ('modules/archives/filament_settlement.py', 'settle'): {
        'modules/archives/routes/filament_settlement.py': ('settle', {'settle_filament'}),
    },
    ('modules/archives/filament_shortfall.py', 'accept_shortfall'): {
        'modules/archives/routes/filament_shortfall.py': ('accept_shortfall', {'_save'}),
    },
    ('modules/archives/filament_shortfall.py', 'move_shortfall'): {
        'modules/archives/routes/filament_shortfall.py': ('move_shortfall', {'_save'}),
    },
    ('modules/printers/plate_clear.py', 'record_plate_clear'): {
        'modules/printers/routes_controls.py': ('record_plate_clear', {'plate_cleared'}),
    },
    ('modules/printers/moonraker_controls.py', '_finish'): {
        'modules/printers/moonraker_controls.py': ('_finish', {'_begin', 'observe_control'}),
    },
    ('modules/jobs/print_failure.py', '_audit'): {
        'modules/jobs/routes/print_failure.py': ('change', {'_apply'}),
    },
    (ORG + 'education_term_retention.py', 'audit'): {
        ORG + 'education_term_retention.py': ('audit', {'create_policy', 'delete_policy'}),
        ORG + 'education_term_cleanup.py': ('audit', {'record_blocked', 'finish_media', 'purge'}),
        ORG + 'education_term_privacy.py': ('audit', {'erase_student', 'resume_erasure', 'anonymize'}),
    },
    ('core/traceability_delivery.py', 'deliver_order'): {
        'modules/orders/routes/orders_crud.py': ('deliver_order', {'update_order', 'ship_order'}),
        'modules/orders/show_fulfillment.py': ('deliver_order', {'dispatch'}),
    },
    ('core/traceability_privacy.py', 'erase_personal'): {
        ORG + 'gdpr_erasure.py': ('erase_personal', {'erase_user_data_sync'}),
        ORG + 'routes_users.py': ('erase_personal', {'delete_user'}),
    },
    (ORG + 'education_program_audit.py', 'audit'): {
        ORG + 'education_program_records.py': ('audit', {'mark', 'approve_hours'}),
        ORG + 'routes_education_program_reports.py': ('audit', {'report'}),
    },
    (ORG + 'education_roster_store.py', 'audit'): {
        ORG + 'education_roster_store.py': ('audit', {'save'}),
        ORG + 'education_roster_sync.py': ('store.audit', {'preview'}),
        ORG + 'routes_education_roster.py': ('store.audit', {'clear_tombstone', 'import_roster'}),
        ORG + 'routes_roster_auth.py': ('store.audit', {'wrapped', 'begin', 'finish', 'callback', 'launch'}),
    },
}


def _calls(node, name):
    return [n for n in ast.walk(node) if isinstance(n, ast.Call) and ast.unparse(n.func) == name]


def _contains_caller_return(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    return isinstance(node, ast.Return) or any(
        _contains_caller_return(child) for child in ast.iter_child_nodes(node)
    )


def _returns_through_biometric_commit(statement, tree):
    issue = statement.value
    if not (isinstance(issue, ast.Call) and ast.unparse(issue.func) == '_issue'
            and issue.args and ast.unparse(issue.args[0]) == 'db'):
        return False
    issuer = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_issue')
    return (ast.unparse(issuer.body[-2]) == 'db.commit()' and isinstance(issuer.body[-1], ast.Return)
            and sum(isinstance(n, ast.Return) for n in ast.walk(issuer)) == 1
            and len(_calls(issuer, 'db.commit')) == 1 and not _calls(issuer, 'db.rollback'))


def _monitor_completion_is_atomic(fn, boundary):
    audits = _calls(fn, 'log_audit')
    if len(audits) != 1 or not audits[0].args or ast.unparse(audits[0].args[0]) != 'db':
        return False
    deductions = _calls(fn, 'deduct_manual_print_end')
    if len(deductions) != 1 or not deductions[0].args or ast.unparse(deductions[0].args[0]) != 'conn':
        return False
    for block in ast.walk(fn):
        if (not isinstance(block, ast.With) or ast.unparse(block.items[-1]) != boundary + ' as conn'
                or deductions[0] not in ast.walk(block)):
            continue
        for index, stmt in enumerate(block.body):
            if not isinstance(stmt, ast.If) or audits[0] not in ast.walk(stmt):
                continue
            # The session must flush into this connection before its owner commits.
            session = stmt.body[-1]
            if any(deductions[0].lineno <= call.lineno <= stmt.end_lineno
                   for op in ('db.commit', 'conn.commit', 'db.rollback', 'conn.rollback')
                   for call in _calls(block, op)):
                return False
            if not (isinstance(session, ast.With) and len(session.items) == 1
                    and ast.unparse(session.items[0]) == 'completion_session(conn) as db'
                    and audits[0] in ast.walk(session)
                    and ast.unparse(session.body[-1]) == 'db.flush()'):
                return False
            following = block.body[index + 1:]
            if boundary == 'engine.begin()':
                return not following
            return bool(following) and ast.unparse(following[0]) == 'conn.commit()'
    return False


def caller_owned_audit_is_atomic(key, sources):
    """Require the shared session, no helper commit, and a later caller commit.

    This extends the existing lexical commit gate across only the listed call
    boundaries. Each invocation must reach a commit in its enclosing statement
    blocks, never merely in an unrelated conditional branch.
    """
    boundary, _ = PROTOCOLS[key].get(key[0], (None, None))
    if boundary in ('engine.begin()', 'get_db()'):
        fn = next(n for n in ast.walk(ast.parse(sources[key[0]]))
                  if isinstance(n, ast.FunctionDef) and n.name == key[1])
        return _monitor_completion_is_atomic(fn, boundary)
    if key == (SQUARE, 'set_scopes'):
        tree = ast.parse(sources[SQUARE])
        revoke = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'revoke_owner_grants')
        forwards = _calls(tree, 'set_scopes')
        if (len(forwards) != 1 or forwards != _calls(revoke, 'set_scopes')
                or not forwards[0].args or ast.unparse(forwards[0].args[0]) != 'db'
                or _calls(revoke, 'db.commit') or _calls(revoke, 'db.rollback')):
            return False
    if key == ('modules/jobs/print_failure.py', '_audit'):
        tree = ast.parse(sources[key[0]])
        # Every correction and answer path must stage on the session _apply commits.
        edges = {
            '_audit': {'_reject', '_undo', '_change_answer'},
            '_undo': {'change', '_change_answer'},
            '_reject': {'change', '_change_answer'},
            '_change_answer': {'change'},
        }
        for callee, expected in edges.items():
            calls = _calls(tree, callee)
            owners = set()
            for fn in tree.body:
                if not isinstance(fn, ast.FunctionDef) or not _calls(fn, callee):
                    continue
                owners.add(fn.name)
                if any(call.func.attr in {'commit', 'rollback'} for call in ast.walk(fn)
                       if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                    return False
            if owners != expected or not all(call.args and ast.unparse(call.args[0]) == 'db' for call in calls):
                return False
            if len(calls) != sum(len(_calls(fn, callee)) for fn in tree.body if isinstance(fn, ast.FunctionDef)):
                return False
    helper = next(n for n in ast.parse(sources[key[0]]).body
                  if isinstance(n, ast.FunctionDef) and n.name == key[1])
    if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and n.func.attr in {'commit', 'rollback'} for n in ast.walk(helper)):
        return False
    audits = _calls(helper, 'log_audit')
    if len(audits) != 1 or not audits[0].args or ast.unparse(audits[0].args[0]) != 'db':
        return False
    for path, (name, expected) in PROTOCOLS[key].items():
        tree = ast.parse(sources[path])
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        def unsafe_rollback(node):
            for rollback in _calls(node, 'db.rollback'):
                ancestor = parents.get(rollback)
                while ancestor is not None and not isinstance(ancestor, ast.ExceptHandler):
                    ancestor = parents.get(ancestor)
                if ancestor is None or not isinstance(ancestor.body[-1], ast.Raise):
                    return True
            return False
        actual = set()
        names = (name,) if isinstance(name, str) else name
        for call in (call for callee in names for call in _calls(tree, callee)):
            if not call.args or ast.unparse(call.args[0]) != 'db':
                return False
            node = call
            committed = False
            exited = False
            while node in parents:
                parent = parents[node]
                if isinstance(parent, (ast.Return, ast.Raise)):
                    if key[0] == BIOMETRIC:
                        return False
                    exited = True
                if key[0] in (RECOVERY, STARTUP) and isinstance(parent, ast.With):
                    # Both bind the session and enter its transaction in the same with.
                    if (len(parent.items) == 2 and isinstance(parent.items[0].optional_vars, ast.Name)
                            and parent.items[0].optional_vars.id == 'db'
                            and ast.unparse(parent.items[1].context_expr) == 'db.begin()'
                            and not _calls(parent, 'db.commit') and not _calls(parent, 'db.rollback')):
                        committed = True
                if not exited and isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module,
                                                      ast.If, ast.Try, ast.TryStar, ast.ExceptHandler,
                                                      ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
                    for field in ('body', 'orelse', 'finalbody'):
                        block = getattr(parent, field, [])
                        if node not in block:
                            continue
                        for following in block[block.index(node) + 1:]:
                            if key[0] == BIOMETRIC and not committed and _contains_caller_return(following):
                                if not (isinstance(following, ast.Return)
                                        and _returns_through_biometric_commit(following, tree)):
                                    return False
                                committed = True
                                break
                            if isinstance(following, ast.Expr) and isinstance(following.value, ast.Call) and ast.unparse(following.value.func) == 'db.commit':
                                committed = True
                                break
                            if isinstance(following, (ast.Return, ast.Raise, ast.Break, ast.Continue)) or unsafe_rollback(following):
                                if not committed:
                                    return False
                                break
                node = parent
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    actual.add(node.name)
                    break
            if not committed:
                return False
        if actual != expected:
            return False
    return True
