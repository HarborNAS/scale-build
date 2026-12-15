import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scale_build.bootstrap.hash import get_repo_hash
from scale_build.exceptions import CallError
from scale_build.product_profiles import apply_release_lock, validate_release_lock
from scale_build.tests.unit.test_product_profiles import fixture


def lock_with_apt_snapshot():
    lock = fixture()
    lock['system_version'] = '27.0.0-20261105-000000'
    snapshot_url = 'https://apt.sys.truenas.net/'
    lock['apt_snapshot'] = {
        'manifest': {
            'base-url': snapshot_url,
            'base-url-internal': snapshot_url,
            'url': '27/27.0.0/debian/',
            'distribution': 'trixie',
            'components': 'main',
            'additional': [],
        },
        'repositories': [{
            'snapshot_id': 'truenas-27.0.0-debian-trixie',
            'base_url': snapshot_url + '27/27.0.0/debian/',
            'suite': 'trixie',
            'inrelease_sha256': 'a' * 64,
            'packages_sha256': 'b' * 64,
            'signing_fingerprint': '64F75CB93467E495243A27C031AAC6F320998A97',
            'packages_path': 'main/binary-amd64/Packages',
        }],
    }
    return lock


class AptSnapshotTests(unittest.TestCase):
    def test_optional_apt_snapshot_validates_and_applies_to_manifest(self):
        lock = lock_with_apt_snapshot()
        self.assertIs(validate_release_lock(lock), lock)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.json'
            path.write_text(json.dumps(lock), encoding='utf-8')
            with patch.dict(os.environ, {
                'HARBOROS_PRODUCT': 'nexus',
                'HARBOROS_ARCHITECTURE': 'amd64',
                'HARBOROS_RELEASE_MANIFEST': str(path),
            }):
                result = apply_release_lock({
                    'sources': [],
                    'apt-repos': {'base-url': 'https://moving.invalid/nightlies/'},
                    'external-packages': {},
                })
        self.assertEqual(result['apt-repos'], lock['apt_snapshot']['manifest'])

    def test_apt_snapshot_verifies_inrelease_and_packages_before_bootstrap(self):
        lock = lock_with_apt_snapshot()
        pin = lock['apt_snapshot']['repositories'][0]
        inrelease = b'signed release bytes'
        packages = b'exact packages index'
        pin['inrelease_sha256'] = hashlib.sha256(inrelease).hexdigest()
        pin['packages_sha256'] = hashlib.sha256(packages).hexdigest()
        responses = [Mock(content=inrelease), Mock(content=packages)]
        for response in responses:
            response.raise_for_status.return_value = None

        with patch('scale_build.bootstrap.hash.release_lock', return_value=lock), patch(
            'scale_build.bootstrap.hash.requests.get', side_effect=responses,
        ) as get:
            digest = get_repo_hash(pin['base_url'], pin['suite'])

        self.assertEqual(len(digest), 64)
        self.assertEqual(get.call_count, 2)
        self.assertTrue(get.call_args_list[0].args[0].endswith('/dists/trixie/InRelease'))
        self.assertTrue(get.call_args_list[1].args[0].endswith('/dists/trixie/main/binary-amd64/Packages'))

        pin['packages_sha256'] = '0' * 64
        with patch('scale_build.bootstrap.hash.release_lock', return_value=lock), patch(
            'scale_build.bootstrap.hash.requests.get', side_effect=responses,
        ), self.assertRaisesRegex(CallError, 'differs from the release lock'):
            get_repo_hash(pin['base_url'], pin['suite'])


if __name__ == '__main__':
    unittest.main()
