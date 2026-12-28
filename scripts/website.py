"""LASLOG owns its configuration, ledger, image and host commands. Only use its verified public CLI."""
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from common import interpreter, require, unpack
import descriptor

SPEC = 'deploy/configure.toml'
ENTRY = 'deploy/website.py'
LEGACY = ('此 LASLOG 发行包没有配置描述。请使用该版本随附的部署工具和指南；'
          '历史 0.1.0-rc.2 请使用 https://github.com/LazyAlienServer/LASDeploy/releases/tag/las-set-533a4af407b4722b-652a6684d716')


def add_options(parser):
    # The non-interactive site installer is also used by the clean-install acceptance job.
    for name in ('handoff', 'service-file', 'psql', 'storage', 'web-root', 'tls-cert', 'tls-key', 'ledger-id'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--ledger-owner', help='仅首次空台账使用的 NOLOGIN 所有者')
    parser.add_argument('--answers', type=Path, help='额外的非秘密配置字段 JSON，不得覆盖已提供的参数')


def add_wizard(parser):
    parser.add_argument('--answers', type=Path, help='非交互模式，读取以配置标识为键的 JSON 对象')
    parser.add_argument('--advanced', action='store_true', help='同时询问高级选项')
    parser.add_argument('--check', action='store_true', help='执行组件预检后退出，不保留文件')


def description(path):
    with ZipFile(path) as archive:
        require(SPEC in archive.namelist(), LEGACY)
        require(ENTRY in archive.namelist() and archive.getinfo(SPEC).file_size <= 65536,
                '缺少 LASLOG 配置入口或描述过大。')
        return descriptor.parse(archive.read(SPEC), 'laslog')


def release_guide(version, release=None):
    if release is not None:
        manual = release / 'README.md'
        if manual.is_file():
            return str(manual)
    return f'https://github.com/LazyAlienServer/LASLOG/blob/v{version}/docs/releases/{version}.md'


def site_values(site):
    values = {'site': site['site']['name'], 'issuer': site['sso']['domain'], 'domain': site['laslog']['domain'],
              **site['session'], 'minecraft.enabled': site['minecraft']['enabled']}
    if site['minecraft']['enabled']:
        values['minecraft.activity'] = site['minecraft']['activity']
        if site['minecraft']['waiting_server']:
            values['minecraft.waiting_server'] = site['minecraft']['waiting_server']
    return values


def invoke(root, lock, action, answers=None, image=None, *, previous=None):
    release = root / 'release'
    entry = release / ENTRY
    require(entry.is_file() and entry.resolve() == entry, LEGACY)
    python = interpreter(root) if action in ('prepare', 'migrate') else sys.executable
    command = [python, '-E', '-s', '-B', entry, action,
               '--image-id', lock['laslog']['image_id'], '--image-sha256', lock['assets']['image']['sha256']]
    if image is not None:
        command += ['--image', image]
    if previous is not None:
        command += ['--previous-root', previous]
    # Secrets are never command-line arguments, environment variables or installation receipts.
    payload = json.dumps(answers).encode('ascii') if answers is not None else b''
    result = subprocess.run(command, input=payload, cwd=release)
    require(result.returncode == 0, 'LASLOG 配置工具拒绝操作；请核对上述提示。')


def options(args, site):
    supplied = site_values(site) if site else {}
    if args.command == 'install':
        for key in ('handoff', 'service_file', 'psql', 'storage', 'web_root', 'tls_cert', 'tls_key',
                    'ledger_id', 'ledger_owner'):
            value = getattr(args, key)
            if value is not None:
                supplied[key] = value
    if args.answers:
        extra = descriptor.read_answers(args.answers)
        require(not supplied.keys() & extra.keys(), '输入 JSON 与站点或命令行参数重复。')
        supplied.update(extra)
    return supplied


def install(args, site, inputs, root):
    unpack(inputs['laslog'], root / 'release')
    action = 'check' if getattr(args, 'check', False) else 'prepare'
    invoke(root, args.lock, action, args.values, inputs['image'])
    if action == 'prepare':
        if 'ledger_owner' in args.values:
            print(f'仅全新空台账：确认目标隔离后执行 {root}/install-ledger --confirm clean-install。')
        print(f'仅首次建站：台账就绪后执行 {root}/prepare-site，再按发行指南导入镜像、发布静态文件并检查站点。')
        print(f'目标发行指南：{release_guide(args.lock["laslog"]["version"], root / "release")}')
    return args.spec['config_version']


def doctor(args, site, root):
    invoke(root, args.lock, 'doctor')
