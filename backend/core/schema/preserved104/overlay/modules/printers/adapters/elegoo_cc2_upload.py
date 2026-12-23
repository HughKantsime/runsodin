"""One pinned HTTP connection per CC2 file. Never reconnect or replay a PUT."""
import hashlib
from http.client import HTTPConnection
import json
import re

from core.license_monitor import connection_fingerprint
from core.webhook_utils import device_connect_ip
from modules.printers.adapters.elegoo_cc2 import NO_LIVE, Refusal

CHUNK = 1024 * 1024
MAX_REPLY = 65536
TOOL = re.compile(rb'^(?:N\d+\s*)?(?:M0?6\s*)?T\s*([+-]?\d+)', re.I)
COMMENT = re.compile(rb'\([^()]*\)')


class UploadUncertain(Exception):
    pass


def inspect_gcode(stream):
    # This is the firmware's required checksum. Dispatch integrity uses SHA-256 separately.
    digest = hashlib.md5(usedforsecurity=False)
    while line := stream.readline(CHUNK):
        if len(line) == CHUNK or b'\x00' in line:
            raise Refusal('Send a plain .gcode file for this printer.')
        digest.update(line)
        for raw in line.split(b'\r'):
            command = raw.split(b';', 1)[0].lstrip().removeprefix(b'\xef\xbb\xbf').strip()
            if b'(' in command:
                command = COMMENT.sub(b'', command).strip()
            tool = TOOL.match(command)
            if tool and tool.group(1).strip(b'0'):
                raise Refusal('This printer only accepts single-tool files that use tool 0.')
    size = stream.tell()
    if not size:
        raise Refusal('The print file is empty.')
    stream.seek(0)
    return size, digest.hexdigest()


def upload(stream, size, digest, filename, creds, live, *, authorize):
    try:
        ip = device_connect_ip(creds['ip'], 80)
        if connection_fingerprint(ip) != live['address']:
            raise Refusal(NO_LIVE)
        client = HTTPConnection(ip, 80, timeout=10)
        client.auto_open = False
    except Exception:
        raise Refusal(NO_LIVE) from None
    headers = {'Content-Type': 'application/octet-stream', 'Accept': 'application/json',
               'X-File-Name': filename, 'X-File-MD5': digest, 'X-Token': creds['access_code'] or '123456'}
    sent = False
    try:
        client.connect()
        for offset in range(0, size, CHUNK):
            chunk = stream.read(min(CHUNK, size - offset))
            if len(chunk) != min(CHUNK, size - offset):
                raise OSError
            headers['Content-Range'] = f'bytes {offset}-{offset + len(chunk) - 1}/{size}'
            authorize()
            sent = True
            client.request('PUT', '/upload', body=chunk, headers=headers)
            with client.getresponse() as response:
                code = response.status
                if code == 401:
                    raise Refusal('The printer rejected the access code.')
                # A gateway error can hide a completed upload. Only documented
                # refusals or an explicit printer response settle the last PUT.
                if offset + len(chunk) == size and code not in (200, 403, 429):
                    raise UploadUncertain()
                if code == 200:
                    body = response.read(MAX_REPLY + 1)
                    if len(body) > MAX_REPLY or response.length:
                        raise UploadUncertain()
                    code = json.loads(body).get('error_code')
                    if type(code) != int:
                        raise UploadUncertain()
                    if code == 0:
                        continue
                raise Refusal(f'The printer refused the file ({code}); no print command was sent.')
    except Refusal:
        raise
    except Exception:
        if sent:
            raise UploadUncertain() from None
        raise Refusal('ODIN could not connect to the printer to upload the file.') from None
    finally:
        client.close()
