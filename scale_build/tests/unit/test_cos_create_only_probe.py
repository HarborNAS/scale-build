from unittest.mock import Mock, patch

import pytest
from qcloud_cos.cos_exception import CosServiceError

from scale_build import release_mirrors as pub


def service_error(status, code):
    return CosServiceError('PUT', {'code': code, 'message': code}, status)


def test_requires_exact_duplicate_error_and_cleans_owned_key():
    client = Mock()
    client.put_object.side_effect = [{}, service_error(409, 'FileAlreadyExists')]
    with patch.object(pub, 'matches_public', side_effect=[False, True]):
        pub.probe_cos_create_only(client)
    first, second = client.put_object.call_args_list
    assert first == second
    assert first.kwargs['ForbidOverwrite'] == 'true'
    key = first.kwargs['Key']
    assert key.startswith('test/.release-checks/')
    client.delete_object.assert_called_once_with(Bucket=pub.COS_BUCKET, Key=key)


@pytest.mark.parametrize('result', [{}, service_error(409, 'OperationAborted'), service_error(403, 'AccessDenied')])
def test_ambiguous_collision_result_is_not_accepted(result):
    client = Mock()
    client.put_object.side_effect = [{}, result]
    with patch.object(pub, 'matches_public', side_effect=[False, True]), pytest.raises((ValueError, CosServiceError)):
        pub.probe_cos_create_only(client)
    assert client.delete_object.called


def test_versioned_bucket_only_removes_the_version_created_by_the_probe():
    client = Mock()
    client.put_object.return_value = {'x-cos-version-id': 'our-version'}
    with patch.object(pub, 'matches_public', return_value=False), pytest.raises(ValueError, match='version ID'):
        pub.probe_cos_create_only(client)
    assert client.put_object.call_count == 1
    assert client.delete_object.call_args.kwargs['VersionId'] == 'our-version'


def test_cleanup_denial_reports_the_specific_probe(capsys):
    client = Mock()
    client.put_object.side_effect = [{}, service_error(409, 'FileAlreadyExists')]
    client.delete_object.side_effect = service_error(403, 'AccessDenied')
    with patch.object(pub, 'matches_public', side_effect=[False, True]):
        pub.probe_cos_create_only(client)
    assert client.delete_object.call_args.kwargs['Key'] in capsys.readouterr().out


def test_bucket_permission_fallback_is_only_used_for_test_keys(monkeypatch):
    monkeypatch.setenv('QCLOUD_ACCESS_KEY_ID', 'test')
    monkeypatch.setenv('QCLOUD_SECRET_ACCESS_KEY', 'test')
    with patch('qcloud_cos.CosS3Client') as ctor, patch.object(pub, 'probe_cos_create_only') as probe:
        client = ctor.return_value
        client.get_bucket_versioning.side_effect = service_error(403, 'AccessDenied')
        put = pub.cos_uploader()
        asset = pub.Asset('image', b'fixture', '', 7)
        with pytest.raises(CosServiceError):
            put('stable/image', asset)
        probe.assert_not_called()
        client.put_object.assert_not_called()
        put('test/image', asset)
        put('test/image-2', asset)
        probe.assert_called_once_with(client)
        assert client.put_object.call_count == 2
