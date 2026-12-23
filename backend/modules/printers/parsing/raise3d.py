"""RaiseTouch readings inferred from two open-source clients, pending hardware captures."""
from dataclasses import dataclass, field
from enum import Enum
import math
import re


class Raise3DState(Enum):
    IDLE = "IDLE"
    PRINTING = "PRINTING"
    PAUSED = "PAUSED"
    ERROR = "ERROR"
    UNKNOWN = "UNKNOWN"
    DISCONNECTED = "DISCONNECTED"


@dataclass
class Raise3DStatus:
    state: Raise3DState = Raise3DState.DISCONNECTED
    internal_state: str = "OFFLINE"
    raw_data: dict = field(default_factory=dict)
    bed_temp: float | None = None
    bed_target: float | None = None
    nozzle_temp: float | None = None
    nozzle_target: float | None = None
    extruders: list = field(default_factory=list)
    filename: str = ""
    progress_percent: float | None = None
    time_printing: int = 0
    remaining_minutes: int | None = None
    job_id: str = ""
    job_state: str = ""
    finished: bool = False


def _text(value):
    return value if isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 255 else ""


def _number(value):
    if type(value) in (int, float) and -1e9 < value < 1e9 and math.isfinite(value):
        return float(value)


_JSON_TYPES = {str: "string", int: "number", float: "number", bool: "boolean",
               type(None): "null", dict: "object", list: "array"}


def _progress_bucket(value):
    number = _number(value)
    if number == 0:
        return "0"
    if number == 1:
        return "1"
    if number is not None and 0 < number < 1:
        return "between 0 and 1"
    if number is not None and 1 < number <= 100:
        return "above 1 to 100"
    return "other"


def _echoed(secret, text):
    # A short secret (an access password such as 1234) is part of ordinary values (a job id 12345):
    # looking for it inside every value would reject every reply. Below eight characters only a
    # value that IS the secret counts; from eight characters up, a value that contains it.
    if not secret:
        return False
    return secret in text if len(secret) >= 8 else secret == text


def echoes_credentials(value, session, password):
    """Check even nested reply values without recursing on untrusted JSON."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif type(item) in (str, int):
            text = str(item)
            if _echoed(session, text) or _echoed(password, text):
                return True
    return False


def read_shape(path, http, body, session, *, password):
    """Build shareable evidence from scratch. Never copy raw fields or nested content."""
    shape = {"http": http, "data": "other", "keys": {}}
    if not isinstance(body, dict):
        return shape
    status = body.get("status")
    if type(status) is int and -1 <= status <= 99 and not echoes_credentials(status, session, password):
        shape["envelope_status"] = status
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if (type(code) in (str, int) and re.fullmatch(r"[0-9]{1,4}", str(code))
            and not echoes_credentials(code, session, password)):
        shape["error_code"] = code
    if "data" in body and body["data"] is None:
        shape["data"] = "null"
    data = body.get("data")
    if not isinstance(data, dict):
        return shape
    shape["data"] = "object"
    names = sorted(k for k in data if re.fullmatch(r"[A-Za-z0-9_]{1,40}", k)
                   and not echoes_credentials(k, session, password))
    shape["keys"] = {k: _JSON_TYPES[type(data[k])] for k in names[:40]}
    field = {"/printer/runningstatus": "running_status", "/job/currentjob": "job_status"}.get(path)
    if field:
        word = data.get(field)
        if (isinstance(word, str) and re.fullmatch(r"[a-z_]{1,20}", word)
                and not echoes_credentials(word, session, password)):
            shape[field] = word
    if (path == "/job/currentjob" and "print_progress" in data
            and not echoes_credentials(data["print_progress"], session, password)):
        shape["print_progress"] = _progress_bucket(data["print_progress"])
    return shape


def parse_system(data):
    if not isinstance(data, dict):
        return None
    identity = {key: _text(data.get(key)) for key in ("model", "machine_name", "firmware_version")}
    return identity if any(identity.values()) else None


def combine_state(running, job):
    """An absent job status can agree with idle, but never proves an active print."""
    if not isinstance(running, str):
        return "UNKNOWN"
    if job is None:
        return {"idle": "IDLE", "completed": "IDLE", "error": "ERROR"}.get(running, "UNKNOWN")
    if running == "idle" and isinstance(job, dict) and "job_status" not in job:
        return "IDLE"
    state = job.get("job_status") if isinstance(job, dict) else None
    if running in ("running", "busy") and state == "running":
        return "PRINTING"
    if running in ("paused", "busy") and state == "paused":
        return "PAUSED"
    if running == "error" and state == "stopped":
        return "ERROR"
    if running == "idle" and state in ("stopped", "completed"):
        return "IDLE"
    if running == "completed" and state == "completed":
        return "IDLE"
    return "UNKNOWN"


def parse_status(printer, job, basic, nozzle1, nozzle2=None):
    running = printer.get("running_status") if isinstance(printer, dict) else None
    state = combine_state(running, job)
    if state == "UNKNOWN":
        return Raise3DStatus(state=Raise3DState.UNKNOWN, internal_state=state)
    job = job or {}
    basic = basic if isinstance(basic, dict) else {}
    extruders = []
    for nozzle in ([nozzle1, nozzle2] if nozzle2 is not None else [nozzle1]):
        nozzle = nozzle if isinstance(nozzle, dict) else {}
        extruders.append({"temp": _number(nozzle.get("nozzle_cur_temp")),
                          "target": _number(nozzle.get("nozzle_tar_temp"))})
    identifier = job.get("job_id")
    progress = _number(job.get("print_progress"))
    elapsed = _number(job.get("printed_time"))
    total = _number(job.get("total_time"))
    return Raise3DStatus(
        state=Raise3DState(state), internal_state=state, raw_data={"running_status": running},
        bed_temp=_number(basic.get("heatbed_cur_temp")), bed_target=_number(basic.get("heatbed_tar_temp")),
        extruders=extruders, nozzle_temp=extruders[0]["temp"], nozzle_target=extruders[0]["target"],
        filename=_text(job.get("file_name")), job_state=_text(job.get("job_status")),
        job_id=str(identifier) if type(identifier) is int and 0 <= identifier < 2**64 else _text(identifier),
        finished=state == "IDLE" and (running == "completed" or job.get("job_status") == "completed"),
        # A value in [0, 1] could be a ratio or a percentage.
        progress_percent=progress if progress is not None and 1 < progress <= 100 else None,
        time_printing=int(elapsed) if elapsed and elapsed > 0 else 0,
        remaining_minutes=int((total - elapsed) // 60) if total and elapsed is not None and 0 <= elapsed <= total else None,
    )
