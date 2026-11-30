# Internal P0 overlay candidate

This recipe produces an internal manual-update candidate by applying the locked
P0 middleware and WebUI packages to the verified Nexus RC4 UPDATE. It does not
publish or modify an OTA train.

The recipe verifies the RC4 UPDATE, both Debian packages, their component build
receipts, and the component Git manifest before making any change. It installs
the packages into an offline root filesystem, regenerates `conf/rootfs.mtree`,
updates the embedded release lock and build/assembly receipts, rebuilds both
SquashFS layers, and reads the finished UPDATE back to verify every manifest
member and installed package payload.

Run on the Linux release builder:

```sh
bash releases/recipes/p0-overlay-20261130/assemble.sh \
  /path/to/verified-rc4.update \
  /path/to/component-inputs \
  /path/to/new-empty-output
```

`component-inputs` must contain:

- `middlewared_20261130115238~truenas+1_all.deb`
- `truenas-webui_20261130114858~truenas+1_all.deb`
- `middlewared.build-receipt.json`
- `truenas_webui.build-receipt.json`
- `GITMANIFEST`

The output is intentionally an internal candidate. New-install, upgrade,
reboot, and rollback acceptance remain pending until run against the exact
artifact digest recorded in `artifact-readback.json`.
