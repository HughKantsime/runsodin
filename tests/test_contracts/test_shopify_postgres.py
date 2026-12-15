"""Use the existing disposable PostgreSQL database and real owner locks."""
import pytest

from tests.test_contracts.test_square_store_concurrency import pg_url
from tests.test_contracts.test_square_setup_rulings_postgres import review_db
from tests.test_contracts.test_square_readonly_workflow import shop
from tests.test_contracts.test_shopify_import import api, concurrent_imports, fake

pytestmark = pytest.mark.postgresql


def test_postgres_simultaneous_imports_and_replay(api, fake, monkeypatch):
    concurrent_imports(api, fake, monkeypatch)
