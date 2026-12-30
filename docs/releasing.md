# 维护者指南：发布工具与更新推荐组合

## 本地开发

只需本仓库和 Python 3.11+（标准库，无 pip 依赖）。在仓库根目录看入口、查文档：

```bash
python3 -B lasdeploy --help
python3 -B ci/verify_portable.py --docs-only
```

Windows 可用 `python` 代替 `python3`。实际运行向导、导入制品或生成文件时，将工作目录、制品和本机记录放到 Git 外；显式指定外部的 `LASDEPLOY_HOME`，通过绝对路径调用本仓库的 `lasdeploy`。用 `menu --offline` 不检查更新。不要把真实站点配置、凭据、读回文件、镜像或打包输出留在仓库里。

| 路径 | 职责 |
| --- | --- |
| `lasdeploy`、`scripts/wizard.py` | 命令行入口、交互流程和角色分派；不启动生产服务 |
| `config/site.example.toml`、`scripts/settings.py` | 可选的公开站点输入及验证，不是运行配置或秘密存储 |
| `scripts/descriptor.py`、`scripts/role_forms.py`、`scripts/website.py` | 解析配置描述、提示并校验字段；SSO、代理和监控的向导字段由工具维护；网站发行包的 `deploy/configure.toml` 描述字段与版本，`deploy/website.py` 负责预检、生成、迁移和诊断。维护 LASDeploy 不需要其他仓库源码，不在工具中复制网站的字段契约或数据库逻辑 |
| `versions/candidate.toml`、`scripts/catalog.py`、`scripts/distribution.py` | 固定组合输入，核对发行及制品；候选输入不等于推荐或生产批准 |
| `ci/`、`.github/workflows/` | 验收、构建交付包和发布；业务软件以对应的已发行制品为验收输入 |

文档验收离线校验相对链接和章节，使用 LASDeploy 的参数解析器检查示例，并在临时目录实际执行配置指南的 `init`、`validate --site-only`，不需要组件制品、Java 或 Docker。Windows、Linux 的已解压便携包也跑同项检查；已有包时可加 `--launcher "带空格的路径/lasdeploy"`（Windows 为 `lasdeploy.exe`）。加 `--archive 新组装的离线ZIP` 可同时核对 ZIP 的指南和模板清单，不解压或运行其中的文件。两者与 `--docs-only` 合用均不触发下载和升级验收。此项检查针对当前打包清单，旧版 ZIP 可能只带合并版 README，仍按原版手册和校验清单使用。

### LASLOG 主机配置文件范围

LASLOG 有新配置文件时，可在发行内的 `deploy/host-files.toml`（`format = 1`）中增列，不必先升级 LASDeploy。LASLOG 负责保证清单与实际生成的配置一致。`backup` 是原站配置备份范围，`confirm` 是切换确认时必须保持不变的候选配置范围；两者可共享文件。`optional` 只处理实际存在的配置，不可与前两类重叠。旧包没有清单时保持原范围；新清单不能删减原范围、接管工具安装记录或把 `compose.env` 加入确认冻结范围。

每份清单最多增列 16 个不同的 `config/<名称>.yml|.yaml|.toml|.json|.conf` 文件。扩展名之前的名称为 1–63 个 ASCII 字符，以字母或数字开头，其余字符只能是字母、数字、下划线或连字符；不接受子目录、通配符、隐藏文件或可执行文件。每个新增文件不得超过 256 KiB，必须是没有符号链接或硬链接的普通文件。安装或候选 pin 不匹配、清单无效或必需文件缺失时停止，不降级为旧规则。

### 文档维护约定

常规组件版本变化只更新候选清单、重新验收并生成发行说明，不在通用指南手工追版本。只有菜单、命令、交互或部署契约变化才更新对应指南。已知历史不兼容是例外：保留确切的旧版入口、适用范围和历史证据。组件安装、迁移与回退步骤以目标组件的同版本手册为准，本仓库不复制这些步骤。

改文档时以当前工具的菜单、帮助和对应发行包为准：写明在哪台机器、点什么或执行什么、看到什么算成功，以及拒绝或失败后如何停下。不改变已有入口和章节锚点，不把候选或预发行写成生产放行。命令示例用单独的 Bash 或 PowerShell 代码块；用 `ld` 时先定义它。包内链接必须指向随包路径，跨仓资料指向对应版本，文档检查不请求外链。新增发货指南需同步 `ci/bundle.py` 的 `TOOLS` 清单，两个便携包共用该清单。

## 只更新 LASDeploy 工具

PR 的必需检查 `verify` 先检查源码文档。只改 README 或指南时，组装并检查 Windows、Linux 两种便携包的解压内容；组装可能需要下载固定 Python，但不跑组件联网下载或 Java 升级验收。其他工具改动跑完整便携验收。组合清单改动跑联合验收；同时改文档或工具就另跑对应的便携检查。手动运行 `Verify LAS combination` 检查组合与源码文档，不构建便携包。PR 不创建 Release。

完整便携 CI 用该作业的只读 Actions 令牌访问固定的 GitHub 发行 API，避免发行查询受匿名额度影响。令牌缺失时停止验收；认证失败时不退回匿名。文档检查、离线流程和公开制品下载不使用该令牌，本机运行不需要配置它。

要本地组装便携包，用 `ci/portable.py --platform linux|windows --output 新目录`（由 Python 执行，每次选一个平台）；可用 `--cache` 复用已核验的固定 CPython 下载，Windows 包另需 Go。离线组合由 `ci/bundle.py` 以 `ci/releases.py fetch` 获取的精确制品和联合验收报告组装，写入 ZIP 后核对指南是否齐全；不通过时不生成发布用校验清单。不要把本地组装视为发布许可。

工具合入 `main` 后，打开 [Build and release LASDeploy tools](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/portable.yml) → **Run workflow**，选择 `main`。

- `version` 留空：只验收，在本次运行的 `verified-tools-…` 中下载两个便携包和 `SHA256SUMS`；不生成发行正文或 Release。
- 输入尚未使用的新版本号（不带 `v`）：验收成功后发布 `lasdeploy-v<版本号>`。稳定版（如 `0.1.0`）还需要独立审核。
- 仅发布本次验收的两个便携包及 `SHA256SUMS`，不变更软件推荐组合。已存在的标签、Release、草稿或运行中已推进的 `main` 都会阻止发布。若创建草稿或上传后失败，先核对标签、草稿和附件状态；不要盲目重跑、覆盖或删除历史制品。

### GitHub 工具发行说明

有确切的用户可感知变化时，在 `ci/tool-notes/<版本号>.md` 逐行写简短的中文 Markdown 条目，每行以 `- ` 开头。不写标题、空条目、内部发布修复或未经验证的性能和兼容性结论。仅目标版本读取同名文件；没有专属说明时只发布通用正文。组件升级细节应链接到目标组件手册，不抄入工具发行说明。

在仓库根预览正文，不构建便携包，也不联网：

```bash
python3 -B ci/tool_delivery.py --version 0.1.0-rc.2 --preview
```

预览核对版本、RC 提示、同标签下载和文档链接。版本化工作流组装时补上本次验收运行链接；正文随同次验收制品传给发布步骤，不作为公开附件。不要预建同名草稿。发布后核对公开正文、链接、三件附件和预发行标记；如需编辑公开说明，另获授权后用 Preview 检查再保存。

## 更新业务软件

1. **检查发行。** 组件独立发布，不必修改其他仓库。每天 04:17 UTC 自动检查；手动时打开 [Check component Releases](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/discover.yml) → **Run workflow**，分支选 `main`，选择 `all`、`sso`、`laslog` 或 `plugin`。只有从稳定版试用 RC 才需要勾选 `include_rc`。不降级、不重发同名附件；没有更新不会发布。
2. **创建或查看 PR。** 从运行摘要核对版本、来源提交、摘要和迁移要求，使用已核验的分支链接开 PR，或继续处理仍对应当前 `main` 和候选锁的开放 PR。已合并的先查发布；同锁 PR 关闭未合并时先核对原因，仍有效且另获授权才手动重开原 PR，不重复创建。候选分支缺失、内容不符或基线已旧时，先核实当前 `main`、原 PR 和分支，再决定是否重新准备；不强推或覆盖原分支。SDK 以 LASLOG 内嵌版本为准；插件声明的 LASLOG 版本是联调基线。
3. **合并前验收。** 修改组合清单的 PR 运行 [Verify LAS combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/accept.yml)，核验真实制品、空库安装、交接、监控导出、同版本配置准备与拒绝路径、HTTPS 网站和 Velocity 端点发现。同版本检查不证明已有数据库的跨版本升级或配对回退；后者须另按目标发行手册演练。新组合要求 LASLOG 提供新版配置入口。仅维护者发起的 `automation/releases-…` 候选 PR 在授权后运行隔离 SSO，验证 Chromium 登录、双会话、设备撤销、同步回执和退出。手动完整验收选对应的未合并候选分支；选 `main` 不做真实身份联调。不使用现网凭据，不验证真实玩家转服和生产恢复。
4. **合并后发布。** 验收制品保留 14 天，须在同一制品仍可用时完成合并和发布；合并不会延长保留期。验收未通过、制品缺失、过期或验收树不符时，先查最新验收和对应尝试，不取较早的成功结果。合并前须在有效的开放候选 PR 重新验收；合并后发现过期须核查并重新走候选验收，不能在 `main` 重跑来补验。[Publish verified combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/publish.yml) 只发布与合并内容相同的已验收包，不重复安装。发布失败后，只有原合并仍是 `main`、验收制品仍有效且标签、发行和草稿均未占用时，才考虑重跑原运行。若草稿可能部分上传或结果不明，先核查草稿、标签和附件，不覆盖或盲目重跑。组件或 SDK 含 RC 时只发布预发行包；发布不等于部署。

### GitHub 组合发行说明

联合验收通过并组装推荐组合时，从推荐锁与验收报告生成中文正文，不手抄组件版本。只读验收制品 `verified-pr-…` 内的 `release-notes.md` 是最终正文的预览；下载并核对同次 Actions 制品摘要后，可以离线查看：

```bash
unzip -p ./verified-pr-artifact.zip release-notes.md
```

预览里的链接引用在合并后才补上准确组合标签，以及原有的英文校验提示、验收和发布运行链接。发布只读取经过摘要核对的正文数据，不执行制品内代码；正文缺失、末行标记不符或为空时不建草稿。旧验收制品缺正文时不能手补，须按上面的重新验收规则处理。正文不进入离线 ZIP、公开校验清单或四个公开附件；本地候选不生成正文。发布后核对公开正文、来源链接、四件附件与预发行标记，不从正文判断部署许可。

仓库设置：保护 `main` 与发布标签。仅在身份负责人授权后设置本仓库变量 `ALLOW_ISOLATED_SSO=true`；撤回授权时关闭。正式版配置 `production-release` 必需审核人、禁止自审和管理员绕过。不需要允许机器人创建 PR 或提供跨仓写入令牌。
