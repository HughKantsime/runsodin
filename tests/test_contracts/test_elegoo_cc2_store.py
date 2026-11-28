from types import SimpleNamespace

import pytest

from modules.printers import elegoo_cc2_store as store
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@both_databases
def test_store_round_trip_and_replace(review_db):
    engine = review_db.get_bind()
    key = 'cc2_test'
    first = {'status': {'layers': [1, 2]}, 'active': True}
    second = {'status': None}
    with engine.begin() as conn:
        assert store.get(conn, key) == {}
        store.put(conn, key, first)
    with engine.begin() as conn:
        assert store.get(conn, key) == first
        store.put(conn, key, second)
    with engine.connect() as conn:
        assert store.get(conn, key) == second


@pytest.fixture
def clock(review_db, monkeypatch):
    monkeypatch.setattr('core.db.engine', review_db.get_bind())
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(store, 'time', SimpleNamespace(time=lambda: clock.now))
    return clock


@both_databases
def test_slot_expires_and_only_current_owner_can_release(review_db, clock):
    first = store.RequestSlot('192.0.2.17')
    next_slot = store.RequestSlot('192.0.2.17')
    assert first.acquire()
    assert not next_slot.acquire()
    clock.now += first.LEASE_SECONDS
    assert next_slot.acquire()
    lease = {'owner': next_slot.owner, 'until': clock.now + next_slot.LEASE_SECONDS}
    first.release(2)
    assert store.get(review_db, next_slot.key) == lease

    next_slot.release(2)
    assert store.get(review_db, next_slot.key) == {'until': clock.now + 2}
    assert not first.acquire()
    clock.now += 2
    assert first.acquire()


@both_databases
def test_renew_checks_the_stored_owner(review_db, clock):
    slot = store.RequestSlot('192.0.2.17')
    assert slot.acquire()
    clock.now += slot.LEASE_SECONDS * .75
    assert slot.renew()
    expected_until = clock.now + slot.LEASE_SECONDS
    assert slot.until == expected_until
    assert store.get(review_db, slot.key) == {'owner': slot.owner, 'until': expected_until}

    # The caller still has a live local deadline, but the persisted owner has changed.
    other = store.RequestSlot('192.0.2.17')
    replacement = {'owner': other.owner, 'until': expected_until}
    store.put(review_db, slot.key, replacement)
    review_db.commit()
    clock.now += slot.LEASE_SECONDS * .75
    assert slot.renew() is False
    assert store.get(review_db, slot.key) == replacement
