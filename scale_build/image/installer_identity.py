"""Prepare the live installer template for a unique identity on each machine."""

from pathlib import Path
import sys


def clear_installer_machine_id(root: Path) -> None:
    # An empty regular file lets systemd bind-mount its generated machine ID
    # even when the installer root is read-only. D-Bus must not seed it again.
    machine_id = root / 'etc/machine-id'
    (root / 'var/lib/dbus/machine-id').unlink(missing_ok=True)
    machine_id.unlink(missing_ok=True)
    machine_id.touch(mode=0o444, exist_ok=False)


if __name__ == '__main__':
    clear_installer_machine_id(Path(sys.argv[1]))
