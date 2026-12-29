# 安装与部署

首次建站按 **LAS SSO → LASLOG** 的顺序安装。已有身份服务？请管理员提供 `laslog-sso.json`，直接从[网站](#网站)开始。只建网站不用安装游戏插件。

**已有实例请走[更新流程](operations.md#升级及数据保护)，不要重新初始化。** 历史 LASLOG `0.1.0-rc.1` 和 `0.1.0-rc.2` 没有新版配置入口：`0.1.0-rc.1` 用[原安装指南](https://github.com/LazyAlienServer/LASLOG/blob/v0.1.0-rc.1/docs/releases/0.1.0-rc.1.md)，`0.1.0-rc.2` 用[原离线包及包内指南](https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-533a4af407b4722b-652a6684d716)。导入旧包成功不代表新版向导能配置它；拒绝时保留原安装和发行材料，不补写配置描述或安装记录。

## 开始前

本指南以已发布的[推荐组合 `las-set-bcf61adf9c94a81f-a3ba06aa420a`](https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-bcf61adf9c94a81f-a3ba06aa420a)为例：LAS SSO `0.1.0-rc.3`、LASLOG `0.2.0-rc.1`、可选 LASVCPlugin `1.1.0-rc.2`。它是预发行，不是生产批准；使用其他版本时按对应组合和包内文档核对依赖。历史 [LASLOG `0.1.0-rc.3` 组合](https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-6437a303526733bb-86e89876dfd5)仍按原包手册维护。

身份服务和网站各运行一个实例，可以同机或分机。两者各需一个 HTTPS 域名、对应证书和 Nginx。浏览器要能访问两个域名，网站要能访问身份服务。游戏代理只连接 **LASLOG 的 HTTPS 地址**。不用让各台机器处于同一局域网，也不要把数据库暴露到公网。

| 部署位置 | 需要准备 |
| --- | --- |
| 身份服务主机 | Linux、Docker Compose v2、Java 21 `keytool`、已核验的 SSO 和 PostgreSQL 18 镜像 |
| 网站主机 | Linux、Docker Compose v2、Java 21、PostgreSQL 和 `psql` 18.4；见[托管运行条件](#网站) |
| 游戏代理主机（可选） | Windows 或 Linux、Java 25、官方 Velocity 4.1.0 build 22 |

在每台目标机上[下载并运行 LASDeploy](../README.md#快速开始)。已发布的 **LASDeploy 工具 0.1.0-rc.1** 直接在主菜单选文件来源；分组菜单先进入「安装与配置」。两种菜单都先选来源，再选本机组件。

- **联网：**选「下载并配置组件」。默认只选稳定组合，试用上面的预发行组合时明确选「包括 RC 预发行组合」或通过「指定历史组合标签」填入完整标签。分机安装时各机用同一个 `las-set-…` 标签，避免在安装期间选到不同版本。
- **离线：**在准备机从 `lasdeploy-v…` 发布下载目标系统的便携包和该工具发布的 `SHA256SUMS`，从 `las-set-…` 发布下载完整的 `*-offline.zip` 和该组合发布的 `SHA256SUMS`。分别用各自发布的清单核验，另从独立可信渠道核对整包 ZIP 的 SHA-256。准备好本机角色的外部运行依赖，把工具和未解压的组合 ZIP 带到目标机。进入便携工具目录，用下面的命令启动，选择「导入离线发行包」，填入已核对的整包 SHA-256。
- **已下载：**选「使用已有制品配置」，用原账号指定核验过的制品保存目录，不用重新下载。Windows 可以取得并核验网站、身份服务或监控制品，但不能配置这三种角色；到目标 Linux 主机用同一标签下载，或在那里导入同一完整离线包。Windows 仍可配置 Velocity 插件。

Linux：

```bash
./lasdeploy menu --offline
```

Windows：

```powershell
.\lasdeploy.exe menu --offline
```

离线向导不检查更新、不联网下载；组合 ZIP 含已验收组件制品和需用 Python 3.11+ 运行的源码工具，不含便携 Python、SSO 和 PostgreSQL 镜像、Velocity、LimboAPI 或监控程序。先按组合清单核对代理 JAR 的摘要；准备 SSO 镜像按该发行包的手册构建、扫描和核验。离线配置不等于服务可断网运行：仍须能访问本部署所需的 HTTPS 入口、回调和私有监控地址。

每次导入只选本机角色，避免跨机拷贝私密文件。配置前按提示核对[本机路径](configuration.md)：制品保存目录和新安装目录分开。便携版生成的身份服务或网站目录若含 `runtime/`，它是生成命令的运行依赖；不能删，也不要移走该安装目录。源码版生成的命令依赖安装时使用的主机 Python。

## 身份服务

1. 选择 **LAS SSO**，填写两个域名、镜像 ID 和经批准的应用登记信息。
2. 按终端提示和[身份服务安装手册](https://github.com/LazyAlienServer/LASSO/blob/v0.1.0-rc.3/docs/zh-CN/deployment.md)启动数据库、迁移、授权、创建首位管理员，再启动服务并配置 HTTPS。用浏览器确认可以登录。
3. 身份服务管理员按计划登记网站登录、资格查询和会话撤销同步，核对[实际登记结果](operations.md#导出网站接入文件)。向导不会代为授权。
4. 选择「应用登记与接入文件」（分组菜单为「应用接入」），再选「用已安装的助手导出 LASLOG 私有交接」。只将 `registration/laslog-sso.json` 通过安全渠道交给网站管理员，不能用登记计划或普通 OIDC 配置代替。

## 网站

**先选安装方式。** 按目标 LASLOG 发行包的 `README.md` 选择托管容器或手动 JAR，核对运行要求。以下是[LASLOG `0.2.0-rc.1` 全新站点](https://github.com/LazyAlienServer/LASLOG/blob/v0.2.0-rc.1/docs/releases/0.2.0-rc.1.md#首次建站)的托管方式；已有站点走[升级流程](operations.md#升级及数据保护)，不要重建台账或手改向导生成的托管文件。

托管容器须使用原生 Linux 与专用的非 root 部署账号，获准访问本机 Docker socket；守护进程不得为 rootless 或启用 UID/GID 重映射。取件、配置和配置预检不连接 Docker、不检查守护进程或提权。不能满足托管要求时，按目标发行手册选主机 JAR 方式，不要绕过检查。

1. 默认「使用已有数据库配置」：按[数据库与恢复指南](https://github.com/LazyAlienServer/LASLOG/blob/v0.2.0-rc.1/docs/zh-CN/operations/recovery.md)准备业务库、独立的删除台账库和各自的账号；台账用于恢复后防止已删除的数据重新出现。只有在已核验的发行包提供建库向导时，新站菜单才另有「自动创建数据库及账号」。
   - 自动方式须先选好 `0700` 空作品卷、新的静态根和私有持久交付目录，通过路径检查后才会打开建库向导。交付目录必须尚不存在，父目录归部署账号独占（`0700`），且不得与安装根、静态根、作品卷、制品、工具目录或临时目录重叠。作品卷和静态根随后不会重复询问。
   - 仅用于已有 PostgreSQL 18.4 主库上的授权新站。如果目标主库上已有向 `PUBLIC` 授予 `CONNECT` 的其他数据库，自动预配不可用；改用手工，不要为使用向导修改旧库授权。建库后取消配置不会回滚；下次可用「使用已有数据库配置」复用已交付的文件和台账标识。失败先按目标发行手册核实状态再续办。
   - 正式 `0.2.0-rc.1` 继续走手工流程。升级、复用、CLI 批量配置和 `--check` 不运行建库向导。
2. 选择 **LASLOG**，提供接入文件和[网站所需的本机路径](configuration.md#网站)。需要游戏接入时启用 Minecraft 网关。
3. 进入向导生成的安装目录。**仅在全新安装、两库为空且已配置台账所有者时**执行 `./install-ledger --confirm clean-install`。台账已存在就跳过，不要重建。
4. 确认台账就绪，生成配置、导入镜像并发布静态文件。任一步失败就停下。

```bash
./prepare-site && ./load-image && ./publish-static
```

首次启动前，将密钥、作品卷和台账标识加密备份到其他机器。完成备份后再启动：

```bash
./start && ./health
```

`start` 如果报错或被中断，不要假定容器没有运行。先保持入口隔离，按本次安装的 `release/guide/runbook.md` 检查同一 Compose 项目的状态和日志，必要时只停止该项目的网站。不重新初始化，也不用 `start` 做迁移。

审阅生成的 `nginx.conf`，只公开静态目录。接入本机 Nginx，`nginx -t` 通过后再重载。先限制外部访问，验证网站能跳转登录、返回、退出并同步撤销。按 `release/guide/runbook.md` 在授权主机和浏览器上共同确认首位网站管理员。SSO 管理员不会自动获得网站权限。

## 游戏代理（可选）

1. 选择 **LASVCPlugin**，填写网站域名，选择 LimboAPI 或已注册的专用等候服。按[插件安装指南](https://github.com/LazyAlienServer/LASVCPlugin/blob/v1.1.0-rc.2/docs/zh-CN/operations/configuration.md)核对依赖。新代理使用生成的 `plugins/`，已有代理不要覆盖原目录和 journal。
2. 在 LASLOG 管理后台登记网关。凭据只通过 `LASLOG_GATEWAY_CREDENTIAL` 注入代理运行环境，不写入配置文件。
3. 按[代理命令](operations.md#游戏代理)运行预检，再启动 Velocity。回到网站绑定发现的业务服务器，再用获准的玩家账号验证准入和实际到服；预检成功不代替这一步。

需要监控时，按[监控指南](operations.md#监控)配置身份服务和网站，不采集游戏代理。
