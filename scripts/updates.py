"""Prepare a separate, validated candidate. No service control or implicit activation."""
from argparse import Namespace
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tomllib
from zipfile import ZipFile

from catalog import ROLES, verified
from common import digest, outside_git, private_file, require, unpack, write_file
import descriptor
import distribution
import identity
import library
import migration
import monitoring
import plugin
import role_forms
import website


SWITCHABLE = ('laslog', 'plugin')
HOST_FILES = 'release/deploy/host-files.toml'
LEGACY_HOST_FILES = {
    'backup': ('website.json', 'nginx.conf', 'compose.env', 'config/application.yml', 'config/host-tool.yml',
               'release/deploy/configure.toml'),
    'confirm': ('nginx.conf', 'config/application.yml', 'config/host-tool.yml', 'release/SHA256SUMS'),
    'optional': ('minecraft.yml', 'compose.minecraft.yml'),
}
BASE_HOST_FILES = frozenset(name for names in LEGACY_HOST_FILES.values() for name in names)
EXTRA_HOST_CONFIG = re.compile(r'config/[A-Za-z0-9][A-Za-z0-9_-]{0,62}\.(?:yml|yaml|toml|json|conf)')
MAX_EXTRA_HOST_CONFIGS = 16
MAX_EXTRA_HOST_BYTES = 256 * 1024


def add_commands(commands):
    update = commands.add_parser('update', help='验证并准备独立升级目录，不切换服务', allow_abbrev=False)
    update.add_argument('role', choices=ROLES)
    update.add_argument('--root', required=True, type=Path, help='原安装目录；插件可指定现有 Velocity 根目录')
    update.add_argument('--output', required=True, type=Path, help='新目录，确认后保留 candidate 和 backup')
    update.add_argument('--confirm', choices=['prepare'], help='默认只预检；指定 prepare 才保留文件')
    update.add_argument('--same-version', action='store_true', help='允许同版本配置复核或导入现有代理')
    update.add_argument('--download', action='store_true', help='自动下载目标到新的 --assets 目录')
    update.add_argument('--include-rc', action='store_true', help='明确允许预发行版')
    update.add_argument('--tag', help='指定完整推荐标签，配合 --download 使用')
    update.add_argument('--answers', type=Path, help='网站新增参数的扁平 JSON 对象')
    update.add_argument('--database-backup', type=Path, help='SSO 已有 PostgreSQL custom-format 私有备份')
    update.add_argument('--backup-sha256', help='SSO 备份的独立可信摘要')
    update.add_argument('--domain', help='仅插件：明确调整 LASLOG 域名')
    waiting = update.add_mutually_exclusive_group()
    waiting.add_argument('--waiting-server', help='仅插件：改用指定等候服')
    waiting.add_argument('--limbo', action='store_true', help='仅插件：明确改用 LimboAPI')
    update.set_defaults(interactive=False)
    switched = commands.add_parser('confirm-update', help='核验管理员已切换的版本并更新本机登记，不启动服务', allow_abbrev=False)
    switched.add_argument('role', choices=SWITCHABLE)
    switched.add_argument('--output', type=Path, required=True, help='保留了 prepared.json 的升级输出目录')
    switched.add_argument('--confirm', choices=['switched'], help='明确确认已完成手动切换及外部检查')
    export = commands.add_parser('export-monitoring', help='导出可供现有监控系统使用的配置，不读取秘密')
    export.add_argument('--output', type=Path, required=True)
    for name, _, help_text, options in monitoring.OPTIONS:
        if options.get('type') is not Path:
            export.add_argument('--' + name, help=help_text, **options)


@contextmanager
def new_directory(path):
    outside_git(path)
    require(not path.exists() and not path.is_symlink() and path.parent.is_dir(),
            '必须是未使用的新目录，且父目录必须存在。')
    path.mkdir(mode=0o700)
    try:
        yield
    except BaseException:
        shutil.rmtree(path)
        raise


def export_monitoring(args, site):
    args.lock = library.selected(args.assets, 'monitoring')
    inputs = verified(args.assets, 'monitoring', lock=args.lock)
    with new_directory(args.output):
        monitoring.export(args, site, inputs, args.output)


def exclude_runtime(args, directories):
    targets = [args.output]
    if args.download:
        targets.append(args.assets.absolute())
    for directory in directories:
        require(all(not path.is_relative_to(directory) for path in targets),
                '候选或下载目录不得写入原安装、公开站点、作品卷或日志目录。')


def host_files(root, action, files):
    """Only use the manifest covered by the verified local installation or preparation pin."""
    path = root / HOST_FILES
    expected = files.get(HOST_FILES)
    invalid = 'LASLOG 主机文件清单无效或不匹配；请核对发行包与本机记录，不要改用旧布局。'
    if expected is None:
        require(HOST_FILES not in files and not path.exists() and not path.is_symlink(), invalid)
        spec = LEGACY_HOST_FILES
    else:
        require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1, invalid)
        with path.open('rb') as stream:
            raw = stream.read(4097)
        require(len(raw) <= 4096 and hashlib.sha256(raw).hexdigest() == expected, invalid)
        try:
            spec = tomllib.loads(raw.decode('utf-8'))
        except ValueError:
            raise ValueError(invalid) from None
        require(spec.keys() == {*LEGACY_HOST_FILES, 'format'} and type(spec['format']) is int
                and spec['format'] == 1, invalid)
        declared, extra = {}, set()
        for key, required in LEGACY_HOST_FILES.items():
            names = spec[key]
            require(isinstance(names, list) and all(isinstance(name, str) for name in names), invalid)
            declared[key] = listed = set(names)
            require(len(listed) == len(names) and listed.issuperset(required), invalid)
            added = listed.difference(required)
            require(added.isdisjoint(BASE_HOST_FILES) and all(EXTRA_HOST_CONFIG.fullmatch(name) for name in added),
                    invalid)
            extra.update(added)
        require(declared['optional'].isdisjoint(declared['backup'] | declared['confirm'])
                and len(extra) <= MAX_EXTRA_HOST_CONFIGS, invalid)
    paths = [root / name for name in spec[action]]
    for name in spec['optional']:
        path = root / name
        require(path.resolve() == path, invalid)
        if path.exists():
            paths.append(path)
    return paths


def _website_backup_paths(root, files):
    return [root / 'installation.json', root / 'overrides.toml', *host_files(root, 'backup', files)]


def _website_source_snapshot(root, files):
    return snapshot(_website_backup_paths(root, files), root, website=True)


def previous(args):
    root, role = args.root, args.role
    if role == 'plugin':
        jar, properties = plugin.existing(root)
        _, journal = plugin.original_settings(properties)
        exclude_runtime(args, [journal])
        original = digest(jar)
        if library.active_pin(root).exists():
            old, _ = library.installation(root, 'plugin')
            require(original == old['assets']['plugin']['sha256'], '原插件与登记不符；如已手动更换，请先确认切换。')
        elif original == args.lock['assets']['plugin']['sha256']:
            old = args.lock
        else:
            prior = args.lock['previous']['plugin']
            require(original == prior['sha256'], '原插件不是清单认可的 stock JAR；不要按文件名猜测版本。')
            old = {'plugin': prior}
        return old, None, [properties], None
    info = root.stat()
    require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700, '请使用原账号和 0700 目录。')
    lock, receipt, files = library.installation(root, role, with_files=True)
    if role == 'laslog':
        binding = json.loads(private_file(root / 'website.json').read_bytes())
        exclude_runtime(args, (Path(binding['storage']), Path(binding['web_root'])))
        return lock, receipt, _website_backup_paths(root, files), files
    paths = [root / 'installation.json', root / 'overrides.toml']
    if role == 'monitoring':
        paths.extend(monitoring.config_files(root))
    else:
        paths.extend(root / 'deployment' / name for name in ('deployment.env', 'config/server.properties',
                                                             'nginx/sso-site.conf', 'nginx/las-forwarding.conf'))
        paths.append(root / identity.PLAN)
    return lock, receipt, paths, None


def _configuration_file(path, root, *, website):
    require(path.is_relative_to(root) and path.resolve() == path,
            '配置路径不在站点内或包含链接；未采用任何候选文件。')
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            '配置须为单链接的普通文件；未采用任何候选文件。')
    name = path.relative_to(root).as_posix()
    if website and EXTRA_HOST_CONFIG.fullmatch(name) and name not in BASE_HOST_FILES:
        require(not info.st_mode & 0o111 and info.st_size <= MAX_EXTRA_HOST_BYTES,
                'LASLOG 清单新增的配置文件不得有执行权限或超过 256 KiB。')
    return name


def snapshot(paths, root, *, website=False):
    result = {}
    for path in paths:
        name = _configuration_file(path, root, website=website)
        result[name] = digest(path)
    return result


def backup(root, before, destination, *, website_files=None):
    website = website_files is not None
    destination.mkdir(mode=0o700)
    for name, checksum in before.items():
        source, target = root / name, destination / name
        _configuration_file(source, root, website=website)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with source.open('rb') as src, target.open('xb') as dst:
            shutil.copyfileobj(src, dst)
        require(digest(target) == checksum, '原配置在准备期间发生变化，已取消。')
    after = (_website_source_snapshot(root, website_files) if website
             else snapshot([root / name for name in before], root))
    require(after == before, '原配置或文件范围已变更，请重新准备。')


def identity_candidate(args, old, receipt, inputs, destination):
    require(args.database_backup and args.backup_sha256, 'SSO 预检需要原数据库备份和独立保全的摘要。')
    root = args.root
    package = destination / 'package' / args.lock['sso']['version']
    unpack(inputs['sso'], package.parent)
    (package / identity.POSTGRES_INIT).chmod(0o644)
    deployment = destination / identity.DEPLOYMENT
    deployment.mkdir(mode=0o700)
    source = root / identity.DEPLOYMENT / 'deployment.env'
    target = deployment / 'deployment.env'
    contents = private_file(source).read_text('utf-8')
    for key, name in [('SECRET_DIR', 'secrets'), ('CONFIG_DIR', 'config'), ('KEY_PATH', 'signing.p12')]:
        require(f'LAS_SSO_{key}={source.parent / name}' in contents.splitlines(), '原身份服务挂载路径已改变。')
    if old['sso']['version'] != args.lock['sso']['version']:
        image = args.lock['sso']['reviewed_image']
        contents, count = re.subn(r'^LAS_SSO_IMAGE=.*$', 'LAS_SSO_IMAGE=' + image, contents, flags=re.M)
        require(count == 1, '原镜像设置缺失或重复。')
    write_file(target, contents)
    # Run only the two pinned helpers, not any sibling file from an operator-controlled download directory.
    helpers = destination / identity.PREPARE.parent
    helpers.mkdir(mode=0o700)
    for key, name in [('prepare', identity.PREPARE), ('registration', identity.REGISTRATION)]:
        shutil.copyfile(inputs[key], destination / name)
        require(digest(destination / name) == args.lock['assets'][key]['sha256'], '离线助手摘要不符。')
    prior = old['assets']['sso']
    archive = Path(receipt['source']) / prior['file']
    require(archive.is_file() and archive.resolve() == archive and digest(archive) == prior['sha256'],
            '请保留原身份发行 ZIP，不能用未经验证的迁移清单代替。')
    original = destination / 'previous-migrations.json'
    with ZipFile(archive) as source_zip:
        write_file(original, source_zip.read(old['sso']['version'] + '/database/migration-manifest.json').decode('utf-8'))
    identity.helper([destination / identity.PREPARE, 'upgrade-preflight', '--package', package,
                     '--previous-env', source, '--env-file', target, '--previous-migrations', original,
                     '--backup', private_file(args.database_backup), '--backup-sha256', args.backup_sha256],
                    '身份服务包不支持该升级，或升级证据不匹配。未重新生成身份材料。')
    write_file(destination / 'compose', identity.compose_script(destination, package), 0o700)
    print('候选环境沿用原配置、签名身份和秘密目录；必须保留原目录。请先独立确认已审镜像在目标机可用。')


def stage(args, old, receipt, files, candidate):
    role = args.role
    if role == 'plugin':
        plugin.migrate(args.root, candidate, files, domain=args.domain,
                       waiting='' if args.limbo else args.waiting_server)
        return
    if role == 'laslog':
        extra = descriptor.read_answers(args.answers) if args.answers else {}
        choices, version = migration.website_candidate(args, receipt, files, candidate, extra)
        stamp = {**receipt, **library.identity(args.lock, role), 'source': str(args.assets.absolute()),
                 'config_version': version, 'configured_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        write_file(candidate / 'installation.json', json.dumps(stamp, indent=2) + '\n')
    elif role == 'sso':
        identity_candidate(args, old, receipt, files, candidate)
        choices = migration.overrides(args.root)
        if old['sso']['version'] != args.lock['sso']['version']:
            choices['image'] = args.lock['sso']['reviewed_image']
    else:
        form = Namespace(role=role, command='profile', lock=args.lock)
        spec = {'fields': [f for f in role_forms.fields(role) if f['type'] not in descriptor.PRIVATE]}
        values, choices = descriptor.collect(spec, {}, saved=migration.overrides(args.root))
        monitoring.export(form, role_forms.bind(form, values), files, candidate)
    write_file(candidate / 'overrides.toml', library.profile_text(choices))


def website_guidance(candidate, old_version, version, receipt):
    print('切换前停写并阻断重连，核验业务库和私有卷的配对备份；单独保全密钥、外部秘密和最新独立台账，核对台账头和业务重放检查点。')
    if old_version == version:
        print('同版本只准备配置，不执行数据库升级。按目标手册复核在用配置和数据后再切换。')
    else:
        print('按目标手册核实支持的起点和切换顺序；该版要求离线升级时，先完成规定步骤再启动，不用 start 代替迁移。迁移后不能只回退 JAR。')
    print('不要执行新装初始化或 repair。切换同批前后端，开放入口前核对健康、迁移历史、存储标识、登录和撤销。')
    if 'site' in receipt and not receipt.get('guided'):
        print('将 ORIGINAL_SITE_TOML 指向原站点 TOML 的绝对路径，不要用新站点文件。')
        print(f'用原启动器运行 --site "$ORIGINAL_SITE_TOML" doctor laslog --root "{candidate}" 核验实际候选，再确认切换。')
    else:
        print(f'用原启动器运行 doctor laslog --root "{candidate}"（不传 --site）核验实际候选，再确认切换。')
    print(f'目标发行指南：{website.release_guide(version, candidate / "release")}')


def guidance(role):
    if role == 'sso':
        print('先隔离停写、核验数据库还原和密钥备份。按新版手册执行 maintenance database-migrate，核对历史和登录再放行。')
        print('不得重新 bootstrap 或回退单个镜像；需要恢复时遵循发行包 recovery.md。')
    elif role == 'plugin':
        print('先停止代理并单独保全 journal。仅替换原位置的插件 JAR 和配置，不从候选目录启动。')
        print('离线预检使用临时凭据和隔离日志，未验证真实绑定。回退须先确认原插件仍能识别现有 journal。')
        print('保留原凭据环境变量及 journal；若切换域名请先确认网关归属。用原环境 preflight，检查等候、发现和准入。')
    else:
        print('仅导出采集配置。先与原规则逐项比较并保留私有文件，运行 promtool、amtool 检查后手动重载，验证告警和恢复。')


def _revision(slot):
    return digest(slot) if slot.exists() else None


def _staged_files(candidate, role, files):
    if role == 'plugin':
        return snapshot(plugin.existing(candidate), candidate)
    # load-image may legitimately select the archive's OCI ID in compose.env; doctor validates it.
    return snapshot([candidate / 'overrides.toml', *host_files(candidate, 'confirm', files)], candidate, website=True)


def _proof(output, role, revision, files):
    return {'previous': revision, 'record': digest(output / 'prepared.json'),
            'staged': _staged_files(output / 'candidate', role, files)}


@contextmanager
def _exclusive_switch():
    # Release the lock on process exit, including an interrupted health check.
    with (library.home() / 'switch.lock').open('a+b') as guard:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def confirm_update(args, confirm=None):
    role, output = args.role, args.output
    outside_git(output)
    candidate = output / 'candidate'
    pin = library.pin('prepared', candidate)
    require(pin.is_file() and not pin.is_symlink(), '没有本机准备记录；请使用原账号和未移动的升级输出目录。')
    saved, name, lock, files = library.registered(pin)
    require(saved == candidate and name == role and candidate.resolve() == candidate, '升级目录或组件与准备记录不符。')
    proof = json.loads(pin.read_bytes()).get('proof')
    require(proof and proof == _proof(output, role, proof['previous'], files), '升级记录或候选内容有变化；请重新准备。')
    record = json.loads((output / 'prepared.json').read_bytes())
    source = Path(record['source'])
    outside_git(source)
    print(f'{role}：{source} → {library.versions(lock, role)[role]}')
    if not (confirm('已完成手动切换和外部检查，核验后更新本机记录？') if confirm else args.confirm == 'switched'):
        print('仅核对准备记录；未确认切换、未检查运行服务，原登记不变。')
        return
    with _exclusive_switch():
        slot = library.active_pin(source)
        require(_revision(slot) == proof['previous'], '原登记已变更，此候选已确认或过期。')
        backup = output / 'backup'
        require(snapshot([backup / path for path in record['backup']], backup, website=role == 'laslog') == record['backup'],
                '升级备份缺失或有变化，请核实恢复材料。')
        if role == 'laslog':
            require(sys.platform == 'linux' and record['config_version'] >= 2,
                    '请在原 Linux 站点使用支持挂载核验的新版配置。')
            require(not library.active_pin(candidate).exists() and library.installation_files(candidate, role) == files,
                    '候选已登记或安装工具有变化。')
            original, original_role, _, source_files = library.registered(slot)
            require(original == source and original_role == role, '原站点与登记不一致；请重新准备。')
            require(_website_source_snapshot(source, source_files) == record['backup'],
                    '准备后原站点配置或文件范围发生变化，请核对后重新准备。')
            website.invoke(candidate, lock, 'doctor')
            current = candidate
        else:
            plugin.confirm(source, candidate, lock)
            current = source
        require(_revision(slot) == proof['previous'] and proof == _proof(output, role, proof['previous'], files),
                '核验期间登记或候选有变化，请重新检查。')
        if role == 'laslog':
            require(_website_source_snapshot(source, source_files) == record['backup'],
                    '核验期间原站点配置或文件范围发生变化，请重新准备。')
        library.remember('installed', current, role, lock, slot=slot, proof={'confirmed': str(output),
                         'time': datetime.now(timezone.utc).isoformat()})
    print(f'本机版本记录已更新：{current}。未修改服务、凭据或代理日志；登记不等于业务放行。')
    if role == 'plugin':
        print('只核对了代理磁盘文件与离线预检，不代表 Velocity 已加载插件或已完成网关绑定。')


class Discard(Exception):
    pass


def execute(args, confirm=None):
    root, output, role = args.root, args.output, args.role
    outside_git(root)
    outside_git(output)
    require(sys.platform == 'linux' or role == 'plugin', '该组件更新须在原 Linux 主机准备。')
    exclude_runtime(args, [root])
    require(root.is_dir() and output.parent.is_dir() and not output.exists() and not output.is_symlink(),
            '请在原安装目录之外选择未使用的新目录，父目录需存在。')
    if os.name == 'posix':
        require(re.fullmatch(r'/[A-Za-z0-9_./-]+', str(output)), '候选目录只允许字母、数字和 / . _ -。')
    require(role == 'plugin' or args.domain is None and args.waiting_server is None and not args.limbo,
            '域名和等候服选项仅用于插件。')
    require(role == 'laslog' or not args.answers, '--answers 仅用于网站新增选项。')
    require(role == 'sso' or not (args.database_backup or args.backup_sha256), '数据库备份参数仅用于身份服务。')
    require(not args.tag or args.download, '--tag 需要 --download。')
    assets = args.assets.absolute()
    if args.download:
        outside_git(assets)
        require(assets != output, '下载与升级目录必须分开。')
        args.lock = distribution.recommended(include_rc=args.include_rc, tag=args.tag)
    else:
        args.lock = library.selected(assets, role)
    if role in SWITCHABLE:
        revision = _revision(library.active_pin(root))
    old, receipt, paths, website_files = previous(args)
    if not migration.versions(old, args.lock, role, allow_rc=args.include_rc, same=args.same_version):
        return
    if args.download:
        library.acquire(args, recommendation=args.lock)
    files = verified(assets, role, lock=args.lock)
    before = snapshot(paths, root, website=role == 'laslog')
    try:
        with new_directory(output):
            candidate = output / 'candidate'
            candidate.mkdir(mode=0o700)
            stage(args, old, receipt, files, candidate)
            staged_files = library.installation_files(candidate, role) if role == 'laslog' else None
            if role in SWITCHABLE:
                staged = _staged_files(candidate, role, staged_files)
            print(f'候选配置预检通过：{candidate}。确认后才保留候选并备份原配置；不会切换或启动服务。')
            if role != 'laslog':
                guidance(role)
            if not (confirm('确认备份原配置并保留候选？') if confirm else args.confirm == 'prepare'):
                raise Discard
            backup(root, before, output / 'backup', website_files=website_files)
            record = {'source': str(root), 'from': library.versions(old, role), **library.identity(args.lock, role),
                      'backup': before}
            if role == 'laslog':
                record['config_version'] = json.loads((candidate / 'installation.json').read_bytes())['config_version']
            write_file(output / 'prepared.json', json.dumps(record, indent=2) + '\n')
            if role in SWITCHABLE:
                require(_revision(library.active_pin(root)) == revision, '准备期间版本记录已变更。')
                proof = _proof(output, role, revision, staged_files)
                require(staged == proof['staged'] and
                        (role != 'laslog' or library.installation_files(candidate, role) == staged_files),
                        '准备期间候选内容有变化，请重新准备。')
                library.remember('prepared', candidate, role, args.lock, proof=proof)
    except Discard:
        print('仅预检：未保留候选或备份。原配置和登记未变。')
        return
    print('已保留候选和配置备份，未切换或登记。配置备份不代替数据库、作品卷、外部秘密或日志备份。请私密保管。')
    if role == 'laslog':
        website_guidance(candidate, old['laslog']['version'], args.lock['laslog']['version'], receipt)
    if role in SWITCHABLE:
        print(f'完成手动切换和检查后，选择“检查与更新 → 确认已切换的网站或代理插件”，升级输出目录：{output}')
