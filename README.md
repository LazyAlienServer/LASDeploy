# LASDeploy

LASDeploy 帮你下载经过联合验证的 LAS 软件，按提示生成本机配置，检查是否有可用更新。它不会远程管理服务器，也不会自动启停服务或切换版本。

<a id="先下载哪个文件"></a>
<a id="新机器打开向导"></a>

## 快速开始

在 [GitHub Releases](https://github.com/LazyAlienServer/LASDeploy/releases) 选择工具版本 `lasdeploy-v…`，下载目标机的便携包和同一发布的 `SHA256SUMS`。便携包自带 Python；服务和代理的运行依赖另备。

| 系统 | 下载文件 | 解压后进入 `LASDeploy` 目录运行 |
| --- | --- | --- |
| Windows x86-64 | `LASDeploy-windows-x86_64.zip` | `.\lasdeploy.exe` |
| Linux x86-64 | `LASDeploy-linux-x86_64.tar.gz` | `./lasdeploy` |

1. 用 `Get-FileHash` 或 `sha256sum` 对照清单校验文件，再解压到 Git 仓库外的私有目录。
2. 运行工具，选择 **安装与配置 → 下载并配置组件**，再选择本机组件。「最新稳定组合」不含 RC；试用预发行组合时，明确选「包括 RC 预发行组合」或指定完整的 `las-set-…` 标签。
3. 核对版本和保存位置，确认下载，按提示填写配置。新站按[安装与部署](docs/installation.md)操作；已有站点按[升级与数据保护](docs/operations.md#升级及数据保护)准备，不重新初始化。

若仍使用已发布的 [LASDeploy 工具 0.1.0-rc.1](https://github.com/LazyAlienServer/LASDeploy/releases/tag/lasdeploy-v0.1.0-rc.1)，直接在主菜单选「下载并配置组件」。`lasdeploy-v…` 是工具版本，`las-set-…` 是独立验收的组件组合；[含 LASLOG `0.2.0-rc.1` 的推荐组合](https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-bcf61adf9c94a81f-a3ba06aa420a)是预发行，不是生产放行。只更换工具时解压到新的目录，使用原账号和登记，不覆盖在用服务的配置或安装目录。

<a id="已有机器检查与更新"></a>
<a id="常见问题"></a>
<a id="按组件获取或检查更新"></a>
<a id="先在准备机核对一次"></a>
<a id="a--身份服务"></a>
<a id="b--网站"></a>
<a id="c--可选游戏代理"></a>
<a id="d--可选监控"></a>
<a id="给其他-oidc-应用接入"></a>
<a id="升级及数据保护"></a>
<a id="确认切换"></a>

## 从哪里开始？

| 你要做的事 | 指南 |
| --- | --- |
| 首次建站、分机或离线安装 | [安装与部署](docs/installation.md) |
| 确认某一项怎么填、复用站点配置 | [配置说明](docs/configuration.md) |
| 更新已有实例、检查备份、确认切换 | [升级与数据保护](docs/operations.md#升级及数据保护) · [确认切换](docs/operations.md#确认切换) |
| 使用脚本、配置监控、排查故障 | [命令行与运维参考](docs/operations.md) |
| 接入其他 OIDC 应用 | [应用登记](docs/operations.md#给其他-oidc-应用接入) |

<a id="只更新-lasdeploy-工具"></a>
<a id="更新业务软件"></a>

维护者：[本地开发、验收与发布](docs/releasing.md)
