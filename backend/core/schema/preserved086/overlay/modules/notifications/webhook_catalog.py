"""Webhook choices for Settings. Print the web catalog with python -m modules.notifications.webhook_catalog."""
import json
from enum import Enum

from core.base import AlertType
from modules.notifications.event_selection import PRIVATE_EVENTS


class WebhookKind(str, Enum):
    DISCORD = "discord"
    SLACK = "slack"
    NTFY = "ntfy"
    TELEGRAM = "telegram"
    PUSHOVER = "pushover"
    WHATSAPP = "whatsapp"
    GOTIFY = "gotify"
    GENERIC = "generic"


def catalog():
    return {"kinds": [kind.value for kind in WebhookKind], "alertTypes": [kind.value for kind in AlertType if kind.value not in PRIVATE_EVENTS]}


if __name__ == "__main__":
    print(json.dumps(catalog(), indent=2))
