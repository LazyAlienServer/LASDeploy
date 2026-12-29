"""LASLOG owns its configuration, ledger, image and host commands. Only use its verified public CLI."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from zipfile import ZipFile

from common import digest, interpreter, outside_git, private_file, require, unpack
import descriptor

SPEC = 'deploy/configure.toml'
ENTRY = 'deploy/website.py'
PROVISION = 'deploy/database/provision.py'
HOST_REQUIREMENTS = ('托管网站运行条件：原生 Linux、非 root 部署账号、Docker Compose v2；'
                     '允许该账号访问本机 Docker socket，守护进程不得 rootless 或启用 UID/GID 重映射。'
                     '取件和配置预检不探测 Docker、不提权；不满足时请查目标发行指南的主机 JAR 方式。')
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


def describe(path):
    with ZipFile(path) as archive:
        require(SPEC in archive.namelist(), LEGACY)
        require(ENTRY in archive.namelist() and archive.getinfo(SPEC).file_size <= 65536,
                '缺少 LASLOG 配置入口或描述过大。')
        return descriptor.parse(archive.read(SPEC), 'laslog'), PROVISION in archive.namelist()


def description(path):
    return describe(path)[0]


def extract(source, release, lock):
    # The private copy connects the trusted ZIP digest to the bytes we actually unpack.
    with TemporaryDirectory(dir=release.parent, prefix='.las-zip-') as stage:
        package = Path(stage) / 'website.zip'
        shutil.copyfile(source, package)
        require(digest(package) == lock['assets']['laslog']['sha256'],
                '发行 ZIP 已变化，未运行配置工具；请重新核验制品。')
        spec, available = describe(package)
        unpack(package, release)
    return spec, available


def _disjoint(first, second):
    return not (first.is_relative_to(second) or second.is_relative_to(first))


def provision_paths(args, scratch, storage, web, output):
    for path in (storage, web, output):
        require(re.fullmatch(r'/[A-Za-z0-9._/-]+', str(path)), '路径只允许字母、数字和 / . _ -。')
        outside_git(path)
    outside_git(args.root)
    require(not args.root.exists(), '安装根已被占用，请重新选择尚不存在的位置。')
    info = storage.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700 and not any(storage.iterdir()),
            '建库前须准备当前部署账号独占的 0700 空作品卷。')
    require(not web.exists() and web.parent.is_dir(), '公开静态根必须尚不存在，且父目录须已存在。')
    require(all(_disjoint(path, args.root) for path in (storage, web)) and _disjoint(storage, web),
            '作品卷、公开静态根与安装根不得重叠。')
    parent = output.parent.stat()
    require(not output.exists() and stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.geteuid()
            and stat.S_IMODE(parent.st_mode) == 0o700, '持久交付目录必须是当前账号独占的 0700 目录下尚不存在的位置。')
    protected = (args.root, args.assets.absolute().resolve(), Path(__file__).resolve().parents[1], scratch,
                 storage, web, Path(gettempdir()).resolve(), Path('/tmp'), Path('/var/tmp'), Path('/dev/shm'))
    require(all(_disjoint(output, path) for path in protected),
            '持久交付目录不得与安装、制品、工具目录、临时目录、公开静态根或作品卷重叠。')


def provision(args, release, result, output):
    entry = release / PROVISION
    require(entry.is_file() and entry.resolve() == entry, '建库入口无效，未运行。')
    require(sys.stdin.isatty() and sys.stdout.isatty(), '建库向导必须使用交互终端。')
    message = ('建库向导未交付有效结果，数据库和持久文件的状态尚未核实；网站未配置或登记。'
               '请先按组件提示检查数据库及持久目录，再按发行手册续办。不要直接重试覆盖。')
    try:
        process = subprocess.run([sys.executable, '-E', '-s', '-B', entry, 'wizard', '--result', result,
                                  '--output', output], cwd=release)
    except (KeyboardInterrupt, OSError):
        raise ValueError(message) from None
    require(process.returncode == 0, message)
    try:
        with private_file(result).open('rb') as stream:
            data = stream.read(4097)
        require(len(data) <= 4096, message)
        values = json.loads(data.decode('utf-8'), object_pairs_hook=descriptor.unique)
        require(isinstance(values, dict) and values.keys() == {'psql', 'service_file', 'ledger_id', 'ledger_owner'}
                and all(descriptor.nonblank(value) for value in values.values()), message)
        fields = {f['key']: f for f in args.spec['fields']}
        for key, value in values.items():
            descriptor.validate(fields[key], value)
        service = private_file(Path(values['service_file']))
        require(service.parent == output, message)
    except (OSError, KeyError, ValueError, RecursionError):
        raise ValueError(message) from None
    return values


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


def install(args, site, inputs, root, *, release=None):
    if release is None:
        spec, _ = extract(inputs['laslog'], root / 'release', args.lock)
        require(spec == args.spec, '网站配置描述与制品不一致。')
    else:
        service = private_file(Path(args.values['service_file']))
        require(all(_disjoint(service.parent, Path(args.values[key])) for key in ('storage', 'web_root')),
                '建库输出目录不能与作品卷或公开目录重叠；已生成的持久文件未删除，请按组件指南处理。')
        release.rename(root / 'release')
    action = 'check' if getattr(args, 'check', False) else 'prepare'
    invoke(root, args.lock, action, args.values, inputs['image'])
    if action == 'prepare':
        if 'ledger_owner' in args.values:
            print(f'仅全新空台账：确认目标隔离后执行 {root}/install-ledger --confirm clean-install。')
        print(f'仅首次建站：台账就绪后执行 {root}/prepare-site，再按发行指南导入镜像、发布静态文件并检查站点。')
        print(f'目标发行指南：{release_guide(args.lock["laslog"]["version"], root / "release")}')
        print(f'日常启停、状态与日志：按本次安装的 {root}/release/guide/runbook.md。'
              '启动失败时保持入口隔离，先确认同一 Compose 项目的容器与日志；不要重新初始化。')
    return args.spec['config_version']


def doctor(args, site, root):
    invoke(root, args.lock, 'doctor')
