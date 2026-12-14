"""Direct route calls bypass FastAPI dependency injection."""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def probe_unsaved_printer(request, current_user):
    from modules.printers.models import Printer
    from modules.printers.routes_crud import test_printer_connection

    engine = create_engine('sqlite://')
    try:
        Printer.__table__.create(engine)
        with Session(engine) as db:
            return test_printer_connection(request, current_user, db)
    finally:
        engine.dispose()
