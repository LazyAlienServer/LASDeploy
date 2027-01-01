# 命令行与运维参考

首次使用向导请看[安装与部署](installation.md)。这里只列脚本用法和需要人工确认的操作。

下文使用分组菜单名。**LASDeploy 工具 0.1.0-rc.1** 在主菜单直接选择更新操作，不用先进入「检查与更新」；「应用接入」对应「应用登记与接入文件」，「更多工具 · 导出监控配置」对应「为已有监控系统导出配置」。命令行用法相同。

只更换 LASDeploy 工具时，先校验同一工具发行的便携包与 `SHA256SUMS`，解压到 Git 外的另一个目录。用原账号，已设置 `LASDEPLOY_HOME` 的继续使用原路径；保留本机登记、站点配置和组件安装目录。不从新工具目录启动已有服务，也不用重新登记。下面的组件升级流程是独立操作。

[身份服务](#身份服务) · [网站](#网站) · [游戏代理](#游戏代理) · [监控](#监控) · [升级与备份](#升级及数据保护) · [常见问题](#常见问题)

## 按组件获取或检查更新

以下示例使用源码版（Python 3.11+，无需 pip），工作目录是 Git 外的私有目录，`LASDeploy/` 是其下的工具目录。使用便携工具时把 `python3 LASDeploy/lasdeploy` 换成 `./LASDeploy/lasdeploy` 或 `.\LASDeploy\lasdeploy.exe`。将 `--site`、`--assets` 放在子命令之前；角色的选项放在角色之后。安装或升级前用 `--help` 核对所装版本的参数。联网取件前，先在当前终端将 `COMBINATION_TAG` 设为已核对的完整 `las-set-…` 标签。

```bash
python3 LASDeploy/lasdeploy --assets ./proxy-files download plugin --tag "${COMBINATION_TAG:?请填写完整组合标签}"
python3 LASDeploy/lasdeploy --assets ./website-files download laslog --tag "${COMBINATION_TAG:?请填写完整组合标签}"
python3 LASDeploy/lasdeploy --assets ./offline-files import laslog "${OFFLINE_ZIP:?请指定同标签离线 ZIP}" --sha256 "${TRUSTED_SHA256:?请填独立核对的摘要}"
```

只执行本机角色所需的一条取件命令：各用新目录，角色可为 `sso`、`laslog`、`plugin` 或 `monitoring`。联网下载一律用[已核对的完整标签](installation.md#开始前)；不要为重试删掉 `--tag`，空标签会阻止命令执行。离线导入指定该标签下已核对的整包和独立可信摘要。下载或导入成功不代表已配置；后续用同一账号和该次取件的 `--assets` 目录。

```bash
python3 LASDeploy/lasdeploy list                 # 本机登记，不联网
python3 LASDeploy/lasdeploy                      # 交互终端打开向导，非交互时仅检查更新
python3 LASDeploy/lasdeploy check-update         # 仅检查更新
python3 LASDeploy/lasdeploy check-update plugin  # 仅查插件
```

已用 RC 的组件也检查预发布，稳定版需显式加 `--include-rc`。检查不下载组件、不切换、不重启；网络、验收信息或登记不完整时不能认定已是最新版。`installation.json` 记录该角色的版本、摘要和配置时间；私有索引默认放在 `~/.lasdeploy`（可用 `LASDEPLOY_HOME` 指定仓库外的私有绝对路径）。不扫描磁盘，不把口令或密钥写入索引。保留该目录及原发行材料。

`list` 和菜单「查看本机组件」只展示本机登记，不探测服务。部分记录损坏时仍列出能核对的登记，并报告无法核对的项；不要把输出当成完整现状。仅取件、`--check`、预检、取消或保留候选都不等于安装登记；命令成功也不表示已切换或放行。发生独立恢复后，索引仍可能指向旧记录而不是正在运行的恢复目标。先核对恢复记录、实际配置目录和正在运行的实例；不要手改索引、重新初始化或把降级重登记当成恢复。

## 先在准备机核对一次

完整离线包：将[选定组合](installation.md#开始前)同一 Release 的四件附件放入空目录，用 `sha256sum -c --strict SHA256SUMS` 核验，并从独立可信渠道核对 ZIP 摘要后再解压；用 `cmp recommended.toml LASDeploy/versions/candidate.toml` 核对内外锁，验收报告也应与包内原件一致。源码的[清单](../versions/candidate.toml)是候选输入，不是发布锁；`local-candidate` 只供本地验证。以下示例使用已核验离线包的 `artifacts/`；只取本机角色时用对应取件目录及 `validate --role 角色`。

后文的 `ld` 是下面定义的 Bash 函数，不是系统的链接器。请在各自的工作目录定义它，按本机实际路径设置变量；便携 Linux 把函数中的 `python3 -B "$PWD/LASDeploy/lasdeploy"` 换成 `"$PWD/LASDeploy/lasdeploy"`。没有现成 `site.toml` 才运行 `init`，它不会覆盖已有文件。

```bash
set -euo pipefail
umask 077
ld() { python3 -B "$PWD/LASDeploy/lasdeploy" --site "$PWD/site.toml" --assets "$PWD/artifacts" "$@"; }
ld init --sso-domain "$IDENTITY_DOMAIN" --laslog-domain "$COMMUNITY_DOMAIN"
# 按需编辑 site.toml，开启 minecraft 或 monitoring。域名不含 https://、端口或路径。
ld validate
ld plan
```

也可以 `ld init`，再按[模板](../config/site.example.toml)替换新建 `site.toml` 中的占位域名。`ld validate --site-only` 只检查配置，不验制品。对完整离线包，`ld validate` 会检查清单中的所有制品，包括 SDK 和独立网页；分机只拿本角色制品时，改用 `ld validate --role 角色`，不要先运行上例的完整校验。分机优先在各目标机用同一组合标签下载或导入，避免让某机的私有索引代替本机登记。手工分发时须保留该组合离线包的工具（含同一版本清单）与相同的公开站点文件，并按下表只分发本机角色制品（键名对应清单 `[assets.*].file`）。**不要复制所有角色的秘密。** 锁文件和工具必须来自可信渠道，不能仅凭同目录的校验文件建立信任。

| 角色 | 制品键 |
| --- | --- |
| sso | sso、prepare、registration |
| laslog | laslog、image |
| plugin | plugin、plugin_info、properties |
| monitoring | sso、laslog |

安装账户使用 Linux 私有目录（`0700`）、文件（`0600`），不使用 Git 目录、符号链接或共享可写路径。以下变量都是本机绝对路径或公开标识；密码只用秘密文件或专门的进程环境。每个 `--root` 必须尚不存在。用 `ld install 角色 --help` 查看参数。

## 身份服务

镜像 ID 由授权人员从固定发行包构建、扫描并独立确认，不是可变标签或 ZIP 的散列。`MONITOR_HASH` 为发行包要求的 `{bcrypt}` 监控口令摘要文件，不是采集端密码；即使暂不开监控也不得复用账号密码。浏览器、资格查询、撤销同步需分别批准。

```bash
ld install sso --root "$SSO" --project las-sso --kid "$SIGNING_KID" \
  --image "$SSO_IMAGE_ID" --db-image "$PG_IMAGE_ID" \
  --memory 1g --cpus 2 --db-memory 1g --db-cpus 1 \
  --monitoring-hash-file "$MONITOR_HASH" --browser-client-id "$BROWSER_ID" \
  --access-client-id "$ACCESS_ID" --machine-id "$SYNC_ID" --audience "$AUDIENCE"
ld doctor sso --root "$SSO"
```

按目标容量调整资源限制。检查 `deployment/` 下的密钥、Nginx、TLS 及实际容器 UID 的只读权限。部署与初始化按所装 LAS SSO [同版手册](installation.md#开始前)执行。

### 导出网站接入文件

`registration/registration-plan.json` 只是计划。身份服务负责人须核实实际登记、机器配置、会话覆盖期、当前安全代次和撤销流读回。仅通过安全渠道向网站管理员传递 `laslog-sso.json`，不复制签名密钥或数据库秘密。

安装命令会打印本机逐步命令，`"$SSO/compose"` 使用本机 Docker 套接字。登记后将实际读回材料放在 `"$SSO/registration"` 下：`discovery.json`、`browser-view.json`、`browser-secret`、`access-view.json`、`access-secret`、`c2-enrollment.json`、`c2-head.json`、`c2-machine-readback.properties`。文件均为 `0600`。用 `"$SSO/handoff" --epoch "$VERIFIED_EPOCH"` 导出站点专用配置。不要用生成的计划或候选属性冒充实际读回。`doctor sso` 只查本地材料，不验证线上登记。

### 给其他 OIDC 应用接入

不必把应用加入 LASDeploy 组合。Linux 选「应用接入」或用下列命令。工具只生成**待审批请求**和核对交接文件，不登录 SSO，也不替管理员创建客户端。仅支持机密 Web 客户端的授权码流程，登录、登出回调各一条精确 HTTPS URI。

```bash
ld access plan --issuer "$ISSUER" --client-id "$CLIENT_ID" --display-name "$CLIENT_NAME" \
  --redirect-uri "$LOGIN_URI" --post-logout-redirect-uri "$LOGOUT_URI" \
  --scope openid --scope profile --output "$REQUEST"
# 管理员独立审批登记并取回实际记录后：
ld access export --request "$REQUEST" --discovery "$DISCOVERY" \
  --client-readback "$READBACK" --secret-file "$SECRET" --output "$PRIVATE_CONFIG"
```

读回 JSON 使用请求中的 `issuer`、`client_id`、`client_name`、`redirect_uris`、`post_logout_redirect_uris`、`scope`、`grant_types`、`response_types`、`token_endpoint_auth_method` 字段及实际 `status`，不含 `kind`，不附带秘密。必须为 ACTIVE。独立核验 discovery 来源；秘密单独使用 0600 单行文件。输出放在 0700 私有目录，不能覆盖。离线比对不证明凭据可用。**LASLOG 专用交接**用前述读回文件，不能用通用配置代替：

```bash
ld access laslog --root "$SSO" --epoch "$VERIFIED_EPOCH"
```


## 网站

新站在网站主机用发行包自带的配置描述生成本机文件。下列新装命令不用于已有站点；已有站点见[升级及数据保护](#升级及数据保护)：

```bash
python3 LASDeploy/lasdeploy --assets ./website-files configure laslog --root "$LOG"
```

可加 `--advanced` 显示高级选项；指定 `--site` 时沿用站点公开参数。也可用 `--answers 文件` 提供以字段标识为键的扁平 JSON 对象；开关与数字使用原生类型，关闭的子项省略，私密材料只填文件路径。加 `--check` 只预检并清理临时目录。正式生成后不要再执行 `install`：`install laslog` 是同一生成流程的站点批处理入口，新增参数可用 `--answers` 补充，不得覆盖已提供项。

按所选 LASLOG [同版手册](installation.md#开始前)准备数据库配置和台账标识。`STORE` 是已建空私有目录，`WEB_ROOT` 是 Nginx 可访问的父目录下尚不存在的静态根。以下是全新空台账的示例；`LEDGER_OWNER` 是按手册准备的 `NOLOGIN` 角色，已有台账不传 `--ledger-owner`，不重建台账。

```bash
PSQL=$(realpath "$(command -v psql)")
ld install laslog --root "$LOG" --handoff "$HANDOFF" --service-file "$SERVICE_FILE" \
  --psql "$PSQL" --ledger-id "$LEDGER_ID" \
  --storage "$STORE" --web-root "$WEB_ROOT" --tls-cert "$TLS_CERT" --tls-key "$TLS_KEY" \
  --ledger-owner "$LEDGER_OWNER"
```

工具只生成配置。按安装目录 `release/README.md` 及其运行手册完成台账、镜像、静态文件和启动操作，再用下节方式检查；不要把 `configure` 或 `install` 成功当作已启动或已开放。

### 检查安装与运行状态

菜单「管理已有组件 → 检查组件状态」调用和 `doctor` 相同的本机检查，不修改安装或索引。选择实际安装根（候选用 `candidate/`），不是外层升级目录。

**菜单建的 LASLOG** 不绑定站点 TOML。启动菜单或运行 `doctor` 都不要传 `--site`，也不要用自动加这个参数的 `ld`。工具不读取当前目录的 `site.toml`，显式传入也会拒绝。**批量建的 LASLOG** 应使用原站点 TOML：菜单未传 `--site` 会请你选择原文件；命令行应在子命令前传原文件的绝对路径，仍兼容在原工作目录读取 `site.toml`。不匹配就核对原账号、目录和输入，不重新初始化。

下例的 `TOOL` 是便携启动器绝对路径，`LOG` 是要核查的安装根或候选根；用源码时在启动器前加 `python3 -B`。

```bash
# 菜单建站
"$TOOL" doctor laslog --root "$LOG"
# 批量建站
"$TOOL" --site "$ORIGINAL_SITE_TOML" doctor laslog --root "$LOG"
```

网站检查涉及本机镜像、挂载、静态文件及健康，不验证公网 HTTPS、登录和撤销。插件调用真实 Java 离线预检；另提供 Velocity（及适用的 LimboAPI）才核对二进制摘要，仍不验证代理在运行或真实网关绑定。

日常启用用原安装根的 `./start`，状态可核对 `./health` 和组件检查。失败或中断时先确认失败发生在哪一步；如果已经尝试启动，即使报错，容器也可能已经创建或运行。保持入口隔离，按该安装的 `release/guide/runbook.md` 使用原账号、安装根、Compose 环境和项目名核对状态、日志，必要时只停止该网站项目。不要使用无范围的 `docker compose down` 或重跑初始化。

## 游戏代理

站点先启用 `minecraft.enabled`，需要统计再开 `activity`。空 `waiting_server` 使用清单固定版本的 LimboAPI，配置 `pre-limbo-profile-request-plugins: ['lasvcplugin']`。否则填写精确、区分大小写的受限等候服名，不将其加入自动选服、强制主机或业务绑定。不要在两个模式间自动回退。

```bash
ld configure plugin --root "$PROXY"
# 在网站登记空网关，只向运行进程注入 LASLOG_GATEWAY_CREDENTIAL；不要写入 site.toml。
ld doctor plugin --root "$PROXY" --velocity "$VELOCITY_JAR" --limbo "$LIMBO_JAR"
```

用站点文件检查已安装的插件时，站点名、网站域名和等候服必须与安装时一致。等候服名称区分大小写，留空表示使用 LimboAPI。只在网站开关活动统计，不需要重新配置插件。已确认切换的代理按确认时的配置摘要检查。

`$PROXY/plugins/` 可交给全新 Velocity 实例。已存在的代理需停机并保留专属 journal、配置与凭据，不能把新目录覆盖到已有实例。外部等候模式未安装 LimboAPI 时省略 `--limbo`。预检不启动代理、不验证真实授权。启动后到 LASLOG 逐个绑定发现的端点，核对准入和实际到服。

## 监控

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

已有监控系统可选「更多工具 · 导出监控配置」，也可运行：

```bash
ld export-monitoring --output "$NEW_MONITOR_CONFIG"
```

不读密码，不生成运行环境；把告警规则、探测配置和 Grafana 面板合并到现有系统。按输出提示单独绑定四个私密文件，设置 `LAS_MONITORING_ROOT` 并检查目录和回环转发。无需监控游戏代理。


## 升级及数据保护

在原主机选「检查与更新 → 准备版本更新或复用已有代理」，复用按[精确标签](#按组件获取或检查更新)取得的制品目录，不在准备时改选最新组合。也可使用 `update`，**默认预检后删除临时目录**。以下取件使用上文填写的同一标签，`$NEW_FILES` 和 `$UPGRADE` 均为不同的新目录。示例假定已明确允许所选 RC，稳定组合省略 `--include-rc`。

```bash
python3 LASDeploy/lasdeploy --assets "${NEW_FILES:?请指定新的制品目录}" update laslog --root "$LOG" --output "$UPGRADE" --include-rc --download --tag "${COMBINATION_TAG:?请填写完整组合标签}"
```

核对预检通过且目标版本与锁一致，决定保留候选后，再单独执行：

```bash
python3 LASDeploy/lasdeploy --assets "${NEW_FILES:?请复用预检时的同一制品目录}" update laslog --root "$LOG" --output "$UPGRADE" --include-rc --confirm prepare
```

若已用同一账号按目标标签下载或导入 LASLOG，首条命令可省略 `--download` 与 `--tag`，填入那次取件登记的原目录，不能拿任意散件目录代替。确认准备复用预检的目录，不重复下载。不降级，不接受同版本制品变化。只有确认后才保留 `candidate/`、原配置的私有 `backup/` 和记录版本及摘要的 `prepared.json`，不要搬动。准备不会停服、加载镜像、改数据库或标记已安装；配置备份可能含密钥，应加密保全。

- **网站**：使用有本机记录、已初始化且作品卷已登记的原站。保留显式选项，其余采用新版默认值；新增必填项可用 `--answers`，可指定新 `web_root`。无法核验配置时停止。
  - 按 `candidate/release/README.md` 或目标 LASLOG [同版手册](installation.md#开始前)核实实际迁移历史、支持起点和所需步骤。同版本只准备配置；跨版本不等于必做迁移，也不能用 `start` 代替手册要求的离线步骤。不预配空库、不重新初始化或 `repair`。
  - 切换前隔离入口、停写并阻断重连，核验[配对备份和最新台账](#备份与恢复)。按目标手册切换同批前后端并在限制入口下核对健康、数据和访问控制；再按[原站点的输入方式](#检查安装与运行状态)检查 `$UPGRADE/candidate`，最后确认切换。
- **已有 Velocity**：支持原版受信 JAR 和 format=1 配置；用所选组合 `[runtime].velocity_java` 指定的 Java 做离线预检，不查真实授权。可显式选 `--domain`、`--waiting-server` 或 `--limbo`。确认后停代理、保全原 JAR 和 journal，只换新 JAR 和配置。不要复制目录覆盖、重置 journal 或从候选启动。用原凭据环境和原日志位置再次 preflight；切换域名前先核对网关归属。
- **身份服务**：保留原 ZIP 和原安装目录。核验迁移前缀、签名身份和备份摘要，候选继续引用原配置、私钥和秘密；不重新登记或 bootstrap。预检不代替在隔离库做恢复演练。
- **监控**：仅生成可比较的配置。手工合并自定义规则，保留原秘密，校验并重载后实测告警和恢复。

分别在对应主机预检，不是顺序执行的步骤：

```bash
ld update plugin --root "$PROXY" --output "$UPGRADE" --same-version
ld update sso --root "$SSO" --output "$UPGRADE" --database-backup "$DUMP" --backup-sha256 "$TRUSTED_SHA256"
ld update monitoring --root "$MON" --output "$UPGRADE"
```

### 确认切换

网站和插件实际切换并验收后，用原账号选「检查与更新 → 确认已切换的网站或代理插件」，指定包含 `prepared.json` 的升级输出目录。脚本示例（二选一）：

```bash
ld confirm-update laslog --output "$UPGRADE" --confirm switched
ld confirm-update plugin --output "$UPGRADE" --confirm switched
ld list
```

不指定 `--confirm switched` 不更新记录。网站须运行对应镜像并挂载候选的配置和原作品卷，确认后 `candidate/` 就是新安装目录，不能移动。插件核对原位置的 JAR、配置和 journal 路径并执行离线预检，不证明 Velocity 已加载它。下次检查更新或准备升级时，网站使用新目录，插件仍用原代理目录。身份服务预检和监控导出不代表实例已切换，不使用此命令。

以上角色都可加 `--confirm prepare` 保留文件；同版本需显式加 `--same-version`。旧包没有安装记录或配置描述时按[原版指南](installation.md)处理。以下 `upgrade --check` 仅核对目标组合 `previous` 指定的原始旧制品；若不匹配或目标锁未列出它，立即停止，不要修改锁绕过检查：

```bash
ld upgrade laslog --check --previous "$ORIGINAL_LASLOG_ZIP"
ld upgrade plugin --check --previous "$ORIGINAL_STOCK_JAR"
ld backup laslog --plan
ld restore laslog --plan
```

`previous` 和检查通过都不授权从该版本升级，也不执行切换。升级路径由目标组件同版手册决定；现有身份站点不因升级重建签名身份。

### 备份与恢复

在有相应 PostgreSQL 客户端的 Linux 运维主机执行。`backup --plan` 和 `restore --plan` 仍需站点文件，前者还要启用备份。`backup --verify` 和 `restore --verify` 只核对当前账号独占的 `0600` PostgreSQL custom-format 归档、独立保全的 SHA-256，以及 `pg_restore --list` 能否读取目录；不传 `--site` 时不读取站点文件，即使当前目录存在该文件。显式给出 `--site` 时仍会验证该文件。以下两条任选其一，也可用于 `sso`：

```bash
"$TOOL" backup laslog --verify "$DUMP" --sha256 "$TRUSTED_SHA256"
"$TOOL" restore laslog --verify "$DUMP" --sha256 "$TRUSTED_SHA256"
```

`--plan` 和 `--verify` 不安排任务、不删旧文件、不还原数据库。升级目录中的 `backup/` 只收原配置，不是数据库备份。

- **网站**：停写后配对备份业务库与整个作品卷，独立保全最新删除台账及外置密钥，不把台账随业务库回档。仅在确认状态未变且旧版兼容时才成套切回；否则按对应 LASLOG 包的恢复手册，在新隔离目标成对恢复并用最新独立台账重放，核对通过后再开放。
- **身份服务**：保全数据库、签名身份及外部秘密；按相应 LAS SSO 发行包的恢复手册恢复和验证，不以升级预检代替恢复演练。

从隔离恢复到重新开放前，核实台账、最新安全代次、撤销进度、权限和存储完整性。验证失败时继续隔离；不能靠回退单个 JAR、重置游标或重签凭据恢复服务。

## 常见问题

| 情况 | 处理 |
| --- | --- |
| 找不到稳定版或网络不通 | 不自动改用 RC；只有获准时才指定预发行标签，或导入已核对的同标签离线包。检查失败不代表已是最新。 |
| 摘要不匹配或输入文件混用 | 停止，核对标签、来源和文件名，重新下载到新目录，不改校验值。 |
| 已有站点没有记录或升级被拒绝 | 使用原安装账号和私有索引，核对原配置、密钥、卷和台账。不要重新初始化或 `repair`。 |
| 准备完成但服务未变化 | 准备更新只生成候选。按组件指南核对备份、维护窗口、启动和健康检查，再切换入口。 |
| 切换后仍显示旧版本 | [确认切换](#确认切换)并登记实际使用的目录。失败时先核对容器挂载或代理文件，别删除旧记录。 |
