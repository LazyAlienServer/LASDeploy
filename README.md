# LASDeploy · 本机配置与升级

在每台机器上只配置本机组件。SSO 和 LASLOG 各一个实例，可以分机；游戏代理只连接 **LASLOG 的 HTTPS 入口**。不用 SSH、同一局域网或常驻管理服务。工具不会替你开放端口、启动业务或切换版本。

## 先下载哪个文件？

在 [LASDeploy Releases](https://github.com/LazyAlienServer/LASDeploy/releases) 按标签选，不要只看最新一条：

| 需要 | 标签 | 下载 |
| --- | --- | --- |
| 配置工具 | `lasdeploy-v…` | Windows 选 `LASDeploy-windows-x86_64.zip`；Linux 选 `LASDeploy-linux-x86_64.tar.gz`，并取 `SHA256SUMS` |
| 软件离线包 | `las-set-…` | `LASDeploy-set-…-offline.zip` 和独立核对的 SHA-256；内含软件、组合清单与对应源码工具，不含系统依赖或生产秘密 |

**已发布的 LASLOG 0.1.0-rc.2** 不支持新向导。用[原版离线包及包内指南](https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-533a4af407b4722b-652a6684d716)，不要用新工具重新初始化。新版网站需要发行包自带 `deploy/configure.toml` 和 `deploy/website.py`。

## 新机器：打开向导

1. 在 Git 外的私有目录核对所选文件的 SHA-256（Windows：`Get-FileHash 文件名`；Linux：`sha256sum 文件名`），解压并保留完整目录。进入 `LASDeploy`，Windows 运行 `.\lasdeploy.exe`，Linux 运行 `./lasdeploy`。无需安装 Python。
2. 联网选“下载并配置组件”。没有稳定组合时明确选择包含 RC。离线运行 `./lasdeploy menu --offline`（Windows 用 `.\lasdeploy.exe menu --offline`），选“导入离线发行包”。已有制品不用重复下载。
3. 选择本机组件及一个新目录。回车保留默认值，`-` 恢复默认或清空可选项，`Ctrl+C` 取消。秘密只提供本机私有文件。确认后按终端提示启动，再用 `doctor` 检查。网站和身份服务运行目录内的 `runtime/` 不能删除。

| 组件 | 配置主机 | 需要准备 |
| --- | --- | --- |
| 身份服务 | Linux | 独立域名、TLS、已核验镜像、PostgreSQL、身份负责人授权 |
| 网站 | Linux | 独立域名、TLS、SSO 交接文件、业务库、独立删除台账、作品卷 |
| 代理插件 | Windows 或 Linux | Java 25、Velocity、LASLOG 域名、等候方式和独立凭据 |
| 监控 | Linux；仅导出配置也可用 Windows | SSO 和网站的回环采集地址，分机先做私有转发；不监控代理 |

## 已有机器：检查与更新

打开向导会检查更新，不自动安装或重启。“修改或复用已有配置”只改保存的非敏感选项或新建同版本配置；**升级已有实例**选“准备版本更新或复用已有代理”。检查差异后确认保留候选目录和备份，按组件指南切换。取消不动原目录，已核验下载仍可复用。

## 常见问题

| 情况 | 处理 |
| --- | --- |
| 找不到稳定版或网络不通 | 明确选预发行组合，或带离线包到目标机；检查失败不代表已是最新 |
| 摘要不匹配或输入文件混用 | 停止，核对标签、来源和文件名，重新下载到新目录，不改校验值 |
| 已有站点没有记录或升级被拒绝 | 使用原安装账号和私有索引，核对原配置、密钥、卷和台账；不要重新初始化或 `repair` |
| 准备完成但服务未变化 | 这是候选，不是自动部署。按安装提示核对备份、维护窗口、启动和健康检查，再切换入口 |
| 切换后仍显示旧版本 | 按下方“确认切换”登记实际使用的目录。失败时先核对容器挂载或代理文件，别删除旧记录 |

<details>
<summary>命令行、分机安装与运维参考</summary>

### 按组件获取或检查更新

以下示例使用源码版（Python 3.11+，无需 pip）。使用便携工具时把 `python3 LASDeploy/lasdeploy` 换成 `./LASDeploy/lasdeploy` 或 `.\LASDeploy\lasdeploy.exe`。在 Git 外运行。

```bash
python3 LASDeploy/lasdeploy --assets ./proxy-files download plugin --include-rc
python3 LASDeploy/lasdeploy --assets ./website-files download laslog
python3 LASDeploy/lasdeploy --assets ./history download laslog --tag "$COMBINATION_TAG"
python3 LASDeploy/lasdeploy --assets ./offline-files import laslog "$OFFLINE_ZIP" --sha256 "$TRUSTED_SHA256"
```

以上独立示例各用一个新目录。角色为 `sso`、`laslog`、`plugin` 或 `monitoring`。默认只选稳定组合；没有稳定版时明确加 `--include-rc`，或从 [LASDeploy Releases](https://github.com/LazyAlienServer/LASDeploy/releases) 选完整组合标签。按组件在线获取时只下载所需制品及推荐信息，核对 GitHub 摘要、验收报告和包内容；离线导入需要从可信渠道独立确认整包 SHA-256。失败时不采用未通过核验的文件。下载不代表已配置，后续命令须使用同一账号和同一个 `--assets` 目录。

```bash
python3 LASDeploy/lasdeploy list                 # 本机登记，不联网
python3 LASDeploy/lasdeploy                      # 交互终端打开向导，非交互时仅检查更新
python3 LASDeploy/lasdeploy check-update         # 仅检查更新
python3 LASDeploy/lasdeploy check-update plugin  # 仅查插件
```

已用 RC 的组件也检查预发布，稳定版需显式加 `--include-rc`。检查不下载组件、不切换、不重启；网络或验收信息有误时不能认定已是最新版。`installation.json` 记录该角色的版本、摘要和配置时间；私有索引默认放在 `~/.lasdeploy`（可用 `LASDEPLOY_HOME` 指定仓库外的私有绝对路径）。不扫描磁盘，不把口令或密钥写入索引。保留该目录及原发行材料。

## 先在准备机核对一次

若一次安装多个角色，从同一 Release 下载 `recommended.toml`、离线 ZIP、`acceptance.json` 和 `SHA256SUMS`，在空目录用 `sha256sum -c --strict SHA256SUMS` 核验，解压后用 `cmp recommended.toml LASDeploy/versions/candidate.toml` 核对。源码中的[清单](versions/candidate.toml)只是候选输入，`local-candidate` 只供本地验证。以下示例使用完整离线包的 `artifacts/`；只下载一个角色时换成对应目录，使用 `validate --role 角色`。

```bash
set -euo pipefail
umask 077
ld() { python3 -B "$PWD/LASDeploy/lasdeploy" --site "$PWD/site.toml" --assets "$PWD/artifacts" "$@"; }
ld init --sso-domain "$IDENTITY_DOMAIN" --laslog-domain "$COMMUNITY_DOMAIN"
# 按需编辑 site.toml，开启 minecraft 或 monitoring。域名不含 https://、端口或路径。
ld validate
ld plan
```

也可以 `ld init` 后手改[模板](config/site.example.toml)中的示例域名。`ld validate --site-only` 只检查配置，不验制品。完整核验会比较发布信息、SDK、独立网页和兼容性元数据。分机时复制同一份工具和站点文件，只需向对应主机分发下表中列出的文件（键名对应清单 `[assets.*].file`）；用 `ld validate --role 角色` 检查。**不要复制所有角色的秘密。** 锁文件和工具必须来自可信渠道，不能仅凭同目录的校验文件建立信任。

| 角色 | 制品键 | 运行条件 |
| --- | --- | --- |
| sso | sso、prepare、registration | Java 21 keytool、已审 SSO 与 PostgreSQL 18 镜像、Compose、主机 Nginx |
| laslog | laslog、image | PostgreSQL 与 psql 18.4、Java 21 主机工具、Linux Docker Compose、主机 Nginx |
| plugin | plugin、plugin_info、properties | Java 25、官方 Velocity 4.1.0 build 22；默认另需固定 LimboAPI |
| monitoring | sso、laslog | 从两个完整 ZIP 提取相应规则，不需要服务端源码或业务凭据 |

安装账户使用 Linux 私有目录（`0700`）、文件（`0600`），不使用 Git 目录、符号链接或共享可写路径。以下变量都是本机绝对路径或公开标识；密码只用秘密文件或专门的进程环境。每个 `--root` 必须尚不存在。用 `ld install 角色 --help` 查看参数。

## A · 身份服务

镜像 ID 由授权人员从固定发行包构建、扫描并独立确认，不是可变标签或 ZIP 的散列。`MONITOR_HASH` 为发行包要求的 `{bcrypt}` 监控口令摘要文件，不是采集端密码；即使暂不开监控也不得复用账号密码。浏览器、资格查询、撤销同步需分别批准。

```bash
ld install sso --root "$SSO" --project las-sso --kid "$SIGNING_KID" \
  --image "$SSO_IMAGE_ID" --db-image "$PG_IMAGE_ID" \
  --memory 1g --cpus 2 --db-memory 1g --db-cpus 1 \
  --monitoring-hash-file "$MONITOR_HASH" --browser-client-id "$BROWSER_ID" \
  --access-client-id "$ACCESS_ID" --machine-id "$SYNC_ID" --audience "$AUDIENCE"
ld doctor sso --root "$SSO"
```

示例资源限制按目标容量调整。检查 `deployment/` 下的密钥、Nginx、TLS 及实际容器 UID 的只读 ACL。按所装 RC3 包的 `docs/zh-CN/deployment.md` 依次启动数据库、迁移、授权、交互创建首位身份管理员，再启动服务。`registration/registration-plan.json` 是待登记计划，绝非管理员回执。必须由身份服务负责人核实真实登记、机器配置、会话覆盖期、独立可信的当前安全代次和撤销流读回后再交接。仅通过安全渠道传递 `laslog-sso.json` 给 B，不复制签名密钥或数据库秘密。

安装命令会打印本机逐步命令，`"$SSO/compose"` 使用本机 Docker 套接字。登记后将实际读回材料放在 `"$SSO/registration"` 下：`discovery.json`、`browser-view.json`、`browser-secret`、`access-view.json`、`access-secret`、`c2-enrollment.json`、`c2-head.json`、`c2-machine-readback.properties`。文件均为 `0600`。用 `"$SSO/handoff" --epoch "$VERIFIED_EPOCH"` 导出站点专用配置。不要用生成的计划或候选属性冒充实际读回。`doctor sso` 只查本地材料，不验证线上登记。

### 给其他 OIDC 应用接入

不必把应用加入 LASDeploy 组合。Linux 选“应用登记与接入文件”或用下列命令。工具只生成**待审批请求**和核对交接文件，不登录 SSO，也不替管理员创建客户端。仅支持机密 Web 客户端的授权码流程，登录、登出回调各一条精确 HTTPS URI。

```bash
ld access plan --issuer "$ISSUER" --client-id "$CLIENT_ID" --display-name "$CLIENT_NAME" \
  --redirect-uri "$LOGIN_URI" --post-logout-redirect-uri "$LOGOUT_URI" \
  --scope openid --scope profile --output "$REQUEST"
# 管理员独立审批登记并取回实际记录后：
ld access export --request "$REQUEST" --discovery "$DISCOVERY" \
  --client-readback "$READBACK" --secret-file "$SECRET" --output "$PRIVATE_CONFIG"
```

读回 JSON 使用请求中的 `issuer`、`client_id`、`client_name`、`redirect_uris`、`post_logout_redirect_uris`、`scope`、`grant_types`、`response_types`、`token_endpoint_auth_method` 字段及实际 `status`，不含 `kind`，不附带秘密。必须为 ACTIVE。独立核验 discovery 来源；秘密单独使用 0600 单行文件。输出放在 0700 私有目录，不能覆盖。离线比对不证明凭据可用。**LASLOG 专用交接**用前述读回文件及 `ld access laslog --root "$SSO" --epoch "$VERIFIED_EPOCH"`，不能用通用配置代替。


## B · 网站

新站在网站主机运行 `python3 LASDeploy/lasdeploy --assets ./website-files configure laslog --root "$LOG"`。按发行包描述填入下列资料；可加 `--advanced` 显示高级选项。指定 `--site` 时沿用站点的公开参数。也可用 `--answers 文件` 提供以字段标识为键的扁平 JSON 对象；开关与数字使用原生类型，关闭的子项省略，私密材料只填文件路径。加 `--check` 只预检并清理临时目录。正式生成后，从下方台账确认步骤开始，**不要再执行 install**。`install laslog` 是同一生成流程的站点批处理入口，新增参数可用 `--answers` 补充，不得覆盖已提供项。

先按 LASLOG 包的 `guide/recovery.md` 建空业务库、独立台账库及最小权限账号。按 `deploy/database/pg_service.conf.example` 配置回环端点；每个运行账号单独用一个只含精确匹配行的 `passfile`。台账 UUID 独立保全。`STORE` 是已建空私有目录，`WEB_ROOT` 是 Nginx 可访问的父目录下尚不存在的静态根。应用使用专用非 root 用户。仅全新空台账提供 `--ledger-owner` 和临时管理员配置，**已有台账去掉该参数并跳过 install-ledger**。

```bash
ld install laslog --root "$LOG" --handoff "$HANDOFF" --service-file "$SERVICE_FILE" \
  --psql "$(realpath "$(command -v psql)")" --ledger-id "$LEDGER_ID" \
  --storage "$STORE" --web-root "$WEB_ROOT" --tls-cert "$TLS_CERT" --tls-key "$TLS_KEY" \
  --ledger-owner laslog_ledger_owner
# 仅新装且确认目标隔离、两库为空：
"$LOG/install-ledger" --confirm clean-install
"$LOG/prepare-site"
"$LOG/load-image"
"$LOG/publish-static"
"$LOG/start"
ld doctor laslog --root "$LOG"
```

首次启动前异机加密保全密钥、卷及台账标识。审阅 `nginx.conf`，在 `nginx -t` 成功后加载。只公开静态根；公网 `/actuator/` 应为 404。限制入口验证登录、退出、资格与撤销同步，再按 `release/guide/runbook.md` 用授权主机终端与浏览器共同确认首位网站管理员。健康检查通过不代表可以发放权限。

## C · 可选游戏代理

站点先启用 `minecraft.enabled`，需要统计再开 `activity`。空 `waiting_server` 使用清单固定版本的 LimboAPI，配置 `pre-limbo-profile-request-plugins: ['lasvcplugin']`。否则填写精确、区分大小写的受限等候服名，不将其加入自动选服、强制主机或业务绑定。不要在两个模式间自动回退。

```bash
ld configure plugin --root "$PROXY"
# 在网站登记空网关，只向运行进程注入 LASLOG_GATEWAY_CREDENTIAL；不要写入 site.toml。
ld doctor plugin --root "$PROXY" --velocity "$VELOCITY_JAR" --limbo "$LIMBO_JAR"
```

`$PROXY/plugins/` 可交给全新 Velocity 实例。已存在的代理需停机并保留专属 journal、配置与凭据，不能把新目录覆盖到已有实例。外部等候模式未安装 LimboAPI 时省略 `--limbo`。预检不启动代理、不验证真实授权。启动后到 LASLOG 逐个绑定发现的端点，核对准入和实际到服。

## D · 可选监控

```bash
ld install monitoring --root "$MON" --sso-metrics-password-file "$SCRAPE_PASSWORD" \
  --alert-webhook-url-file "$WEBHOOK_URL_FILE" --alert-webhook-token-file "$WEBHOOK_TOKEN_FILE" \
  --grafana-admin-password-file "$GRAFANA_PASSWORD"
"$MON/check-config"
# 经授权后，用不同终端或服务管理器分别运行：
# "$MON/start" blackbox
# "$MON/start" alertmanager
# "$MON/start" prometheus
# "$MON/start" grafana
# 至少采集一轮后：
ld doctor monitoring --root "$MON"
```

只监控两个 Web 服务及相应基础设施。SSO 的 `sso:9091` 仅在私有监控网络内，将它安全转发到采集端回环地址，不能直接发布到公网。LASLOG 采集回环健康检查，不假设有 Prometheus 端点。分机时使用专用私有隧道，并显式设置对应的 `--sso-metrics-address`、`--laslog-health-address` 和可重复的 `--node-exporter-address`。上线需实测告警与恢复通知。

使用主机安装的 Prometheus / promtool、支持 `url_file` 的 Alertmanager / amtool、Blackbox Exporter、Grafana 和启用 `timex`、`filesystem` 的 node_exporter。采集端需要原密码而非 bcrypt 摘要。监控管理端口只在回环监听，推荐独立监控机；同机断电需要额外的异机拨测。`doctor monitoring` 还会检查实时采集，服务未启动时只运行 `check-config`。

已有监控系统可直接用 `ld export-monitoring --output "$NEW_MONITOR_CONFIG"`，或选“为已有监控系统导出配置”。不读密码，不生成运行环境；把告警规则、探测配置和 Grafana 面板合并到现有系统。按输出提示单独绑定四个私密文件，设置 `LAS_MONITORING_ROOT` 并检查目录和回环转发。无需监控游戏代理。


## 升级及数据保护

在原主机选“准备版本更新或复用已有代理”。也可使用 `update`，**默认预检后删除临时目录**。指定 `--download` 时向新的 `--assets` 目录下载，已核验的制品会保留。重复预检或确认时复用该目录，**不要再加 `--download`**。

```bash
python3 LASDeploy/lasdeploy --assets "$NEW_FILES" update laslog --root "$LOG" --output "$UPGRADE" --download
python3 LASDeploy/lasdeploy --assets "$NEW_FILES" update laslog --root "$LOG" --output "$UPGRADE" --confirm prepare
```

选择 RC 时加 `--include-rc`。不降级，不接受同版本制品变化。只有确认后才保留 `candidate/`、原配置的私有 `backup/` 和记录版本及摘要的 `prepared.json`。候选使用绝对路径，不要搬动。操作不会停服、加载镜像、改数据库或将候选标为已安装。备份可能含密钥，应加密保全。切换前重新核实现场未变化，单独备份数据与外部秘密。数据库发生不兼容变化后不能仅回退二进制。

- **网站**：适用于有本机记录、已初始化且作品卷已登记的站点。保留显式选项，其余采用新版默认值。新增必填项由向导询问，脚本用 `--answers` 补充；可指定新的 `web_root`。更名、删除或类型变更由新版组件转换；无法验证时停止。核对配对备份，停写切换，使用候选的 `load-image`、`publish-static`、`start` 和 `health`；不要重新初始化。用 `doctor laslog --root "$UPGRADE/candidate"` 核验后检查公网入口、登录和撤销，再确认切换。
- **已有 Velocity**：`ld update plugin --root "$PROXY" --output "$UPGRADE" --same-version`。支持原版受信 JAR 和 format=1 配置；Java 25 离线预检用临时环境，不查真实授权。可显式选 `--domain`、`--waiting-server` 或 `--limbo`。确认后停代理、保全原 JAR 和 journal，只换新 JAR 和配置。不要复制目录覆盖、重置 journal 或从候选启动。用原凭据环境和原日志位置再次 preflight；切换域名前先核对网关归属。
- **身份服务**：`ld update sso --root "$SSO" --output "$UPGRADE" --database-backup "$DUMP" --backup-sha256 "$TRUSTED_SHA256"`。保留原 ZIP 和原安装目录。核验迁移前缀、签名身份和备份摘要，候选继续引用原配置、私钥和秘密；不重新登记或 bootstrap。预检不代替在隔离库做恢复演练。
- **监控**：`ld update monitoring --root "$MON" --output "$UPGRADE"` 仅生成可比较的配置。手工合并自定义规则，保留原秘密，校验并重载后实测告警和恢复。

### 确认切换

网站和插件实际切换并验收后，用原账号选“确认已切换的网站或代理插件”，指定包含 `prepared.json` 的升级输出目录。脚本示例（二选一）：

```bash
ld confirm-update laslog --output "$UPGRADE" --confirm switched
ld confirm-update plugin --output "$UPGRADE" --confirm switched
ld list
```

不指定 `--confirm switched` 不更新记录。网站须运行对应镜像并挂载候选的配置和原作品卷，确认后 `candidate/` 就是新安装目录，不能移动。插件核对原位置的 JAR、配置和 journal 路径并执行离线预检，不证明 Velocity 已加载它。下次检查更新或准备升级时，网站使用新目录，插件仍用原代理目录。身份服务预检和监控导出不代表实例已切换，不使用此命令。

以上角色都可加 `--confirm prepare` 保留文件；同版本需显式加 `--same-version`。旧包没有安装记录或配置描述时按原版指南处理，以下 `upgrade --check` 只核对历史制品：

```bash
ld upgrade laslog --check --previous "$ORIGINAL_RC1_ZIP"
ld upgrade plugin --check --previous "$ORIGINAL_STOCK_JAR"
ld backup laslog --plan
ld backup laslog --verify "$DUMP" --sha256 "$TRUSTED_SHA256"
ld restore laslog --plan
```

备份和恢复的角色也可选 `sso`。升级检查只接受清单中 `previous` 指定的已审原始制品，不自动切换。现有身份站点按包内步骤及 `sso_rc3_prepare.py upgrade-preflight` 处理，不重建签名身份。备份计划和归档检查不安装定时任务、不自动清理、不还原数据库；还原必须在独立空目标演练。恢复期间保持隔离，核实删除台账、最新安全代次、撤销进度和权限后才能重新开放。不能靠回退单个 JAR、重置游标或重签凭据恢复服务。

</details>

<details>
<summary>维护者：发布工具或更新组件</summary>

### 只更新 LASDeploy 工具

PR 的必需检查 `verify` 按改动验收：工具改动跑 Windows 和 Linux，组合清单改动跑联合验收，同时修改则两者都必须通过。PR 不创建 Release。工具合入 `main` 后，打开 [Build and release LASDeploy tools](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/portable.yml) → **Run workflow**，选择 `main`。

- `version` 留空：只验收，在本次运行的 `verified-tools-…` 中下载两个便携包和 `SHA256SUMS`。
- 输入新版本号（如 `0.1.0-rc.1`，不带 `v`）：验收成功后发布 `lasdeploy-v0.1.0-rc.1` 预发行。稳定版（如 `0.1.0`）还需要独立审核。
- 仅发布本次验收的原文件，不变更软件推荐组合。已存在的标签、Release、草稿或运行中已推进的 `main` 都会阻止发布；先核查原因，不覆盖历史制品。

### 更新业务软件

1. **检查发行。** 组件独立发布，不必修改其他仓库。每天 04:17 UTC 自动检查；手动时打开 [Check component Releases](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/discover.yml) → **Run workflow**，分支选 `main`，选择 `all`、`sso`、`laslog` 或 `plugin`。只有从稳定版试用 RC 才需要勾选 `include_rc`。不降级、不重发同名附件；没有更新不会发布。
2. **创建或查看 PR。** 从运行摘要里的链接核对版本、来源提交、摘要和迁移要求，点击 `Review and open a pull request`。已有提案直接打开原 PR。SDK 以 LASLOG 内嵌版本为准；插件声明的 LASLOG 版本是联调基线。
3. **合并前验收。** 修改组合清单的 PR 运行 [Verify LAS combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/accept.yml)，核验真实制品、空库安装、交接、监控导出、升级保护、HTTPS 网站和 Velocity 端点发现。新组合要求 LASLOG 提供新版配置入口。仅维护者发起的 `automation/releases-…` 候选 PR 在授权后运行隔离 SSO，验证 Chromium 登录、双会话、设备撤销、同步回执和退出。手动完整验收选对应的未合并候选分支；选 `main` 不做真实身份联调。不使用现网凭据，不验证真实玩家转服和生产恢复。
4. **合并后发布。** 14 天内合并该候选。[Publish verified combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/publish.yml) 只发布与合并内容相同的已验收包，不重复安装。发布失败可在对应 `main` 提交重跑；过期或内容变化须重新验收。同名草稿需人工核查，工作流不会覆盖。含 RC 只发布预发行包；发布不等于部署。

仓库设置：保护 `main` 与发布标签。仅在身份负责人授权后设置本仓库变量 `ALLOW_ISOLATED_SSO=true`；撤回授权时关闭。正式版配置 `production-release` 必需审核人、禁止自审和管理员绕过。不需要允许机器人创建 PR 或提供跨仓写入令牌。

</details>
