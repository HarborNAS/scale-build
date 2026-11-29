"""Seal short-lived object-specific PUT authorizations for the regional release operator."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import parse_qs, urlsplit

import requests

from .release_mirrors import COS_BUCKET, COS_ORIGIN, cos_client, ensure_create_only, release_assets


def authorization(client, asset):
    key = f'test/{asset.name}'
    with asset.open_source() as source:
        content_md5 = base64.b64encode(hashlib.file_digest(source, 'md5').digest()).decode('ascii')
    headers = {'Content-Length': str(asset.size), 'Content-Type': asset.content_type, 'Content-MD5': content_md5,
               'x-cos-meta-sha256': asset.sha256, 'x-cos-forbid-overwrite': 'true'}
    url = client.get_presigned_url(Bucket=COS_BUCKET, Key=key, Method='PUT', Expired=3600,
                                   Headers=headers.copy(), SignHost=True)
    parsed = urlsplit(url)
    signed = parse_qs(parsed.query).get('q-header-list', [''])[0].split(';')
    if (parsed._replace(query='').geturl() != f'{COS_ORIGIN}/{key}'
            or set(signed) != {'host', *(name.lower() for name in headers)}):
        raise ValueError('COS did not bind the expected object and headers')
    return {'name': asset.name, 'sha256': asset.sha256, 'bytes': asset.size, 'url': url, 'headers': headers}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('directory', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r'26\.04\.0-[0-9]{8}-[0-9]{6}', args.version):
        parser.error('Expected a timestamped Nexus version')
    assets = release_assets(args.directory, args.version)
    client = cos_client()
    ensure_create_only(client, 'test')
    entries = []
    with requests.Session() as session:
        session.trust_env = False
        for asset in assets:
            with session.head(f'{COS_ORIGIN}/test/{asset.name}', allow_redirects=False, timeout=(15, 30)) as head:
                if head.status_code == 200:
                    if int(head.headers['Content-Length']) != asset.size:
                        raise ValueError(f'Existing COS object has a different length: {asset.name}')
                    continue
                if head.status_code != 404:
                    raise ValueError(f'COS HEAD for {asset.name} returned HTTP {head.status_code}')
            entries.append(authorization(client, asset))
    payload = json.dumps({'version': args.version, 'objects': entries}).encode()
    cert = Path(__file__).resolve().parents[1] / '.github/legacy-r2-recovery.pem'
    subprocess.run(['openssl', 'cms', '-encrypt', '-binary', '-aes-256-gcm', '-outform', 'DER',
                    '-out', str(args.output), str(cert)], input=payload, check=True)
    print(f'Encrypted {len(entries)} one-hour conditional upload authorizations for the regional operator.')


if __name__ == '__main__':
    main()
