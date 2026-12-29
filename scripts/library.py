"""Per-user pins. An untrusted file next to a downloaded ZIP cannot authorize execution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

from catalog import LOCK, ROLES, verified
from common import digest, outside_git, require, write_file
import distribution


def add_commands(commands):
    commands.add_parser('list', help='仅列出本机已登记的组件，不联网')
    check = commands.add_parser('check-update', help='检查已登记的组件，不下载或切换软件')
    check.add_argument('role', choices=ROLES, nargs='?')
    check.add_argument('--include-rc', action='store_true', help='允许稳定版查看预发行组合')
    for action, description in [('download', '从已验收的 GitHub 组合下载指定组件'),
                                ('import', '按独立可信的 SHA-256 导入组合包中的指定组件')]:
        parser = commands.add_parser(action, help=description)
        parser.add_argument('role', choices=ROLES)
        if action == 'download':
            choice = parser.add_mutually_exclusive_group()
            choice.add_argument('--include-rc', action='store_true', help='包含预发行版')
            choice.add_argument('--tag', help='明确选择已发布组合的完整标签（可含 RC）')
        else:
            parser.add_argument('archive', type=Path, help='完整 LASDeploy 离线 ZIP')
            parser.add_argument('--sha256', required=True, help='从可信渠道独立核对的离线 ZIP 摘要')


def profile_text(overrides):
    # Format 1 values are scalar. Quote dotted keys literally instead of creating TOML tables.
    return ''.join(f'{json.dumps(key)} = {json.dumps(value, ensure_ascii=False)}\n'
                   for key, value in overrides.items())


def home():
    base = Path(os.environ.get('LASDEPLOY_HOME') or Path.home() / '.lasdeploy')
    outside_git(base)
    if base.exists():
        info = base.stat()
        require(base.is_dir() and (os.name != 'posix' or info.st_uid == os.geteuid() and not info.st_mode & 0o077),
                'LASDEPLOY_HOME 须为当前用户的私有目录。')
    return base


def pin(kind, path):
    key = hashlib.sha256(os.fsencode(os.path.normcase(path.absolute()))).hexdigest()
    return home() / f'{kind}-{key}.json'


def installation_files(directory, role):
    files = [directory / 'installation.json']
    if role == 'laslog':
        # Verify executable inputs before doctor imports anything from the local extraction.
        files.append(directory / 'website.json')
        deploy = directory / 'release/deploy'
        require(deploy.resolve() == deploy and deploy.is_dir(), '本机配置工具路径已变更。')
        for path in deploy.rglob('*'):
            require(not path.is_symlink(), '本机配置工具目录中不能有链接。')
            if not path.is_dir():
                files.append(path)
    require(all(path.is_file() and not path.is_symlink() for path in files), '配置记录或工具文件无效。')
    return {path.relative_to(directory).as_posix(): digest(path) for path in files}


PLUGIN_CONFIG = 'plugins/lasvcplugin/gateway.properties'


def active_pin(directory, *, read_only=False):
    # A site keeps its original slot across directory changes. Replace it atomically:
    # no window where neither (or both) versions appear in check-update.
    path = pin('installed', directory)
    if path.exists():
        require(registered(path)[0] == directory, '此目录已由后续安装替代，请使用当前目录。')
        return path
    incomplete = False
    for entry in home().glob('installed-*.json'):
        try:
            if registered(entry)[0] == directory:
                return entry
        except RECORD_ERRORS:
            if not read_only:
                raise
            incomplete = True
    require(not incomplete, '本机索引有损坏，无法确定该目录身份；请先核对原记录。')
    return path


def remember(kind, directory, role, lock, *, slot=None, proof=None):
    path = slot or pin(kind, directory)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    record = {'path': str(directory.absolute()), 'role': role, 'lock': lock}
    if kind == 'installed' and slot is None:
        require(not active_pin(directory).exists(), '该目录已有登记，不能覆盖。')
    if proof is not None:
        record['proof'] = proof
    if kind in ('installed', 'prepared'):
        if role == 'plugin' and proof is not None:
            record['files'] = {PLUGIN_CONFIG: digest(directory / PLUGIN_CONFIG)}
        else:
            record['files'] = installation_files(directory, role)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / 'entry'
        write_file(staged, json.dumps(record, ensure_ascii=False) + '\n')
        staged.replace(path)


def registered(path):
    require(not path.is_symlink() and stat.S_ISREG(path.stat().st_mode), '本机索引无效。')
    record = json.loads(path.read_bytes())
    directory, role, lock = Path(record['path']), record['role'], record['lock']
    require(role in ROLES and directory.is_absolute() and str(directory).isprintable(), '组件登记无效。')
    if lock != LOCK:
        distribution.validate_lock(lock)
    return directory, role, lock, record.get('files')


def selected(directory, role=None):
    path = pin('source', directory)
    if not path.exists():
        return LOCK
    saved, name, lock, _ = registered(path)
    require(saved == directory.absolute() and (not role or name == role),
            '目录与登记组件不一致，请指定对应组件的目录。')
    return lock


def installation(directory, role, *, inspect_candidate=False, with_files=False):
    path = active_pin(directory, read_only=inspect_candidate)
    if inspect_candidate and role == 'laslog' and not path.exists():
        path = pin('prepared', directory)
    require(path.exists(), '未找到本机配置记录，请核对安装账号；旧版请使用相应发行工具。')
    saved, name, lock, files = registered(path)
    if role == 'plugin' and name == role and PLUGIN_CONFIG in files:
        # A manually operated proxy has no LASDeploy-owned files in its live directory.
        require(saved == directory, '代理安装目录与登记不符。')
        return lock, {**identity(lock, role), 'confirmed_config': files[PLUGIN_CONFIG]}
    stamp = directory / 'installation.json'
    require(saved == directory and name == role and not stamp.is_symlink()
            and installation_files(directory, role) == files, '安装目录、配置工具或记录已变更，停止检查。')
    receipt = json.loads(stamp.read_bytes())
    return (lock, receipt, files) if with_files else (lock, receipt)


def versions(lock, role):
    return {key: lock[key]['version'] for key in (('sso', 'laslog') if role == 'monitoring' else (role,))}


def identity(lock, role):
    return {'role': role, 'versions': versions(lock, role),
            'sha256': {key: lock['assets'][key]['sha256'] for key in ROLES[role]}}


RECORD_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, IndexError)


def _local_record(root, role, lock, files):
    require(isinstance(files, dict), '安装文件登记无效。')
    if role == 'plugin' and PLUGIN_CONFIG in files:
        jar = root / 'plugins' / lock['assets']['plugin']['file']
        if not jar.is_file() or jar.resolve() != jar or digest(jar) != lock['assets']['plugin']['sha256']:
            return False
        config = root / PLUGIN_CONFIG
        require(config.is_file() and config.resolve() == config and digest(config) == files[PLUGIN_CONFIG],
                '代理配置与登记不一致，请核对切换状态。')
        return True
    stamp = root / 'installation.json'
    if not stamp.is_file() or stamp.is_symlink():
        return False
    require(root.resolve() == root and installation_files(root, role) == files,
            '安装目录或文件与登记不一致，请核实制品来源。')
    return True


def installed(role):
    for path in sorted(home().glob('installed-*.json')):
        root, name, lock, files = registered(path)
        if role and name != role:
            continue
        require(_local_record(root, name, lock, files),
                '本机登记文件缺失或有变化；请核对对应安装，未执行后续操作。')
        yield root, name, lock


def list_records():
    records, unavailable, damaged = [], 0, 0
    for path in sorted(home().glob('installed-*.json')):
        try:
            root, role, lock, files = registered(path)
            if _local_record(root, role, lock, files):
                records.append((root, role, lock))
            else:
                unavailable += 1
        except RECORD_ERRORS:
            damaged += 1
    return records, unavailable, damaged


def report_incomplete(count):
    print(f'{count} 条登记无法核对。请用原部署账号核对私有索引、原安装目录及故障恢复记录；'
          '不要编辑索引或重新初始化。未核对不等于无安装、已更新或已停止。')


def compare(local, new, role, *, downloading=False):
    for key, current in versions(local, role).items():
        target = new[key]['version']
        if distribution.order(target) < distribution.order(current):
            require(not downloading, '目标版本较旧，需用 --tag 明确选择历史组合，不能覆盖现有目录。')
            status = f'本机高于推荐版 {target}，不自动降级'
        elif current == target:
            for asset in ROLES[role]:
                if asset in ROLES[key] and asset not in ('prepare', 'registration'):
                    require(local['assets'][asset]['sha256'] == new['assets'][asset]['sha256'],
                            f'{key} 同版本制品摘要变化，请核实发布来源。')
            status = '与推荐版本相同'
        else:
            status = f'有可用更新 → {target}'
        if not downloading:
            print(f'  {key} {current}：{status}')


def show(role=None, *, check=False, include_rc=False, startup=False):
    if check and not startup:
        records, unavailable, damaged = list(installed(role)), 0, 0
    else:
        records, unavailable, damaged = list_records()
    failures = unavailable + damaged
    if failures:
        report_incomplete(failures)
    if not records and not failures:
        print('本机还没有匹配的登记。仅下载、预检或保留候选均不算已登记。')
        return
    if startup or not check:
        for root, name, lock in records:
            current = '、'.join(f'{key} {v}' for key, v in versions(lock, name).items())
            label = f'监控（{current}）' if name == 'monitoring' else current
            print(f'  已登记（运行状态未知） · {label} · {root}')
    if failures or not check:
        if failures and check:
            print('更新状态未知：登记不完整，未检查推荐版本。')
        return not damaged
    if startup:
        print('正在检查更新…  Ctrl+C 跳过')
    releases = {}
    for root, name, lock in records:
        if not startup:
            print(f'{name} · {root}')
        rc = include_rc or any('-rc.' in v for v in versions(lock, name).values())
        if rc not in releases:
            try:
                releases[rc] = distribution.recommended(include_rc=rc)
            except ValueError as error:
                if not startup:
                    raise
                print(f'更新状态未知：{error} 仍可使用本机制品。')
                return
        compare(lock, releases[rc], name)


def acquire(args, *, recommendation=None):
    target = args.assets.absolute()
    outside_git(target)
    require(target.parent.is_dir() and not target.exists(), '请用 --assets 指定尚不存在的新目录，父目录需存在。')
    role = args.role
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.las-download-') as tmp:
        stage = Path(tmp) / 'assets'
        stage.mkdir(mode=0o700)
        if args.command == 'import':
            lock = distribution.offline(args.archive, args.sha256, role, stage)
        else:
            lock = recommendation or distribution.recommended(include_rc=args.include_rc, tag=args.tag)
            if not args.tag:
                for _, name, current in installed(role):
                    compare(current, lock, name, downloading=True)
            distribution.fetch(lock, role, stage)
        files = verified(stage, role, lock=lock)
        # Reserve the destination exclusively. Rename only verified local files, never merge directories.
        target.mkdir(mode=0o700)
        try:
            for file in files.values():
                file.rename(target / file.name)
            remember('source', target, role, lock)
        except BaseException:
            shutil.rmtree(target)
            raise
    print(f"{lock['suite']}：已核验 {role} 的 {len(files)} 项制品，保存到 {target}。仅取件，尚未配置或切换。")
    return lock
