import hashlib
import unittest
from unittest.mock import Mock, patch

from scale_build.bootstrap.hash import get_repo_hash
from scale_build.exceptions import CallError
from scale_build.tests.unit.test_product_profiles import v2_fixture


class AptSnapshotTests(unittest.TestCase):
    def test_v2_verifies_inrelease_and_packages_before_apt_uses_snapshot(self):
        lock = v2_fixture()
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
