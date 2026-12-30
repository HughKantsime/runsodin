from pathlib import Path


def test_retry_video_changelog_covers_timeout_and_restart():
    changelog = (Path(__file__).resolve().parents[2] / 'CHANGELOG.md').read_text()
    entries = [line for line in changelog.splitlines() if line.startswith('- Timelapses:') and 'Retry video' in line]
    assert entries == [
        '- Timelapses: a recording whose video failed because the video step ran out of time or was cut off '
        'by a restart can be tried again with Retry video, as long as its frames are still there.'
    ]
