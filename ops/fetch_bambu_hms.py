#!/usr/bin/env python3
"""Release-only Bambu list fetcher. Never imported by runtime application code."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from modules.printers.bambu_hms_bundle import GENERAL_TABLE, MAX_BYTES, payload_bytes, valid_prefix, validate_response

# Bambu Studio resources/printers/*.json sn_prefix, keyed by ODIN's model name.
MODEL_PREFIXES = {
    'X1C': ('00M',), 'X1': ('00W',), 'X1E': ('03W',),
    'P1P': ('01S',), 'P1S': ('01P',), 'P2S': ('22E',),
    'A1 Mini': ('030',), 'A1': ('039',),
    'H2D': ('094',), 'H2D Pro': ('239',), 'H2S': ('093',), 'H2C': ('31B',),
    'H3C': ('32X',), 'P3C': ('331',),
}
# Includes H3C (32X) and the additional Studio families X2D and A2L.
PREFIXES = tuple(p for family in MODEL_PREFIXES.values() for p in family) + ('20P', '26A')
TIMEOUT = 20


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Bambu list redirects are not allowed')


def fetch(prefix, opener=None):
    if prefix != GENERAL_TABLE and not valid_prefix(prefix):
        raise ValueError('Expected a three-character model prefix')
    url = 'https://e.bambulab.com/query.php?lang=en'
    if prefix != GENERAL_TABLE:
        url += f'&d={prefix}'
    opener = opener or urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(url, headers={'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': 'ODIN-release-fetch/1.0'})
    with opener.open(request, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise ValueError('Bambu list HTTP status is not 200')
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('Bambu list exceeds size limit')
    payload = json.loads(raw)
    validate_response(payload)
    return dict(prefix=prefix, version=payload['ver'], fetched_at=datetime.now(timezone.utc).isoformat(),
                source_url=url, sha256=hashlib.sha256(payload_bytes(payload)).hexdigest(), response=payload)


def write_bundle(destination, prefixes, opener=None):
    # Validate every response before replacing any last-good release data.
    bundles = {prefix: fetch(prefix, opener) for prefix in sorted(set(prefixes))}
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    index = {'format': 1, 'lists': {p: {k: v for k, v in b.items() if k != 'response'} for p, b in bundles.items()}}
    for name, value in [(f'{p}.json', b) for p, b in bundles.items()] + [('index.json', index)]:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        try:
            temporary.chmod(0o644)  # Public vendor data must be readable by the image's non-root user.
            temporary.replace(destination / name)
        finally:
            temporary.unlink(missing_ok=True)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'backend/data/bambu_hms')
    parser.add_argument('--prefix', action='append', default=[],
                        help='Additional serial family to include with the upstream set')
    args = parser.parse_args()
    try:
        index = write_bundle(args.output, (*PREFIXES, GENERAL_TABLE, *args.prefix))
    except Exception as exc:
        # Never emit response bodies, credentials or arbitrary exception messages.
        parser.exit(1, f'Bambu list fetch failed ({type(exc).__name__}); release data was not refreshed.\n')
    print(f"Wrote {len(index['lists'])} bundled Bambu lists to {args.output}")


if __name__ == '__main__':
    main()
