"""Every FEATURES.md feature section keeps its bullets under a ### subsection.

The site sync (odin-site scripts/sync-from-odin.mjs) reads each '## N.' section's
'### N.M' subsections; bullets directly under the '##' heading are dropped, which
left the site's section 7 (Consumables) empty."""
import re
from pathlib import Path

FEATURES = (Path(__file__).resolve().parents[2] / "FEATURES.md").read_text(encoding="utf-8")


def test_numbered_sections_put_bullets_under_a_subsection():
    orphans = []
    section = None
    in_subsection = False
    for line in FEATURES.splitlines():
        if re.match(r"^## \d+\. ", line):
            section, in_subsection = line, False
        elif line.startswith("## "):
            section, in_subsection = None, False
        elif line.startswith("### "):
            in_subsection = True
        elif section and not in_subsection and line.startswith("- "):
            orphans.append((section, line))
    assert orphans == []


def test_maintenance_guide_lists_count_and_filament_progress_since_service():
    tracking = FEATURES.split('### 17.1 Maintenance Tracking', 1)[1].split('\n## ', 1)[0]
    assert any('prints' in line and 'grams' in line and 'since service' in line
               for line in tracking.lower().splitlines())


def test_maintenance_guide_explains_unknown_backdated_readings():
    guide = (Path(__file__).resolve().parents[2] / 'docs/features/maintenance.md').read_text().lower()
    for phrase in ('unknown', 'retained print history', 'deleted spool', 'no recorded time', 'without a date'):
        assert phrase in guide


def test_documented_job_states_match_the_lifecycle():
    from core.base import JobStatus

    line, = [line.removeprefix("- States: ") for line in FEATURES.splitlines() if line.startswith("- States: ")]
    names = [re.sub(r" \([^()]*\)$", "", entry).lower() for entry in line.split(", ")]
    assert names == ["submitted", "rejected", "pending", "scheduled", "printing", "paused", "completed", "failed", "cancelled"]
    assert set(names) == {status.value for status in JobStatus}


def test_plate_clear_documents_recording_and_confirmed_start_next():
    line, = [line for line in FEATURES.splitlines() if line.startswith("- **Plate Cleared Confirmation**")]
    assert line == ("- **Plate Cleared Confirmation** — With automatic dispatch on, confirming the cleared bed releases "
                    "the next queued job on printers set to wait. Otherwise it records the cleared bed. Operators and "
                    "admins can confirm with `POST /api/printers/{id}/plate-cleared`. On supported printers, “Bed clear, "
                    "start next” starts the suggested job after confirmation.")
