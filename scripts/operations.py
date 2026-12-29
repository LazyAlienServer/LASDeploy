"""Read-only operator plans. No implicit restore, credential rotation or database writes."""
from hashlib import file_digest
from pathlib import Path
import os
import re
import subprocess

from catalog import LOCK, verified
from common import digest, private_file, require
from website import release_guide


def add_commands(commands):
    upgrade = commands.add_parser('upgrade', help='核对迁移来源及制品，不执行切换')
    upgrade.add_argument('role', choices=LOCK['previous'])
    upgrade.add_argument('--previous', type=Path, required=True, help='原先实际安装的完整 ZIP 或插件 JAR')
    upgrade.add_argument('--check', action='store_true', required=True)
    for name in ('backup', 'restore'):
        sub = commands.add_parser(name, help='生成主机操作计划或验证 PostgreSQL 备份')
        sub.add_argument('role', choices=['sso', 'laslog'])
        mode = sub.add_mutually_exclusive_group(required=True)
        mode.add_argument('--plan', action='store_true')
        mode.add_argument('--verify', type=Path, metavar='DUMP')
        sub.add_argument('--sha256', help='备份当时独立保全的 SHA-256')


def execute(args, site):
    role = args.role
    if args.command == 'upgrade':
        old = args.lock['previous'][role]
        require(args.previous.is_file() and not args.previous.is_symlink() and digest(args.previous) == old['sha256'],
                '不支持的原制品；不要以文件名、标记或版本字符串代替原始摘要。')
        verified(args.assets, role, lock=args.lock)
        print(f"{role} {old['version']} → {args.lock[role]['version']}：仅新旧制品匹配，未验证在用版本或切换。")
        if role == 'laslog':
            print('这不证明现有站点可从原制品升级。请按已核验目标完整 ZIP 的 README.md 核实受支持的起点和步骤。')
            print(f"包内缺少手册时查对应发行指南：{release_guide(args.lock['laslog']['version'])}")
        else:
            print('停代理，保留凭据、配置、等候方式和原 journal；仅保留新 stock JAR，先用其 preflight 检查原配置，再验收发现和绑定。')
        return
    if args.verify:
        require(os.name == 'posix', '请在 Linux 主机上核对归档和私有文件权限。')
        require(args.sha256 and re.fullmatch('[0-9a-f]{64}', args.sha256), '需提供可信的备份摘要。')
        # pg_restore receives the OS descriptor, so rewind it rather than a Python read buffer.
        with private_file(args.verify).open('rb', buffering=0) as stream:
            require(file_digest(stream, 'sha256').hexdigest() == args.sha256, '备份字节与已保全摘要不符。')
            stream.seek(0)
            require(stream.read(5) == b'PGDMP', '仅接受 PostgreSQL custom-format 备份。')
            stream.seek(0)
            try:
                subprocess.run(['pg_restore', '--list'], stdin=stream, check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60)
            except FileNotFoundError:
                raise ValueError('找不到 pg_restore；请先准备能读取该备份版本的 PostgreSQL 客户端。') from None
            except subprocess.SubprocessError:
                raise ValueError('pg_restore --list 无法读取归档目录；请核对客户端版本与原始备份。未尝试还原。') from None
        print('备份摘要及归档目录可读；仍须核对来源、完整性、最新性和独立空目标还原结果。')
        return
    require(not args.sha256, '仅 --verify 使用 --sha256。')
    if args.command == 'backup':
        require(site['backup']['enabled'], '该站点未启用备份计划。')
        print(f"{site['site']['name']}/{role} · 至少每小时一个可恢复点，保留 {site['backup']['retention_days']} 天；不自动执行、过期或删档。")
        print('停写并核实目标。用 pg_dump -Fc 生成私有 0600 备份，分开保全 SHA-256、外置密钥和配置，异机加密保管。')
        if role == 'laslog':
            print('业务库必须与整个私有卷、标记和 UUID 同步；独立保全最新删除台账、head、UUID 与连续 WAL，不能和业务库一起回档。')
        else:
            print('保全签名身份与 pepper；按已装 SSO 包的 operations.md 和 recovery.md 定期演练独立恢复。')
    else:
        print('仅限新建隔离目标，停止写入，封锁入口和对外业务；先验证可信摘要及还原演练，不覆盖原库。')
        if role == 'sso':
            print('恢复原 pepper，换新签名密钥和 kid。由授权操作员按 recovery.md 轮换安全代次，核对旧登录失效及各消费方完成恢复。')
        else:
            print('按 guide/recovery.md 恢复业务库和配对卷；先接入独立最新台账，重放后执行 deploy/database/laslog_db.py recovery-check。')
            print('核对 SSO 安全代次、同步连续性、网关权限与存储完整性；不通过则继续隔离。')
