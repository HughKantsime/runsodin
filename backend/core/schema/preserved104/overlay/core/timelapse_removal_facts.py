"""Only the copy's inode and file clocks may differ from publication evidence."""
from core.timelapse_manifest import root_relative_facts
from core.timelapse_media_errors import RetirementUnavailable


REMOVAL_NOTICES = ('folder_changed', 'removal_interrupted', 'removal_unverified')


def removal_facts(row, stored_device, live_device, pin=None):
    projected = root_relative_facts(row, stored_device, live_device)
    if pin is not None:
        if row['device'] != stored_device:
            raise RetirementUnavailable('object_changed')
        inode, mtime, ctime = pin
        projected['inode'] = inode
        if row.get('kind') == 'file':
            projected.update(mtime_ns=mtime, ctime_ns=ctime)
    return projected
