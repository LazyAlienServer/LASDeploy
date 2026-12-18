"""Prepare host-local monitoring for the released LAS SSO and LASLOG services."""

from http.client import HTTPConnection, HTTPException
import json
import math
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode, urlsplit
from zipfile import BadZipFile, ZipFile

from common import outside_git, private_file, require, run, write_file


LOOPBACK = "127.0.0.1"
PROMETHEUS = 9090
ALERTMANAGER = 9093
BLACKBOX = 9115
GRAFANA = 3000
DATASOURCE = "las-prometheus"
SECRETS = (
    ("sso-metrics-password", "SSO 监控原密码", "SSO 监控原密码（不是 bcrypt 哈希）"),
    ("alert-webhook-url", "告警 Webhook 地址", "告警 Webhook 地址（地址不得包含凭据）"),
    ("alert-webhook-token", "告警 Webhook 令牌", "告警 Webhook Bearer Token（不含 Bearer 前缀）"),
    ("grafana-admin-password", "Grafana 初始管理员密码", "Grafana 初始管理员密码"),
)
_GRAFANA_ASSETS = (
    "dashboards/las-sso.json", "dashboards/laslog.json",
    "provisioning/dashboards/las.yml", "provisioning/datasources/prometheus.yml",
)
_CONFIG_FILES = (
    "prometheus.yml", "node-exporters.json", "alertmanager.yml", "blackbox.yml",
    "laslog-alerts.yml", "laslog-alerts.test.yml", "las-sso-alerts.yml", "las-sso-alerts.test.yml",
    "grafana.ini", *_GRAFANA_ASSETS,
)
NODE_EXPORTER_DEFAULT = f"{LOOPBACK}:9100"
OPTIONS = (
    *((f"{name}-file", f"{label}文件", f"{description}的 0600 私有文件", {"required": True, "type": Path})
      for name, label, description in SECRETS),
    ("sso-metrics-address", "SSO 指标采集地址", "SSO 私有指标的本机回环转发地址（默认 127.0.0.1:9091）",
     {"default": f"{LOOPBACK}:9091"}),
    ("laslog-health-address", "LASLOG 健康采集地址", "LASLOG 私有健康端口或本机回环转发地址（默认 127.0.0.1:8090）",
     {"default": f"{LOOPBACK}:8090"}),
    ("node-exporter-address", "主机指标采集地址", f"node_exporter 的本机回环地址；可重复，默认 {NODE_EXPORTER_DEFAULT}",
     {"action": "append"}),
)


def add_options(parser):
    for name, label, description, kwargs in OPTIONS:
        parser.add_argument(f"--{name}", help=description, **kwargs)


def config_files(root) -> list[Path]:
    """List managed configuration paths, including missing files for change detection."""
    outside_git(root)
    paths = [root / name for name in _CONFIG_FILES]
    for path in paths:
        outside_git(path)
        require(not path.exists() or path.is_file(), "监控配置路径须指向普通文件。")
    return paths


def _address(value):
    match = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", value)
    require(match is not None and int(match[1]) <= 65535,
            "监控采集地址必须为 127.0.0.1:端口（1 至 65535）；异机请先安排私有回环转发")
    return value


def targets(args):
    sso = _address(args.sso_metrics_address)
    laslog = _address(args.laslog_health_address)
    hosts = [_address(value) for value in args.node_exporter_address or [NODE_EXPORTER_DEFAULT]]
    addresses = {sso, laslog, *hosts}
    require(len(addresses) == 2 + len(hosts), "SSO、LASLOG 与各主机 exporter 须使用不同的回环端口，同一主机只列一次")
    require(not addresses.intersection(f"{LOOPBACK}:{port}" for port in (PROMETHEUS, ALERTMANAGER, BLACKBOX, GRAFANA)),
            "私有采集地址不得占用本机监控监听端口 9090、9093、9115 或 3000")
    return sso, laslog, hosts


def _secret(path, description):
    try:
        with private_file(path).open(encoding="utf-8") as handle:
            raw = handle.read(8193)
    except (ValueError, OSError):
        raise ValueError(f"无法读取{description}：请提供仓库外本用户所有的 0600 UTF-8 普通文件") from None
    value = raw.removesuffix("\n")
    require(0 < len(value) <= 8192 and value == value.strip() and value.isprintable(),
            f"{description}必须为不带首尾空白或控制字符的单行文本")
    return value


def _validate_secret(name, value):
    if name == "alert-webhook-url":
        try:
            url = urlsplit(value)
            valid = (url.hostname and url.username is None and url.port != 0
                     and not any(char in value for char in "?#\\")
                     and value.isascii() and not any(char.isspace() for char in value)
                     and (url.scheme == "https" or (url.scheme == "http" and url.hostname == LOOPBACK)))
        except ValueError:
            valid = False
        require(valid, "告警 Webhook 须为 HTTPS 或本机 127.0.0.1 的 HTTP，不得含用户信息、查询或片段；凭据单独放在 Token 文件")
    elif name == "alert-webhook-token":
        require(re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", value) is not None,
                "告警 Webhook Token 须为单行 Bearer Token，不带 Bearer 前缀")
    elif name == "sso-metrics-password":
        require(not value.startswith("{bcrypt}"), "SSO 监控需要原密码，不能使用 {bcrypt} 哈希")


def _release_files(archive, prefix, files):
    # Read only exact members from SHA-pinned inputs; do not extract the app bundles.
    try:
        with ZipFile(archive) as bundle:
            return {name: bundle.read(prefix + name).decode("utf-8").replace("\r\n", "\n") for name in files}
    except (BadZipFile, KeyError, OSError, UnicodeError):
        raise ValueError("无法读取约定的发布监控文件；请检查已校验的 LASLOG RC2 和 LAS SSO RC3 全量 ZIP") from None


def _render(template, replacements):
    for old, new in replacements:
        require(old in template, "发布监控模板与固定版本不符，请检查版本锁定文件及 ZIP")
        template = template.replace(old, new)
    return template


def _write_json(path, value):
    write_file(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _grafana(root, dashboard, password_file):
    for name in ("dashboards", "provisioning", "provisioning/dashboards", "provisioning/datasources"):
        (root / name).mkdir(mode=0o700)
    write_file(root / "dashboards/las-sso.json", dashboard)
    source = {"type": "prometheus", "uid": DATASOURCE}
    panels = []
    for index, (title, expr) in enumerate((
        ("LASLOG 就绪与存活（1 = 正常）", 'probe_success{job=~"laslog-(readiness|liveness)"}'),
        ("LAS 公网登录与 TLS（1 = 正常）", 'probe_success{job="las-external-https"}'),
    )):
        panels.append({
            "id": index + 1, "type": "timeseries", "title": title, "datasource": source,
            "gridPos": {"h": 8, "w": 24, "x": 0, "y": 8 * index},
            "fieldConfig": {"defaults": {"min": 0, "max": 1, "noValue": "无数据"}, "overrides": []},
            "targets": [{"refId": "A", "expr": expr, "legendFormat": "{{job}} · {{instance}}"}],
        })
    _write_json(root / "dashboards/laslog.json", {
        "uid": "laslog-health", "title": "LASLOG 健康监控", "schemaVersion": 39,
        "editable": False, "refresh": "30s", "time": {"from": "now-1h", "to": "now"}, "panels": panels,
    })
    # Grafana provisioning accepts JSON syntax in YAML files. Use an env var for the host path.
    _write_json(root / "provisioning/datasources/prometheus.yml", {
        "apiVersion": 1, "datasources": [{**source, "name": "LAS Prometheus", "access": "proxy",
                                            "url": f"http://{LOOPBACK}:{PROMETHEUS}",
                                            "isDefault": True, "editable": False}],
    })
    _write_json(root / "provisioning/dashboards/las.yml", {
        "apiVersion": 1, "providers": [{"name": "LAS", "type": "file", "folder": "LAS",
                                         "allowUiUpdates": False, "options": {"path": "$LAS_MONITORING_ROOT/dashboards"}}],
    })
    write_file(root / "grafana.ini", f"""[server]
http_addr = {LOOPBACK}
http_port = {GRAFANA}

[security]
admin_user = admin
admin_password = $__file{{{password_file}}}

[auth.anonymous]
enabled = false

[users]
allow_sign_up = false

[analytics]
reporting_enabled = false
check_for_updates = false
check_for_plugin_updates = false

[plugins]
public_key_retrieval_disabled = true
preinstall_disabled = true
""")


_SCRIPT_HEADER = """#!/bin/sh
set -eu
umask 077
cd -- "$(dirname -- "$0")"
"""


def _scripts(root):
    write_file(root / "check-config", _SCRIPT_HEADER + """for tool in promtool amtool blackbox_exporter; do
    command -v "$tool" >/dev/null || { echo "缺少官方工具：$tool" >&2; exit 1; }
done
promtool check config prometheus.yml
promtool check rules laslog-alerts.yml las-sso-alerts.yml
promtool test rules laslog-alerts.test.yml las-sso-alerts.test.yml
amtool check-config alertmanager.yml >/dev/null 2>&1 || {
    echo 'Alertmanager 配置校验失败；请检查私有 Webhook 文件及 amtool 是否支持 webhook_configs.url_file。' >&2
    exit 1
}
blackbox_exporter --config.file=blackbox.yml --config.check
""", mode=0o700)
    write_file(root / "start", _SCRIPT_HEADER + f"""case "${{1:-}}" in
    prometheus)
        exec prometheus --config.file=prometheus.yml --storage.tsdb.path=prometheus-data --web.listen-address={LOOPBACK}:{PROMETHEUS}
        ;;
    alertmanager)
        exec alertmanager --config.file=alertmanager.yml --storage.path=alertmanager-data --web.listen-address={LOOPBACK}:{ALERTMANAGER} --cluster.listen-address=
        ;;
    blackbox)
        exec blackbox_exporter --config.file=blackbox.yml --web.listen-address={LOOPBACK}:{BLACKBOX}
        ;;
    grafana)
        home=${{GRAFANA_HOME:-/usr/share/grafana}}
        if [ ! -r "$home/conf/defaults.ini" ]; then
            echo '未找到 Grafana conf/defaults.ini；请将 GRAFANA_HOME 设为官方 Grafana 安装目录。' >&2
            exit 1
        fi
        export LAS_MONITORING_ROOT="$PWD"
        export GF_PATHS_DATA="$PWD/grafana-data" GF_PATHS_LOGS="$PWD/grafana-data/logs"
        export GF_PATHS_PLUGINS="$PWD/grafana-data/plugins" GF_PATHS_PROVISIONING="$PWD/provisioning"
        exec grafana server --homepath "$home" --config "$PWD/grafana.ini"
        ;;
    *)
        echo '先运行 ./check-config；随后以部署用户在独立终端执行 ./start prometheus|alertmanager|blackbox|grafana（每次一个组件）。' >&2
        exit 2
        ;;
esac
""", mode=0o700)


def _public_targets(site):
    return [f"https://{site[service]['domain']}/login" for service in ("sso", "laslog")]


def _configure(args, site, inputs, root, grafana_password_file):
    sso, laslog, hosts = targets(args)
    log_files = _release_files(inputs["laslog"], "deploy/monitoring/", (
        "prometheus.yml.example", "alertmanager.yml.example", "blackbox.yml.example",
        "laslog-alerts.yml", "laslog-alerts.test.yml",
    ))
    sso_files = _release_files(inputs["sso"], args.lock["sso"]["version"] + "/deploy/monitoring/", (
        "las-sso-alerts.yml", "las-sso-alerts.test.yml", "grafana-dashboard.json",
    ))
    # Preserve the release scrape jobs/rule selectors; add the second rule set and replace the host inventory.
    sso_login, laslog_login = _public_targets(site)
    require(sso_login != laslog_login, "SSO 与 LASLOG 须使用不同公网域名，以分别拨测两个登录端点")
    prometheus = _render(log_files["prometheus.yml.example"], (
        ("/etc/prometheus/laslog-alerts.yml", "laslog-alerts.yml"),
        ("  # Also include the reviewed LAS SSO alert file from your SSO deployment bundle when scraping las-sso:\n"
         "  # - /etc/prometheus/las-sso-alerts.yml", "  - las-sso-alerts.yml"),
        ("alertmanager:9093", f"{LOOPBACK}:{ALERTMANAGER}"),
        ("laslog:8090", laslog),
        ("offhost-blackbox.example:9115", f"{LOOPBACK}:{BLACKBOX}"),
        ("blackbox:9115", f"{LOOPBACK}:{BLACKBOX}"),
        ("sso:9091", sso),
        ("    basic_auth:\n", "    follow_redirects: false\n    basic_auth:\n"),
        ("/run/secrets/las-sso-monitoring-password", "secrets/sso-metrics-password"),
        ("          - https://sso.example/login\n          - https://log.example/login",
         f"          - {sso_login}\n          - {laslog_login}"),
    ))
    start = prometheus.index("  # 3.")
    end = prometheus.index("  # 5.", start)
    prometheus = (prometheus[:start] + "  - job_name: las-hosts-linux\n"
                  "    follow_redirects: false\n"
                  "    file_sd_configs:\n      - files: [node-exporters.json]\n\n" + prometheus[end:])
    write_file(root / "prometheus.yml", prometheus.replace(
        "# Copy outside the repository, replace all placeholder hostnames/ports/secrets, and validate with:",
        "# Supply the referenced private password file separately, and validate with:",
    ))
    _write_json(root / "node-exporters.json", [{"targets": hosts}])

    alertmanager = _render(log_files["alertmanager.yml.example"], (
        ("url: https://alerts.example/hooks/las", "url_file: secrets/alert-webhook-url"),
        ("        http_config:\n", "        http_config:\n          follow_redirects: false\n"),
        ("/run/secrets/las-alert-webhook-token", "secrets/alert-webhook-token"),
    ))
    write_file(root / "alertmanager.yml", alertmanager.replace(
        "# Copy outside the repository, replace the placeholder receiver with a real on-call channel\n"
        "# (for example email_configs, telegram_configs, or an authenticated webhook), and validate with:",
        "# Supply the referenced private Webhook files separately, and validate with:",
    ).replace(
        "# Replace with your real private alert relay / notification endpoint.",
        "# Read the real private alert relay / notification endpoint from a separate file.",
    ))
    write_file(root / "blackbox.yml", log_files["blackbox.yml.example"])
    for files, base in ((log_files, "laslog-alerts"), (sso_files, "las-sso-alerts")):
        for suffix in (".yml", ".test.yml"):
            name = base + suffix
            write_file(root / name, files[name])
    _grafana(root, sso_files["grafana-dashboard.json"], grafana_password_file)


def export(args, site, inputs, root):
    """Render config for an existing monitoring environment without touching credentials."""
    outside_git(root)
    require(root.is_dir() and not any(root.iterdir()), "监控导出目标须为新建的空目录，不覆盖现有配置。")
    _configure(args, site, inputs, root, "secrets/grafana-admin-password")
    print(f"监控配置已导出到 {root}；未读取或写入凭据，也未修改或启动服务。")
    print("请在部署位置单独创建以下 UTF-8 单行私有文件，禁止将值写入配置文件。"
          "在 Linux 使用 0600；在 Windows 使用仅授权账号可读的 ACL。")
    for name, _, description in SECRETS:
        print(f"  secrets/{name} · {description}")
    print("请让 Alertmanager 和 Grafana 以部署目录为工作目录，或在各自配置中改用私有文件的绝对路径。")
    print("请在现有 Grafana 环境中将 LAS_MONITORING_ROOT 设为部署目录的绝对路径，"
          "并合并 provisioning 下的配置；不要覆盖现有 Grafana 数据。")
    print("应用前请用 promtool、amtool 和 blackbox_exporter 校验配置，并安排回环采集或私有回环转发；不要公开监控端口。")


def install(args, site, inputs, root):
    # Grafana file-provider expressions use braces and do not escape paths.
    require(not any(char in str(root) for char in "${}\r\n"), "监控运行目录路径不能包含 $、大括号或换行")
    _configure(args, site, inputs, root, root / "secrets/grafana-admin-password")
    (root / "secrets").mkdir(mode=0o700)
    for name, _, description in SECRETS:
        value = _secret(getattr(args, name.replace("-", "_") + "_file"), description)
        _validate_secret(name, value)
        write_file(root / "secrets" / name, value + "\n")
    for name in ("prometheus-data", "alertmanager-data", "grafana-data"):
        (root / name).mkdir(mode=0o700)
    _scripts(root)
    print("已生成监控配置，未启动服务。请进入监控目录先运行 ./check-config，再分别运行 ./start blackbox、alertmanager、prometheus、grafana。")
    print("请先将 SSO 私有网络的 sso:9091 安全转发到配置的本机回环地址；异机 LASLOG 与 node_exporter 同样使用私有回环转发。禁止通过公网反代暴露监控或健康端点。")
    print("每台纳入监控的 Linux 主机以私有回环地址运行 node_exporter（如 --web.listen-address=127.0.0.1:9100），启用 timex 与 filesystem 采集器。Grafana 仅通过本机或私有管理隧道访问。")
    print("采用独立于业务主机的监控主机可从异机拨测公网 HTTPS；单机部署不能在本机断电时告警，请另设独立拨测与通知。")


def _get(port, path, component, *, parse_json=False):
    connection = HTTPConnection(LOOPBACK, port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        require(response.status == 200, f"{component} 返回 HTTP {response.status}；请检查运行日志及回环监听")
        if parse_json:
            return json.load(response)
    except (OSError, HTTPException, json.JSONDecodeError, UnicodeError):
        raise ValueError(f"无法检查 {component}；请检查本机服务是否启动、端口和运行日志") from None
    finally:
        connection.close()


def _query(expr):
    data = _get(PROMETHEUS, "/api/v1/query?" + urlencode({"query": expr}), "Prometheus 查询", parse_json=True)
    require(data.get("status") == "success" and data.get("data", {}).get("resultType") == "vector",
            "Prometheus 未返回有效监控向量；请检查生成的采集配置")
    return {sample["metric"].get("instance"): float(sample["value"][1]) for sample in data["data"]["result"]}


def _samples(expr, description, *, expected=None, predicate=lambda value: value == 1):
    values = _query(expr)
    require((len(values) == 1 if expected is None else values.keys() == set(expected))
            and all(math.isfinite(value) and predicate(value) for value in values.values()),
            f"{description}缺失或异常；请检查私有转发、采集目标、凭据及 Prometheus Targets，初次启动请等待至少一次采集")


def doctor(args, site, root):
    for name, _, description in SECRETS:
        _validate_secret(name, _secret(root / "secrets" / name, description))
    try:
        run([root / "check-config"], cwd=root)
        for path in _GRAFANA_ASSETS:
            json.loads((root / path).read_text(encoding="utf-8"))
        require((root / "grafana.ini").is_file(), "Grafana 配置缺失，请检查监控目录")
        hosts = json.loads((root / "node-exporters.json").read_text(encoding="utf-8"))[0]["targets"]
        require(bool(hosts), "node_exporter 目标清单不能为空")
        for host in hosts:
            _address(host)
    except subprocess.CalledProcessError:
        raise ValueError("监控静态校验失败；请按 check-config 输出修复后重试") from None
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise ValueError("监控静态文件不完整或格式错误；请检查 check-config、Grafana 配置及 exporter 清单") from None

    _get(PROMETHEUS, "/-/ready", "Prometheus")
    _get(ALERTMANAGER, "/-/ready", "Alertmanager")
    _get(BLACKBOX, "/metrics", "Blackbox Exporter")
    grafana = _get(GRAFANA, "/api/health", "Grafana", parse_json=True)
    require(grafana.get("database") == "ok", "Grafana 数据库异常；请检查运行目录权限及 Grafana 日志")
    alerting = _get(PROMETHEUS, "/api/v1/alertmanagers", "Prometheus 告警配置", parse_json=True)
    require(any(urlsplit(manager["url"]).netloc == f"{LOOPBACK}:{ALERTMANAGER}"
                for manager in alerting.get("data", {}).get("activeAlertmanagers", [])),
            "Prometheus 未启用本机 Alertmanager；请检查告警配置")

    _samples('up{job="las-sso"}', "LAS SSO 私有指标采集")
    _samples('las_sso_snapshot_available{job="las-sso"}', "LAS SSO 数据库快照")
    _samples('time() - las_sso_snapshot_last_success_seconds{job="las-sso"}',
             "LAS SSO 快照新鲜度（0–60 秒）", predicate=lambda value: 0 <= value <= 60)
    for probe in ("readiness", "liveness"):
        _samples(f'probe_success{{job="laslog-{probe}"}}', f"LASLOG 私有 {probe} 探测")
    public_targets = _public_targets(site)
    _samples('probe_success{job="las-external-https"}', "公网 HTTPS 登录拨测", expected=public_targets)
    _samples('probe_ssl_earliest_cert_expiry{job="las-external-https"} - time()',
             "公网 TLS 证书有效期", expected=public_targets, predicate=lambda value: value > 0)
    _samples('up{job="las-hosts-linux"}', "主机 exporter 采集", expected=hosts)
    _samples('node_timex_sync_status{job="las-hosts-linux"}', "主机时钟同步", expected=hosts)
    _samples('node_timex_offset_seconds{job="las-hosts-linux"}', "主机时钟偏差（小于等于 0.5 秒）",
             expected=hosts, predicate=lambda value: abs(value) <= 0.5)
    _samples('count by (instance) (node_filesystem_avail_bytes{job="las-hosts-linux"})',
             "主机磁盘指标", expected=hosts, predicate=lambda value: value > 0)
    print("监控配置、组件健康、告警路由和实时采集正常。真实通知送达与恢复请在获准的隔离演练中由值班人确认。")
