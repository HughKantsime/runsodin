"""Structural checks for the quiet-hours schema, status log, claims and webhook transport.
The delivery and configuration behavior tests exercise the runner against a database.
"""

import ast
import re
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
QUIET_HOURS = BACKEND_DIR / "modules" / "notifications" / "quiet_hours.py"
REPORT_RUNNER = BACKEND_DIR / "modules" / "reporting" / "report_runner.py"
MIGRATION = BACKEND_DIR / "core" / "migrations" / "002_quiet_hours_digest_sends.sql"


def _get_function_source(source: str, name: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node)
    return ""


class TestMigration:
    def test_migration_file_exists(self):
        assert MIGRATION.exists(), (
            "002_quiet_hours_digest_sends.sql migration is missing. "
            "Without the table, _record_digest_sent / _already_sent_digest "
            "raise at runtime and digests never dispatch."
        )

    def test_migration_has_unique_constraint(self):
        sql = MIGRATION.read_text()
        assert "UNIQUE(user_id, window_ended_at)" in sql, (
            "Migration must include UNIQUE(user_id, window_ended_at). "
            "That's the idempotency key — without it, sibling workers "
            "send duplicate digests and the atomic-INSERT contract breaks."
        )

    def test_migration_uses_if_not_exists(self):
        sql = MIGRATION.read_text()
        assert "CREATE TABLE IF NOT EXISTS" in sql, (
            "Migration must be idempotent (IF NOT EXISTS). The loader "
            "runs migrations on every startup."
        )


class TestQuietHoursHelpers:
    """All 5 helpers must exist and be callable."""

    def test_compute_last_window_end_exists(self):
        src = QUIET_HOURS.read_text()
        assert _get_function_source(src, "compute_last_window_end"), (
            "compute_last_window_end helper missing — driver can't scope "
            "the alert query without it."
        )

    def test_compute_window_bounds_exists(self):
        src = QUIET_HOURS.read_text()
        assert _get_function_source(src, "compute_window_bounds"), (
            "compute_window_bounds helper missing."
        )

    def test_get_suppressed_alerts_for_window_exists(self):
        src = QUIET_HOURS.read_text()
        fn = _get_function_source(src, "get_suppressed_alerts_for_window")
        assert fn, (
            "get_suppressed_alerts_for_window helper missing — this is "
            "how the driver reads alerts scoped to one org's window."
        )
        # Must filter by org when org_id passed
        assert "org_id" in fn, (
            "get_suppressed_alerts_for_window must accept org_id so "
            "per-org digests don't leak other orgs' alerts."
        )
        # Shared policy validates printer, job and spool ownership. Behavioral
        # fixtures verify missing/conflicting references and actual recipients.
        assert "resolve_alert_scope" in fn, (
            "Digest selection must use the shared resource recipient policy."
        )

    def test_group_suppressed_by_user_exists(self):
        src = QUIET_HOURS.read_text()
        fn = _get_function_source(src, "group_suppressed_by_user")
        assert fn, "group_suppressed_by_user helper missing"
        # Must skip NULL user_id rows rather than crash
        assert "None" in fn or "is None" in fn, (
            "group_suppressed_by_user should skip NULL user_id rows "
            "rather than raise KeyError."
        )

    def test_iter_orgs_with_digest_enabled_exists(self):
        src = QUIET_HOURS.read_text()
        fn = _get_function_source(src, "iter_orgs_with_digest_enabled")
        assert fn, (
            "iter_orgs_with_digest_enabled helper missing — driver can't "
            "iterate targets without it."
        )
        # Must include a system-level fallback row so driver handles both
        # org-configured AND system-level digests in one loop.
        assert "system" in fn.lower(), (
            "iter_orgs_with_digest_enabled should include a system-level "
            "row (id=None) so the driver iterates uniformly over orgs + "
            "system config."
        )


class TestDigestDriver:
    """process_quiet_hours_digest() uses the new helpers + table."""

    def test_driver_uses_new_helpers(self):
        src = REPORT_RUNNER.read_text() + "\n" + REPORT_RUNNER.with_name("report_digest.py").read_text()
        fn = _get_function_source(src, "process_quiet_hours_digest")
        assert fn, "process_quiet_hours_digest is missing"
        assert "digest_queue.prepare" in fn and "digest_queue.ready" in fn
        assert "get_suppressed_alerts_for_window" not in fn

    def test_driver_does_not_use_old_global_flag(self):
        """Old 'last_digest_sent' system_config flag must be gone —
        superseded by individual delivery rows."""
        src = REPORT_RUNNER.read_text() + "\n" + REPORT_RUNNER.with_name("report_digest.py").read_text()
        fn = _get_function_source(src, "process_quiet_hours_digest")
        code_only = re.sub(r'""".*?"""', "", fn, flags=re.DOTALL)
        code_only = re.sub(r"#[^\n]*", "", code_only)
        assert "last_digest_sent" not in code_only, (
            "process_quiet_hours_digest still references the global "
            "'last_digest_sent' system_config flag. That's the broken "
            "idempotency we replaced — use deferred delivery rows and "
            "their conditional state updates."
        )

    def test_driver_keeps_digest_status_log(self):
        src = REPORT_RUNNER.read_text() + "\n" + REPORT_RUNNER.with_name("report_digest.py").read_text()
        assert "quiet_hours_digest_sends" in src, (
            "report_runner doesn't touch quiet_hours_digest_sends — "
            "the Alerts page needs a delivery status for each attempt."
        )

    def test_driver_claims_before_deliver(self):
        src = REPORT_RUNNER.read_text()
        for helper, delivery in (("_deliver_user_digest", "_deliver_digest_email"),
                                 ("_deliver_webhook_digests", "_deliver_global_webhook_digests")):
            fn = _get_function_source(src, helper)
            assert fn.index("digest_queue.claim") < fn.index(delivery)

    def test_org_webhook_idempotency_migration_exists(self):
        """The org-level idempotency table needs a migration."""
        org_migration = BACKEND_DIR / "core" / "migrations" / "003_quiet_hours_org_digest_sends.sql"
        assert org_migration.exists(), (
            "Migration 003_quiet_hours_org_digest_sends.sql is missing. "
            "Without it, the Alerts page cannot show whether "
            "org webhooks were delivered."
        )
        sql = org_migration.read_text()
        assert "UNIQUE(org_id, window_ended_at)" in sql, (
            "Migration must include UNIQUE(org_id, window_ended_at) for "
            "atomic claim semantics."
        )

    def test_driver_dispatches_org_webhook_via_safe_post(self):
        src = REPORT_RUNNER.read_text() + "\n" + REPORT_RUNNER.with_name("report_digest.py").read_text()
        # Look in the helper we delegate to
        helper = _get_function_source(src, "_deliver_digest_webhook")
        assert helper, "_deliver_digest_webhook helper missing"
        # The digest delegates to the typed delivery helper, which posts every
        # user-supplied URL type (generic/discord/slack/ntfy) through safe_post().
        assert "post_typed_webhook(" in helper
        payloads = (REPORT_RUNNER.parents[1] / "notifications" / "webhook_payloads.py").read_text()
        typed = _get_function_source(payloads, "post_typed_webhook")
        assert typed.count("safe_post(") >= 4, (
            "Org digest webhook must dispatch via safe_post() for SSRF "
            "defense — the org webhook URL is user-configured."
        )

    def test_driver_survives_single_endpoint_failure(self):
        """Errors must be logged and the loop continues, not raise out."""
        src = REPORT_RUNNER.read_text() + "\n" + REPORT_RUNNER.with_name("report_digest.py").read_text()
        fn = _get_function_source(src, "_deliver_user_digest")
        assert "except Exception" in fn and "log.error" in fn
