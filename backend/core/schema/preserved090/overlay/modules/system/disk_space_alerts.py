"""Five-minute data volume check from the supervised report runner."""
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite

from core.models import SystemConfig
from modules.notifications.services import deliver_staged_alert
from modules.system.backup_failure_alerts import active_platform_admins, stage_admin_alert

log = logging.getLogger("odin.disk_space")
GB = 10**9
MIN_FREE_BYTES = 2 * GB
MIN_FREE_PERCENT = 10
RECOVERY_FREE_BYTES = 3 * GB
RECOVERY_FREE_PERCENT = 12
REPEAT = timedelta(days=1)
LAST_ALERT = "disk_space_low_last_alert_at"
_last_read_warning = None


def data_directory():
    return Path(os.getenv("ODIN_DATA_DIR", "/data"))


def check_disk_space(session_factory, *, now=None):
    global _last_read_warning
    try:
        usage = shutil.disk_usage(data_directory())
        if usage.total <= 0:
            raise OSError("Volume size unavailable")
    except OSError:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if _last_read_warning is None or now - _last_read_warning >= REPEAT:
            log.warning("Could not read the free space on the data disk")
            _last_read_warning = now
        return

    percent = 100 * usage.free / usage.total
    low = percent < MIN_FREE_PERCENT or usage.free < MIN_FREE_BYTES
    recovered = percent >= RECOVERY_FREE_PERCENT and usage.free >= RECOVERY_FREE_BYTES
    if not low and not recovered:
        return
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with session_factory() as db:
        config = SystemConfig.__table__
        marker = db.get(SystemConfig, LAST_ALERT)
        if recovered:
            if marker is not None:
                db.execute(delete(config).where(config.c.key == LAST_ALERT,
                                                config.c.value['at'].as_string() == marker.value['at']))
                db.commit()
            return
        cutoff = (now - REPEAT).isoformat(timespec='microseconds')
        if marker is not None and marker.value['at'] > cutoff:
            return
        admins = active_platform_admins(db)
        if not admins:
            return
        # Claim the interval atomically with the inbox rows, even across a runner restart
        # or two overlapping checks. Ordinary healthy and suppressed checks only read.
        dialect = postgresql if db.get_bind().dialect.name == 'postgresql' else sqlite
        claim = dialect.insert(config).values(key=LAST_ALERT, value={'at': now.isoformat(timespec='microseconds')})
        claimed = db.execute(claim.on_conflict_do_update(
            index_elements=[config.c.key], set_={'value': claim.excluded.value},
            where=config.c.value['at'].as_string() <= cutoff,
        ).returning(config.c.key)).scalar_one_or_none()
        if claimed is None:
            return
        message = (f"The data disk has {usage.free / GB:.2f} GB free out of {usage.total / GB:.2f} GB "
                   f"({percent:.1f}% free).\nTimelapse recordings are usually the cause. "
                   "Open Timelapses to see your recordings.")
        plan = stage_admin_alert(db, "Low disk space", message, {"kind": "disk_space_low"}, admins)
        db.commit()
        deliver_staged_alert(db, plan)
