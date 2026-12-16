#!/usr/bin/env python3
"""Offline host-Nginx installation preparation for the published LAS SSO RC3."""

import argparse
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

# Pin the manifest of the published RC3 extracted release, before invoking its verifier.
MANIFEST_SHA256 = "3de059f4bd77daea59c0c43df107666a25700a6f7bc64ca77eee66a85b2bcae5"
DOCKER = Path("deploy/docker")
NAMES = (
    "db-admin-password", "db-runtime-password", "db-migrator-password", "db-backup-password",
    "signing-password", "recovery-pepper", "transient-pepper", "captcha-secret", "monitoring-hash",
)
SIMPLE_PATH = r"/[A-Za-z0-9_./-]+"
MACHINE = r"[a-z0-9][a-z0-9-]{0,63}"
CLIENT = r"[A-Za-z0-9][A-Za-z0-9._-]{2,99}"


class Invalid(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def digest(path):
    with path.open("rb") as stream:
        result = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
        return result.hexdigest()


def private_host():
    require(os.name == "posix", "私有文件和容器路径检查需要 Linux/WSL 的原生 POSIX 文件系统。")
    os.umask(0o077)


def checked_command(command, *, cwd=None, message, timeout=120, env=None):
    try:
        result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise Invalid(message) from None
    require(result.returncode == 0, message)
    return result.stdout


def package(root):
    root = root.resolve(strict=True)
    manifest = root / "provenance/release-manifest.json"
    require(digest(manifest) == MANIFEST_SHA256, "发行清单与固定的公开 RC3 不一致。")
    records = {entry["path"]: entry["sha256"] for entry in json.loads(manifest.read_bytes())["files"]}
    # Verify executable helper bytes and reject import shadowing before running them.
    require({p.name for p in (root / "scripts").iterdir()} == {
        Path(name).name for name in records if Path(name).parent == Path("scripts")},
        "RC3 scripts 目录包含缺失或额外文件。")
    for name in ("verify-package.py", "verify_docker_deployment.py", "release_version.py", "release_layout.py"):
        relative = f"scripts/{name}"
        member = root / relative
        require(member.resolve() == member and digest(member) == records[relative], "RC3 验证器文件不匹配。")
    checked_command([sys.executable, "-E", "-B", "-S", str(root / "scripts/verify-package.py")], cwd=root,
                    message="RC3 验包失败；在可信解压件上按包内说明排查。")
    return root


def assignments(text):
    values = {}
    for raw in text.splitlines():
        if not raw or raw.startswith("#"):
            continue
        name, separator, value = raw.partition("=")
        require(separator and matches(r"[A-Za-z0-9_.-]+", name) and name not in values,
                "配置存在非标准行或重复键。")
        values[name] = value
    return values


def https_origin(value):
    require(matches(r"https://[a-z0-9.-]+(?::[1-9][0-9]{0,4})?", value), "需要无路径的规范 HTTPS origin。")
    parsed = urlsplit(value)
    host = parsed.hostname
    require(len(host) <= 253 and "." in host and all(
        matches(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")), "HTTPS 域名无效。")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise Invalid("HTTPS origin 需要 DNS 域名，不能使用 IP。")
    require(not any(host == x or host.endswith("." + x) for x in
                    ("example", "example.com", "example.org", "example.net", "localhost")),
            "请使用本环境的实际 HTTPS 域名，不能使用发行模板域名。")
    port = parsed.port or 443
    require(value == "https://" + host + (f":{port}" if port != 443 else ""), "HTTPS origin 不是规范形式。")
    return host, port


def outside_package(path, root):
    resolved = path.resolve()
    require(not resolved.is_relative_to(root) and not resolved.is_relative_to(Path(__file__).resolve().parent),
            "外部部署文件必须放在发行包与助手目录之外。")
    return resolved


def outside_release_tree(path):
    require(not path.is_relative_to(Path(__file__).resolve().parent) and not any(
        (ancestor / ".git").exists() or (ancestor / "provenance/release-manifest.json").is_file()
        for ancestor in (path, *path.parents)), "输出必须在助手、发行包和 Git 工作区之外。")


def regular(path):
    require(not path.is_symlink() and path.is_file(), "输入必须为普通文件，不得使用符号链接。")
    return path.stat().st_mode & 0o777


def protected(path, *, allow_acl=False):
    mode = regular(path)
    require(mode & 0o707 == 0o600, "私有文件应由所有者读写，且其他用户不可访问。")
    if mode & 0o070:
        require(allow_acl and mode & 0o070 == 0o040, "私有文件不得授予组访问；容器 ACL 仅允许指定 UID 读取。")
        acl = checked_command(["getfacl", "-cpn", str(path)], message="不能核验文件的 POSIX ACL。")
        lines = acl.splitlines()
        require(b"group::---" in lines and all(
            re.fullmatch(rb"user:[0-9]+:r--", line) for line in lines if line.startswith(b"user:") and not line.startswith(b"user::"))
            and not any(line.startswith(b"group:") and not line.startswith(b"group::") for line in lines),
            "容器 ACL 只允许命名 UID 的读取条目，不可授予组访问。")


def protected_dir(path):
    require(not path.is_symlink() and path.is_dir() and path.stat().st_mode & 0o777 == 0o700,
            "配置和秘密目录必须是非符号链接的 0700 目录。")


def create_file(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
    except BaseException:
        path.unlink()
        raise


def read_secret(path, *, allow_acl=False):
    protected(path, allow_acl=allow_acl)
    with path.open("rb") as stream:
        raw = stream.read(4097)
    require(len(raw) <= 4096, "秘密文件超出预期长度。")
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    require(raw and not any(c in raw for c in (b"\r", b"\n", b"\x00")), "秘密文件必须只含一项（无换行或单个结尾 LF）。")
    return raw.decode("utf-8")


def monitoring_hash(path, *, allow_acl=False):
    value = read_secret(path, allow_acl=allow_acl)
    require(matches(r"\{bcrypt\}\$2[aby]\$(?:10|11|12|13|14)\$[./A-Za-z0-9]{53}", value),
            "监控摘要必须是 cost 10–14 的 {bcrypt} 格式。")
    return value


def env_values(path, root):
    protected(path)
    values = assignments(path.read_text(encoding="utf-8"))
    validate_env(values, root)
    return values


def validate_env(values, root):
    template = assignments((root / DOCKER / "deployment.host-nginx.env.example").read_text(encoding="utf-8"))
    require(values.keys() == template.keys(), "部署 env 只允许且必须提供 RC3 主机 Nginx 模板的键。")
    host, https = https_origin(values["LAS_SSO_ISSUER"])
    require(values["LAS_SSO_HOST"] == host and values["LAS_SSO_HTTPS_PORT"] == str(https), "入口域名、HTTPS 端口或 issuer 不一致。")
    ports = [values[f"LAS_SSO_{name}_PORT"] for name in ("HTTP", "HTTPS", "APP")]
    require(all(matches(r"[1-9][0-9]{0,4}", p) and int(p) <= 65535 for p in ports)
            and len(set(ports)) == 3, "HTTP、HTTPS 与应用回环端口必须有效且各不相同。")
    require(matches(r"[a-z0-9][a-z0-9_-]*", values["LAS_SSO_PROJECT"]), "Compose 项目名无效。")
    require(matches(r"[a-z0-9][a-z0-9._-]{0,127}", values["LAS_SSO_SIGNING_KEY_ALIAS"]), "PKCS12 alias 必须为小写、有效标识符。")
    kid = values["LAS_SSO_SIGNING_KEY_ID"].lower()
    require(matches(r"[a-z0-9._-]{1,128}", kid) and not kid.startswith(("las-local", "las-test"))
            and not any(marker in kid for marker in ("local-only", "test-only", "change-me", "changeme")), "签名 kid 无效。")
    for prefix in ("LAS_SSO", "LAS_SSO_DB"):
        require(matches(r"(?:sha256:|[a-z0-9./:_-]+@sha256:)[a-f0-9]{64}", values[f"{prefix}_IMAGE"]),
                "镜像必须是已核验的不可变 ID 或 digest。")
        require(matches(r"[1-9][0-9]*(?:[bkmgBKMG])?", values[f"{prefix}_MEMORY_LIMIT"]), "内存限额必须是正整数与可选 b/k/m/g。")
        cpu = values[f"{prefix}_CPUS"]
        require(matches(r"[0-9]+(?:\.[0-9]+)?", cpu) and math.isfinite(float(cpu)) and float(cpu) > 0, "CPU 限额必须为有限正数。")
    for name in ("CONFIG_DIR", "SECRET_DIR", "KEY_PATH"):
        path = values[f"LAS_SSO_{name}"]
        require(matches(SIMPLE_PATH, path) and str(outside_package(Path(path), root)) == path,
                "挂载路径必须为规范外部绝对路径（无符号链接、空格或变量表达式）。")


def keytool_command(*args):
    return ["keytool", "-J-Duser.language=en", "-J-Duser.country=US", *map(str, args)]


def verify_key(key, password, alias):
    result = checked_command(keytool_command("-list", "-v", "-storetype", "PKCS12", "-keystore", key,
                                             "-alias", alias, "-storepass:file", password),
                             message="keytool 无法用配置的密码文件读取 PKCS12/alias。", timeout=30)
    require(b"Entry type: PrivateKeyEntry" in result and re.search(rb"Subject Public Key Algorithm: \d+-bit RSA key", result),
            "PKCS12 alias 不是 RSA 签名私钥条目。")
    # Generate a CSR only in memory to ensure the key can actually be used with this password.
    checked_command(keytool_command("-certreq", "-storetype", "PKCS12", "-keystore", key,
                                   "-alias", alias, "-storepass:file", password, "-keypass:file", password),
                    message="PKCS12 私钥不可用或不能按 RC3 要求使用相同密码。", timeout=30)


def validate_config(config, template):
    actual = assignments(config.read_text(encoding="utf-8"))
    expected = assignments(template.read_text(encoding="utf-8"))
    require(all(actual.get(key) == value for key, value in expected.items()), "server.properties 未保留 RC3 核心边界。")
    machines = {}
    for key in actual.keys() - expected.keys():
        match = re.fullmatch(rf"las\.sso\.c2-stream\.machines\.({MACHINE})\.(recipient|secret-sha256)", key)
        require(match, "最小配置只接受 RC3 默认属性和专用 C2 机器属性；其他扩展须独立审核。")
        machine, field = match.groups()
        machines.setdefault(machine, {})[field] = actual[key]
    for fields in machines.values():
        require(fields.keys() == {"recipient", "secret-sha256"} and matches(CLIENT, fields["recipient"])
                and matches(r"[a-f0-9]{64}", fields["secret-sha256"]), "C2 机器属性缺失或格式无效。")
    require(len({x["secret-sha256"] for x in machines.values()}) == len(machines), "C2 机器摘要不能复用。")


def nginx_files(root, host, issuer, http_port, https_port, app_port):
    base = root / "deploy/nginx"
    site = (base / "sso-container-site.conf.example").read_text(encoding="utf-8")
    return (site.replace("return 308 https://auth.example.com$request_uri;", f"return 308 {issuer}$request_uri;")
            .replace("auth.example.com", host).replace("listen 80;", f"listen {http_port};")
            .replace("listen 443 ssl;", f"listen {https_port} ssl;")
            .replace("127.0.0.1:19000", f"127.0.0.1:{app_port}"), base / "las-forwarding.conf")


def prepared_values(args, target):
    host, https = https_origin(args.issuer)
    return {f"LAS_SSO_{key}": value for key, value in {
        "PROJECT": args.project, "IMAGE": args.image, "DB_IMAGE": args.db_image, "HOST": host,
        "ISSUER": args.issuer, "SIGNING_KEY_ALIAS": args.alias, "SIGNING_KEY_ID": args.kid,
        "HTTP_PORT": args.http_port, "HTTPS_PORT": str(https), "APP_PORT": args.app_port,
        "CONFIG_DIR": str(target / "config"), "SECRET_DIR": str(target / "secrets"),
        "KEY_PATH": str(target / "signing.p12"), "MEMORY_LIMIT": args.memory,
        "CPUS": args.cpus, "DB_MEMORY_LIMIT": args.db_memory, "DB_CPUS": args.db_cpus,
    }.items()}


def prepare(args, root):
    target = outside_package(args.output.parent, root) / args.output.name
    outside_release_tree(target)
    values = prepared_values(args, target)
    validate_env(values, root)
    monitor = monitoring_hash(args.monitoring_hash_file)
    env = "".join(f"{key}={value}\n" for key, value in values.items())
    site, forwarding = nginx_files(root, values["LAS_SSO_HOST"], args.issuer, args.http_port,
                                   values["LAS_SSO_HTTPS_PORT"], args.app_port)
    target.mkdir(mode=0o700)
    try:
        config, secret_dir, nginx = (target / sub for sub in ("config", "secrets", "nginx"))
        for directory in (config, secret_dir, nginx):
            directory.mkdir(mode=0o700)
            protected_dir(directory)
        protected_dir(target)
        create_file(target / "deployment.env", env.encode("utf-8"))
        create_file(config / "server.properties", (root / DOCKER / "server.properties.example").read_bytes())
        create_file(nginx / "sso-site.conf", site.encode("utf-8"))
        create_file(nginx / "las-forwarding.conf", forwarding.read_bytes())
        for name in NAMES[:-1]:
            create_file(secret_dir / name, secrets.token_hex(32).encode("ascii"))
        create_file(secret_dir / NAMES[-1], monitor.encode("ascii"))
        password = secret_dir / "signing-password"
        key = target / "signing.p12"
        checked_command(keytool_command("-genkeypair", "-alias", args.alias, "-keyalg", "RSA", "-keysize", "3072",
                                        "-sigalg", "SHA256withRSA", "-storetype", "PKCS12", "-validity", "365",
                                        "-keystore", key, "-dname", "CN=LAS SSO Signing", "-storepass:file", password,
                                        "-keypass:file", password), timeout=30,
                        message="签名密钥生成失败；检查 Java 21 keytool 及目标权限。")
        key.chmod(0o600)
        protected(key)
        verify_key(key, password, args.alias)
    except BaseException:
        shutil.rmtree(target)
        raise
    print("新装材料已准备；未部署。请在目标机核对 TLS、ACL、镜像及入口后再操作。")


def doctor(args, root):
    path = outside_package(args.env_file.parent, root) / args.env_file.name
    values = env_values(path, root)
    config_dir = Path(values["LAS_SSO_CONFIG_DIR"])
    secret_dir = Path(values["LAS_SSO_SECRET_DIR"])
    key = Path(values["LAS_SSO_KEY_PATH"])
    config = config_dir / "server.properties"
    for directory in (config_dir, secret_dir):
        protected_dir(directory)
    for file in (config, key):
        protected(file, allow_acl=True)
    validate_config(config, root / DOCKER / "server.properties.example")
    known = set()
    for index, name in enumerate(NAMES[:-1]):
        value = read_secret(secret_dir / name, allow_acl=True)
        require(len(value.encode("utf-8")) >= (12 if index < 5 else 32) and value == value.strip(),
                "密码/pepper/HMAC 未达到 RC3 长度要求，或含首尾空白。")
        require(value not in known, "RC3 秘密文件必须互相独立。")
        known.add(value)
    monitoring_hash(secret_dir / NAMES[-1], allow_acl=True)
    verify_key(key, secret_dir / "signing-password", values["LAS_SSO_SIGNING_KEY_ALIAS"])
    if args.render_compose:
        # Compose config renders only; it never starts a container. Drop inherited overrides.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "LAS_SSO_"))}
        checked_command([sys.executable, "-E", "-B", "-S", str(root / "scripts/verify_docker_deployment.py"),
                         "--env-file", str(path), "--compose", str(root / DOCKER / "compose.host-nginx.yml"),
                         "--topology", "host-nginx"], cwd=root, env=env, timeout=70,
                        message="RC3 Compose 渲染检查失败；请检查 Docker Compose 插件和私有配置。")
    return values


def migrations(path):
    data = json.loads(path.read_text(encoding="utf-8"))["migrations"]
    versions = {}
    for item in data:
        match = re.fullmatch(r"BOOT-INF/classes/db/migration/V([1-9][0-9]*)__[A-Za-z0-9_]+\.sql", item["jarPath"])
        require(match and matches(r"[a-f0-9]{64}", item["sha256"]), "迁移清单格式不匹配。")
        version = int(match[1])
        require(version not in versions, "迁移清单包含重复版本。")
        versions[version] = item
    require(versions and versions.keys() == set(range(1, len(versions) + 1)), "迁移清单不是连续版本。")
    return versions


def upgrade(args, root):
    candidate = doctor(args, root)
    previous_path = outside_package(args.previous_env.parent, root) / args.previous_env.name
    require(previous_path != args.env_file.resolve(), "旧 env 和候选 env 必须分别保留。")
    previous = env_values(previous_path, root)
    for name in ("PROJECT", "ISSUER", "KEY_PATH", "SIGNING_KEY_ALIAS", "SIGNING_KEY_ID", "SECRET_DIR", "DB_IMAGE"):
        require(candidate[f"LAS_SSO_{name}"] == previous[f"LAS_SSO_{name}"],
                f"就地升级不得改变 {name}；数据库、签名或身份变更需独立方案。")
    backup = outside_package(args.backup.parent, root) / args.backup.name
    protected(backup)
    with backup.open("rb") as stream:
        require(stream.read(5) == b"PGDMP", "备份不是公开流程的 PostgreSQL custom dump。")
    require(matches(r"[a-f0-9]{64}", args.backup_sha256) and digest(backup) == args.backup_sha256,
            "本地备份与已记录的 SHA-256 不匹配。")
    installed = migrations(args.previous_migrations)
    candidate_migrations = migrations(root / "database/migration-manifest.json")
    require(all(candidate_migrations.get(version) == row for version, row in installed.items()),
            "旧制品迁移不是 RC3 的同摘要前缀；不要执行迁移。")
    pending = ", ".join(f"V{version}" for version in sorted(candidate_migrations.keys() - installed.keys())) or "无"
    print(f"就地升级材料离线预检通过；制品间待迁移：{pending}。未核验实际 Flyway 历史、还原、停写、镜像或回退兼容性。")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    new = commands.add_parser("prepare", help="仅新装，生成外部私有配置与 RSA 签名密钥")
    new.add_argument("--output", type=Path, required=True)
    new.add_argument("--monitoring-hash-file", type=Path, required=True)
    for flag in ("issuer", "project", "image", "db-image", "kid", "memory", "cpus", "db-memory", "db-cpus"):
        new.add_argument(f"--{flag}", required=True)
    new.add_argument("--alias", default="las-sso-signing")
    new.add_argument("--app-port", default="19000")
    new.add_argument("--http-port", default="80")
    inspect = commands.add_parser("doctor", help="离线检查包、配置、秘密格式与 PKCS12")
    update = commands.add_parser("upgrade-preflight", help="就地升级材料预检，不查询/修改数据库")
    for parser in (new, inspect, update):
        parser.add_argument("--package", type=Path, required=True, help="已解压的 RC3 根目录")
    for parser in (inspect, update):
        parser.add_argument("--env-file", type=Path, required=True)
        parser.add_argument("--render-compose", action="store_true", help="调用包内验证器，只渲染 Compose，不连接 Docker daemon")
    update.add_argument("--previous-env", type=Path, required=True)
    update.add_argument("--previous-migrations", type=Path, required=True)
    update.add_argument("--backup", type=Path, required=True)
    update.add_argument("--backup-sha256", required=True)
    args = cli.parse_args()
    try:
        private_host()
        root = package(args.package)
        if args.command == "prepare":
            prepare(args, root)
        elif args.command == "doctor":
            doctor(args, root)
            print("RC3 离线检查通过。未检查镜像、DNS/TLS、目标 UID 的读取权、端口占用、容量、备份或监控。")
        else:
            upgrade(args, root)
    except Invalid as error:
        cli.exit(1, f"失败：{error}\n")
    except (OSError, ValueError, TypeError, KeyError):
        cli.exit(1, "失败：无法读取、解析或创建本地材料；请私下核对路径、格式及权限。\n")


if __name__ == "__main__":
    main()
