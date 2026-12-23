"""The API viewer uses only files from ODIN's web build."""
from html import escape
from pathlib import Path

from fastapi.responses import HTMLResponse


def docs_page(root_path: str, dist: Path) -> HTMLResponse:
    root = escape(root_path.rstrip("/"))
    assets = dist / "assets" / "api-docs"
    if not all((assets / name).is_file() for name in ("swagger-ui.css", "swagger-ui-bundle.js", "init.js")):
        return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ODIN API documentation</title></head>
<body>
  <h1>ODIN API documentation</h1>
  <p>The documentation viewer is part of the ODIN web build, which is missing on this server.</p>
  <a href="{root}/openapi.json">Open the API description (JSON)</a>
</body></html>""")

    base = f"{root}/assets/api-docs"
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ODIN API documentation</title>
  <link rel="icon" href="{root}/favicon.svg">
  <link rel="stylesheet" href="{base}/swagger-ui.css">
</head>
<body>
  <div id="swagger-ui" data-spec-url="{root}/openapi.json"></div>
  <script src="{base}/swagger-ui-bundle.js"></script>
  <script src="{base}/init.js"></script>
</body>
</html>""")
