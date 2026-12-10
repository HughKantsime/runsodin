"""Text cells written to downloadable CSV files."""


def csv_text(value):
    if value is None:
        return ''
    value = str(value)
    return "'" + value if value.startswith(('=', '+', '-', '@', '\t', '\r')) else value
