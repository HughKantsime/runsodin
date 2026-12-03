"""Response and audit helpers shared by the spool and filament exports."""
import csv
import io
import json
from inspect import signature

from fastapi import Response
from core.csv_text import csv_text
from modules.inventory.listing import LibraryFilters, SpoolFields


FILAMENT_EXPORT_PARAMS = {"format"} | signature(LibraryFilters).parameters.keys()
SPOOL_EXPORT_PARAMS = FILAMENT_EXPORT_PARAMS | signature(SpoolFields).parameters.keys()


def export_filter_presence(params, allowed):
    presence = {name: True for name in allowed if name in params}
    if any(name.startswith("custom.") for name in params):
        presence["custom"] = True
    return presence


def csv_download(name, columns, rows, response):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(columns)
    writer.writerows(rows)
    return Response(stream.getvalue(), media_type="text/csv", headers={
        **({"X-Total-Count": response.headers["X-Total-Count"]} if "X-Total-Count" in response.headers else {}),
        "Content-Disposition": f"attachment; filename={name}_export.csv"})


def csv_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return csv_text(value) if isinstance(value, str) else value
