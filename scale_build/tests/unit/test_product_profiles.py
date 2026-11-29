import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from scale_build.product_profiles import (
    selected_profile, apply_release_lock, release_lock, validate_release_lock, verify_download, strict_release_enabled,
    verify_source_pin, verify_unprovisioned_image, assert_publishable, github_asset_request,
)
from scale_build.exceptions import CallError


def fixture():
    names = {
        'beacon': 'Bean-Harbor-Engineering/HarborBeacon', 'gate': 'Bean-Harbor-Engineering/HarborGate',
        'webui': 'HarborNAS/webui', 'middleware': 'HarborNAS/middleware',
        'harborlink': 'Bean-Harbor-Engineering/HarborLink', 'runtime': 'Bean-Harbor-Engineering/HarborBeacon',
    }
    result = {
        'schema_version': 1, 'product': 'nexus', 'architecture': 'amd64',
        'system_version': '26.04.0-NEXUS-RC1', 'source_date_epoch': 1793836800,
        'components': {name: {'repository': 'https://github.com/' + repository, 'commit': 'a' * 40, 'ref': '26.04.0'}
                       for name, repository in names.items()},
        'runtime': {'mode': 'embedded', 'packages': {'harboros-ffmpeg': {
            'deb_version': '1.0.0', 'architecture': 'amd64', 'sha256': 'c' * 64,
            'url_template': 'https://update.harboros.ai/deb/harboros-ffmpeg_1.0.0_linux_amd64.deb',
        }}},
        'packages': {},
    }
    version = '1.1.0+nexus.amd64.20261105.1'
    repositories = {'harboros-beacon': 'HarborBeacon', 'harboros-im-gate': 'HarborGate', 'harborlink': 'HarborLink'}
    for package, repository in repositories.items():
        result['packages'][package] = {
            'version': version, 'architecture': 'amd64', 'source_commit': 'a' * 40, 'sha256': 'b' * 64,
            'product_profile': 'nexus-amd64',
            'url': (f'https://github.com/Bean-Harbor-Engineering/{repository}/releases/download/v{version}/'
                    f'{package}_{version}_linux_amd64.deb'),
        }
    return result


def v2_fixture():
    result = fixture()
    result['schema_version'] = 2
    result['upstream_baseline'] = {
        'release': '27.0', 'status': 'pending_ga', 'commit': None,
        'repository': 'https://github.com/truenas/middleware',
    }
    result['sources'] = {}
    repositories = {
        'kernel': 'https://github.com/HarborNAS/linux',
        'openzfs': 'https://github.com/HarborNAS/zfs',
        'truenas_samba': 'https://github.com/HarborNAS/samba',
        'scst': 'https://github.com/HarborNAS/scst',
        'zettarepl': 'https://github.com/HarborNAS/zettarepl',
        'rclone': 'https://github.com/HarborNAS/rclone',
        'truenas': 'https://github.com/HarborNAS/middleware',
        'truenas_webui': 'https://github.com/HarborNAS/webui',
    }
    for index, (name, repository) in enumerate(repositories.items(), 1):
        result['sources'][name] = {
            'repository': repository, 'commit': f'{index:x}' * 40, 'ref': 'harbor/27.0',
            'tree_sha256': f'{index:x}' * 64, 'license_classification': 'open_source',
            'license_expression': 'GPL-3.0-or-later', 'license_files': ['LICENSE'],
        }
    snapshot_url = 'https://snapshot.debian.org/archive/debian/20261129T000000Z/'
    result['apt_snapshot'] = {
        'manifest': {
            'base-url': snapshot_url, 'base-url-internal': snapshot_url,
            'url': 'debian/', 'distribution': 'trixie', 'components': 'main', 'additional': [],
        },
        'repositories': [{
            'snapshot_id': 'debian-trixie-2026-11-29T00:00:00Z',
            'base_url': snapshot_url + 'debian/',
            'suite': 'trixie', 'inrelease_sha256': 'a' * 64, 'packages_sha256': 'b' * 64,
            'signing_fingerprint': 'A' * 40, 'packages_path': 'main/binary-amd64/Packages',
        }],
    }
    result['build_container'] = {'image': 'harbornas/release-builder', 'digest': 'sha256:' + 'c' * 64}
    result['webui_dependencies'] = {'yarn_lock_sha256': 'd' * 64}
    result['patch_provenance'] = []
    result['security_baseline'] = {
        'source_release': '25.10.8',
        'decisions': [{
            'component': component, 'status': 'included', 'upstream_commits': ['e' * 40],
        } for component in ('kernel', 'openzfs', 'truenas_samba', 'nvme_tcp')],
    }
    result['excluded_capabilities'] = [
        'ha', 'native_s3', 'truenas_connect', 'webshare_truesearch', 'enterprise_tiering',
    ]
    result['compatibility_matrix'] = {
        name: {'status': 'verified', 'contract': name + '-v1'} for name in (
            'middleware_api', 'webui_api', 'database_migration', 'boot_environment_rollback')
    }
    return result


class ProductProfileTests(unittest.TestCase):
    def test_standard_halfmoon_version_is_bound_to_the_locked_utc_epoch(self):
        lock = fixture()
        lock['system_version'] = '26.04.0-20261105-000000'
        self.assertIs(validate_release_lock(lock), lock)

    def test_legacy_nexus_candidates_remain_valid(self):
        for version in ('26.04.0-NEXUS-RC1', '26.04.0-NEXUS-20261105.2'):
            with self.subTest(version=version):
                lock = fixture()
                lock['system_version'] = version
                self.assertIs(validate_release_lock(lock), lock)

    def test_standard_system_versions_reject_mutable_invalid_or_mismatched_values(self):
        for version in (
            '26.04.0', '26.04.0-MASTER', '26.04.0-MASTER-20261105-000000',
            '26.04.0-latest', '26.04.0-20261105', '26.04.0-20261105-00000',
            '26.04.0-20261305-000000', '26.04.0-20260230-000000', '26.04.0-20261105-240000',
            '26.04.0-20261105-000000-extra', '26.04.0-20261105-000001', '26.04.0-20261104-000000',
            '26.04.1-20261105-000000', '26.04.0-20261105-000000\n',
        ):
            with self.subTest(version=version):
                lock = fixture()
                lock['system_version'] = version
                with self.assertRaises(CallError):
                    validate_release_lock(lock)

    def test_standard_version_keeps_epoch_commit_and_artifact_hash_gates(self):
        for mutate in (
            lambda lock: lock.update(source_date_epoch=0),
            lambda lock: lock.update(source_date_epoch=True),
            lambda lock: lock.update(source_date_epoch=10 ** 30),
            lambda lock: lock['components']['middleware'].update(commit='main'),
            lambda lock: lock['packages']['harboros-beacon'].update(sha256='unknown'),
            lambda lock: lock['packages']['harboros-im-gate'].update(source_commit='c' * 40),
        ):
            lock = fixture()
            lock['system_version'] = '26.04.0-20261105-000000'
            mutate(lock)
            with self.assertRaises(CallError):
                validate_release_lock(lock)
        lock = fixture()
        lock['system_version'] = '26.04.0-20261105-000000'
        with patch.dict(os.environ, {'SOURCE_DATE_EPOCH': str(lock['source_date_epoch'] + 1)}):
            with self.assertRaises(CallError):
                validate_release_lock(lock)

    def test_standard_locked_version_controls_config_and_rejects_overrides(self):
        lock = fixture()
        lock['system_version'] = '26.04.0-20261105-000000'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.json'
            path.write_text(json.dumps(lock), encoding='utf-8')
            environment = {
                'HARBOROS_PRODUCT': 'nexus', 'HARBOROS_ARCHITECTURE': 'amd64',
                'HARBOROS_RELEASE_MANIFEST': str(path), 'TRUENAS_VERSION': lock['system_version'],
                'SOURCE_DATE_EPOCH': str(lock['source_date_epoch']),
            }
            with patch.dict(os.environ, environment), patch('time.time', side_effect=AssertionError('wall clock')):
                config = runpy.run_path(str(Path(__file__).parents[2] / 'config.py'))
                self.assertEqual(config['VERSION'], lock['system_version'])
                self.assertEqual(config['BUILD_TIME'], lock['source_date_epoch'])
                with patch.dict(os.environ, {'TRUENAS_VERSION': '26.04.0-20261105-000001'}):
                    with self.assertRaisesRegex(CallError, 'TRUENAS_VERSION differs'):
                        runpy.run_path(str(Path(__file__).parents[2] / 'config.py'))

    def test_correct_canonical_repositories_and_versions_reach_manifest(self):
        lock = fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release.json"
            path.write_text(json.dumps(lock), encoding="utf-8")
            with patch.dict(os.environ, {
                'HARBOROS_PRODUCT': 'nexus', 'HARBOROS_ARCHITECTURE': 'amd64',
                'HARBOROS_RELEASE_MANIFEST': str(path),
            }):
                original = {"sources": [{"name": "truenas_webui", "repo": "old",
                                         "branch": "master"}], "external-packages": {}}
                result = apply_release_lock(original)
                self.assertEqual(result['sources'][0]['repo'], 'https://github.com/HarborNAS/webui')
                self.assertEqual(result['sources'][0]['branch'], '26.04.0')
                self.assertIn('/HarborBeacon/releases/', result['external-packages']['harboros-beacon']['url_template'])
                self.assertIn('/HarborGate/releases/', result['external-packages']['harboros-im-gate']['url_template'])
                self.assertEqual(result['external-packages']['harboros-im-gate']['sha256'], 'b' * 64)
                self.assertEqual(original['external-packages'], {})
                verify_source_pin('truenas_webui', 'a' * 40, 'https://github.com/HarborNAS/webui.git')
                with self.assertRaises(CallError):
                    verify_source_pin('truenas_webui', 'c' * 40, 'https://github.com/HarborNAS/webui')

    def test_v2_pins_every_declared_source_to_its_exact_commit(self):
        lock = v2_fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.json'
            path.write_text(json.dumps(lock), encoding='utf-8')
            with patch.dict(os.environ, {
                'HARBOROS_PRODUCT': 'nexus', 'HARBOROS_ARCHITECTURE': 'amd64',
                'HARBOROS_RELEASE_MANIFEST': str(path),
            }):
                original = {'sources': [
                    {'name': name, 'repo': 'old', 'branch': 'moving'} for name in lock['sources']
                ], 'apt-repos': {'base-url': 'https://moving.invalid/nightlies/'}, 'external-packages': {}}
                result = apply_release_lock(original)
                for source in result['sources']:
                    pin = lock['sources'][source['name']]
                    self.assertEqual(source['repo'], pin['repository'])
                    self.assertEqual(source['branch'], pin['commit'])
                    verify_source_pin(source['name'], pin['commit'], pin['repository'] + '.git')
                self.assertEqual(result['apt-repos'], lock['apt_snapshot']['manifest'])

    def test_v2_requires_full_closure_and_excludes_truenas_connect(self):
        for mutate in (
            lambda lock: lock['sources'].pop('kernel'),
            lambda lock: lock['sources']['kernel'].update(commit='stable/27'),
            lambda lock: lock['sources']['openzfs'].pop('tree_sha256'),
            lambda lock: lock['apt_snapshot']['repositories'][0].update(packages_sha256='moving'),
            lambda lock: lock['build_container'].update(digest='latest'),
            lambda lock: lock['webui_dependencies'].update(yarn_lock_sha256='moving'),
            lambda lock: lock['security_baseline']['decisions'].pop(),
            lambda lock: lock['excluded_capabilities'].remove('truenas_connect'),
            lambda lock: lock['sources']['rclone'].update(repository='https://github.com/truenas/truenas-connect'),
        ):
            with self.subTest(mutate=mutate):
                lock = v2_fixture()
                mutate(lock)
                with self.assertRaises(CallError):
                    validate_release_lock(lock)

    def test_wrong_arch_old_mutable_version_and_unpinned_sources_fail(self):
        for mutate in (lambda x: x.update(architecture='riscv64'),
                       lambda x: x['packages']['harboros-beacon'].update(version='1.0.0'),
                       lambda x: x['packages']['harboros-im-gate'].update(version='1.1.0+n2.riscv64.1'),
                       lambda x: x['components']['beacon'].update(commit='master'),
                       lambda x: x['packages']['harboros-beacon'].update(sha256=None),
                       lambda x: x['packages']['harboros-beacon'].update(source_commit='b' * 40),
                       lambda x: x['runtime'].update(packages={})):
            value = fixture()
            mutate(value)
            with self.assertRaises(CallError):
                validate_release_lock(value)

    def test_runtime_package_cannot_overwrite_a_component_or_guess_harborlink(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.json'
            with patch.dict(os.environ, {
                'HARBOROS_PRODUCT': 'nexus', 'HARBOROS_ARCHITECTURE': 'amd64',
                'HARBOROS_RELEASE_MANIFEST': str(path),
            }):
                value = fixture()
                value['runtime']['packages'] = {'harboros-beacon': {
                    'sha256': 'c' * 64, 'deb_version': '1.0.0',
                    'url_template': 'https://github.com/old/pkg.deb',
                }}
                path.write_text(json.dumps(value))
                with self.assertRaises(CallError):
                    apply_release_lock({'sources': []})
                value = fixture()
                value['packages']['harborlink'].pop('url')
                path.write_text(json.dumps(value))
                with self.assertRaises(CallError):
                    apply_release_lock({'sources': []})
                value = fixture()
                value['packages']['harborlink']['product_profile'] = 'n2-riscv64'
                path.write_text(json.dumps(value))
                with self.assertRaises(CallError):
                    apply_release_lock({'sources': []})

    def test_pinned_checkout_reproduces_commit_after_branch_moves(self):
        from scale_build.product_profiles import checkout_pinned_source, source_tree_sha256
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            repository = Path(folder) / 'origin'
            repository.mkdir()

            def git(*args): return subprocess.check_output(['git',
                                                            '-C',
                                                            str(repository),
                                                            *args],
                                                           stderr=subprocess.DEVNULL,
                                                           text=True).strip()
            git('init')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            path = repository / 'source.txt'
            path.write_text('old')
            git('add', '.')
            git('commit', '-m', 'first')
            first = git('rev-parse', 'HEAD')
            path.write_text('new')
            git('commit', '-am', 'second')
            checkout = Path(folder) / 'build'
            checkout_pinned_source(str(checkout), str(repository), first, ['git'])
            self.assertEqual((checkout / 'source.txt').read_text(), 'old')
            tree_digest = source_tree_sha256(checkout, ['git'])
            checkout_pinned_source(str(checkout), str(repository), first, ['git'], tree_digest)
            with self.assertRaisesRegex(CallError, 'tree digest'):
                checkout_pinned_source(str(checkout), str(repository), first, ['git'], '0' * 64)
            (checkout / 'source.txt').write_text('local changes')
            with self.assertRaises(CallError):
                checkout_pinned_source(str(checkout), str(repository), first, ['git'])

    def test_download_hash_fails_before_any_install(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'package.deb'
            path.write_bytes(b'actual downloaded bytes')
            verify_download(path, hashlib.sha256(path.read_bytes()).hexdigest())
            with self.assertRaises(CallError):
                verify_download(path, '0' * 64)

    def test_strict_release_flag_parses_false_and_true_explicitly(self):
        for value in ("", "0", "false", "no", "off", "False"):
            with patch.dict(os.environ, {"HARBOROS_STRICT_RELEASE": value}):
                self.assertFalse(strict_release_enabled(), value)
        for value in ("1", "true", "yes", "on", "TRUE"):
            with patch.dict(os.environ, {"HARBOROS_STRICT_RELEASE": value}):
                self.assertTrue(strict_release_enabled(), value)

    def test_strict_release_flag_parses_boolean_values(self):
        from scale_build.product_profiles import strict_release_enabled
        for value in ('1', 'true', 'TRUE', 'yes', 'on'):
            with patch.dict(os.environ, {'HARBOROS_STRICT_RELEASE': value}):
                self.assertTrue(strict_release_enabled())
        for value in ('', '0', 'false', 'no', 'off', 'random'):
            with patch.dict(os.environ, {'HARBOROS_STRICT_RELEASE': value}):
                self.assertFalse(strict_release_enabled())

    def test_missing_lock_and_cross_product_build_are_rejected(self):
        with patch.dict(os.environ, {
            'HARBOROS_PRODUCT': 'nexus', 'HARBOROS_ARCHITECTURE': 'amd64', 'HARBOROS_RELEASE_MANIFEST': '',
        }):
            with self.assertRaises(CallError):
                release_lock(required=True)
        with patch.dict(os.environ, {"HARBOROS_PRODUCT": "n2", "HARBOROS_ARCHITECTURE": "riscv64"}):
            with self.assertRaisesRegex(CallError, 'not scale-build'):
                selected_profile()

    def test_image_credentials_are_not_silently_reused_across_devices(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            verify_unprovisioned_image(root)
            auth = root / 'etc/harboros/service-auth'
            auth.mkdir(parents=True)
            (auth / 'gate-to-beacon.send').write_text('per-device-key')
            with self.assertRaises(CallError):
                verify_unprovisioned_image(root)
            (auth / 'gate-to-beacon.send').unlink()
            env = root / 'etc/default/harboros-beacon'
            env.parent.mkdir(parents=True)
            env.write_text('HARBOR_MODEL_API_TOKEN=baked-secret\n')
            with self.assertRaises(CallError):
                verify_unprovisioned_image(root)
            env.write_text('HARBOR_MODEL_API_BACKEND=candle\n')
            verify_unprovisioned_image(root)
            link = root / 'var/lib/harborlink/secrets'
            link.mkdir(parents=True)
            (link / 'mediamtx-api.pass').write_text('device-private')
            with self.assertRaises(CallError):
                verify_unprovisioned_image(root)
            (link / 'mediamtx-api.pass').unlink()
            legacy = root / 'etc/default/harboros-beacon-gate'
            legacy.write_text('GATE_TO_BEACON_TOKEN=legacy-shared-secret\n')
            with self.assertRaises(CallError):
                verify_unprovisioned_image(root)

    def test_internal_candidates_need_appliance_and_package_evidence_to_publish(self):
        value = fixture()
        with self.assertRaises(CallError):
            assert_publishable(value)
        value = v2_fixture()
        with self.assertRaisesRegex(CallError, '27.0 GA baseline'):
            assert_publishable(value)
        value['upstream_baseline'].update(status='locked', commit='f' * 40)
        value['security_baseline']['decisions'][0].update(
            status='pending_ancestor_check', upstream_commits=[])
        with self.assertRaisesRegex(CallError, 'pending_security'):
            assert_publishable(value)
        value['security_baseline']['decisions'][0].update(status='included', upstream_commits=['e' * 40])
        for row in [*value['packages'].values(), *value['runtime']['packages'].values()]:
            row['release_eligible'] = True
        value['acceptance'] = {
            key: 'passed' for key in (
                'new_install',
                'native_upgrade',
                'boot_environment_rollback',
                'reboot')}
        assert_publishable(value)
        value['runtime']['packages']['harboros-ffmpeg']['release_eligible'] = False
        with self.assertRaises(CallError):
            assert_publishable(value)
        value['runtime']['packages']['harboros-ffmpeg']['release_eligible'] = True
        value['packages']['harborlink']['release_eligible'] = False
        with self.assertRaises(CallError):
            assert_publishable(value)

    def test_private_asset_token_is_only_sent_to_github_api(self):
        from unittest.mock import Mock
        call = Mock()
        call.return_value.json.return_value = {'assets': [
            {'name': 'pkg_1.1.deb', 'url': 'https://api.github.com/repos/org/repo/releases/assets/42'}]}
        with patch.dict(os.environ, {'HARBOROS_COMPONENT_READ_TOKEN': 'scoped-read-only-token'}):
            url, headers = github_asset_request('https://github.com/org/repo/releases/download/v1.1/pkg_1.1.deb', call)
            self.assertEqual(url, 'https://api.github.com/repos/org/repo/releases/assets/42')
            self.assertEqual(headers['Authorization'], 'Bearer scoped-read-only-token')
            self.assertEqual(github_asset_request('https://update.harboros.ai/deb/pkg.deb', call),
                             ('https://update.harboros.ai/deb/pkg.deb', {}))
            call.return_value.json.return_value = {'assets': [
                {'name': 'pkg_1.1.deb', 'url': 'https://attacker.invalid/asset'}]}
            with self.assertRaises(CallError):
                github_asset_request('https://github.com/org/repo/releases/download/v1.1/pkg_1.1.deb', call)

    def test_workflow_compatibility_inputs_and_publish_boundaries(self):
        import yaml
        test = yaml.safe_load((Path('.github/workflows') / 'buildiso-test.yml').read_text(encoding='utf-8'))
        formal = yaml.safe_load((Path('.github/workflows') / 'buildiso.yml').read_text(encoding='utf-8'))
        test_inputs = test['on']['workflow_dispatch']['inputs']
        formal_inputs = formal['on']['workflow_dispatch']['inputs']
        self.assertEqual(test_inputs['webui']['default'], 'develop')
        self.assertEqual(test_inputs['middleware']['default'], 'develop')
        self.assertFalse(test_inputs['releaseUpdate']['default'])
        self.assertIn('version', formal_inputs)
        self.assertNotIn('webui', formal_inputs)
        self.assertNotIn('releaseUpdate', formal_inputs)
        for data in (test, formal):
            self.assertEqual(data['env']['HARBOROS_ARCHITECTURE'], 'amd64')
            self.assertEqual(data['jobs']['build-iso']['runs-on'], ['self-hosted', 'Linux', 'X64'])
            self.assertTrue(any(
                step.get('uses') in {
                    'actions/upload-artifact@v4',
                    'actions/upload-artifact@65c4c4a1ddee5b72f698fdd19549f0f0fb45cf08',
                }
                for step in data['jobs']['build-iso']['steps']
            ))

    def test_strict_workflow_retains_only_failure_diagnostics(self):
        import yaml
        workflow = yaml.safe_load((Path('.github/workflows') / 'buildiso.yml').read_text(encoding='utf-8'))
        reset = next(row for row in workflow['jobs']['build-iso']['steps']
                     if row.get('name') == 'Reset build diagnostics')
        step = next(row for row in workflow['jobs']['build-iso']['steps']
                    if row.get('name') == 'Save failed build diagnostics')
        self.assertEqual(reset['id'], 'reset-diagnostics')
        self.assertEqual(
            reset['run'],
            'sudo rm -f -- logs/rootfs-bootstrap.log logs/rootfs-packages.log logs/GITMANIFEST',
        )
        self.assertEqual(step['if'], "${{ failure() && steps.reset-diagnostics.outcome == 'success' }}")
        self.assertEqual(
            step['uses'],
            'actions/upload-artifact@65c4c4a1ddee5b72f698fdd19549f0f0fb45cf08',
        )
        self.assertEqual(
            set(step['with']['path'].splitlines()),
            {'logs/rootfs-bootstrap.log', 'logs/rootfs-packages.log', 'logs/GITMANIFEST'},
        )
        self.assertEqual(step['with']['if-no-files-found'], 'warn')
        self.assertEqual(step['with']['retention-days'], 7)

    def test_makefile_bootstraps_without_mutating_system_python(self):
        makefile = Path('Makefile').read_text(encoding='utf-8')
        check = makefile[makefile.index('check:'):makefile.index('\nall:', makefile.index('check:'))]

        self.assertIn('${PYTHON} -m venv venv-${COMMIT_HASH}', check)
        self.assertNotIn('${PYTHON} -m pip install', check)
        self.assertNotIn('BREAK_SYS_PKGS_FLAG', makefile)
        for workflow in ('buildiso-test.yml', 'buildiso.yml'):
            with self.subTest(workflow=workflow):
                self.assertIn(
                    'python3-venv',
                    (Path('.github/workflows') / workflow).read_text(encoding='utf-8'),
                )


if __name__ == '__main__':
    unittest.main()
