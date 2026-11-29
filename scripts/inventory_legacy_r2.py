"""Read legacy catalog bytes, public component metadata and referenced update availability."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile


ENDPOINT = 'https://b001991453068c59d8f4aa512bc0b16a.r2.cloudflarestorage.com'
BUCKET = 'harboros-update'
CATALOG = 'scale/trains_v2.json'
JUNE = 'scale/TrueNAS-SCALE-Halfmoon-Nightlies/HarborOS-26.04.0-MASTER-20260604-000528'
COMPONENTS = ('deb/harboros-ffmpeg_1.0.0_linux_amd64.deb',
              'deb/harboros-featured-photos_0.1.0_linux_amd64.deb')
AWS_ERRORS = {'NoSuchKey', 'NoSuchBucket', 'AccessDenied', 'InvalidAccessKeyId', 'InvalidToken',
              'SignatureDoesNotMatch', 'Unauthorized', 'Forbidden', 'ExpiredToken', 'BadRequest',
              'RequestTimeTooSkewed', 'UnauthorizedAccess', '400', '401', '403', '404', '429', '500', '503'}


def request(operation, args):
    # Never relay remote errors, arbitrary object/metadata values, or raw CLI output to public logs.
    command = ['aws', 's3api', operation, '--endpoint-url', ENDPOINT, '--region', 'auto',
               '--bucket', BUCKET, '--no-cli-pager', '--output', 'json', *args]
    result = subprocess.run(command, capture_output=True)
    if result.returncode:
        code = re.search(rb'An error occurred \(([A-Za-z0-9]+)\)', result.stderr)
        status = code[1].decode() if code else ''
        return status if status in AWS_ERRORS else 'OtherError', None
    return 'OK', json.loads(result.stdout)


def read_metadata(root, key):
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    status, _ = request('get-object', ['--key', key, str(path)])
    if status != 'OK':
        path.unlink(missing_ok=True)
        return {'status': status}, None
    data = path.read_bytes()
    return {'status': 'OK', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}, data


def probe_binary(key):
    # A ranged GET tests the actual read permission and returns the complete object length.
    with tempfile.TemporaryDirectory() as scratch:
        status, result = request('get-object', ['--key', key, '--range', 'bytes=0-0',
                                 '--query', '{extent:ContentRange,etag:ETag}', str(Path(scratch) / 'byte')])
    return {'status': status, **(result or {})}


def parse_index(data, summary):
    try:
        value = json.loads(data)
        if isinstance(value, dict):
            return value
    except (ValueError, UnicodeError):
        pass
    summary['invalid_indexes'] += 1
    return {}


def signed_get(key):
    command = ['aws', 's3', 'presign', f's3://{BUCKET}/{key}', '--endpoint-url', ENDPOINT,
               '--region', 'auto', '--expires-in', '21600', '--no-cli-pager']
    result = subprocess.run(command, capture_output=True)
    if result.returncode:
        raise RuntimeError('Failed to create an offline recovery grant')
    return result.stdout.decode('ascii').strip()


def inventory(root, issue_download_grants=False):
    root.mkdir(parents=True, exist_ok=False)
    report, summary = {}, Counter()
    # Listing is an independent diagnostic. Known URLs are read even if listing is denied.
    for prefix in ('scale/', 'deb/'):
        status, page = request('list-objects-v2', ['--prefix', prefix, '--delimiter', '/', '--no-paginate',
                               '--max-keys', '1000', '--query', '{count:KeyCount,truncated:IsTruncated}'])
        report[prefix] = {'status': status, **(page or {})}
        summary[f'List {status}'] += 1

    static = Path(__file__).resolve().parents[1] / 'updateserver/trains_v2.json'
    trains = set(json.loads(static.read_bytes())['trains'])
    report[CATALOG], data = read_metadata(root, CATALOG)
    summary['Catalog ' + report[CATALOG]['status']] += 1
    if data is not None:
        remote = parse_index(data, summary).get('trains', {})
        if isinstance(remote, dict):
            trains.update(k for k in remote if re.fullmatch(r'TrueNAS-SCALE-[A-Za-z0-9-]{1,80}', k))

    binaries = {JUNE + '.iso', JUNE + '.update'}
    for train in sorted(trains):
        base = f'scale/{train}'
        key = base + '/releases.json'
        report[key], data = read_metadata(root, key)
        summary['Release index ' + report[key]['status']] += 1
        if data is None:
            continue
        for value in parse_index(data, summary).values():
            name = value.get('filename') if isinstance(value, dict) else None
            if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,220}\.update', name):
                binaries.add(f'{base}/{name}')
            else:
                summary['unrecognized_references'] += 1

    objects = sorted(binaries | set(COMPONENTS))
    with ThreadPoolExecutor(max_workers=8) as pool:
        for key, result in zip(objects, pool.map(probe_binary, objects)):
            report[key] = result
            summary['Range ' + result['status']] += 1
        checksums = sorted(b + '.sha256' for b in binaries)
        for key, (result, _) in zip(checksums, pool.map(lambda key: read_metadata(root, key), checksums)):
            report[key] = result
            summary['Checksum ' + result['status']] += 1

    if issue_download_grants:
        # Only exact binaries already read through this endpoint may reach the fixed recovery recipient.
        readable = [key for key in objects if report[key]['status'] == 'OK']
        grants = {key: signed_get(key) for key in readable}
        (root / 'grants.json').write_text(json.dumps(grants) + '\n')
    (root / 'receipt.json').write_text(json.dumps(report, indent=2) + '\n')
    for category, count in sorted(summary.items()):
        print(f'{category}: {count}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--issue-download-grants', action='store_true')
    args = parser.parse_args()
    inventory(args.directory, args.issue_download_grants)
