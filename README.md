# LASDeploy · 分机安装 LAS

用一份**无秘密**的 `site.toml` 和按版本锁定的制品，在各主机本地生成可独立运行的安装目录。SSO 与 LASLOG 各一个实例，各有独立域名和数据库；可同机或分机。游戏代理只向 LASLOG 的 HTTPS 入口发请求。LASDeploy 不代理流量、不保管统一密码、不远程登录，也不是常驻进程。

**从 LASDeploy 的同一个 GitHub Release 下载 `recommended.toml`、离线 ZIP、`acceptance.json` 和 `SHA256SUMS`。** 在空目录用 `sha256sum -c --strict SHA256SUMS` 核验，解压后用 `cmp recommended.toml LASDeploy/versions/candidate.toml` 核对。没有这样的 Release 就没有已推荐组合；不要自行拼接三个仓库的最新版。[源码中的清单](versions/candidate.toml)是候选输入，`local-candidate` 只供本地验证。含 RC 的组合只发预发布。

**以下命令只在目标主机按授权执行。** `install` 创建新目录，不替你启动服务、登记账号、覆盖旧配置或对外开放。升级不要走新装流程。离线 ZIP 包含 LAS 软件与安装工具，不含操作系统依赖、外部镜像、Velocity、LimboAPI 或生产密钥。

## 先在准备机核对一次

Python 3.11+，无需 pip。把本目录与已核准的 `artifacts/` 并排放置，工作目录选在仓库外。命令示例使用 Bash：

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

## B · 网站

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

## 升级及数据保护

```bash
ld upgrade laslog --check --previous "$ORIGINAL_RC1_ZIP"
ld upgrade plugin --check --previous "$ORIGINAL_STOCK_JAR"
ld backup laslog --plan
ld backup laslog --verify "$DUMP" --sha256 "$TRUSTED_SHA256"
ld restore laslog --plan
```

备份和恢复的角色也可选 `sso`。升级检查只接受清单中 `previous` 指定的已审原始制品，不自动切换。现有身份站点按包内步骤及 `sso_rc3_prepare.py upgrade-preflight` 处理，不重建签名身份。备份计划和归档检查不安装定时任务、不自动清理、不还原数据库；还原必须在独立空目标演练。恢复期间保持隔离，核实删除台账、最新安全代次、撤销进度和权限后才能重新开放。不能靠回退单个 JAR、重置游标或重签凭据恢复服务。

## 维护者：如何更新一个组件

1. **检查发行。** 组件独立发布，不必修改其他仓库。每天 04:17 UTC 自动检查；手动时打开 [Check component Releases](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/discover.yml) → **Run workflow**，分支选 `main`，选择 `all`、`sso`、`laslog` 或 `plugin`。只有从稳定版试用 RC 才需要勾选 `include_rc`。不降级、不重发同名附件；没有更新不会发布。
2. **创建或查看 PR。** 从运行摘要里的链接核对版本、来源提交、摘要和迁移要求，点击 `Review and open a pull request`。已有提案直接打开原 PR。SDK 以 LASLOG 内嵌版本为准；插件声明的 LASLOG 版本是联调基线。
3. **合并前验收。** [Verify LAS combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/accept.yml) 验证真实制品、空库安装、HTTPS 网站和 Velocity 端点发现。仅本仓库维护者发起的 `automation/releases-…` 候选 PR 在授权后运行隔离 SSO，用合成登记和临时账号验证 Chromium 登录、双会话、设备撤销、同步回执和退出。重试用 **Re-run all jobs**；手动完整验收需选对应的未合并候选分支，选 `main` 仅做安装检查。不使用现网凭据，不验证真实玩家转服和生产恢复。
4. **合并后发布。** 14 天内合并该候选。[Publish verified combination](https://github.com/LazyAlienServer/LASDeploy/actions/workflows/publish.yml) 只发布与合并内容相同的已验收包，不重复安装。发布失败可在对应 `main` 提交重跑；过期或内容变化须重新验收。同名草稿需人工核查，工作流不会覆盖。含 RC 只发布预发行包；发布不等于部署。

仓库设置：保护 `main` 与发布标签。仅在身份负责人授权后设置本仓库变量 `ALLOW_ISOLATED_SSO=true`；撤回授权时关闭。正式版配置 `production-release` 必需审核人、禁止自审和管理员绕过。不需要允许机器人创建 PR 或提供跨仓写入令牌。
