"""The request budget must follow the production router on both API mounts."""
import re

from fastapi.routing import APIRoute
from starlette.routing import Mount, compile_path

from core.multipart_bounds import UPLOAD_LIMITS
from core.print_upload_limits import DEFAULT_REQUEST_BODY_BYTES
from core.request_body_budget import EXCEPTIONS, request_limit
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_slicer_receiver import production_client  # noqa: F401


def routes_at(routes, prefix=""):
    for route in routes:
        if isinstance(route, Mount):
            yield from routes_at(route.routes, prefix + route.path)
        elif isinstance(route, APIRoute):
            yield from ((method, prefix + route.path) for method in route.methods)


def test_policy_matches_real_routes(production_client):
    routes = set(routes_at(production_client.app.routes))
    for prefix in ("/api", "/api/v1"):
        for method, path, limit in EXCEPTIONS:
            assert (method, prefix + path) in routes
            concrete = prefix + re.sub(r"{\w+}", "1", path)
            assert request_limit(method, concrete) == request_limit(method, concrete + "/") == limit
        for method, path in (*UPLOAD_LIMITS, ("POST", "/education/submissions")):
            assert (method, prefix + path) in routes
            concrete = prefix + re.sub(r"{\w+}", "1", path)
            assert request_limit(method, concrete) is None
            assert request_limit(method, concrete + "/") is None
    slicer = ("POST", "/slicer/api/files/local")
    assert slicer in routes and request_limit(*slicer) is None
    assert request_limit(slicer[0], slicer[1] + "/") is None


def test_exception_patterns_are_sorted_unique_and_reachable():
    rows = [(method, path) for method, path, _ in EXCEPTIONS]
    assert rows == sorted(set(rows))
    prior = list(UPLOAD_LIMITS) + [("POST", "/education/submissions")]
    for method, path in rows:
        # A previous single-segment parameter also matches the later template's braces.
        assert not any(m == method and compile_path(p)[0].fullmatch(path) for m, p in prior), path
        prior.append((method, path))


def test_only_real_mounts_methods_and_single_segments_get_larger_limits():
    for method, path in [
        ("POST", "/api/print-files/upload//"), ("POST", "/api/profiles//"),
        ("GET", "/api/print-files/upload"), ("POST", "/print-files/upload"),
        ("POST", "/api/slicer/api/files/local"), ("POST", "/api/v1/slicer/api/files/local"),
        ("POST", "/apix/education/submissions"), ("POST", "/api/models//revisions"),
        ("POST", "/api/v1/models/1/more/revisions"), ("POST", "/api/education/roster/school/confirm"),
        ("GET", "/api/profiles/1"), ("POST", "/api/profiles/1/revisions/more"),
    ]:
        assert request_limit(method, path) == DEFAULT_REQUEST_BODY_BYTES


def test_only_headroom_rows_are_fractional():
    # The refusal names whole MiB; a row may exceed a whole MiB only by the catalogue headroom.
    from core.print_upload_limits import MIB
    from core.request_body_budget import CATALOGUE_HEADROOM
    assert all(limit % MIB in (0, CATALOGUE_HEADROOM) for _, _, limit in EXCEPTIONS)
