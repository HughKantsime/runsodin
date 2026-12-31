"""
modules/notifications/schemas.py — Pydantic schemas for the notifications domain.
"""

import re
import ssl
from datetime import datetime
from typing import Optional, List, Dict, Any, Literal
from enum import Enum
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.base import AlertType, AlertSeverity


# Schema-layer enums (mirror of ORM enums, used in Pydantic validators)
class AlertTypeEnum(str, Enum):
    PRINT_COMPLETE = "print_complete"
    PRINT_FAILED = "print_failed"
    PRINT_PAUSED = "print_paused"
    PRINT_CANCELLED = "print_cancelled"
    PRINTER_ERROR = "printer_error"
    SPOOL_LOW = "spool_low"
    MAINTENANCE_OVERDUE = "maintenance_overdue"
    JOB_SUBMITTED = "job_submitted"
    JOB_APPROVED = "job_approved"
    JOB_REJECTED = "job_rejected"
    SPAGHETTI_DETECTED = "spaghetti_detected"
    FIRST_LAYER_ISSUE = "first_layer_issue"
    DETACHMENT_DETECTED = "detachment_detected"
    BED_COOLED = "bed_cooled"
    QUEUE_ADDED = "queue_added"
    QUEUE_SKIPPED = "queue_skipped"
    QUEUE_FAILED_START = "queue_failed_start"
    AUDIT_INTEGRITY = "audit_integrity"
    PRINTER_OFFLINE = "printer_offline"
    FIRST_LAYER_DONE = "first_layer_done"
    PRINT_STARTED = "print_started"
    SYSTEM = "system"


class AlertSeverityEnum(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


# ============== Alert Schemas ==============

class AlertResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("alert_type", "severity", mode="before")
    @classmethod
    def normalize_legacy_classification(cls, value, info):
        if isinstance(value, str):
            value = value.lower()
            if info.field_name == "severity":
                # Match the dispatcher and the UI's red critical / green info tones.
                value = {"error": "critical", "success": "info"}.get(value, value)
        return value

    id: int
    user_id: int
    alert_type: AlertTypeEnum
    severity: AlertSeverityEnum
    title: str
    message: Optional[str] = None
    is_read: Optional[bool] = False
    is_dismissed: Optional[bool] = False
    printer_id: Optional[int] = None
    job_id: Optional[int] = None
    spool_id: Optional[int] = None
    metadata_json: Optional[Dict[str, Any]] = None
    created_at: datetime

    # Populated by API for display
    printer_name: Optional[str] = None
    job_name: Optional[str] = None
    spool_name: Optional[str] = None
    condition_active: Optional[bool] = None


class AlertSummary(BaseModel):
    """Aggregated alert counts for dashboard widget."""
    print_paused: int = 0
    print_failed: int = 0
    spool_low: int = 0
    maintenance_overdue: int = 0
    total: int = 0


class AlertPreferenceBase(BaseModel):
    alert_type: AlertTypeEnum
    in_app: bool = True
    browser_push: bool = False
    email: bool = False
    threshold_value: Optional[float] = None


class AlertPreferenceResponse(AlertPreferenceBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int


class AlertPreferencesUpdate(BaseModel):
    """Bulk update of all alert preferences for a user."""
    preferences: List[AlertPreferenceBase]


# ============== Push Subscription Schemas ==============

class PushSubscriptionCreate(BaseModel):
    """Accepts the flat ODIN shape and the browser's PushSubscription.toJSON()
    shape ({endpoint, expirationTime, keys: {p256dh, auth}})."""
    endpoint: str
    p256dh_key: str
    auth_key: str

    @model_validator(mode="before")
    @classmethod
    def _accept_browser_shape(cls, data):
        if isinstance(data, dict) and isinstance(data.get("keys"), dict):
            keys = data["keys"]
            data = {k: v for k, v in data.items() if k not in ("keys", "expirationTime")}
            data.setdefault("p256dh_key", keys.get("p256dh"))
            data.setdefault("auth_key", keys.get("auth"))
        return data


# ============== SMTP Config Schemas ==============

SmtpEncryption = Literal["starttls", "implicit"]


class SmtpConfigBase(BaseModel):
    auth: Literal["password", "microsoft365"] = "password"
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = Field(default="", repr=False)
    enabled: bool = False
    host: str = ""
    port: int = 587
    username: str = ""
    password: str = Field(default="", repr=False)
    from_address: str = ""
    use_tls: bool = True
    encryption: SmtpEncryption = "starttls"
    verify_certificate: bool = True
    ca_certificate: str = ""
    # Application URL used in emailed links (password reset). None leaves the
    # stored value unchanged; "" clears it.
    base_url: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _mail_settings(cls, data):
        # FastAPI includes invalid field values in validation errors. Never echo credentials.
        from fastapi import HTTPException
        if not isinstance(data, dict) or any(not isinstance(data.get(k, ""), str)
                                             for k in ("password", "client_secret")):
            raise HTTPException(400, "Check the mail settings and enter the password or client secret as text.")
        pem = data.get("ca_certificate", "")
        if pem != "":
            # OpenSSL can skip non-certificate blocks, including a private key
            # pasted alongside a valid certificate. Keep only certificates, without
            # the notes that OpenSSL exports around them.
            block = r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----"
            try:
                if not isinstance(pem, str) or len(pem) > 65536:
                    raise ValueError
                blocks = re.findall(block, pem, re.ASCII)
                if not blocks or "-----" in re.sub(block, "", pem, flags=re.ASCII):
                    raise ValueError
                pem = "\n".join(blocks) + "\n"
                ssl.create_default_context(cadata=pem)
                data = {**data, "ca_certificate": pem}
            except (ValueError, ssl.SSLError):
                raise HTTPException(400, "The certificate must be in PEM format.") from None
        if data.get("auth") == "microsoft365":
            return {k: v for k, v in data.items() if k not in ("host", "port", "use_tls", "verify_certificate", "ca_certificate")}
        return data


class SmtpConfigResponse(BaseModel):
    """SMTP config response without credentials."""
    auth: str = "password"
    tenant_id: str = ""
    client_id: str = ""
    client_secret_set: bool = False
    enabled: bool = False
    host: str = ""
    port: int = 587
    username: str = ""
    password_set: bool = False
    from_address: str = ""
    use_tls: bool = True
    encryption: SmtpEncryption = "starttls"
    encryption_stored: bool = False
    verify_certificate: Optional[bool] = True
    verify_certificate_inferred: Optional[bool] = None
    ca_certificate: str = ""
    base_url: str = ""
