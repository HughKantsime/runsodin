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
