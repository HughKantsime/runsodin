"""Farm-wide limits. Only the member list is scoped to the caller's printers."""
from importlib import import_module

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import check_org_access, require_role, require_superadmin
from license_manager import require_feature
from modules.jobs.services import not_before, power_circuits, sqlite_writer
from modules.printers.models import Printer

router = APIRouter(tags=["Printers"])
schema = import_module("core.schema.migrations.118_power_circuits")
circuits, members = schema.circuits, schema.members


@router.get("/power-circuits")
def list_circuits(db: Session = Depends(get_db),
                  current_user=Depends(require_role("viewer", scope="read:printers"))):
    now = not_before.now_utc()
    loads = power_circuits.load(db, now)
    rows = db.execute(select(circuits.c.id, circuits.c.name, circuits.c.limit_watts,
        members.c.printer_id, members.c.print_watts, Printer.name.label("printer"), Printer.org_id, Printer.shared)
        .select_from(circuits.outerjoin(members).outerjoin(Printer, Printer.id == members.c.printer_id))
        .order_by(circuits.c.name, Printer.name))
    result = {}
    for row in rows:
        if row.id not in result:
            circuit = loads.get(row.printer_id)
            active = circuit.printing(now) if circuit else set()
            result[row.id] = dict(id=row.id, name=row.name, limit_watts=row.limit_watts,
                                  load_now_watts=sum(circuit.watts[pid] for pid in active), printers=[])
        if row.printer_id and (row.shared or check_org_access(current_user, row.org_id)):
            result[row.id]["printers"].append(dict(printer_id=row.printer_id, name=row.printer,
                print_watts=row.print_watts, printing_now=row.printer_id in active))
    return list(result.values())


def invalid(field, message, **details):
    raise HTTPException(422, dict(field=field, message=message, **details))


def validate(db, body, circuit_id):
    name, limit, chosen = body.get("name"), body.get("limit_watts"), body.get("printers")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
        invalid("name", "Enter a circuit name with 1 to 80 characters.")
    name = name.strip()
    if type(limit) is not int or not 100 <= limit <= 100000:
        invalid("limit_watts", "Enter a limit from 100 to 100000 watts.")
    if not isinstance(chosen, list):
        invalid("printers", "Choose the printers on this circuit.")
    if any(r.id != circuit_id and r.name.casefold() == name.casefold()
           for r in db.execute(select(circuits.c.id, circuits.c.name))):
        invalid("name", "That circuit name is already in use.", code="duplicate")
    ids = {}
    for item in chosen:
        pid = item.get("printer_id") if isinstance(item, dict) else None
        if type(pid) is not int or not 1 <= pid <= 2147483647:
            invalid("printers", "Choose an existing printer.")
        if pid in ids:
            invalid("printers", "Choose each printer only once.")
        watts = item.get("print_watts")
        if type(watts) is not int or not 10 <= watts <= 10000:
            invalid("print_watts", "Enter a draw from 10 to 10000 watts.", printer_id=pid)
        ids[pid] = watts
    printers = dict(db.execute(select(Printer.id, Printer.name).where(Printer.id.in_(ids))
                               .order_by(Printer.id).with_for_update()).all())
    occupied = dict(db.execute(select(members.c.printer_id, circuits.c.name).select_from(members.join(circuits))
                               .where(members.c.printer_id.in_(ids), members.c.circuit_id != circuit_id)).all())
    for pid, watts in ids.items():
        if pid not in printers:
            invalid("printers", "That printer no longer exists.")
        printer = printers[pid]
        if pid in occupied:
            invalid("print_watts", f"{printer} is already on circuit {occupied[pid]}.",
                    printer_id=pid, printer=printer, circuit=occupied[pid])
        if watts > limit:
            invalid("print_watts", f"{printer} alone draws more than this circuit allows.",
                    printer_id=pid, printer=printer)
    return name, limit, [dict(printer_id=pid, print_watts=w) for pid, w in ids.items()]


def change(db, actor, circuit_id, body):
    require_feature("power_circuits")
    try:
        sqlite_writer(db)
        if circuit_id is not None:
            old = db.execute(select(circuits).where(circuits.c.id == circuit_id).with_for_update()).first()
            if not old:
                raise HTTPException(404, "Circuit not found.")
        if body is None:
            name, limit, action = old.name, old.limit_watts, "deleted"
            chosen = [dict(r) for r in db.execute(select(members.c.printer_id, members.c.print_watts)
                      .where(members.c.circuit_id == circuit_id)).mappings()]
            db.execute(circuits.delete().where(circuits.c.id == circuit_id))
        else:
            name, limit, chosen = validate(db, body, circuit_id)
            now = not_before.now_utc()
            values = dict(name=name, limit_watts=limit, updated_at=now, updated_by=actor.get("id"))
            if circuit_id is None:
                action = "created"
                circuit_id = db.execute(circuits.insert().values(created_at=now, **values)).inserted_primary_key[0]
            else:
                action = "updated"
                db.execute(circuits.update().where(circuits.c.id == circuit_id).values(**values))
                db.execute(members.delete().where(members.c.circuit_id == circuit_id))
            if chosen:
                db.execute(members.insert(), [dict(circuit_id=circuit_id, **p) for p in chosen])
        details = dict(id=circuit_id, name=name, limit_watts=limit, printers=chosen)
        log_audit(db, "power_circuit." + action, "power_circuit", circuit_id, details)
        db.commit()
        return details
    except IntegrityError as exc:
        db.rollback()
        if "uq_power_circuits_name" in str(exc.orig):
            invalid("name", "That circuit name is already in use.", code="duplicate")
        invalid("printers", "The printer list changed. Refresh it and try again.")
    except Exception:
        db.rollback()
        raise


@router.post("/power-circuits")
def add_circuit(body: dict, db: Session = Depends(get_db),
                current_user=Depends(require_superadmin(scope="write:printers"))):
    return change(db, current_user, None, body)


@router.put("/power-circuits/{circuit_id}")
def edit_circuit(body: dict, circuit_id: int = Path(gt=0), db: Session = Depends(get_db),
                 current_user=Depends(require_superadmin(scope="write:printers"))):
    return change(db, current_user, circuit_id, body)


@router.delete("/power-circuits/{circuit_id}")
def delete_circuit(circuit_id: int = Path(gt=0), db: Session = Depends(get_db),
                   current_user=Depends(require_superadmin(scope="write:printers"))):
    return change(db, current_user, circuit_id, None)
