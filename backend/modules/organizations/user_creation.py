"""All runtime user creation goes through this capacity-checked insert."""
from threading import Lock

from sqlalchemy import event, text
from sqlalchemy.orm import Session
from core.db_compat import execute_insert_returning_id
from core.license_capacity import lock_capacity


_seat_lock = Lock()


@event.listens_for(Session, "after_transaction_end")
def _release_seat_lock(db, transaction):
    if transaction.parent is None and db.info.pop("user_seat_locked", False):
        _seat_lock.release()


def create_user_record(db, *, username, email, password_hash, role, group_id=None,
                       is_active=True, oidc_subject=None, oidc_provider=None,
                       oidc_issuer=None, last_login=None):
    from license_manager import check_user_limit
    # Take the database lock first. Classroom and setup may already own
    # the SQLite writer. A roster can insert many users in one transaction.
    lock_capacity(db, "users")
    if not db.info.get("user_seat_locked"):
        _seat_lock.acquire()
        db.info["user_seat_locked"] = True
    check_user_limit(db.execute(text("SELECT COUNT(*) FROM users")).scalar())
    return execute_insert_returning_id(db,
        "INSERT INTO users (username,email,password_hash,role,group_id,is_active,"
        "oidc_subject,oidc_provider,oidc_issuer,last_login) VALUES "
        "(:username,:email,:password_hash,:role,:group_id,:is_active,"
        ":oidc_subject,:oidc_provider,:oidc_issuer,:last_login)",
        {"username": username, "email": email, "password_hash": password_hash,
         "role": role, "group_id": group_id, "is_active": is_active,
         "oidc_subject": oidc_subject, "oidc_provider": oidc_provider,
         "oidc_issuer": oidc_issuer, "last_login": last_login})
