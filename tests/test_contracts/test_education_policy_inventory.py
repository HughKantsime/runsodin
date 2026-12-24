from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def test_policy_inventory_is_complete_and_matches_registered_surfaces() -> None:
    from modules.organizations.education_policy_inventory import (
        POLICY_INVENTORY,
        REGISTERED_EXECUTION_SURFACES,
        validate_policy_inventory,
    )

    validate_policy_inventory()
    assert {entry["surface"] for entry in POLICY_INVENTORY} == set(
        REGISTERED_EXECUTION_SURFACES
    )
    by_surface = {entry["surface"]: entry for entry in POLICY_INVENTORY}
    assert by_surface["printers.monitors.raise3d_monitor"]["focused_test"] == "test_raise3d_monitor.py"
    for surface in ("core.attempt_start_observation", "notifications.job_faults"):
        assert by_surface[surface]["focused_test"] == "test_pause_log_lane.py"
    assert by_surface["notifications.job_faults"]["disposition"] == "guarded"
    for surface in (
        "jobs.routes.jobs_bulk_creation", "jobs.routes.jobs_crud", "jobs.routes.jobs_agent", "jobs.routes.jobs_lifecycle",
        "jobs.bulk_actions", "models_library.routes.models_crud", "models_library.routes._models_helpers",
        "models_library.routes.print_file_names", "models_library.routes.print_files",
    ):
        assert by_surface[surface]["disposition"] == "guarded"
        assert by_surface[surface]["focused_test"] == "test_unscoped_jobs_and_models.py"
    for surface in ("printers.routes_controls", "printers.routes_smart_plug"):
        assert by_surface[surface]["focused_test"] == "test_printer_controls_org_scope.py"
    assert by_surface["printers.routes_crud"]["focused_test"] == "test_unscoped_printer_configuration.py"
    for surface in ("archives.routes.archives_crud", "archives.routes.tags", "orders.routes.orders_crud",
                    "orders.routes.products", "system.routes_maintenance"):
        assert by_surface[surface]["focused_test"] == "test_unscoped_stock_orders_archives.py"


def test_policy_inventory_gate_fails_for_new_unclassified_surface(
    tmp_path: Path,
) -> None:
    from modules.organizations.education_policy_inventory import (
        discover_execution_surfaces,
        validate_policy_inventory,
    )

    backend = tmp_path / "backend"
    sink = backend / "modules" / "new_sink.py"
    sink.parent.mkdir(parents=True)
    sink.write_text(
        'db.execute(text("SELECT * FROM jobs WHERE id=:id"), {"id": 1})\n',
        encoding="utf-8",
    )
    discovered = discover_execution_surfaces(backend)
    assert discovered == {"new_sink"}
    with pytest.raises(RuntimeError, match="missing=.*new_sink"):
        validate_policy_inventory(discovered)


def test_ams_refresh_job_read_is_classified_and_has_a_focused_test() -> None:
    from modules.organizations.education_policy_inventory import POLICY_INVENTORY

    entry = next(item for item in POLICY_INVENTORY if item["surface"] == "printers.routes_ams_env")
    assert entry["disposition"] == "guarded"
    assert entry["focused_test"] == "test_ams_environment_behavior.py"


def test_delegated_slicer_queue_is_a_registered_education_surface(tmp_path: Path) -> None:
    from modules.organizations.education_policy_inventory import discover_execution_surfaces, POLICY_INVENTORY

    receiver = tmp_path / "modules" / "models_library" / "routes" / "slicer.py"
    receiver.parent.mkdir(parents=True)
    receiver.touch()  # Delegation needs to stay registered even without sensitive SQL.
    assert discover_execution_surfaces(tmp_path) == {"models_library.routes.slicer"}
    entries = {entry["surface"]: entry for entry in POLICY_INVENTORY}
    assert "stage_model_schedule" in entries["models_library.routes.models_crud"]["callable_or_topic"]


def test_central_policy_interface_covers_lifecycle_and_dispatch() -> None:
    from core.interfaces.education_policy import EducationPolicyProvider

    assert EducationPolicyProvider.__abstractmethods__ == {
        "assert_file_preview_allowed",
        "assert_generic_job_mutation_allowed",
        "assert_generic_model_reference_allowed",
        "assert_user_tenant_change_allowed",
        "assert_user_hard_delete_allowed",
        "assert_org_hard_delete_allowed",
        "assert_printer_tenant_change_or_delete_allowed",
        "printer_is_currently_entitled",
        "authorize_dispatch",
        "reconcile_dispatch_denial",
        "reserve_dispatch",
        "cancel_dispatch_reservation",
        "confirm_dispatch_started",
        "claim_monitor_observation",
        "classify_monitor_observation",
        "terminal_monitor_observation",
        "resolve_active_monitor_observation",
        "scheduler_context",
        "advance_schedule",
        "reset_stale_schedule",
        "reconcile_schedule_denial",
    }


def test_websocket_principal_has_explicit_provenance_and_snapshot_identity() -> None:
    source = (BACKEND / "core" / "app.py").read_text(encoding="utf-8")
    issuer = (
        BACKEND / "modules" / "organizations" / "routes_auth.py"
    ).read_text(encoding="utf-8")
    assert 'principal["_auth_kind"] = "websocket_token"' in source
    assert 'principal["_capability_snapshot_id"]' in source
    assert 'payload.get("jti")' in source
    assert '"capability_snapshot_id": capability_snapshot_id(db, current_user)' in issuer
    assert 'principal["_capability_snapshot_id"] = capability_snapshot_id' in source
