import hashlib
import time
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from qcloud_cos import CosConfig, CosS3Client

from scale_build.cos_regional_relay import authorization
from scale_build.release_mirrors import Asset, COS_ORIGIN


ASSET = Asset('HarborOS-26.04.0-20261129-045133.iso', b'abc', hashlib.sha256(b'abc').hexdigest(), 3)


def test_signature_binds_expected_key_and_bytes():
    client = CosS3Client(CosConfig(Region='ap-guangzhou', SecretId='fixture', SecretKey='fixture', Scheme='https'))
    record = authorization(client, ASSET)
    parsed = urlsplit(record['url'])
    assert parsed._replace(query='').geturl() == f'{COS_ORIGIN}/test/{ASSET.name}'
    parameters = parse_qs(parsed.query)
    assert set(parameters['q-header-list'][0].split(';')) == {
        'host', 'content-type', 'content-length', 'content-md5', 'x-cos-meta-sha256', 'x-cos-forbid-overwrite'}
    start, end = map(int, parameters['q-sign-time'][0].split(';'))
    assert start <= time.time() <= start + 65
    assert 3595 <= end - time.time() <= 3600
    assert record['headers'] == {'Content-Type': 'application/octet-stream', 'Content-Length': '3',
                                  'Content-MD5': 'kAFQmDzST7DWlj99KOF/cg==',
                                  'x-cos-meta-sha256': ASSET.sha256, 'x-cos-forbid-overwrite': 'true'}


@pytest.mark.parametrize('url', [f'{COS_ORIGIN}/test/{ASSET.name}?q-header-list=host',
                                 f'{COS_ORIGIN}/stable/{ASSET.name}?q-header-list=host'])
def test_rejects_unsigned_headers_or_wrong_key(url):
    client = Mock()
    client.get_presigned_url.return_value = url
    with pytest.raises(ValueError, match='bind'):
        authorization(client, ASSET)
