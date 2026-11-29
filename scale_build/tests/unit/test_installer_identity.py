from pathlib import Path
import tempfile
import unittest

from scale_build.image.installer_identity import clear_installer_machine_id


class InstallerIdentityTests(unittest.TestCase):
    def test_remove_both_preseeded_identities_and_keep_empty_readonly_mountpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            machine_id = root / 'etc/machine-id'
            dbus_id = root / 'var/lib/dbus/machine-id'
            machine_id.parent.mkdir()
            dbus_id.parent.mkdir(parents=True)
            machine_id.write_text('a' * 32 + '\n')
            dbus_id.write_text('b' * 32 + '\n')
            clear_installer_machine_id(root)
            clear_installer_machine_id(root)
            self.assertEqual(machine_id.read_bytes(), b'')
            self.assertEqual(machine_id.stat().st_mode & 0o777, 0o444)
            self.assertFalse(dbus_id.exists())

    def test_old_symlinks_are_unlinked_without_modifying_their_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'kept'
            target.write_text('preserve')
            for relative in ('etc/machine-id', 'var/lib/dbus/machine-id'):
                path = root / relative
                path.parent.mkdir(parents=True)
                path.symlink_to(target)
            clear_installer_machine_id(root)
            self.assertEqual(target.read_text(), 'preserve')
            self.assertFalse((root / 'etc/machine-id').is_symlink())
            self.assertFalse((root / 'var/lib/dbus/machine-id').is_symlink())
