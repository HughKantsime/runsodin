"""Claims ledger row 43 (B152): the README must describe the optional update check, not deny it.

B217 h: "at most once a day" is the automatic check; a check started by hand is limited to once a minute."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUTOMATIC = "asks GitHub for the release list automatically at most once a day"


def test_readme_describes_the_optional_update_check():
    assert (ROOT / "backend/modules/system/update_check.py").exists()
    readme = (ROOT / "README.md").read_text()
    assert "no update checker" not in readme.lower()
    assert readme.count("Update checks are off unless an administrator turns them on") == 2
    assert "Optional update check" in (ROOT / "FEATURES.md").read_text()


def test_once_a_day_is_claimed_for_the_automatic_check_only():
    readme = (ROOT / "README.md").read_text()
    assert readme.count(AUTOMATIC) == 2
    assert "release list at most once a day" not in readme
    # The sentence stays in the release notes it shipped in: under Unreleased before a cut, under the version after.
    assert (ROOT / "CHANGELOG.md").read_text().count(AUTOMATIC) == 1


def test_the_code_limits_match_the_sentence(monkeypatch):
    """Automatic: never twice within a day. By hand: refused inside a minute."""
    from datetime import datetime, timedelta, timezone

    import pytest
    from fastapi import HTTPException

    from modules.system import update_check

    noon = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    pref = {"enabled": True, "offset_minutes": 0, "enabled_at": "2026-12-01T00:00:00+00:00"}
    started = noon - timedelta(hours=1)
    todays_slot = noon.replace(hour=0)
    assert update_check.due_slot(pref, {}, noon, started) == todays_slot
    ran_at_noon = {"scheduled_at": todays_slot.isoformat(), "attempt_at": noon.isoformat(),
                   "scheduled_attempt_at": noon.isoformat()}
    assert update_check.due_slot(pref, ran_at_noon, noon + timedelta(hours=1), started) is None
    # The next day's slot has come, but the last automatic request was under a day ago.
    next_slot_reached = noon + timedelta(hours=12, minutes=30)
    assert update_check.due_slot(pref, ran_at_noon, next_slot_reached, started) is None
    assert update_check.due_slot(pref, ran_at_noon, noon + timedelta(days=1), started) == todays_slot + timedelta(days=1)

    result = {"attempt_at": (noon - timedelta(seconds=30)).isoformat()}
    monkeypatch.setattr(update_check, "disabled_reason", lambda: None)
    monkeypatch.setattr(update_check, "now", lambda: noon)
    monkeypatch.setattr(update_check, "lock_setting", lambda db: None)
    monkeypatch.setattr(update_check, "read", lambda db, key: pref if key == update_check.SETTING else result)

    class Session:
        def rollback(self):
            pass

    with pytest.raises(HTTPException) as refused:
        update_check.run_check(Session())
    assert refused.value.status_code == 429
    assert refused.value.detail == "Please wait a minute before checking again."
