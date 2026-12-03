"""Job-level start refusals that auto-dispatch may skip to try the next job."""
from modules.jobs.services import not_before


def held(job, now=None):
    return job.get("hold") not in (None, False, 0)


def starts_later(job, now=None):
    return not_before.blocks(job.get("not_before"), now)


PERSON_START_GATES = {"hold": held, "not_before": starts_later}


def person_start_refusal(job, now):
    return next((reason for reason, blocks in PERSON_START_GATES.items() if blocks(job, now)), None)
