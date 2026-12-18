"""Prepare a verified LAS SSO release and LASLOG registration locally."""

import math
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
from subprocess import CalledProcessError
import sys

from common import digest, interpreter, private_file, require, run, unpack, write_file

PREPARE = Path("helpers/sso_rc3_prepare.py")
REGISTRATION = Path("helpers/laslog_registration.py")
DEPLOYMENT = Path("deployment")
PLAN = Path("registration/registration-plan.json")
MACHINE = PLAN.parent / "c2-machine"
DOCKER = Path("deploy/docker")
COMPOSE = DOCKER / "compose.host-nginx.yml"
POSTGRES_INIT = DOCKER / "postgres-init.sh"
PYTHON = ("-E", "-s", "-B", "-S")

EVIDENCE = (
    ("discovery", "discovery.json"),
    ("browser-view", "browser-view.json"),
    ("browser-secret-file", "browser-secret"),
    ("c2-enrollment", "c2-enrollment.json"),
    ("c2-head", "c2-head.json"),
    ("machine-properties", "c2-machine-readback.properties"),
    ("access-client-view", "access-view.json"),
    ("access-secret-file", "access-secret"),
)


OPTIONS = (
    ("project", "Compose 项目名", "此新装独占的 Compose 项目名，不能复用已有卷", {}),
    ("image", "SSO 镜像 ID", "已核验且已准备加载至目标主机的 SSO 镜像 ID（sha256:…）", {}),
    ("db-image", "PostgreSQL 镜像 ID", "已核验且已准备加载至目标主机的 PostgreSQL 镜像 ID（sha256:…）", {}),
    ("kid", "签名密钥 ID", "本次新装的独立签名 key ID", {}),
    ("memory", "SSO 内存限额", "SSO 内存限额（如 2g）", {}),
    ("cpus", "SSO CPU 限额", "SSO CPU 限额（如 2）", {}),
    ("db-memory", "PostgreSQL 内存限额", "PostgreSQL 内存限额（如 1g）", {}),
    ("db-cpus", "PostgreSQL CPU 限额", "PostgreSQL CPU 限额（如 1）", {}),
    ("browser-client-id", "浏览器客户端 ID", "本环境获批准的 LASLOG 浏览器 client ID", {}),
    ("machine-id", "撤销同步客户端 ID", "为 LASLOG 会话撤销同步分配的独立客户端 ID", {}),
    ("access-client-id", "资格查询客户端 ID", "仅在已批准独立 FIRST_PARTY 资格查询时填写实际 client ID", {}),
    ("audience", "资源 audience", "已批准的精确资源 audience，可重复指定", {"action": "append"}),
    ("monitoring-hash-file", "监控摘要文件", "Git 外独占的 0600 单行 {bcrypt} 摘要文件绝对路径，不是采集密码", {"type": Path}),
)

LIMIT_DEFAULTS = {"memory": "1g", "cpus": "2", "db_memory": "1g", "db_cpus": "1"}


def add_options(parser):
    for name, label, description, kwargs in OPTIONS:
        parser.add_argument(f"--{name}", required=True, help=description, **kwargs)


def _validate_images(args):
    require(all(re.fullmatch(r"sha256:[a-f0-9]{64}", image) for image in (args.image, args.db_image)),
            "--image 与 --db-image 必须是已核验的 sha256: 镜像 ID（64 位小写十六进制）。")


def validate_form(args):
    # The release's offline helpers still validate the complete plan and environment.
    _validate_images(args)
    client = r"[A-Za-z0-9][A-Za-z0-9._-]{2,99}"
    require(re.fullmatch(client, args.browser_client_id) and re.fullmatch(client, args.access_client_id),
            "浏览器及资格查询客户端 ID 格式无效。")
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.machine_id), "撤销同步客户端 ID 格式无效。")
    require(len({args.browser_client_id.lower(), args.machine_id, args.access_client_id.lower()}) == 3,
            "浏览器、撤销同步及资格查询必须使用各自的客户端 ID。")
    require(1 <= len(args.audience) <= 10 and len(set(args.audience)) == len(args.audience)
            and all(re.fullmatch(r"[^\s\x00-\x1f\x7f]{1,500}", item) for item in args.audience),
            "audience 须为 1–10 个互不重复的精确资源标识，每项不超过 500 字符。")
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project), "Compose 项目名无效。")
    kid = args.kid.lower()
    require(re.fullmatch(r"[a-z0-9._-]{1,128}", kid) and not kid.startswith(("las-local", "las-test"))
            and not any(marker in kid for marker in ("local-only", "test-only", "change-me", "changeme")),
            "签名密钥 ID 无效。")
    require(all(re.fullmatch(r"[1-9][0-9]*(?:[bkmgBKMG])?", memory) for memory in (args.memory, args.db_memory)),
            "内存限额必须为正整数，可带 b/k/m/g 单位。")
    require(all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cpu) and math.isfinite(float(cpu)) and float(cpu) > 0
                for cpu in (args.cpus, args.db_cpus)), "CPU 限额必须为有限正数。")


def private_dir(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.geteuid(),
            f"需要当前账号所有的非符号链接 0700 目录：{path}")


def helper(argv, message):
    try:
        run([sys.executable, *PYTHON, *argv])
    except CalledProcessError:
        raise ValueError(message) from None


def origins(site):
    return "https://" + site["sso"]["domain"], "https://" + site["laslog"]["domain"]


def compose_script(root, package):
    return f'''#!/bin/bash
set -euo pipefail
umask 077
if (( $# == 0 )); then
    printf '%s\\n' '请按发行包部署手册显式指定 Compose 子命令；此启动器不会自动初始化。' >&2
    exit 2
fi
# The release env and Compose file, not invoking-shell settings, select this deployment.
for name in "${{!LAS_SSO_@}}" "${{!COMPOSE_@}}"; do unset "$name"; done
unset DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS DOCKER_TLS_VERIFY DOCKER_CERT_PATH
cd {shlex.quote(str(package))}
exec docker --host unix:///var/run/docker.sock compose --env-file {shlex.quote(str(root / DEPLOYMENT / 'deployment.env'))} -f {shlex.quote(str(package / COMPOSE))} "$@"
'''


def handoff_script(root):
    directory = root / PLAN.parent
    evidence_args = " ".join(f"--{flag} {name}" for flag, name in EVIDENCE)
    evidence_files = " ".join(name for _, name in EVIDENCE)
    return f'''#!/bin/bash
set -euo pipefail
umask 077
if [[ $# != 2 || $1 != --epoch ]]; then
    printf '%s\\n' '用法：handoff --epoch <由 OP 负责人独立核验的当前 epoch>' >&2
    exit 2
fi
private_dir() {{
    [[ ! -L "$1" && -d "$1" && -O "$1" && $(stat -c %a -- "$1") == 700 ]]
}}
private_dir {shlex.quote(str(root))} && private_dir {shlex.quote(str(directory))} || {{
    printf '%s\\n' '安装根和 registration 必须是当前账号的非符号链接 0700 目录。' >&2
    exit 1
}}
cd {shlex.quote(str(directory))}
private_dir c2-machine || {{ printf '%s\\n' 'c2-machine 必须是当前账号的非符号链接 0700 目录。' >&2; exit 1; }}
for file in {PLAN.name} c2-machine/machine-secret {evidence_files}; do
    if [[ -L "$file" || ! -f "$file" || ! -O "$file" || $(stat -c %a:%h -- "$file") != 600:1 ]]; then
        printf '请提供当前账号独占的 0600 普通文件：%s\\n' "$file" >&2
        exit 1
    fi
done
exec {shlex.quote(str(interpreter(root)))} {' '.join(PYTHON)} {shlex.quote(str(root / REGISTRATION))} handoff --plan {PLAN.name} {evidence_args} \\
    --machine-secret-file c2-machine/machine-secret --epoch="$2" --output laslog-sso.json
'''


def install(args, site, inputs, root):
    require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(root)),
            "SSO 安装根只能使用 RC3 支持的绝对路径（字母、数字、点、斜线、下划线和连字符）。")
    _validate_images(args)
    monitor = private_file(args.monitoring_hash_file)
    issuer, origin = origins(site)
    (root / PREPARE.parent).mkdir(mode=0o700)
    shutil.copyfile(inputs["prepare"], root / PREPARE)
    shutil.copyfile(inputs["registration"], root / REGISTRATION)

    (root / PLAN.parent).mkdir(mode=0o700)
    helper([root / REGISTRATION, "plan", "--output", root / PLAN,
            "--issuer", issuer, "--public-origin", origin, "--browser-client-name", "LASLOG",
            f"--browser-client-id={args.browser_client_id}", f"--machine-id={args.machine_id}",
            f"--access-client-id={args.access_client_id}",
            "--idle-seconds", str(site["session"]["idle_days"] * 86400),
            "--absolute-days", str(site["session"]["absolute_days"]),
            *(f"--audience={value}" for value in args.audience)],
           "登记计划无效；请核对批准的三个独立 ID、HTTPS 域名、audience 和会话期限。")
    helper([root / REGISTRATION, "machine-config", "--plan", root / PLAN, "--output", root / MACHINE],
           "不能生成撤销同步凭据；请核对登记目录与权限。")

    package = root / "package" / args.lock["sso"]["version"]
    unpack(inputs["sso"], package.parent)
    helper([root / PREPARE, "prepare", "--package", package, "--output", root / DEPLOYMENT,
            "--issuer", issuer, "--monitoring-hash-file", monitor,
            f"--project={args.project}", f"--image={args.image}", f"--db-image={args.db_image}", f"--kid={args.kid}",
            f"--memory={args.memory}", f"--cpus={args.cpus}", f"--db-memory={args.db_memory}",
            f"--db-cpus={args.db_cpus}"],
           "RC3 准备失败；请按助手提示核对发行包、Java 21 keytool、目标权限和部署参数。")
    # Restore this public member's release mode: the bind-mounted script is read by the PostgreSQL UID.
    (package / POSTGRES_INIT).chmod(0o644)
    write_file(root / "compose", compose_script(root, package), 0o700)
    write_file(root / "handoff", handoff_script(root), 0o700)
    next_steps(root, package)


def next_steps(root, package):
    docs = package / "docs/zh-CN"
    deployment = root / DEPLOYMENT
    registration = root / PLAN.parent
    compose = shlex.quote(str(root / "compose"))
    sql = shlex.quote(str(package / DOCKER / "postgres-runtime-permissions.sql"))
    print(f"SSO 材料已就位，未启动、未登记：{root}")
    print(f"1. 先读 {docs / 'deployment.md'} 和 {docs / 'configuration.md'}。确认实际镜像 ID、扫描、项目/卷、"
          f"资源、端口和回退条件；只为容器实际映射 UID 授予 {deployment} 下所需文件的读 ACL，"
          "用 getfacl 核对，不能把秘密改为 0644。Compose 启动器使用本机 /var/run/docker.sock。")
    print("2. 仅在授权且确认是新库后，逐条执行（任何失败都停止；bootstrap 使用真实交互终端）：")
    print(f"   {compose} up -d --wait --wait-timeout 120 postgres\n"
          f"   {compose} --profile maintenance run --rm -T maintenance database-migrate\n"
          f"   {compose} exec -T postgres psql -X -U postgres -d las_sso -v ON_ERROR_STOP=1 < {sql}\n"
          f"   {compose} --profile maintenance run --rm --no-TTY=false maintenance admin-bootstrap --username=InitialAdmin\n"
          f"   {compose} up -d --wait --wait-timeout 120 sso")
    print(f"3. 按手册配置实际 TLS 和续期，手工安装 {deployment / 'nginx/sso-site.conf'} 及 "
          f"{deployment / 'nginx/las-forwarding.conf'}（include 默认 /etc/nginx/snippets/las-sso-forwarding.conf）；"
          "nginx -t 通过后才 reload。保持受限入口，验证 readiness、HTTPS、错误 Host 421、公网 actuator 404 和端口隔离。")
    print(f"4. 仅在获批后，SSO 管理员按 {docs / 'administrators.md'} 的 A05 和 {root / PLAN} 实际登记浏览器 client；"
          "使用授权码、client_secret_basic、PKCE S256 和要求会话关联的 BCL；另按批准范围登记独立 ACTIVE FIRST_PARTY 资格查询 client。")
    print(f"   在 {registration} 私下保存实际 ClientView 到 browser-view.json 和 access-view.json，"
          "独立明文只保存到 browser-secret 和 access-secret（单行、0600；不放在命令参数或日志中）。")
    print(f"5. 身份服务负责人依 {docs / 'c2-revocation.md'} 核对 V17–V20、退出通知地址和 audience，在获审查的离线事务中用实际浏览器内部 ID 登记会话撤销同步。"
          "记录实际 recipient、registered_client_id、整数 max_session_absolute_days 到 c2-enrollment.json。")
    print(f"   经批准将 {root / MACHINE / 'machine.properties'} 安全合并到 {deployment / 'config/server.properties'} 并按手册启用；"
          "实际配置中只导出该机器的两条属性到 c2-machine-readback.properties，计划和候选属性不能充当读回。")
    print(f"6. OP 负责人依 {docs / 'recovery.md'} 独立核验 issuer/TLS/当前 epoch。"
          f"在 {registration} 保存真实 /.well-known/openid-configuration 为 discovery.json，"
          "保存 /.well-known/las-revocation-stream/v2/head 的实际 200 JSON 为 c2-head.json"
          "（HTTPS POST {}；用专用机器身份通过私有终端或秘密管理器提供 Basic 密码；不 ACK、不跳游标）。"
          "真实证据均为 0600 文件，勿输出内容。")
    print(f"   {shlex.quote(str(root / 'handoff'))} --epoch \"$VERIFIED_EPOCH\"")
    print(f"   只将生成的 {registration / 'laslog-sso.json'} 送入 LASLOG 私有秘密存储；"
          "不得公开打包，不得用 HEAD 当初始游标。")


# Reuse RC3's parsers and machine digest format; the registration CLI has no read-only check command.
CHECK_INSTALLATION = """
from pathlib import Path
import sys

root = Path(sys.argv[2])
sys.path.insert(0, sys.argv[1])
from sso_rc3_prepare import Invalid, assignments, env_values, matches, read_secret, require
from laslog_registration import machine_properties, plan_input

package, deployment, registration_plan, machine_dir = (root / path for path in sys.argv[3:7])
issuer, origin, idle, absolute = sys.argv[7:]
try:
    env = env_values(deployment / 'deployment.env', package)
    require(env['LAS_SSO_ISSUER'] == issuer, '安装的 issuer 与站点配置不一致。')
    for name, path in (('CONFIG_DIR', 'config'), ('SECRET_DIR', 'secrets'), ('KEY_PATH', 'signing.p12')):
        require(env['LAS_SSO_' + name] == str(deployment / path), '部署挂载不再指向安装目录。')
    plan = plan_input(registration_plan)
    require((plan['issuer'], plan['publicOrigin'], plan['sessionIdleSeconds'],
             plan['c2']['max_session_absolute_days']) == (issuer, origin, int(idle), int(absolute))
            and plan['serviceAccessClientId'], '登记计划的域名、会话期限或独立资格查询与站点要求不一致。')
    secret = read_secret(machine_dir / 'machine-secret')
    require(matches(r'[a-f0-9]{64}', secret) and
            assignments((machine_dir / 'machine.properties').read_text(encoding='utf-8')) == machine_properties(plan, secret),
            '撤销同步凭据与登记计划或机器配置片段不匹配。')
except Invalid as error:
    sys.exit(f'失败：{error}')
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    sys.exit('失败：请私下核对部署 env、登记计划及撤销同步材料的格式和权限。')
"""


def doctor(args, site, root):
    package = Path("package") / args.lock["sso"]["version"]
    for path in (Path(), package.parent, package, PREPARE.parent, DEPLOYMENT, DEPLOYMENT / "nginx", PLAN.parent, MACHINE):
        private_dir(root / path)
    for path in (PREPARE, REGISTRATION, DEPLOYMENT / "deployment.env", DEPLOYMENT / "nginx/sso-site.conf",
                 DEPLOYMENT / "nginx/las-forwarding.conf", PLAN, MACHINE / "machine-secret", MACHINE / "machine.properties"):
        private_file(root / path)
    for key, path in (("prepare", PREPARE), ("registration", REGISTRATION)):
        require(digest(root / path) == args.lock["assets"][key]["sha256"], "离线助手已变更，不能继续执行。")
    for launcher in ("compose", "handoff"):
        info = (root / launcher).lstat()
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                and info.st_nlink == 1 and info.st_uid == os.geteuid(), f"启动器须为当前账号独占的 0700 普通文件：{root / launcher}")
    for name in ("laslog-sso.json", *(name for _, name in EVIDENCE)):
        path = root / PLAN.parent / name
        if path.exists() or path.is_symlink():
            private_file(path)
    init = (root / package / POSTGRES_INIT).lstat()
    require(stat.S_ISREG(init.st_mode) and stat.S_IMODE(init.st_mode) == 0o644,
            "发行包 postgres-init.sh 须保留 0644，以供 PostgreSQL 容器读取。")
    issuer, origin = origins(site)
    helper(["-I", "-c", CHECK_INSTALLATION, root / PREPARE.parent, root, package, DEPLOYMENT, PLAN, MACHINE,
            issuer, origin, str(site["session"]["idle_days"] * 86400), str(site["session"]["absolute_days"])],
           "SSO 本地安装材料检查失败；请按上方提示处理。")
    helper([root / PREPARE, "doctor", "--package", root / package, "--env-file", root / DEPLOYMENT / "deployment.env"],
           "RC3 离线自检失败；请按助手提示核对发行包、密钥、配置或文件权限。")
    print("SSO 本地材料检查通过；未检查线上登记、证据真实性、容器、镜像、网络或 TLS。")
