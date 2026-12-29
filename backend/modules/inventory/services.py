"""Inventory services — sanctioned cross-module surface for spool + Spoolman helpers.

Route handlers under modules/inventory/routes/ expose HTTP endpoints.
Anything that needs to be called from OUTSIDE the inventory module
(e.g. jobs_lifecycle.py pushing consumption back to Spoolman on job
completion) lives here, in a services.py that other modules can import
via the `.services import` allowlist entry in
tests/test_contracts/test_no_cross_module_imports.py.
"""

from __future__ import annotations

import logging

from core.spoolman_settings import get_spoolman_url
from core.config import settings
from core.redaction import redact_urls
from core.webhook_utils import _pin_dns, WebhookSSRFError
from sqlalchemy import text

from core.rbac import check_org_access, check_org_write
from .spoolman_delivery import EARLIER_DELIVERY, DeliveryStopped, Outcome, spoolman_server_id, usage_request

log = logging.getLogger("odin.api")



def _post_spoolman_usage(base: str, spool_id: int, grams: float, *, stop_event=None):
    """PUT one usage record through core.spoolman_client (the one validator: no userinfo,
    query or fragment; device policy and ODIN's own endpoints refused; pinned; no redirects).

    Spoolman declares the usage endpoint as ``PUT /api/v1/spool/{id}/use``
    with body ``{"use_weight": grams}`` (the same verb archive delivery used);
    any other method is answered 405. Hardware acceptance: confirm against
    the deployed Spoolman version (HARDWARE_ACCEPTANCE_CHECKLIST).
    """
    from core.spoolman_client import spoolman_request
    if isinstance(spool_id, bool) or not isinstance(spool_id, int) or spool_id <= 0:
        raise ValueError("Invalid Spoolman spool ID")

    def before_request():
        if stop_event is not None and stop_event.is_set():
            raise DeliveryStopped()

    return spoolman_request("PUT", f"/api/v1/spool/{spool_id}/use", url=base, json={"use_weight": grams}, timeout=5, before_request=before_request)

def push_consumption_to_spoolman(deductions: list) -> list:
    """PUT usage records to the configured Spoolman instance.

    Ships bidirectional sync (v1.8.5): ODIN already owns the authoritative
    local spool count; this pushes the consumption delta back to Spoolman
    so its inventory stays in lock-step.

    Args:
        deductions: list of dicts with at least:
            - spoolman_spool_id: int | None  (None = spool not linked to Spoolman; skip)
            - grams: float  (positive consumption amount)
            - job_id: int   (for log context)

    Returns:
        list[str] of human-readable error messages, one per failed push.
        Empty list means every linked deduction was accepted.

    Design notes:
        * Fails loud — errors are returned to the caller, which surfaces
          them via log + job.notes. No silent swallowing.
        * Uses a fixed administrator-configured integration destination, with
          DNS pinning, metadata exclusions and ITAR checks. Local Spoolman
          is supported; generic webhook policy remains unchanged.
        * Skips entries with spoolman_spool_id=None without raising.
          A job may involve spools that aren't linked to Spoolman; that's
          a supported state.
        * No-op when the saved Spoolman URL (core.spoolman_settings) is empty — Spoolman integration
          is disabled.
    """
    errors: list = []

    base = get_spoolman_url().rstrip("/")
    if not base:
        return errors  # integration disabled; not an error

    for d in deductions:
        spoolman_id = d.get("spoolman_spool_id")
        if not spoolman_id:
            continue  # not linked — skip silently

        grams = float(d.get("grams", 0) or 0)
        if grams <= 0:
            continue  # nothing consumed (edge case)

        try:
            resp = _post_spoolman_usage(base, spoolman_id, grams)
            # Spoolman returns 200 on success. 4xx is usually a bad spool
            # id or a malformed body — surface it so operators see it.
            if hasattr(resp, "status_code") and resp.status_code >= 300:
                errors.append(
                    f"Spoolman spool={spoolman_id} job={d.get('job_id')} "
                    f"rejected push: HTTP {resp.status_code}"
                )
        except WebhookSSRFError as e:
            errors.append(
                f"Spoolman URL blocked by SSRF check (spool={spoolman_id}): {redact_urls(e)}"
            )
        except Exception as e:
            errors.append(
                f"Spoolman push failed (spool={spoolman_id} job={d.get('job_id')}): {redact_urls(e)}"
            )

    return errors


# Spoolman link conflicts: shared by the inventory route and system diagnostics.

def spoolman_link_conflicts(db) -> list:
    """Existing duplicate links (possible in 1.9.x data), for the admin warning. Never rewritten."""
    rows = db.execute(text(
        "SELECT spoolman_spool_id, id, qr_code, org_id FROM spools WHERE spoolman_spool_id IN ("
        "SELECT spoolman_spool_id FROM spools WHERE spoolman_spool_id IS NOT NULL "
        "GROUP BY spoolman_spool_id HAVING COUNT(*) > 1) ORDER BY spoolman_spool_id, id")).all()
    conflicts = {}
    for spoolman_id, spool_id, qr_code, org_id in rows:
        conflicts.setdefault(spoolman_id, []).append({"id": spool_id, "qr_code": qr_code, "org_id": org_id})
    return [{"spoolman_spool_id": key, "spools": value} for key, value in conflicts.items()]


from modules.inventory.constants import OTHER_ORG_SPOOL


def visible_spoolman_link_conflicts(db, current_user: dict) -> list:
    """Conflicts touching a spool the caller can see; spools they cannot see are masked
    exactly like the 409 detail (no id, QR or org)."""
    visible = []
    for conflict in spoolman_link_conflicts(db):
        members = []
        for member in conflict["spools"]:
            if check_org_access(current_user, member["org_id"]):
                members.append({**member, "label": f"#{member['id']} ({member['qr_code']})"})
            else:
                members.append({"id": None, "qr_code": None, "org_id": None, "label": OTHER_ORG_SPOOL})
        if any(member["id"] is not None for member in members):
            visible.append({"spoolman_spool_id": conflict["spoolman_spool_id"], "spools": members})
    return visible


def cancel_unlinked_deliveries(db, spool_id, linked_id):
    """Caller holds the spool write lock and owns the transaction."""
    db.execute(text("""UPDATE filament_delivery_outbox SET state='failed', outcome_reason='unlinked',
        next_attempt_at=NULL, updated_at=CURRENT_TIMESTAMP WHERE spool_id=:id AND state='pending' AND NOT legacy
        AND NOT orphan_resend AND spoolman_spool_id IS DISTINCT FROM :linked"""), {"id": spool_id, "linked": linked_id})


def deliver_spoolman_usage(spoolman_spool_id: int, grams: float, *, stop_event=None, base=None):
    """Released delivery rules for pre-upgrade rows only.

    Preserve the historical ConnectionError and HTTP classifications for the
    startup and job-event drains. New rows use classify_delivery instead.
    """
    import httpx
    import requests
    base = (get_spoolman_url() if base is None else base).rstrip("/")
    if not base:
        return "pending", "spoolman_not_configured"
    try:
        resp = _post_spoolman_usage(base, spoolman_spool_id, grams, stop_event=stop_event)
    except DeliveryStopped:
        return "pending", "not_sent: stopped"
    except (ValueError, WebhookSSRFError) as exc:  # SpoolmanURLRefused is a ValueError
        return "failed", f"refused: {redact_urls(exc)}"[:500]
    except (httpx.ConnectError, httpx.ConnectTimeout, requests.exceptions.ConnectionError,
            requests.exceptions.ConnectTimeout) as exc:
        return "pending", f"connect_failed: {type(exc).__name__}"
    except Exception as exc:
        return "outcome_unknown", f"transport: {type(exc).__name__}"
    status = getattr(resp, "status_code", None)
    if isinstance(status, int) and 200 <= status < 300:
        return "sent", None
    return "failed", f"HTTP {status}"


# Public transactional inventory graph boundary; callers own commit/rollback.
from modules.inventory.slot_assignments import (
    ams_slot_spool, refresh_slot_after_flush, authorize_ams_spool, assign_slot, lock_slot_graph, unload_spool_graph, slot_integrity_report,
)
from modules.inventory.stale_locations import repair_stale_locations


from modules.inventory.catalogue_slots import enrich_catalogue_slots


from modules.inventory.bootstrap.services import backfill_catalogue_materials
from modules.inventory.custom_fields import remove_org_custom_fields, spool_csv_custom_columns
from modules.inventory.spool_tags import clear_org_on_spool_tags


def flush_bambu_inventory(printer_ids, *, db=None, spool=None, current_user=None):
    """Best effort before locking. The caller supplies authorized printer IDs and their API types."""
    from modules.printers.services import request_inventory_flush
    from modules.printers.models import Printer

    printers = dict(printer_ids)
    if spool is not None:
        try:
            source = spool.location_printer_id
            if source is not None and source not in printers and check_org_write(current_user, spool.org_id, operate=True):
                row = db.query(Printer.api_type, Printer.org_id, Printer.shared).filter(Printer.id == source).first()
                if row and (check_org_write(current_user, row.org_id, operate=True) or row.shared):
                    printers[source] = row.api_type
        except Exception:
            # The normal locked move still checks all associations and permissions.
            pass
    for pid, api_type in printers.items():
        if api_type is not None and api_type.lower() != 'bambu':
            continue
        try:
            if request_inventory_flush(pid) == 'accepted':
                continue
        except Exception:
            pass
        log.debug("AMS inventory flush unavailable for printer %s", pid)


def spool_metric_lines(db, user, label):
    """Two weight series per visible, non-archived spool, bounded together."""
    from sqlalchemy import case, func
    from core.base import SpoolStatus
    from core.rbac import get_org_scope, should_filter_org
    from modules.inventory.models import FilamentLibrary, Spool

    org = get_org_scope(user)
    query = db.query(Spool)
    if should_filter_org(user, org):
        query = query.filter((Spool.org_id == org) | Spool.org_id.is_(None))
    below_threshold = func.coalesce(Spool.remaining_weight_g, 0) < func.coalesce(Spool.low_stock_threshold_g, 50)
    groups = query.with_entities(
        Spool.status, func.count(), func.count(Spool.remaining_weight_g),
        func.sum(case((Spool.remaining_weight_g < 100, 1), else_=0)),
        func.sum(case((below_threshold, 1), else_=0)),
    ).group_by(Spool.status).all()
    # Preserve the unlabelled legacy total (known weights only) and its 100 g warning.
    lines = ["# HELP odin_spools_total Total tracked spools", "# TYPE odin_spools_total gauge",
             f"odin_spools_total {sum(known for _, _, known, _, _ in groups)}"]
    low = sum(count for status, _, _, _, count in groups if status == SpoolStatus.ACTIVE)
    lines.extend(["# HELP odin_spools_low Spools under 100g remaining", "# TYPE odin_spools_low gauge",
                  f"odin_spools_low {sum(count for _, _, _, count, _ in groups)}",
                  "# HELP odin_spools_by_status Spools by status", "# TYPE odin_spools_by_status gauge"])
    for status, count, _, _, _ in groups:
        lines.append(f'odin_spools_by_status{{status="{label(status.value if status else "unknown")}"}} {count}')
    lines.extend(["# HELP odin_spools_low_stock Active spools below their low-stock threshold",
                  "# TYPE odin_spools_low_stock gauge", f"odin_spools_low_stock {low}"])
    rows = (query.outerjoin(FilamentLibrary, Spool.filament_id == FilamentLibrary.id)
            .filter(Spool.status.is_distinct_from(SpoolStatus.ARCHIVED))
            .with_entities(Spool.id, FilamentLibrary.material, FilamentLibrary.brand,
                           Spool.remaining_weight_g, Spool.initial_weight_g).limit(1001).all())
    if len(rows) > 1000:
        lines.append("# Per-spool weights omitted because they exceed 2,000 series.")
        rows = []
    for metric in ("remaining", "initial"):
        family = f"odin_spool_{metric}_grams"
        lines.extend([f"# HELP {family} {metric.capitalize()} spool weight in grams", f"# TYPE {family} gauge"])
        for identity, material, brand, remaining, initial in rows:
            labels = f'spool_id="{identity}",material="{label(material or "")}",brand="{label(brand or "")}"'
            value = remaining if metric == "remaining" else initial
            lines.append(f'{family}{{{labels}}} {value if value is not None else "NaN"}')
    return lines


def delete_org_label_designs(db, org_id: int):
    from modules.inventory.models import LabelDesign
    db.query(LabelDesign).filter(LabelDesign.org_id == org_id).delete(synchronize_session=False)


def render_order_tag(order_id, number, fmt):
    from modules.inventory.label_layout import builtin_layout
    from modules.inventory.label_render import draw_label, render_pages
    layout = builtin_layout("order", numbered_order=bool(number))
    base = (settings.odin_public_url or "").rstrip("/")
    payload = f"{base}/orders?order={order_id}" if base else f"ODIN-ORDER-{order_id}"
    def paint(value):
        return draw_label(layout, {"order.number": value}, lambda _: payload)
    raw, _ = render_pages(layout, [number or str(order_id)], paint, fmt, None)
    return raw


def visit_packing_list(db, actor, loads):
    """Count slots by visible Demand group, showing its stock only once."""
    from core.rbac import get_org_scope, is_scoped_token, token_scope_granted
    from modules.inventory.demand import demand_plan
    from modules.inventory.stock import source_stock_key, stock_identity

    if not loads:
        return []
    show_stock = not is_scoped_token(actor) or token_scope_granted(actor.get('_token_scopes') or [], 'read:spools')
    aliases = {}
    if show_stock:
        plan = demand_plan(db, actor, get_org_scope(actor), includes_orders=False, aliases=aliases)
        stock = {(row['material'], row['color']): row['stock_g'] for row in plan['rows']}
    groups = {}
    for printer, load in loads:
        material, color = load['material'], load['color']
        key = source_stock_key(material, color, aliases) if show_stock else None
        group = key or stock_identity(material, color)
        item = groups.setdefault(group, dict(material=material, color=color, slots=0, printers=[]))
        item['slots'] += 1
        if printer not in item['printers']:
            item['printers'].append(printer)
        if show_stock:
            item['stock_g'] = stock.get(key, 0) if key else None
    return list(groups.values())
