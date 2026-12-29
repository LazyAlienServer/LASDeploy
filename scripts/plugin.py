import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from unicodedata import category
from uuid import uuid4

from common import digest, outside_git, require, run, write_file
from settings import domain as checked_domain


_STOCK_JAR = re.compile(r'LASVCPlugin-[A-Za-z0-9._-]+-stock-all\.jar', re.IGNORECASE | re.ASCII)
_REQUIRED = frozenset('''
    format login-ingress backend-uri confirmation-origin allow-loopback-http credential-environment
    http-timeout service-timeout transfer-timeout maximum-waiting maximum-connections service-threads
    service-queue confirmation-interval endpoint-interval execution-wait execution-interval
    execution-timeout execution-batch journal-directory journal-maximum-records journal-maximum-bytes
    journal-retention journal-interval journal-request-timeout journal-batch
'''.split())
_ALLOWED = _REQUIRED | {'waiting-server', 'confirmation-message'}
_CREDENTIAL = re.compile(r'(?i)\bbearer\s+\S|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.[A-Za-z0-9_-]{43}')
_MAX_PROPERTIES = 65_536


def _local(path):
    outside_git(path)
    require(not path.anchor.startswith('\\\\'), '代理迁移只支持本机路径。')
    if os.name == 'nt':
        require(not any(p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        for p in (path, *path.parents)), '代理路径不能经过重解析点。')
    return path


def existing(root):
    """Locate the original stock artifact and config; authorization of the JAR digest is separate."""
    _local(root)
    plugins = _local(root / 'plugins')
    require(plugins.is_dir(), '缺少 Velocity plugins 目录。')
    jars = [p for p in plugins.iterdir()
            if p.name.casefold().startswith('lasvcplugin') and p.suffix.casefold() == '.jar']
    require(len(jars) == 1 and _STOCK_JAR.fullmatch(jars[0].name),
            'plugins 目录须仅有一份原版 LASVCPlugin-*-stock-all.jar，不得混装旧版或补丁版。')
    jar = _local(jars[0])
    config = _local(plugins / 'lasvcplugin' / 'gateway.properties')
    require(jar.is_file() and config.is_file(), '原版插件与 gateway.properties 均须是普通文件。')
    return jar, config


def _read_existing(config):
    with config.open('rb') as stream:
        raw = stream.read(_MAX_PROPERTIES + 1)
    require(0 < len(raw) <= _MAX_PROPERTIES, 'gateway.properties 须为 1–65536 字节。')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('gateway.properties 须为有效的 UTF-8。') from None
    values = {}
    # Accept the literal key=value subset of Java Properties. Do not interpret escapes,
    # continuations, alternate separators, or copy comments that could contain secrets.
    for line in re.split(r'\r\n?|\n', text):
        line = line.lstrip(' \t')
        if not line or line.startswith(('#', '!')):
            continue
        key, sep, value = line.partition('=')
        key = key.rstrip(' \t')
        require(sep and key in _ALLOWED and key not in values,
                'gateway.properties 存在不支持的语法、未知键或重复键。')
        value = value.lstrip(' \t')
        if key not in {'waiting-server', 'confirmation-message'}:
            value = value.rstrip(' \t')
        require(value and '\\' not in value and not _CREDENTIAL.search(value)
                and not any(category(c) in {'Cc', 'Cf', 'Zl', 'Zp'} for c in value),
                'gateway.properties 不得含空值、转义、控制字符或内联凭据。')
        values[key] = value
    require(_REQUIRED <= values.keys() and values['format'] == '1',
            '需要完整的 format=1 原版插件配置。')
    require(re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', values['credential-environment'])
            and values['credential-environment'] not in {'LASLOG_SCOPED_END_ENABLED', 'LASLOG_SOURCE_PROVENANCE'},
            'credential-environment 须为受支持的环境变量名，不得填写凭据。')
    return values


def _render(values):
    return ''.join(f'{key}={value}\n' for key, value in values.items())


def _preflight(destination, jar, *configs):
    # The stock CLI validates with the same parser as the runtime. Give it neither a
    # real credential nor the live journal path, and do not inherit JVM option hooks.
    executable = 'java.exe' if os.name == 'nt' else 'java'
    paths = (Path(folder) / executable for folder in os.get_exec_path())
    java = next((p.resolve() for p in paths if p.is_absolute() and p.is_file() and os.access(p, os.X_OK)), None)
    require(java, '请在 PATH 上配置 JDK 25 的 java 后重新迁移。')
    env = {'LASDEPLOY_PREFLIGHT_CREDENTIAL': f'{uuid4()}.{secrets.token_urlsafe(32)}'}
    if os.name == 'nt' and 'SystemRoot' in os.environ:
        env['SystemRoot'] = os.environ['SystemRoot']
    with TemporaryDirectory(dir=destination, prefix='.preflight-') as tmp:
        work = Path(tmp)
        (work / 'journal').mkdir(mode=0o700)
        for number, values in enumerate(configs):
            path = work / f'gateway-{number}.properties'
            stand_in = dict(values)
            stand_in['credential-environment'] = 'LASDEPLOY_PREFLIGHT_CREDENTIAL'
            stand_in['journal-directory'] = 'journal'
            write_file(path, _render(stand_in))
            try:
                result = subprocess.run([java, '-jar', jar, 'preflight', path], cwd=work, env=env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                raise ValueError('无法运行原版插件的离线预检，请核对本机 JDK 25。') from None
            require(result.returncode == 0,
                    '原版插件离线预检未通过，请核对 JDK 25 与发行包的 format=1 配置要求。')


def _journal(config, values):
    value = values['journal-directory']
    path = Path(value)
    require(value == value.strip() and (not path.anchor or path.is_absolute()),
            'journal-directory 须为明确的绝对路径或相对于配置目录的路径。')
    location = config.parent / path
    if '..' in location.parts:
        # Check the written path before normalization can hide an unsafe component.
        for part in (location, *location.parents):
            info = part.lstat()
            require(not stat.S_ISLNK(info.st_mode) and not (os.name == 'nt' and
                    info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                    'journal-directory 不能经过符号链接或重解析点。')
    journal = _local(Path(os.path.abspath(location)))
    require(journal.is_dir(), '请保留原有的本机 journal 目录。')
    return journal


def original_settings(config):
    original = _read_existing(config)
    return original, _journal(config, original)


def migrate(root, destination, inputs, *, domain=None, waiting=None):
    """Stage only the verified stock JAR and replacement config for this same proxy."""
    _, config = existing(root)
    _local(destination)
    info = destination.stat()
    require(stat.S_ISDIR(info.st_mode) and not destination.is_relative_to(root)
            and (os.name != 'posix' or info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
            and not any(destination.iterdir()), '迁移目标须是独立、已创建的空私有目录。')
    original, journal = original_settings(config)
    require(not (destination.is_relative_to(journal) or journal.is_relative_to(destination)),
            '须保留已有的本机 journal 目录，且不得与迁移目标重叠。')
    updated = original.copy()
    if domain is not None:
        origin = 'https://' + checked_domain(domain)
        updated.update({'backend-uri': origin + '/api/v1/gateway/', 'confirmation-origin': origin})
    if waiting == '':
        updated.pop('waiting-server', None)
    elif waiting is not None:
        require(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', waiting), '等候服名称无效。')
        updated['waiting-server'] = waiting
    jar = _local(inputs['plugin'])
    require(_STOCK_JAR.fullmatch(jar.name) and jar.is_file(), '需要已核验的原版插件 JAR。')
    text = _render(updated)
    require(len(text.encode('utf-8')) <= _MAX_PROPERTIES, '候选 gateway.properties 超过 65536 字节。')
    configs = (original, updated) if updated != original else (original,)
    _preflight(destination, jar, *configs)
    plugins = destination / 'plugins'
    plugins.mkdir(mode=0o700)
    data = plugins / 'lasvcplugin'
    data.mkdir(mode=0o700)
    write_file(data / 'gateway.properties', text)
    with jar.open('rb') as source:
        fd = os.open(plugins / jar.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
        with os.fdopen(fd, 'wb') as target:
            shutil.copyfileobj(source, target)


def confirm(root, candidate, lock):
    """Check a manual switch without running Velocity or touching its journal."""
    try:
        jar, config = existing(root)
        asset = lock['assets']['plugin']
        require(jar.name == asset['file'] and digest(jar) == asset['sha256'], '插件 JAR 与候选不符。')
        _, prepared = existing(candidate)
        backup = _local(candidate.parent / 'backup' / 'plugins' / 'lasvcplugin' / 'gateway.properties')
        require(backup.is_file(), '缺少原有的 gateway.properties 备份。')
        installed = _read_existing(config)
        require(installed == _read_existing(prepared), '已切换的 gateway.properties 与候选设置不符。')
        # Resolve the backup relative to its original live location, not the backup directory.
        original_journal = _journal(config, _read_existing(backup))
        journal = _journal(config, installed)
        require(journal == original_journal and not (journal.is_relative_to(candidate.parent)
                or candidate.parent.is_relative_to(journal)), '须保留原有的本机 journal 目录。')
        _preflight(None, jar, installed)
    except (OSError, RuntimeError) as error:
        raise ValueError('无法安全读取代理文件或验证切换。') from error


def properties(site):
    origin = 'https://' + site['laslog']['domain']
    expected = {'backend-uri': origin + '/api/v1/gateway/', 'confirmation-origin': origin,
                'credential-environment': 'LASLOG_GATEWAY_CREDENTIAL', 'allow-loopback-http': 'false',
                'journal-directory': 'journal'}
    if site['minecraft']['waiting_server']:
        expected['waiting-server'] = site['minecraft']['waiting_server']
    return expected


def install(args, site, inputs, root):
    plugins = root / 'plugins'
    data = plugins / 'lasvcplugin'
    (data / 'journal').mkdir(parents=True, mode=0o700)
    settings = properties(site)
    lines = []
    for line in inputs['properties'].read_text('utf-8').splitlines():
        key, sep, value = line.partition('=')
        if sep and not key.startswith('#'):
            lines.append(key + '=' + settings.get(key, value))
    if 'waiting-server' in settings:
        lines.append('waiting-server=' + settings['waiting-server'])
    write_file(data / 'gateway.properties', '\n'.join(lines) + '\n')
    shutil.copyfile(inputs['plugin'], plugins / inputs['plugin'].name)
    if not site['minecraft']['waiting_server']:
        print('使用固定 LimboAPI，须配置 pre-limbo-profile-request-plugins。')
    print('在 LASLOG 登记空网关，凭据仅由运行环境注入。先预检，再启动 Velocity 并绑定已发现的端点。')


def doctor(args, site, root):
    asset = args.lock['assets']['plugin']
    confirmed = getattr(args, 'confirmed_config', None)
    if confirmed is not None:
        jar, path = existing(root)
        require(jar.name == asset['file'] and digest(jar) == asset['sha256'], '插件 JAR 与候选不符。')
        require(digest(path) == confirmed, 'gateway.properties 与已确认的设置不符。')
        waiting = _read_existing(path).get('waiting-server')
    else:
        plugins = root / 'plugins'
        jar = plugins / asset['file']
        require(not jar.is_symlink() and digest(jar) == asset['sha256'], '插件 JAR 与候选不符。')
        path = plugins / 'lasvcplugin/gateway.properties'
        lines = path.read_text('utf-8').splitlines()
        for key, val in properties(site).items():
            require(f'{key}={val}' in lines, f'请核对插件 {key} 与站点配置。')
        waiting = site['minecraft']['waiting_server']
        if not waiting:
            require(not any(line.strip().startswith('waiting-server') for line in lines), '站点要求使用 LimboAPI。')
    if args.velocity:
        require(digest(args.velocity) == args.lock['runtime']['velocity_sha256'], 'Velocity 不是固定的官方构建。')
        require(args.limbo or waiting, '默认等候方式必须核对 LimboAPI。')
    if args.limbo:
        require(digest(args.limbo) == args.lock['runtime']['limbo_sha256'], 'LimboAPI 版本不符。')
    run(['java', '-jar', jar, 'preflight', path], cwd=root)
    if args.velocity:
        print('插件及配置离线预检通过；已核对指定的 Velocity 及适用依赖摘要，未验证代理运行或业务绑定。')
    else:
        print('仅预检插件及配置，未提供 Velocity 二进制；未验证代理运行和业务绑定。')
