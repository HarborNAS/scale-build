import json
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import inventory_legacy_r2 as inv


def test_direct_reads_and_private_receipt_after_denied_listing(tmp_path, capsys):
    train = 'TrueNAS-SCALE-Test'
    metadata = {'unpublished': 'sensitive-value'}
    original = json.dumps({'trains': {train: metadata, '../outside': {}}, 'notes': metadata}).encode()
    release = json.dumps({'old': {'filename': 'HarborOS-old.update', **metadata},
                          'other': {'filename': '../other.update'}}).encode()
    entries = f'scale/{train}/releases.json'
    key = f'scale/{train}/HarborOS-old.update'

    def respond(operation, args):
        if operation == 'list-objects-v2':
            return 'AccessDenied', None
        assert operation == 'get-object'
        name = args[args.index('--key') + 1]
        if '--range' in args:
            assert args[args.index('--range') + 1] == 'bytes=0-0'
            return 'OK', {'extent': 'bytes 0-0/12345', 'etag': 'example'}
        data = {inv.CATALOG: original, entries: release, key + '.sha256': b'a' * 64}.get(name)
        if data is None:
            return 'NoSuchKey', None
        Path(args[-1]).write_bytes(data)
        return 'OK', {}

    with patch.object(inv, 'request', side_effect=respond), patch.object(inv, 'signed_get', return_value='signed-only'):
        destination = tmp_path / 'capture'
        inv.inventory(destination, issue_download_grants=True)
    receipt = json.loads((destination / 'receipt.json').read_bytes())
    assert (destination / inv.CATALOG).read_bytes() == original
    assert (destination / entries).read_bytes() == release
    assert key in receipt and inv.JUNE + '.iso.sha256' in receipt
    assert all(receipt[k]['status'] == 'OK' for k in inv.COMPONENTS)
    assert all('..' not in name for name in receipt)
    grants = json.loads((destination / 'grants.json').read_bytes())
    assert set(grants) == {key, inv.JUNE + '.iso', inv.JUNE + '.update', *inv.COMPONENTS}
    output = capsys.readouterr().out
    assert 'sensitive-value' not in output and 'signed-only' not in output


def test_grant_uses_the_fixed_source_and_expires(capsys):
    with patch.object(inv.subprocess, 'run', return_value=Mock(returncode=0, stdout=b'signed-only\n')) as run:
        assert inv.signed_get('scale/train/image.update') == 'signed-only'
    args = run.call_args.args[0]
    assert args[:4] == ['aws', 's3', 'presign', f's3://{inv.BUCKET}/scale/train/image.update']
    assert args[args.index('--endpoint-url') + 1] == inv.ENDPOINT
    assert args[args.index('--expires-in') + 1] == '21600'
    assert not capsys.readouterr().out


def test_cli_error_text_and_identity_never_reach_logs(capsys):
    for raw, expected in [('InvalidAccessKeyId', 'InvalidAccessKeyId'), ('unexpected', 'OtherError')]:
        response = Mock(returncode=1, stderr=f'An error occurred ({raw}) during GetObject: sensitive-value'.encode())
        with patch.object(inv.subprocess, 'run', return_value=response) as run:
            assert inv.request('get-object', ['--key', 'fixture', 'out']) == (expected, None)
        argv = run.call_args.args[0]
        assert argv[argv.index('--endpoint-url') + 1] == inv.ENDPOINT
        assert argv[argv.index('--bucket') + 1] == inv.BUCKET
    assert not capsys.readouterr().out
