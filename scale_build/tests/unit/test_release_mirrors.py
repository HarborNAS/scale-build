import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, Mock, patch

from botocore.exceptions import ClientError
import pytest
import yaml

from scale_build import release_mirrors as pub


TRAIN = 'TrueNAS-SCALE-Halfmoon-Nightlies'
VERSION = '26.04.0-20261129-045133'
PRIOR = '26.04.0-20261126-142118'
KEY = f'pilot/scale/{TRAIN}/releases.json'
CATALOG = 'pilot/scale/trains_v2.json'


def error(code):
    return ClientError({'Error': {'Code': code}}, 'S3')


class Store:
    def __init__(self):
        self.data = {}
        self.writes = []

    def get_object(self, Bucket, Key):
        if Key not in self.data:
            raise error('NoSuchKey')
        body = self.data[Key]
        return {'ETag': '"' + hashlib.sha256(body).hexdigest() + '"', 'Body': BytesIO(body)}

    def put_object(self, Bucket, Key, Body, **headers):
        if 'IfNoneMatch' in headers:
            assert headers['IfNoneMatch'] == '*'
            if Key in self.data:
                raise error('PreconditionFailed')
        elif self.get_object(Bucket, Key)['ETag'] != headers['IfMatch']:
            raise error('PreconditionFailed')
        self.data[Key] = Body.read() if hasattr(Body, 'read') else Body
        self.writes.append(Key)


@pytest.fixture
def r2():
    mirror = object.__new__(pub.R2)
    mirror.client = Store()
    mirror.bucket, mirror.prefix = 'test', 'pilot/scale'
    return mirror


def entry(version=VERSION):
    return dict(version=version, filename=f'HarborOS-{version}.update', filesize=4,
                checksum='a' * 64, profile='EARLY_ADOPTER')


def test_bootstrap_order_identity_and_idempotent_retry(r2):
    r2.publish_index(TRAIN, entry(), entry(PRIOR))
    assert r2.client.writes == [KEY, CATALOG]
    index = json.loads(r2.client.data[KEY])
    assert index[PRIOR]['checksum'] == entry(PRIOR)['checksum']
    assert index[PRIOR]['date'] == '2026-11-26T14:21:18+00:00'
    assert index[VERSION]['date'] == '2026-11-29T04:51:33+00:00'
    assert list(index) == [PRIOR, VERSION]
    assert list(json.loads(r2.client.data[CATALOG])['trains']) == [TRAIN]
    assert json.loads(r2.client.data[CATALOG])['trains_redirection'] == {TRAIN: TRAIN}
    original = dict(r2.client.data)
    r2.publish_index(TRAIN, entry(), entry(PRIOR))
    assert r2.client.data == original and r2.client.writes == [KEY, CATALOG]


def test_existing_index_preserves_history_and_checks_conflicts(r2):
    old = {str(i): {'date': f'2015-01-{i}', 'legacy': [i]} for i in range(1, 35)}
    r2.client.data[KEY] = json.dumps(old).encode()
    r2.publish_index(TRAIN, entry())
    index = json.loads(r2.client.data[KEY])
    assert {k: index[k] for k in old} == old
    assert index[VERSION]['filename'] == entry()['filename']
    with pytest.raises(ValueError, match='Different existing OTA release'):
        r2.publish_index(TRAIN, dict(entry(), checksum='b' * 64))
    assert len(r2.client.writes) == 1


@pytest.mark.parametrize('body', [b'null', b'[]', b'{', b'{}', b'{"broken": null}'])
def test_invalid_prior_index_is_never_replaced(r2, body):
    r2.client.data[KEY] = body
    with pytest.raises(ValueError):
        r2.publish_index(TRAIN, entry())
    assert r2.client.writes == []


@pytest.mark.parametrize('code', ['AccessDenied', 'NoSuchBucket', 'SlowDown'])
def test_explicit_initialization_does_not_turn_read_failure_into_empty_index(r2, code):
    with patch.object(r2.client, 'get_object', side_effect=error(code)), pytest.raises(ClientError):
        r2.publish_index(TRAIN, entry(), entry(PRIOR))
    assert r2.client.writes == []


def test_regular_index_requires_existing_file(r2):
    with pytest.raises(ClientError, match='NoSuchKey'):
        r2.publish_index(TRAIN, entry())
    assert r2.client.writes == []


def test_conflicting_pilot_setup_is_not_extended(r2):
    r2.client.data[CATALOG] = b'{"trains": {"unrelated": {}}}'
    with pytest.raises(ValueError, match='catalog'):
        r2.publish_index(TRAIN, entry(), entry(PRIOR))
    r2.client.data.pop(CATALOG)
    r2.client.data[KEY] = b'{"other": {}}'
    with pytest.raises(ValueError, match='versions'):
        r2.publish_index(TRAIN, entry(), entry(PRIOR))
    assert r2.client.writes == []


def test_simultaneous_update_does_not_lose_other_versions(r2):
    r2.client.data[KEY] = b'{"original": {}}'
    write = r2.client.put_object

    def competing_write(**parameters):
        r2.client.data[KEY] = b'{"original": {}, "another": {}}'
        return write(**parameters)

    with patch.object(r2.client, 'put_object', side_effect=competing_write), pytest.raises(ClientError):
        r2.publish_index(TRAIN, entry())
    assert 'another' in json.loads(r2.client.data[KEY]) and not r2.client.writes


def test_r2_artifact_put_is_create_only(r2):
    asset = pub.Asset('image.iso', b'new', '', 3)
    r2.client.data['image.iso'] = b'original'
    with pytest.raises(ClientError, match='PreconditionFailed'):
        r2.put_new(asset.name, asset)
    assert r2.client.data['image.iso'] == b'original'


def test_asset_and_baseline_inputs(tmp_path):
    def fixture(version, suffix, data):
        path = tmp_path / f'TrueNAS-SCALE-{version}{suffix}'
        path.write_bytes(data)
        Path(str(path) + '.sha256').write_text(hashlib.sha256(data).hexdigest())
        return path
    fixture(VERSION, '-HarborOS.iso', b'iso')
    update = fixture(VERSION, '.update', b'update')
    original = fixture(PRIOR, '.update', b'old')
    assets = pub.release_assets(tmp_path, VERSION)
    assert len(assets) == 4 and PRIOR.encode() not in assets[-1].source
    assert assets[-1].source == f'{assets[2].sha256}  HarborOS-{VERSION}.update\n'.encode()
    assert pub.baseline_release(original, None, VERSION)['filesize'] == 3
    with pytest.raises(ValueError, match='baseline'):
        pub.baseline_release(original, 'wrong', VERSION)
    update.write_bytes(b'changed')
    with pytest.raises(ValueError, match='Invalid release input'):
        pub.release_assets(tmp_path, VERSION)


def test_public_readback_rejects_wrong_bytes_and_redirects():
    session, reply = Mock(), MagicMock()
    session.get.return_value = MagicMock()
    session.get.return_value.__enter__.return_value = reply
    asset = pub.Asset('image.iso', b'iso', hashlib.sha256(b'iso').hexdigest(), 3)
    reply.status_code = 200
    reply.iter_content.return_value = [b'i', b'so']
    assert pub.matches_public(session, 'https://example.test/image.iso', asset)
    reply.iter_content.return_value = [b'bad']
    with pytest.raises(ValueError, match='Different bytes'):
        pub.matches_public(session, 'https://example.test/image.iso', asset)
    reply.status_code = 302
    with pytest.raises(RuntimeError, match='HTTP 302'):
        pub.matches_public(session, 'https://example.test/image.iso', asset)


def test_reviewed_pilot_receipt_requires_qualified_lineage_and_artifact_bytes(tmp_path):
    baseline = Path('releases/pilot-baselines') / f'{PRIOR}.json'
    assets = [pub.Asset('target.iso', b'iso', 'a' * 64, 3), pub.Asset('target.update', b'update', 'b' * 64, 6)]
    q = {'system_version': VERSION, 'product': 'HarborOS Nexus', 'architecture': 'amd64',
         'channel': 'manual-public-prerelease', 'tested_upgrade_from': PRIOR,
         'artifacts': {'iso': {'sha256': 'a' * 64, 'bytes': 3}, 'update': {'sha256': 'b' * 64, 'bytes': 6}},
         'appliance_acceptance': {gate: 'passed' for gate in
                                  ('new_install', 'native_upgrade', 'boot_environment_rollback', 'reboot')}}
    path = tmp_path / 'approved.json'

    def load():
        path.write_bytes(json.dumps(q).encode())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return pub.baseline_from_receipt(baseline, path, digest, VERSION, assets)

    assert load()['checksum'] == 'b9d3a165eb0e9c43ee125ffb93fbfa26de60d6776341eec6df1d8f63768673a9'
    assert load()['filesize'] == 2395439104
    with pytest.raises(ValueError, match='SHA-256'):
        pub.baseline_from_receipt(baseline, path, '0' * 64, VERSION, assets)
    q['tested_upgrade_from'] = VERSION
    with pytest.raises(ValueError, match='cover'):
        load()
    q['tested_upgrade_from'] = PRIOR
    q['artifacts']['update']['bytes'] += 1
    with pytest.raises(ValueError, match='media'):
        load()


def test_pilot_notes_are_in_the_client_filename_format_and_refer_to_public_release():
    path = Path('releases/pilot-notes') / f'HarborOS-{VERSION}.release-notes.txt'
    notes = path.read_text(encoding='ascii')
    assert f'https://github.com/HarborNAS/scale-build/releases/tag/nexus-{VERSION}-rc4.2' in notes
    assert 'Back up' in notes


@pytest.mark.parametrize('bad_notes', [False, True])
def test_public_release_notes_and_both_mirrors_precede_pilot_index(bad_notes):
    args = ['publish', 'index', '--train', TRAIN, '--version', VERSION, '--initialize',
            '--baseline-receipt', 'baseline.json', '--qualification', 'qualification.json',
            '--qualification-sha256', 'a' * 64]
    assets = [pub.Asset(f'HarborOS-{VERSION}.update', b'new', 'a' * 64, 3)]
    with patch.object(sys, 'argv', args), patch.object(pub, 'release_assets', return_value=assets), \
         patch.object(pub, 'baseline_from_receipt', return_value=entry(PRIOR)), patch.object(pub, 'R2') as adapter, \
         patch.object(pub, 'publish_assets') as publish:
        r2 = adapter.return_value
        r2.prefix, r2.origin = 'pilot/scale', 'https://downloads.example.org'
        if bad_notes:
            publish.side_effect = [None, None, ValueError('notes readback failed')]
            with pytest.raises(ValueError, match='notes readback'):
                pub.main()
            r2.publish_index.assert_not_called()
        else:
            pub.main()
            r2.publish_index.assert_called_once()
        cos_check, r2_check, notes_write = publish.call_args_list
        assert cos_check.args[1:] == (pub.COS_ORIGIN, 'test', assets, None)
        assert r2_check.args[1:] == (r2.origin, f'pilot/scale/{TRAIN}', assets, None)
        assert notes_write.args[3][0].name == f'HarborOS-{VERSION}.release-notes.txt'
        assert notes_write.args[-1] == r2.put_new


def test_missing_artifact_blocks_index():
    args = ['publish', 'index', '--train', TRAIN, '--version', VERSION]
    with patch.object(sys, 'argv', args), patch.object(pub, 'release_assets', return_value=[entry()]), \
         patch.object(pub, 'R2') as adapter, patch.object(pub, 'publish_assets', side_effect=ValueError('missing')):
        with pytest.raises(ValueError, match='missing'):
            pub.main()
        adapter.return_value.publish_index.assert_not_called()


def test_cos_checks_bucket_versioning_and_requests_no_overwrite(monkeypatch):
    for name in ('QCLOUD_ACCESS_KEY_ID', 'QCLOUD_SECRET_ACCESS_KEY'):
        monkeypatch.setenv(name, 'fixture')
    with patch('qcloud_cos.CosS3Client') as ctor:
        put = pub.cos_uploader()
        asset = pub.Asset('fixture', b'sample', '', 6)
        ctor.return_value.get_bucket_versioning.return_value = {'{namespace}Status': 'Enabled'}
        with pytest.raises(ValueError, match='versioning'):
            put('test/fixture', asset)
        ctor.return_value.put_object.assert_not_called()
        ctor.return_value.get_bucket_versioning.return_value = {'VersioningConfiguration': None}
        put('test/fixture', asset)
        assert ctor.return_value.put_object.call_args.kwargs['ForbidOverwrite'] == 'true'


def test_stable_cannot_write_to_pilot_origin_or_prefix(monkeypatch):
    monkeypatch.setenv('R2_ENDPOINT', 'https://' + 'a' * 32 + '.r2.cloudflarestorage.com')
    for origin, prefix in [('https://download.example.org', 'scale'), (pub.STABLE_ORIGIN, 'pilot/scale')]:
        monkeypatch.setenv('R2_PUBLIC_URL', origin)
        monkeypatch.setenv('R2_PREFIX', prefix)
        with pytest.raises(ValueError, match='Stable publication'):
            pub.R2('stable')


def test_workflows_execute_both_uploads_and_fail_closed_by_default():
    workflows = Path('.github/workflows')
    targets = [('buildiso-test.yml', 'TEST'), ('buildiso.yml', 'STABLE'), ('update_release.yml', 'STABLE')]
    for filename, scope in targets:
        workflow = yaml.safe_load((workflows / filename).read_text(encoding='utf-8'))
        steps = workflow['jobs']['build-iso']['steps']
        publications = [s for s in steps if 'updateserver/' in s.get('run', '')]
        assert len(publications) == (2 if scope == 'TEST' else 1)
        for step in publications:
            assert f'--scope {scope.lower()}' in step['run']
            assert step['env']['R2_BUCKET'] == '${{ vars.HARBOROS_' + scope + '_R2_BUCKET }}'
            assert step['env']['R2_SECRET_ACCESS_KEY'] == '${{ secrets.HARBOROS_' + scope + '_R2_SECRET_ACCESS_KEY }}'
        if scope == 'TEST':
            assert 'upload' in publications[0]['run'] and 'test-release.sh' in publications[1]['run']
            assert publications[1]['if'] == '${{ inputs.releaseUpdate }}'
