"""Trusted service bootstrap for independently supervised monitor processes."""
from core.registry import registry


def bootstrap_monitor_authority() -> None:
    """Fail before connections or lifecycle writes if required authority is absent."""
    try:
        from modules.orders import register_providers as register_order_providers

        register_order_providers(registry)
    except Exception:
        raise RuntimeError("Monitor production authority initialization failed") from None
    try:
        from modules.organizations import register_providers
        from core.interfaces.education_policy import EducationPolicyProvider

        register_providers(registry)
        policy = registry.get_provider("EducationPolicyProvider")
        if not isinstance(policy, EducationPolicyProvider):
            raise TypeError("Invalid Education policy")
    except Exception:
        raise RuntimeError("Monitor Education authority initialization failed") from None
    try:
        from core.event_bus import get_event_bus
        from modules.printers import register_subscribers

        register_subscribers(get_event_bus())
        from modules.notifications.services import register_start_alert
        register_start_alert(get_event_bus())
    except Exception:
        raise RuntimeError("Monitor event initialization failed") from None
