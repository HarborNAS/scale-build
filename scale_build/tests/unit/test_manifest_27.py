from pathlib import Path
import unittest

from scale_build.driver_materials import validate_nvidia_material
from scale_build.utils.manifest import get_manifest, validate_manifest


class Manifest27Tests(unittest.TestCase):
    def setUp(self):
        get_manifest.cache_clear()

    def test_build_manifest_validates_for_truenas_27(self):
        validate_manifest()
        manifest = get_manifest()

        self.assertEqual(manifest['code_name'], '27')
        self.assertEqual(manifest['debian_release'], 'trixie')

        apt = manifest['apt-repos']
        self.assertEqual(apt['url'], '27/27.0.0/debian/')
        self.assertEqual(apt['distribution'], 'trixie')
        self.assertEqual(apt['components'], 'main')
        additional_urls = [repo['url'] for repo in apt['additional']]
        self.assertEqual(additional_urls, [
            '27/27.0.0/debian-security/',
            '27/27.0.0/debian-backports/',
            '27/27.0.0/debian-debug/',
            '27/27.0.0/yarn/',
            '27/27.0.0/netdata/',
            '27/27.0.0/docker/',
        ])
        backports = next(r for r in apt['additional'] if r['url'] == '27/27.0.0/debian-backports/')
        self.assertEqual(backports['component'], 'main')

    def test_sources_and_middleware_explicit_deps(self):
        manifest = get_manifest()
        sources = {s['name']: s for s in manifest['sources']}

        for obsolete in ('avahi', 'parted', 'nfs4xdr_acl_tools'):
            self.assertNotIn(obsolete, sources)

        for required in (
            'harboros_truenas27_shims',
            'truenas_pysnmp',
            'truenas_pydiscovery',
            'upgrade_pyutils',
            'licenselib',
            'truenas',
            'truenas_webui',
        ):
            self.assertIn(required, sources)

        self.assertEqual(len(sources), 51)
        for name, src in sources.items():
            self.assertEqual(src['branch'], 'harbor/27.0', f'{name} branch must be harbor/27.0')
            self.assertTrue(
                src['repo'].startswith('https://github.com/HarborNAS/'),
                f'{name} repo must point to HarborNAS',
            )

        middlewared = next(
            sub for sub in sources['truenas']['subpackages'] if sub['name'] == 'middlewared'
        )
        for dep in ('harboros_truenas27_shims', 'truenas_pysnmp', 'truenas_pydiscovery', 'upgrade_pyutils'):
            self.assertIn(dep, middlewared['explicit_deps'])

    def test_base_external_nvidia_and_reference_files(self):
        manifest = get_manifest()
        base = {p['name'] for p in manifest['base-packages']}
        for removed in ('avahi-daemon', 'avahi-utils'):
            self.assertNotIn(removed, base)
        for added in (
            'harboros-truenas27-shims',
            'python3-truenas-pysnmp',
            'python3-truenas-pydiscovery',
            'truenas-initrd',
            'openipmi',
            'websockify',
        ):
            self.assertIn(added, base)

        external = manifest['external-packages']
        for removed in ('truenas-file-manager', 'truesearch', 'rwd'):
            self.assertNotIn(removed, external)
        for kept in ('caddy', 'harboros-subscreen', 'harboros-ffmpeg', 'harboros-featured-photos'):
            self.assertIn(kept, external)

        nvidia = validate_nvidia_material(manifest['extensions']['nvidia'])
        self.assertEqual(nvidia['current'], '580.173.02')

        passwd = Path('conf/reference-files/etc/passwd').read_text(encoding='utf-8')
        group = Path('conf/reference-files/etc/group').read_text(encoding='utf-8')
        self.assertNotIn('avahi:', passwd)
        self.assertNotIn('avahi:', group)
        self.assertIn('truenas-discovery:x:445:1:', passwd)
        for harbor_user in ('harborbeacon:', 'harborlink:', 'harborlink-mediamtx:'):
            self.assertIn(harbor_user, passwd)
            self.assertIn(harbor_user, group)


if __name__ == '__main__':
    unittest.main()
