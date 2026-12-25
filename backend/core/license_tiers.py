"""Canonical license tier capabilities."""
# ── Tier definitions ──
TIERS = {
    "community": {
        "name": "Community",
        "max_printers": 5,
        "max_users": 1,
        # Browser push is included in every tier (it is listed in each tier below too).
        "features": ["push_notifications", "cost_calculator"],
    },
    "pro": {
        "name": "Pro",
        "max_printers": None,
        "max_users": None,
        "features": [
            "multi_user", "rbac", "sso", "white_label",
            "permissions", "branding",
            "webhooks", "email_notifications", "push_notifications",
            "orders", "products", "bom",
            "analytics", "csv_export",
            "maintenance", "care_counters", "visit_list", "attended_finish", "auto_planning", "printer_availability", "power_circuits", "plate_planner",
            "usage_reports",
        ],
    },
    "education": {
        "name": "Education",
        "max_printers": None,
        "max_users": None,
        "features": [
            "multi_user", "rbac", "sso", "white_label",
            "permissions", "branding",
            "webhooks", "email_notifications", "push_notifications",
            "orders", "products", "bom",
            "analytics", "csv_export",
            "maintenance", "care_counters", "visit_list", "attended_finish", "auto_planning", "printer_availability", "power_circuits", "plate_planner",
            "job_approval", "user_groups", "print_quotas", "usage_reports",
            "education_workflows", "term_retention", "classes", "training_signoff", "program_reports", "roster_sync",
        ],
    },
    "enterprise": {
        "name": "Enterprise",
        "max_printers": None,
        "max_users": None,
        "features": [
            "multi_user", "rbac", "sso", "white_label",
            "permissions", "branding",
            "webhooks", "email_notifications", "push_notifications",
            "orders", "products", "bom",
            "analytics", "csv_export",
            "maintenance", "care_counters", "visit_list", "attended_finish", "auto_planning", "printer_availability", "power_circuits", "plate_planner",
            "job_approval", "user_groups", "print_quotas", "usage_reports",
            "education_workflows", "term_retention", "classes", "training_signoff", "program_reports", "roster_sync",
            "mqtt_republish", "audit_export", "controlled_parts", "audit_integrity", "siem_stream", "traceability",
        ],
    },
}

