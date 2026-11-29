"""Publish immutable Nexus install media and conditionally update an OTA index."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from time import time_ns
from urllib.parse import urlsplit

import requests


COS_BUCKET = 'harboros-1317635745'
COS_REGION = 'ap-guangzhou'
COS_ORIGIN = f'https://{COS_BUCKET}.cos.{COS_REGION}.myqcloud.com'
STABLE_ORIGIN = 'https://update.harboros.ai'


def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f'Missing publisher setting: {name}')
    return value


@dataclass(frozen=True)
class Asset:
    name: str
    source: Path | bytes
    sha256: str
    size: int

    def open_source(self):
        return self.source.open('rb') if isinstance(self.source, Path) else BytesIO(self.source)

    @property
    def content_type(self):
        return 'text/plain' if self.name.endswith('.sha256') else 'application/octet-stream'


def release_assets(directory, version):
    assets = []
    for extension, suffix in [('iso', '-HarborOS.iso'), ('update', '.update')]:
        path = directory / f'TrueNAS-SCALE-{version}{suffix}'
        name = f'HarborOS-{version}.{extension}'
        with path.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        checksum = Path(str(path) + '.sha256').read_text(encoding='ascii').split()
        if not checksum or checksum[0].lower() != digest or not path.stat().st_size:
            raise ValueError(f'Invalid release input or SHA-256: {path.name}')
        assets.append(Asset(name, path, digest, path.stat().st_size))
        # The downloadable file has a different name from the build output.
        companion = f'{digest}  {name}\n'.encode('ascii')
        assets.append(Asset(name + '.sha256', companion, hashlib.sha256(companion).hexdigest(), len(companion)))
    return assets


def baseline_release(path, expected, target):
    match = re.fullmatch(r'TrueNAS-SCALE-(26\.04\.0-[0-9]{8}-[0-9]{6})\.update', path.name)
    if not match or not re.fullmatch(r'26\.04\.0-[0-9]{8}-[0-9]{6}', target) or match[1] >= target:
        raise ValueError('Expected an earlier timestamped Nexus update as the pilot baseline')
    if not expected:
        expected = Path(str(path) + '.sha256').read_text(encoding='ascii').split()[0]
    with path.open('rb') as source:
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
    if digest != expected or not path.stat().st_size:
        raise ValueError('Pilot baseline checksum or size mismatch')
    # The client needs its installed version's metadata before it can look for an upgrade.
    # It never downloads this old build; only the new release is sent to the mirrors.
    return dict(version=match[1], filename=f'HarborOS-{match[1]}.update', checksum=digest,
                filesize=path.stat().st_size, profile='EARLY_ADOPTER')


def matches_public(session, url, asset):
    # A pre-upload CDN 404 must not mask the object on its subsequent readback.
    with session.get(url, params={'verify': time_ns()}, stream=True, timeout=(15, 120),
                     allow_redirects=False, headers={'Accept-Encoding': 'identity'}) as response:
        if response.status_code == 404:
            return False
        if response.status_code != 200:
            raise RuntimeError(f'Could not verify {url}: HTTP {response.status_code}')
        digest = hashlib.sha256()
        length = 0
        for block in response.iter_content(4 * 1024 * 1024):
            digest.update(block)
            length += len(block)
        if length != asset.size or digest.hexdigest() != asset.sha256:
            raise ValueError(f'Different bytes at {url}; refusing to replace the published object')
        return True


def cos_uploader():
    from qcloud_cos import CosConfig, CosS3Client

    client = CosS3Client(CosConfig(Region=COS_REGION, SecretId=required('QCLOUD_ACCESS_KEY_ID'),
                                   SecretKey=required('QCLOUD_SECRET_ACCESS_KEY'), Scheme='https'))

    def put(key, asset):
        # COS ignores ForbidOverwrite in versioned buckets. Do not issue an unconditional write.
        versioning = {k.rsplit('}', 1)[-1]: v for k, v in client.get_bucket_versioning(Bucket=COS_BUCKET).items()}
        if versioning not in ({}, {'VersioningConfiguration': None}):
            raise ValueError('COS bucket versioning prevents guaranteed create-only publication')
        with asset.open_source() as source:
            client.put_object(Bucket=COS_BUCKET, Key=key, Body=source, ContentType=asset.content_type,
                              ForbidOverwrite='true')

    return put


def origin_from_setting(name):
    value = required(name).rstrip('/')
    parts = urlsplit(value)
    if (parts.scheme != 'https' or not parts.hostname or parts.netloc != parts.hostname
            or parts.path or parts.query or parts.fragment):
        raise ValueError(f'{name} must be an HTTPS origin without a path')
    return value


class R2:
    def __init__(self, scope):
        import boto3
        from botocore.config import Config

        endpoint = origin_from_setting('R2_ENDPOINT')
        if not re.fullmatch(r'[0-9a-f]{32}(?:\.[a-z0-9-]+)?\.r2\.cloudflarestorage\.com', urlsplit(endpoint).hostname):
            raise ValueError('R2_ENDPOINT must identify the Cloudflare R2 account endpoint')
        self.origin = origin_from_setting('R2_PUBLIC_URL')
        self.prefix = os.environ.get('R2_PREFIX') or 'scale'
        if not re.fullmatch(r'(?:[A-Za-z0-9_-]+/)*scale', self.prefix):
            raise ValueError('R2_PREFIX must be a relative update root ending in scale')
        if scope == 'stable' and (self.origin != STABLE_ORIGIN or self.prefix != 'scale'):
            raise ValueError('Stable publication requires the production update origin and scale root')
        self.bucket = required('R2_BUCKET')
        self.client = boto3.client('s3', region_name='auto', endpoint_url=endpoint,
                                   aws_access_key_id=required('R2_ACCESS_KEY_ID'),
                                   aws_secret_access_key=required('R2_SECRET_ACCESS_KEY'),
                                   config=Config(request_checksum_calculation='when_required'))

    def put_new(self, key, asset):
        with asset.open_source() as source:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=source, ContentType=asset.content_type,
                                   IfNoneMatch='*')

    def existing_json(self, key, allow_missing):
        from botocore.exceptions import ClientError

        try:
            reply = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if not allow_missing or error.response['Error']['Code'] != 'NoSuchKey':
                raise
            return None, None
        with reply['Body'] as source:
            value = json.load(source)
        if not isinstance(value, dict):
            raise ValueError(f'Expected an existing JSON object at {key}')
        return value, reply['ETag']

    def write_json(self, key, value, prior_etag):
        # A simultaneous write fails the precondition. A rerun must read the latest index.
        condition = {'IfMatch': prior_etag} if prior_etag else {'IfNoneMatch': '*'}
        self.client.put_object(Bucket=self.bucket, Key=key, Body=(json.dumps(value, indent=2) + '\n').encode(),
                               ContentType='application/json', CacheControl='no-cache', **condition)

    def publish_index(self, train, release, baseline=None):
        catalog_key = f'{self.prefix}/trains_v2.json'
        entries_key = f'{self.prefix}/{train}/releases.json'
        if baseline:
            expected = {'trains': {train: {'description': 'HarborOS Nexus pilot'}}, 'trains_redirection': {}}
            catalog, _ = self.existing_json(catalog_key, allow_missing=True)
            if catalog is not None and catalog != expected:
                raise ValueError('Pilot train catalog already exists with different contents')
        entries, etag = self.existing_json(entries_key, allow_missing=bool(baseline))
        records = [baseline, release] if baseline else [release]
        if baseline and entries is not None and set(entries) != {r['version'] for r in records}:
            raise ValueError('Pilot index already exists with different versions')
        if entries is None:
            entries = {}
        elif not entries or not all(isinstance(v, dict) for v in entries.values()):
            raise ValueError(f'Empty or invalid existing OTA index: {entries_key}')
        changed = False
        for record in records:
            version = record['version']
            if version in entries:
                if not all(entries[version].get(k) == v for k, v in record.items()):
                    raise ValueError(f'Different existing OTA release: {version}')
                continue  # Keep the original date, changelog, and any other metadata.
            entries[version] = dict(record, date=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f'),
                                    changelog='')
            changed = True
        if changed:
            self.write_json(entries_key, entries, etag)
        if baseline and catalog is None:
            self.write_json(catalog_key, expected, None)


def publish_assets(session, origin, directory, assets, write):
    for asset in assets:
        key = f'{directory}/{asset.name}'
        url = f'{origin}/{key}'
        if not matches_public(session, url, asset):
            if write is None:
                raise ValueError(f'Missing public release object: {url}')
            write(key, asset)
            if not matches_public(session, url, asset):
                raise ValueError(f'Upload is missing on readback: {url}')
        print(f'Verified {url} {asset.sha256}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['upload', 'index'])
    parser.add_argument('--scope', choices=['stable', 'test'])
    parser.add_argument('--version', default=os.environ.get('TRUENAS_VERSION'))
    parser.add_argument('--train', default=os.environ.get('TRUENAS_TRAIN'))
    parser.add_argument('--mirror', choices=['both', 'cos', 'r2'], default='both')
    parser.add_argument('--directory', type=Path, default=Path('tmp/release'))
    parser.add_argument('--initialize', action='store_true', help='create a missing isolated test index')
    parser.add_argument('--baseline-update', type=Path, help='local original update for pilot client identification')
    parser.add_argument('--baseline-sha256', help='expected original digest if the baseline has no adjacent .sha256')
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9][A-Za-z0-9.-]*', args.version or ''):
        parser.error('Expected a release version')
    if not re.fullmatch(r'TrueNAS-SCALE-[A-Za-z0-9-]+', args.train or ''):
        parser.error('Expected a Nexus update train')
    is_test = args.train.endswith(('-Nightlies', '-RC', '-BETA'))
    scope = 'test' if is_test else 'stable'
    if args.scope and args.scope != scope:
        parser.error('Release scope and train do not match')
    if args.operation == 'index' and args.mirror != 'both':
        parser.error('Updating an index requires verification of both public mirrors')
    r2 = R2(scope) if args.mirror != 'cos' else None
    if args.initialize and (args.operation != 'index' or args.train != 'TrueNAS-SCALE-Halfmoon-Nightlies'
                            or r2.prefix != 'pilot/scale' or not args.baseline_update):
        parser.error('Initialization requires pilot/scale, the original Nexus Nightlies train and a local baseline')
    if not args.initialize and (args.baseline_update or args.baseline_sha256):
        parser.error('Baseline metadata is only used during explicit pilot initialization')
    baseline = baseline_release(args.baseline_update, args.baseline_sha256, args.version) if args.initialize else None
    assets = release_assets(args.directory, args.version)
    upload = args.operation == 'upload'
    with requests.Session() as session:
        session.trust_env = False  # Mirror verification must use anonymous HTTP, including on credentialed runners.
        if args.mirror != 'r2':
            publish_assets(session, COS_ORIGIN, scope, assets, cos_uploader() if upload else None)
        if r2:
            directory = f'{r2.prefix}/{args.train}'
            publish_assets(session, r2.origin, directory, assets, r2.put_new if upload else None)
            if not upload:
                update = next(a for a in assets if a.name.endswith('.update'))
                profile = 'GENERAL'
                if is_test:
                    profile = ('DEVELOPER' if args.train.endswith('-Nightlies') and r2.prefix != 'pilot/scale'
                               else 'EARLY_ADOPTER')
                release = dict(version=args.version, filename=update.name, checksum=update.sha256,
                               filesize=update.size, profile=profile)
                r2.publish_index(args.train, release, baseline)


if __name__ == '__main__':
    main()
