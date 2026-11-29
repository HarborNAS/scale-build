# Nexus RC4 image assembly

This recipe uses the immutable RC1 root filesystem as a binary input. It rebuilds the system version package and installs the locked RC4 Beacon, HarborLink, FFmpeg and their Debian dependencies. The kernel, middleware, WebUI and Gate retain their verified binary inputs. Component package builds use the source commits and package producers identified by the release lock.

Run `bash assemble.sh INPUTS RC1 OUTPUT` from the clean scale-build checkout containing the RC4 lock. Use a new, empty output directory on a Linux filesystem with device-node and extended-attribute support. The command verifies the baseline UPDATE, rootfs, installer archive, package identities and installed payload before sealing the new UPDATE.

- `INPUTS` contains the candidate JSON under `candidate.json`, the commit containing that lock under `lock-commit.txt`, the four versioned component Debian packages, `deps/` for the locked Debian dependencies, and the installer Git archive and its reviewed `installer-pin.json`. Build the installer archive using Linux Git with `git archive --format=tar dacbabf8d2227afb1a17c059cf12b462b90f5f9c truenas_install`. Restricted historical build inputs and component packages require maintainer access.
- `RC1/assembly` contains the original `release/`, `rc/rootfs.squashfs` and `packages/`. The original middleware package and its source-build receipt belong under `RC1/middleware-work/`.
- For the manual ISO, place the UPDATE output under `assembly/release/` in a new workspace. Put the release lock's version and source epoch in `inputs/parameters.json` under `version` and `epoch`. Run `prepare_live.sh SOURCE_ISO` and `build_iso.sh SOURCE_ISO` from that workspace. Both verify the source ISO. The second script reads back and compares the finished ISO's live filesystem and UPDATE and checks its BIOS and UEFI entries.

Build receipts are recorded before appliance validation. A public prerelease also needs the independent new-install, upgrade, reboot and rollback results for these exact artifacts.
