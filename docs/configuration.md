# 配置说明

**第一次使用无需手写配置文件。** 在向导里按回车保留方括号中的值，输入 `-` 恢复默认值或清空可选项。按 `Ctrl+C` 取消当前操作，已核验的下载仍可复用。

## 目录怎么选？

| 向导提示 | 填什么 | Linux 示例 |
| --- | --- | --- |
| 制品保存目录 | 下载或导入时指定新目录，保留供复用 | `/srv/downloads/laslog` |
| 新安装目录 | 还不存在的目录，父目录需已创建 | `/srv/laslog` |
| 独立空作品卷 | 已创建、为空且权限为 `0700` 的持久目录 | `/data/laslog` |
| 静态目录 | 尚不存在，父目录允许 Nginx 访问 | `/var/www/laslog` |

使用本机绝对路径，不放在 Git 仓库或已有安装目录里。Linux 用独立的非 root 部署账号，私有目录权限 `0700`，敏感文件 `0600`。填写文件路径，不要粘贴秘密内容。

## 身份服务

- **镜像 ID**：使用已核验的 SSO、PostgreSQL 镜像的 `sha256:…` ID，不是镜像标签或下载文件的校验值。
- **Compose 项目名、签名密钥 ID**：为新实例单独分配，不复用旧卷或更换已有实例的签名身份。
- **客户端与资源**：向身份服务负责人索取分别获批的登录、资格查询、撤销同步客户端 ID 和资源标识（`audience`）。两个域名和会话期限要与网站一致。
- **监控摘要文件**：向导要求时提供单行 `{bcrypt}` 摘要文件，不是采集密码；按所选 LAS SSO 手册确认要求。

## 网站

| 向导提示 | 填什么 |
| --- | --- |
| SSO 接入文件 | 身份服务管理员导出的 `laslog-sso.json` 的本机路径 |
| PostgreSQL 服务配置 | 由所选 LASLOG 手册准备的服务文件绝对路径，不填写密码 |
| `psql` | 满足目标手册要求的可执行文件绝对路径，Linux 可用 `realpath "$(command -v psql)"` 查看 |
| 台账 UUID | 这一份删除台账的非零 UUID，单独保全；已有台账必须沿用原值 |
| 台账所有者 | 仅全新空台账，填写按所选 LASLOG 手册准备的 `NOLOGIN` 角色；已有台账留空 |
| HTTPS 证书、私钥 | 对应该网站域名的完整证书链和私钥文件路径 |

默认填入已准备的数据库配置。只有工具与已核验的目标包都支持时，获准的 Linux 新站才能从[网站安装向导](installation.md#网站)选择自动预配空库。已有站点保留原服务配置、台账 UUID 和作品卷；准备升级不建库、不重新初始化。

## 多台机器复用配置

`site.toml` 是可选的向导输入，不是正在运行的服务配置。进入 Git 外的便携工具目录，在没有 `site.toml` 时执行以下命令，先换成自己的两个域名：

```bash
./lasdeploy init --sso-domain login.yourdomain.cn --laslog-domain www.yourdomain.cn
./lasdeploy validate --site-only
```

Windows 将 `./lasdeploy` 换成 `.\lasdeploy.exe`。已有文件时不要重复 `init`。修改后重新执行校验，看到「站点配置有效」仅说明配置可读且字段有效，不测试网络或登录。把这份文件复制到其他机器启动向导时的工作目录，选择用它预填。**不要放入任何密码、私钥或网关凭据。**

### 常用选项

在[完整模板](../config/site.example.toml)中修改对应分组，保留其他字段。两个域名用不同的小写主机名，不含 `https://`、端口或路径。

| 分组 | 选项 | 含义 |
| --- | --- | --- |
| `session` | `idle_days` / `absolute_days` | 默认空闲 14 天或登录满 30 天后重新登录。均为 1–90 天，前者不能超过后者。 |
| `minecraft` | `enabled` / `activity` | 默认都关闭。先启用游戏接入，再按需启用活动统计。 |
| `minecraft` | `waiting_server` | `""` 使用固定版 LimboAPI；如用专用等候服，填写区分大小写的 Velocity 注册名。两者不会自动切换。 |
| `monitoring` | `enabled` | 默认关闭。启用后可配置 SSO 和网站的[监控](operations.md#监控)，不会自动启动采集。 |
| `backup` | `enabled` / `retention_days` | 默认计划保留 30 天。不会安装定时任务、执行备份或删除旧文件。 |

关闭 Minecraft 时，保持 `activity = false` 和 `waiting_server = ""`。这里的空字符串只适用于站点模板；直接编辑插件的 `gateway.properties` 时，使用 LimboAPI 要省略 `waiting-server` 这一行。

## 修改已有配置

选择「管理已有组件 → 修改或复用已有配置」，可以修改保存的非敏感选项，或用同版本文件生成一个新目录。两者都不改正在运行的服务。要更换版本，请按[升级流程](operations.md#升级及数据保护)操作。
