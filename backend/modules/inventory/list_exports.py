"""CSV responses shared by the spool and filament exports."""
import csv
import io
import json

from fastapi import Response
from core.csv_text import csv_text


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
