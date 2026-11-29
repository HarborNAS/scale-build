# HarborOS Nexus / N2 发布整合

## ISO 构建入口

日常操作和 strict candidate 构建使用同一套 `scale-build`，但入口不同：

- **开发测试镜像**：`build test iso`。输入 WebUI 和 middleware 分支，当前默认值为 `develop`；测试 train 为 `-Nightlies`、`-RC` 或 `-BETA`，可选择是否更新测试 OTA 索引。版本由 runner 生成时间戳。
- **正式基础 ISO**：`build iso`。日常输入只有 `version=26.04.0`；workflow 校验 WebUI 和 middleware 存在同名 `26.04.0` 分支，生成 `26.04.0-YYYYMMDD-HHMMSS`，上传 stable ISO/update，但不更新 OTA 索引。
- **strict candidate**：通过 workflow 的可选 strict 输入提供 reviewed immutable manifest。它锁定完整源码 SHA、包 SHA256、包架构、source epoch、组件契约和发布门禁，供 Harbor Assistant 正式候选与审计构建使用。
- **正式 OTA**：新装、升级、重启和回退验收通过后，单独运行 `Release stable OTA update`，输入完整时间戳版本。

当前 WebUI 和 middleware 没有 `master` 分支，开发默认使用 `develop`。正式 `26.04.0` 分支必须先包含已审核的 Harbor Assistant WebUI/middleware 改动；旧基线分支不能直接作为 Harbor Assistant 正式候选。

兼容构建不会猜测 Beacon、Gate 或 HarborLink 的新下载 URL，也不会把普通分支构建宣称为 Harbor Assistant 正式候选。严格候选仍使用已审核的组件包来源和 release manifest。

## 产品与构建边界

| 产品 | 架构与基线 | 组件版本 | 构建入口 |
|---|---|---|---|
| Nexus | amd64，Halfmoon 26.04.0 | `1.1.0+nexus.amd64.<build>` | 本仓库 `make checkout/packages/update/iso` |
| N2 | riscv64，HarborNavi 锁定 Bianbu 4.0.6 输入 | `0.2.0+n2.riscv64.<build>` | HarborNavi `make n2-406-build` |

Nexus 的 Beacon 产品配置使用现有内部 `n1` ABI；N2 保持 `n2`。两条产品线不能交换 Debian 包、rootfs 或安装镜像。

## Strict Nexus 发布输入

strict 模式的 `HARBOROS_RELEASE_MANIFEST` 必须包含 `schema_version=1`、`product=nexus`、`architecture=amd64`、完整组件 Git SHA、包版本/架构/SHA256、真实 artifact URL、runtime 依赖和正整数 `source_date_epoch`。下载后先验证全部 SHA256、Debian 字段和嵌入式组件契约，再以一次本地 APT 事务装入 rootfs。

strict 构建会拒绝工作树脏改动、错误 source pin、错误 epoch、设备凭据和缺失包收据。`assert_publishable` 仍要求所有组件具备资格，并通过新装、升级、boot environment 回退和重启验收。普通开发/分支构建不要求 manifest，也不获得这些正式候选资格。

所有 stable 上传和 stable OTA 索引操作还必须通过
[`promotion-manifest` 校验](nexus-stable-promotion.md)。普通分支构建可以保存内部
artifact，但没有真实材料与验收证据不能写入 stable 存储。

私有草稿 release 资产通过官方 GitHub API 读取，令牌只存在构建环境；草稿 tag 查询返回 404 时仅分页读取官方 release 列表，401、403 和服务器错误不会回退。

## 手动构建顺序

```text
make checkout
make packages
make update
make iso
```

`make iso` 依赖 `make update`。每次 workflow 都保存 `tmp/release/`、SHA256 和 `logs/GITMANIFEST`。正式 workflow 上传 stable 对象，但不更新 OTA 索引；测试 workflow 上传 test 对象，并按 `releaseUpdate` 选择是否更新测试索引。

## 正式组件准备

正式构建 `version=26.04.0` 前：

1. 审核 WebUI PR #22 和 middleware PR #5。
2. 将已审核提交纳入各自 `26.04.0` 分支，或建立内容完全相同的正式版本分支。
3. 验证分支包含 Harbor Assistant 改动，再运行正式基础 ISO。
4. Harbor Assistant strict candidate 仍使用完整 SHA 和包锁，不依赖可移动分支单独证明内容。

## 首次启动、候选和放行

正式 WebUI 安装于 `/usr/share/truenas/webui`，服务认证、首次启动凭据和 Gate/Beacon/HarborLink 状态按正式包流程处理。包不携带客户照片、会话、索引、模型权重或设备凭据。

当前 Beacon `.6`、Gate、HarborLink 和 WebUI/middleware 候选仍是内部候选；Nexus 分发授权、旧 FFmpeg 溯源材料和真实整机新装/升级/重启/回退验收未完成。N2 继续走独立 RISC-V 流程，未宣称已有 RISC-V 包或实板资格。

不自动合并 Draft PR、不触发 ISO、不更新 stable OTA、不覆盖 GPU/iSCSI dirty changes。


## Daily ISO workflow compatibility

The GitHub Actions pages expose a branch-driven compatibility path for routine
builds. `build test iso` accepts `webui` and `middleware` branch names (the
current forks default to `develop`), a test train suffix and an optional test
OTA-index update. `build iso` accepts the base version `26.04.0`, checks that
both `HarborNAS/webui` and `HarborNAS/middleware` have that branch, and creates
the timestamped system version. Stable ISO/update upload additionally requires
the reviewed release lock and checksum-bound promotion manifest. Without a
promotion manifest the workflow retains the candidate artifact and skips every
stable-storage write, so a branch-only build cannot bypass that gate. It does
not update the OTA index.

These compatibility builds do not prove that the Harbor Assistant candidate is
inside the image. The candidate path is the optional strict mode with a reviewed
release manifest; it resolves the final component SHAs and package hashes and
runs the publication gates. Before using the simple `version=26.04.0` flow for
Harbor Assistant, the reviewed WebUI and middleware changes must be present on
their `26.04.0` branches. The current repositories do not expose a `master`
branch, so `develop` is the safe development default.

## Download mirrors and online updates

The test and stable workflows publish the complete ISO, update and their
SHA-256 files under the historical Tencent COS `test/` or `stable/` paths.
R2 uses `<prefix>/<train>/HarborOS-<version>.<extension>`. The publisher installs
the pinned AWS CLI and uploads each R2 file with `aws s3api put-object` and
`--if-none-match '*'` using the bucket-scoped credentials. Public readback of
both mirrors verifies the actual bytes before an online update can be offered.
Test index publication is opt-in. Stable publication remains subject to the
reviewed promotion manifest.

Configure **separate** GitHub variables `HARBOROS_TEST_R2_ENDPOINT`,
`HARBOROS_TEST_R2_BUCKET`, `HARBOROS_TEST_R2_PUBLIC_URL` and the corresponding
`HARBOROS_STABLE_R2_*` settings. The endpoint is the account's private S3 API
origin. The public URL is an HTTPS origin without a path. Set the bucket-scoped
secrets `HARBOROS_TEST_R2_ACCESS_KEY_ID` and `HARBOROS_TEST_R2_SECRET_ACCESS_KEY`
and their stable equivalents only for the intended channels. The public stable
update origin is `https://update.harboros.ai`, with prefix `scale`. The test
prefix defaults to `scale` and can be isolated with `HARBOROS_TEST_R2_PREFIX`.
Before the pilot token expires, rotate both test repository secrets together
using a new Cloudflare account API token with Object Read & Write limited to
the pilot bucket. [Cloudflare R2 authentication](https://developers.cloudflare.com/r2/api/tokens/)

For a published prerelease, run `mirror-nexus-prerelease.yml` twice using the
same `tag` and `qualification_sha256` (the approved digest of `Nexus-qualification.json`).
Select `target=cos` for Tencent and `target=r2-test` for Cloudflare. COS uses
`QCLOUD_SECRETID` and `QCLOUD_SECRETKEY`. If COS denies the bucket-versioning
read, the test publisher checks that COS rejects overwriting a probe object.
If the cross-border upload fails, `target=cos-regional` issues encrypted,
one-hour upload URLs for the authorized regional operator. Keep these URLs
private and use public download URLs on the release page. After anonymous
readback verifies both mirrors, dispatch `target=pilot-index` with the same tag and digest.

For an explicitly configured pilot client, set the test prefix to `pilot/scale`.
After the **new** image and update are uploaded, bootstrap the isolated feed with
`bash updateserver/test-release.sh --scope test --initialize --baseline-update <RC3-update>`.
Pass the original local `TrueNAS-SCALE-<version>.update` and its adjacent
`.sha256` or provide the independently verified digest with `--baseline-sha256`.
Only the predecessor's version, hash and size are published. The pilot client
continues to report its original `TrueNAS-SCALE-Halfmoon-Nightlies` train and
uses the `EARLY_ADOPTER` profile. Existing feeds are read and conditionally
updated. An access failure, a conflicting object or a simultaneous index write
stops publication. Inspect the conflicting data before retrying.

A hosted runner can initialize the pilot without access to the private RC3
binary. Supply the reviewed `--baseline-receipt releases/pilot-baselines/26.04.0-20261126-142118.json`
in place of `--baseline-update`, plus the downloaded `--qualification` file and
its approved `--qualification-sha256`. The publisher checks the tested starting
version and target media against the qualification. It verifies both mirrors,
publishes the English release notes for the new version, then writes the release
index and single-train catalog. Both pilot entries use their UTC build times.
