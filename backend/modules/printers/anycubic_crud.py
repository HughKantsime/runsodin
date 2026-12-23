"""Protocol-specific credential rules shared by printer create and update routes."""

from fastapi import HTTPException


def validate_credentials(api_type, api_key):
    """Check the supplied credentials against the selected protocol."""
    if api_type == "raise3d" and not (api_key or "").strip():
        raise HTTPException(400, "Enter the Raise3D access password.")
    if api_type == "elegoo_cc2":
        from modules.printers.adapters.elegoo_cc2 import Refusal, credentials
        serial, sep, code = (api_key or '').partition('|')
        try:
            credentials(serial if sep else '', code)
        except Refusal as exc:
            raise HTTPException(400, str(exc)) from None
    if api_type == "anycubic_lan" and api_key:
        raise HTTPException(400, "Anycubic LAN does not accept credentials")


def prepare_update_credentials(update_data, current_api_type, current_host=None):
    """Keep saved credentials for edits, never carry them to a different protocol."""
    kind = update_data.get("api_type", current_api_type)
    if kind == 'raise3d' and not (update_data.get('api_host', current_host) or '').strip():
        raise HTTPException(400, "Enter the Raise3D printer address.")
    if current_api_type in ('elegoo_cc2', 'raise3d') and kind != current_api_type:
        update_data.setdefault('api_key', None)
    if kind in ('elegoo_cc2', 'raise3d') and ('api_key' in update_data or kind != current_api_type):
        validate_credentials(kind, update_data.get('api_key'))
    if kind == "anycubic_lan":
        validate_credentials("anycubic_lan", update_data.get("api_key"))
        update_data["api_key"] = None
