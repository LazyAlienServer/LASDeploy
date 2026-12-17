"""Host-local LASLOG installer and standalone operator entry point."""
import argparse
import base64
import configparser
from functools import cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
from zipfile import BadZipFile


ACTIONS = ('prepare-site', 'load-image', 'publish-static', 'start', 'health')
PATHS = ('handoff', 'service_file', 'psql', 'storage', 'web_root', 'tls_cert', 'tls_key')


def add_options(parser):
    for name, help_text in (
        ('handoff', 'SSO 实际登记交接 JSON（0600）'),
        ('service-file', '两套 PostgreSQL 运行服务及精确 passfile 的私有配置（0600）'),
        ('psql', '原版 PostgreSQL 18.4 psql 的绝对路径'),
        ('storage', '现有空作品卷（独立目录、0700）'),
        ('web-root', '待发布的静态目录（不得存在；Nginx 须可遍历父目录）'),
        ('tls-cert', 'Nginx 完整证书链的绝对路径'),
        ('tls-key', 'Nginx 私钥的绝对路径（不得对公众开放）'),
    ):
        parser.add_argument('--' + name, type=Path, required=True, help=help_text)
    parser.add_argument('--ledger-id', required=True, help='独立删除台账的非零规范 UUID')
    parser.add_argument('--ledger-owner', help='预配 NOLOGIN 所有者；仅生成需显式确认的台账初始化入口')


def install(args, site, inputs, root):
    from common import private_file, unpack, write_file

    check_account(os.geteuid(), os.getegid())
    settings = {name: str(getattr(args, name)) for name in PATHS}
    settings.update(site_binding(site), uid=os.geteuid(), gid=os.getegid(), ledger_id=args.ledger_id,
                    ledger_owner=args.ledger_owner, image_id=args.image_id)
    for name in ('handoff', 'service_file'):
        private_file(Path(settings[name]))
    validate_paths(root, settings, fresh=True)
    release = root / 'release'
    unpack(inputs['laslog'], release)
    p3 = bundled(root)
    try:
        p3.check_package()
        p3.db.check_ledger_uuid(settings['ledger_id'])
        cfg = bound_handoff(p3, settings)
        profiles = runtime_profiles(p3, settings, admin=bool(args.ledger_owner))
        need(len({profiles[p3.db.BUSINESS]['password'], profiles[p3.db.LEDGER]['password'],
                  cfg['CLIENT_SECRET'], cfg['ACCESS_CLIENT_SECRET'], cfg['REVOCATION_SYNC_CLIENT_SECRET']}) == 5,
             '业务库、台账与三套 SSO 口令必须分别独立。')
    except p3.Blocked:
        raise ValueError('LASLOG RC2 包、SSO 交接、台账 UUID 或数据库服务项不符合要求；请核对 P3 手册。') from None
    except (KeyError, TypeError, configparser.Error, BadZipFile, OSError, ValueError) as error:
        if isinstance(error, OperatorError):
            raise
        raise ValueError('无法读取 LASLOG RC2 文件、交接 JSON 或 PostgreSQL 服务配置；请核对输入格式。') from None
    receipt = read_json(release / 'provenance/release.json')
    need(receipt.get('checkoutDirty') is False, '只接受干净源码生成的 LASLOG RC2 包。')
    settings['jar_sha256'] = file_digest(release / f"backend/laslog-server-{receipt['version']}.jar")

    archive = root / 'laslog-image.tar.gz'
    digest = hashlib.sha256()
    with inputs['image'].open('rb') as source, archive.open('xb') as target:
        while block := source.read(1024 * 1024):
            digest.update(block)
            target.write(block)
    settings['archive_sha256'] = digest.hexdigest()
    settings['image_tag'], settings['oci_id'] = check_image_archive(archive, settings)
    write_file(root / 'website.json', json_text(settings))
    write_file(root / 'website-host.py', Path(__file__).read_text(encoding='utf-8'))
    for action in (*ACTIONS, *(('install-ledger',) if args.ledger_owner else ())):
        command = shlex.join((str(Path(sys.executable).resolve()), '-I', '-B', str(root / 'website-host.py'), action))
        write_file(root / action, '#!/bin/sh\nexec ' + command + ' "$@"\n', 0o700)
    write_file(root / 'compose.env', compose_settings(root, settings, settings['image_id']))
    write_file(root / 'nginx.conf', nginx_config(release, settings))
    if settings['gateway']:
        write_file(root / 'minecraft.yml', json_text(minecraft_profile(settings['activity'])))
        write_file(root / 'compose.minecraft.yml', json_text(minecraft_compose(root)))
        waiting = settings['waiting_server']
        print('Minecraft 已启用：请按 release/guide/gateway.md 登记网关；凭据仅注入 Velocity 进程。')
        print(f'Velocity 等候设置：waiting-server={waiting}' if waiting else 'Velocity 等候设置：省略 waiting-server，使用 Limbo。')
    print('已生成网站操作入口，未连接数据库、发布网页、导入镜像或启动服务。')


def doctor(args, site, root):
    settings = read_json(root / 'website.json')
    need(settings.get('image_id') == args.image_id and all(settings.get(k) == v for k, v in site_binding(site).items()),
         '网站部署与当前站点配置不符；不要在现有数据上重新安装。')
    check_account(settings['uid'], settings['gid'])
    validate_paths(root, settings)
    p3 = bundled(root)
    try:
        p3.check_package()
        cfg = bound_handoff(p3, settings)
        profiles = runtime_profiles(p3, settings)
        managed = p3.read_map(root / 'config/application.yml')
        profile = managed['laslog']
        marker = Path(settings['storage']) / '.laslog-store-id'
        need(not marker.is_symlink() and marker.is_file() and marker.stat().st_size == 37
             and marker.read_bytes() == (profile['work']['storage']['id'] + '\n').encode(),
             '作品卷标识不符；请保持入口隔离。')
        key = profile['sso']['security-state']['token-keys']['current']
        expected = p3.make_settings(cfg, profiles[p3.db.BUSINESS], profiles[p3.db.LEDGER], settings['ledger_id'],
                                    Path(settings['storage']), profile['work']['storage']['id'], key)
        need(len(base64.b64decode(key, validate=True)) == 32 and managed == expected['application.yml']
             and p3.read_map(root / 'config/host-tool.yml') == expected['host-tool.yml'],
             'P3 托管配置已偏离本机交接；不要在现有数据上重新生成配置。')
    except (p3.Blocked, KeyError, OSError, TypeError, BadZipFile, configparser.Error) as error:
        if isinstance(error, FileNotFoundError) and not (root / 'config').exists():
            raise ValueError('尚未生成应用配置；初始化台账后执行 prepare-site。') from None
        raise ValueError('无法核对 LASLOG 包、私有配置和作品卷标识；先检查 prepare-site 与启动结果。') from None
    need((root / 'nginx.conf').read_text('utf-8') == nginx_config(root / 'release', settings),
         '站点 Nginx 配置已偏离交付模板，请核对 TLS、网页目录和后端路径。')
    runtime_id = check_compose(root, settings, p3)
    web = Path(settings['web_root'])
    need(web.is_dir(), '网页尚未发布，请执行 publish-static；不要公开 release 目录。')
    expected = manifest_web_files(root / 'release')
    actual = public_files(web)
    need(actual.keys() == expected.keys() and all(file_digest(path) == expected[name] for name, path in actual.items()),
         'Nginx 静态目录与 RC2 清单不符；应仅包含本次发布的公开网页。')
    check_image(settings, runtime_id)
    ids = docker((*compose_args(root, settings), 'ps', '-q', 'laslog'), capture=True).splitlines()
    need(len(ids) == 1 and re.fullmatch(r'[a-f0-9]{64}', ids[0]), '未找到唯一运行中的 LASLOG Compose 容器。')
    identity = docker(('inspect', '--type', 'container', '--format', '{{.Image}} {{.Config.User}}', ids[0]), capture=True)
    need(identity.strip() == f'{runtime_id} {settings["uid"]}:{settings["gid"]}',
         '运行中的 LASLOG 容器未使用固定镜像及指定非 root 账号。')
    p3_command(root, 'health')
    print('网站本机检查通过；另行通过 nginx -t、HTTPS 登录回跳及管理员流程验收后再开放入口。')


class OperatorError(ValueError):
    """Actionable without exposing the input values."""


def need(ok, message):
    if not ok:
        raise OperatorError(message)


def site_binding(site):
    return {'site': site['site']['name'], 'issuer': 'https://' + site['sso']['domain'],
            'origin': 'https://' + site['laslog']['domain'],
            'idle': f"PT{site['session']['idle_days'] * 86400}S", 'absolute': f"P{site['session']['absolute_days']}D",
            'gateway': site['minecraft']['enabled'], 'activity': site['minecraft']['activity'],
            'waiting_server': site['minecraft']['waiting_server']}


def check_account(uid, gid):
    need(sys.platform == 'linux' and os.geteuid() == uid != 0 and os.getegid() == gid != 0,
         '请用原 Linux 非 root 部署账号运行；UID 和 GID 均不得为零。')


def outside(path, root):
    need(path != Path('/') and path.is_absolute() and path.resolve() == path
         and re.fullmatch(r'/[A-Za-z0-9._/-]+', str(path)) and not path.is_relative_to(root)
         and not root.is_relative_to(path) and not any((p / '.git').exists() for p in (path, *path.parents)),
         '外部路径须为 Git 和部署目录外的规范绝对路径，不允许符号链接或特殊字符。')


def validate_paths(root, settings, *, fresh=False):
    paths = {name: Path(settings[name]) for name in PATHS}
    for path in paths.values():
        outside(path, root)
    store, web = paths['storage'], paths['web_root']
    need(not store.is_relative_to(web) and not web.is_relative_to(store), '公开目录与私有作品卷必须完全分离。')
    for name in ('handoff', 'service_file', 'tls_cert', 'tls_key', 'psql'):
        path = paths[name]
        need(not path.is_relative_to(web) and not path.is_relative_to(store) and path.is_file(),
             f'--{name.replace("_", "-")} 须为现有普通文件，不得放入网页目录或作品卷。')
    need(os.access(paths['psql'], os.X_OK), '--psql 不可执行，请指定原版 PostgreSQL 18.4 psql。')
    need(paths['tls_cert'] != paths['tls_key'] and not paths['tls_key'].stat().st_mode & 0o027,
         'TLS 证书和私钥必须分离；私钥须禁止其他用户访问和组写入。')
    need(store.is_dir() and store.stat().st_uid == os.geteuid() and stat.S_IMODE(store.stat().st_mode) == 0o700,
         '请预配归部署账号持有的独立 0700 作品卷。')
    if fresh:
        need(not any(store.iterdir()), '新站只接受空作品卷；不得覆盖已有数据。')
        need(not web.exists() and web.parent.is_dir(), '--web-root 必须尚不存在，其父目录必须已存在。')
    else:
        need(not web.exists() or web.is_dir(), '公开目录不是普通目录；请检查 --web-root。')


@cache
def bundled(root):
    directory = root / 'release/deploy'
    spec = importlib.util.spec_from_file_location('_p3_website', directory / 'laslog.py')
    module = importlib.util.module_from_spec(spec)
    names = ('database', 'database.laslog_db')
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    no_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(directory))
    try:
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.pop(0)
        sys.dont_write_bytecode = no_bytecode
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(previous)


def bound_handoff(p3, settings):
    cfg = p3.registration(Path(settings['handoff']))
    need(all(cfg[key] == settings[name] for key, name in (
        ('ISSUER', 'issuer'), ('PUBLIC_ORIGIN', 'origin'), ('SESSION_IDLE_TIMEOUT', 'idle'),
        ('SESSION_ABSOLUTE_TIMEOUT', 'absolute'))), 'SSO 交接的签发方、LASLOG HTTPS 入口或会话期限与站点不符。')
    return cfg


def runtime_profiles(p3, settings, *, admin=False):
    # Inspect only the local files here; the bundled helper owns endpoint/role/version and database checks.
    path = Path(settings['service_file'])
    p3.private(path)
    parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
    parser.optionxform = str
    with path.open(encoding='utf-8') as stream:
        parser.read_file(stream)
    need(not parser.defaults(), 'PostgreSQL 服务文件不得包含 DEFAULT 设置。')
    names = (p3.db.BUSINESS, p3.db.LEDGER)
    runtime = {}
    paths = []
    for name in names:
        need(parser.has_section(name) and parser[name].keys() == {'host', 'port', 'dbname', 'user', 'passfile'},
             f'[{name}] 必须仅包含 host、port、dbname、user、passfile。')
        profile = parser[name]
        need(profile['host'] in ('127.0.0.1', '::1') and re.fullmatch(r'[1-9][0-9]{3,4}', profile['port'])
             and 1024 <= int(profile['port']) <= 65535, f'[{name}] 必须使用明确的回环地址和端口。')
        p3.db.identifier(profile['user'])
        p3.db.identifier(profile['dbname'])
        need(profile['dbname'] not in ('postgres', 'template0', 'template1'), f'[{name}] 不得指向系统库。')
        paths.append(Path(profile['passfile']))
        runtime[name] = p3.database_settings(profile)
    need(all(not p.is_relative_to(Path(settings['web_root'])) and not p.is_relative_to(Path(settings['storage']))
             for p in paths) and paths[0] != paths[1] and parser[names[0]]['dbname'] != parser[names[1]]['dbname']
         and parser[names[0]]['user'] != parser[names[1]]['user'],
         '业务库、台账的库名、账号和私有 passfile 必须各自独立。')
    if admin:
        name = p3.db.ADMIN
        p3.db.identifier(settings['ledger_owner'])
        need(parser.has_section(name) and parser[name].keys() == {'host', 'port', 'dbname', 'user', 'passfile'},
             f'生成台账初始化入口须预配 [{name}] 及其私有 passfile。')
        profile, ledger = parser[name], parser[names[1]]
        p3.db.identifier(profile['user'])
        need(all(profile[k] == ledger[k] for k in ('host', 'port', 'dbname'))
             and len({settings['ledger_owner'], profile['user'], *(parser[n]['user'] for n in names)}) == 4,
             '台账管理员须指向同一台账，以独立登录 SET ROLE 到独立 NOLOGIN 所有者。')
        admin_path = Path(profile['passfile'])
        need(admin_path not in paths and not admin_path.is_relative_to(Path(settings['web_root']))
             and not admin_path.is_relative_to(Path(settings['storage'])), '台账管理员须使用独立私有 passfile。')
        p3.database_settings(profile)
    return runtime


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + '\n'


def read_json(path):
    return json.loads(path.read_text('utf-8'))


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def compose_settings(root, settings, runtime_id):
    need(re.fullmatch(r'/[A-Za-z0-9._/-]+', str(root)), '网站部署根目录不允许空格或特殊字符。')
    return (f'LASLOG_IMAGE={runtime_id}\nLASLOG_UID={settings["uid"]}\nLASLOG_GID={settings["gid"]}\n'
            f'LASLOG_CONFIG_DIR={root / "config"}\nLASLOG_STORAGE={settings["storage"]}\n')


def nginx_config(release, settings):
    template = (release / 'deploy/nginx.conf.example').read_text('utf-8').split('\n', 1)[1]
    replacements = {'community.example.org': settings['origin'].removeprefix('https://'),
        '/srv/laslog/web-dist': settings['web_root'], '/etc/laslog/tls/fullchain.pem': settings['tls_cert'],
        '/etc/laslog/tls/privkey.pem': settings['tls_key']}
    return re.sub('|'.join(map(re.escape, replacements)), lambda match: replacements[match[0]], template)


def minecraft_profile(activity):
    def keys(key_id):
        return {'enabled': True, 'active-digest-key-id': key_id,
                'digest-keys': {key_id: base64.b64encode(secrets.token_bytes(32)).decode('ascii')}}

    gateway = keys('gateway-v1')
    gateway.update({'development-loopback-http': False,
        'login': {'enabled': True, 'profile-base-uri': 'https://api.minecraftservices.com/minecraft/profile/lookup/name/',
                  'profile-timeout': 'PT2S', 'profile-validity': 'PT5M', 'attempt-validity': 'PT2M',
                  'pending-connection-validity': 'PT2M', 'maximum-profile-concurrency': 4,
                  'maximum-open-connections': 64, 'maintenance-interval': 'PT5S', 'maintenance-batch': 50,
                  'development-loopback-profile-http': False},
        'binding': {**keys('binding-v1'), 'minimum-replacement-interval': 'PT1S', 'maximum-challenges-per-connection': 10},
        'admission': {'enabled': True, 'decision-validity': 'PT2S', 'maximum-operations-per-connection': 100},
        'execution': {'enabled': True, 'maximum-wait': 'PT5S', 'check-interval': 'PT0.25S',
                      'maximum-concurrent-polls': 16, 'maximum-batch': 16}})
    return {'laslog': {'gateway': gateway, 'activity': {'enabled': activity}}}


def minecraft_compose(root):
    target = '/etc/laslog/minecraft.yml'
    return {'services': {'laslog': {
        'entrypoint': ['java', '-jar', '/opt/laslog/application.jar',
                       f'--spring.config.additional-location=file:/etc/laslog/application.yml,file:{target}'],
        'volumes': [{'type': 'bind', 'source': str(root / 'minecraft.yml'), 'target': target,
                     'read_only': True, 'bind': {'create_host_path': False}}]}}}


def manifest_web_files(release):
    result = {}
    for line in (release / 'SHA256SUMS').read_text('utf-8').splitlines():
        digest, relative = line.split('  ', 1)
        if relative.startswith('web-dist/'):
            result[relative.removeprefix('web-dist/')] = digest
    return result


def public_files(web):
    files = {}
    for path in web.rglob('*'):
        need(not path.is_symlink() and (path.is_dir() or path.is_file()), '公开目录不得包含链接或特殊文件。')
        if path.is_file():
            files[path.relative_to(web).as_posix()] = path
    return files


def publish(root, settings):
    p3 = bundled(root)
    p3.check_package()
    source = root / 'release/web-dist'
    files = public_files(source)
    need(files.keys() == manifest_web_files(root / 'release').keys(), '网页目录必须只包含交付清单中的公开文件。')
    target = Path(settings['web_root'])
    need(not target.exists(), '拒绝覆盖已有网页目录；请先按变更流程处理现有目录。')
    target.mkdir(mode=0o700)
    try:
        for relative, path in files.items():
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            with path.open('rb') as data, dest.open('xb') as output:
                shutil.copyfileobj(data, output)
            dest.chmod(0o644)
        for directory, dirs, _ in os.walk(target, topdown=False):
            for name in dirs:
                (Path(directory) / name).chmod(0o755)
        target.chmod(0o755)
    except BaseException:
        shutil.rmtree(target)
        raise
    print('只发布了公开网页；请由 Nginx 管理员确认工作进程可遍历父目录并执行 nginx -t。')


def oci_identity(documents, config_id):
    """Resolve the single runnable manifest, not an attestation or an unrelated OCI index."""
    if 'index.json' not in documents:
        return config_id

    def descriptor(ref):
        digest = ref['digest']
        need(re.fullmatch(r'sha256:[a-f0-9]{64}', digest), 'OCI 描述符摘要非法。')
        raw = documents['blobs/sha256/' + digest[7:]]
        need(hashlib.sha256(raw).hexdigest() == digest[7:] and len(raw) == ref['size'], 'OCI 描述符内容不符。')
        return json.loads(raw)

    top, = json.loads(documents['index.json'])['manifests']
    target = descriptor(top)
    if 'manifests' in target:
        image, = [entry for entry in target['manifests']
                  if entry.get('annotations', {}).get('vnd.docker.reference.type') != 'attestation-manifest']
        target = descriptor(image)
    need(target['config']['digest'] == config_id, 'OCI 镜像与已核验的 Docker 配置摘要不符。')
    return top['digest']


def check_image_archive(path, settings):
    config_sha = settings['image_id'].removeprefix('sha256:')
    configs = {f'blobs/sha256/{config_sha}', f'{config_sha}.json'}
    documents = {}
    try:
        with tarfile.open(path, mode='r|gz') as archive:
            for member in archive:
                if (member.name in ('manifest.json', 'index.json') or member.name in configs
                        or member.size <= 65536 and re.fullmatch('blobs/sha256/[a-f0-9]{64}', member.name)):
                    need(member.name not in documents and member.isfile() and member.size <= 65536,
                         'Docker 归档的清单或镜像配置非法。')
                    documents[member.name] = archive.extractfile(member).read()
        manifest = json.loads(documents['manifest.json'])
        config_name, = configs.intersection(documents)
        raw_config = documents[config_name]
        config = json.loads(raw_config)
        need(len(manifest) == 1 and manifest[0]['Config'] == config_name
             and 'sha256:' + hashlib.sha256(raw_config).hexdigest() == settings['image_id'] and config['os'] == 'linux'
             and config['config']['Labels']['org.laslog.jar.sha256'] == settings['jar_sha256'],
             'Docker 归档不是固定的单一 Linux RC2 镜像，或其中 JAR 与发行 ZIP 不匹配。')
        tag, = manifest[0]['RepoTags']
        need(re.fullmatch(r'laslog:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}', tag), '归档应只含一个 LASLOG 镜像标签。')
        return tag, oci_identity(documents, settings['image_id'])
    except (tarfile.TarError, OSError, EOFError, KeyError, TypeError, ValueError) as error:
        if isinstance(error, OperatorError):
            raise
        raise OperatorError('无法读取固定 RC2 Docker 归档的 manifest.json 或镜像配置。') from None


def check_compose(root, settings, p3):
    text = (root / 'compose.env').read_text('utf-8')
    runtime_id = text.partition('\n')[0].removeprefix('LASLOG_IMAGE=')
    need(runtime_id in (settings['image_id'], settings['oci_id']) and text == compose_settings(root, settings, runtime_id),
         'Compose 环境与站点不符；请核对镜像 ID、非 root UID/GID 与作品卷。')
    if settings['gateway']:
        try:
            mc = p3.read_map(root / 'minecraft.yml')['laslog']
            keys = [segment['digest-keys'][segment['active-digest-key-id']]
                    for segment in (mc['gateway'], mc['gateway']['binding'])]
            need(mc['gateway']['enabled'] is True and mc['activity']['enabled'] is settings['activity']
                 and keys[0] != keys[1] and all(len(base64.b64decode(key, validate=True)) == 32 for key in keys),
                 'Minecraft 开关与站点不符，或网关摘要密钥无效；不要重建现有密钥。')
        except (p3.Blocked, KeyError, OSError, TypeError, ValueError) as error:
            if isinstance(error, OperatorError):
                raise
            raise OperatorError('无法核对私有 Minecraft 配置和摘要密钥。') from None
        need(read_json(root / 'compose.minecraft.yml') == minecraft_compose(root), 'Minecraft Compose 挂载或启动参数与站点不符。')
    return runtime_id


DOCKER = ('docker', '--host', 'unix:///var/run/docker.sock')


def docker(args, *, capture=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('COMPOSE_', 'DOCKER_', 'LASLOG_'))}
    try:
        return subprocess.run([*DOCKER, *args], env=env, check=True, text=True, capture_output=capture).stdout
    except (OSError, subprocess.CalledProcessError):
        raise OperatorError('本机 Docker 操作失败；检查部署账号访问本机 Docker 套接字的授权和镜像状态。') from None


def check_image(settings, runtime_id):
    value = docker(('image', 'inspect', runtime_id, '--format', '{{json .}}'), capture=True)
    image = json.loads(value)
    need(image['Id'] == runtime_id and image['Os'] == 'linux'
         and (image['Config'].get('Labels') or {}).get('org.laslog.jar.sha256') == settings['jar_sha256'],
         '本机镜像 ID、Linux 平台或 JAR 摘要与 RC2 制品不匹配。')


def p3_command(root, action, *args, database=False):
    tool = root / 'release/deploy' / ('database/laslog_db.py' if database else 'laslog.py')
    try:
        # The P3 website helper imports its sibling database module from the script directory.
        subprocess.run([sys.executable, '-E', '-s', '-B', str(tool), action, *args],
                       check=True, cwd=root / 'release')
    except subprocess.CalledProcessError:
        raise OperatorError('捆绑的 LASLOG 检查未通过；请按上方提示检查配置、数据库或服务状态。') from None


def prepare_or_start(root, settings, *, start):
    p3 = bundled(root)
    bound_handoff(p3, settings)
    runtime_profiles(p3, settings)
    args = ('--config', str(root / 'config'), '--storage', settings['storage'], '--handoff', settings['handoff'],
            '--service-file', settings['service_file'], '--psql', settings['psql'], '--ledger-id', settings['ledger_id'])
    if not start:
        need(not (root / 'config').exists(), '站点配置已存在，拒绝重新初始化。')
        p3_command(root, 'init', '--confirm', 'new-site', *args)
        return
    need((root / 'config/application.yml').is_file(), '请在台账就绪后执行 prepare-site。')
    check_image(settings, check_compose(root, settings, p3))
    security = json.loads(docker(('info', '--format', '{{json .SecurityOptions}}'), capture=True)) or []
    need(not any('rootless' in entry or 'userns' in entry for entry in security),
         '当前 Docker UID 映射不能用于同 UID 私有绑定挂载；请使用本机未重映射的 Docker 守护进程。')
    mode = 'upgrade' if any(Path(settings['storage']).iterdir()) else 'first-start'
    p3_command(root, 'preflight', '--mode', mode, *args)
    docker((*compose_args(root, settings), 'up', '-d', '--wait', '--pull', 'never', '--no-build'))
    p3_command(root, 'health')


def compose_args(root, settings):
    args = ['compose', '--env-file', str(root / 'compose.env'), '-p', 'laslog-' + settings['site'],
            '-f', str(root / 'release/deploy/compose.yml')]
    if settings['gateway']:
        args += ['-f', str(root / 'compose.minecraft.yml')]
    return args


def install_ledger(root, settings):
    need(settings['ledger_owner'], '未配置台账所有者；请查阅捆绑的 P3 台账安装手册。')
    need(not (root / 'config').exists() and not any(Path(settings['storage']).iterdir()),
         '台账初始化只允许未配置且作品卷为空的新站。')
    p3 = bundled(root)
    p3.check_package()
    bound_handoff(p3, settings)
    runtime_profiles(p3, settings, admin=True)
    services = configparser.ConfigParser(interpolation=None)
    services.read(settings['service_file'], encoding='utf-8')
    p3_command(root, 'install', '--confirm', 'clean-install', '--psql', settings['psql'],
               '--service-file', settings['service_file'], '--ledger-id', settings['ledger_id'],
               '--ledger-owner', settings['ledger_owner'], '--ledger-role', services[p3.db.LEDGER]['user'], database=True)


def main():
    from fcntl import LOCK_EX, LOCK_NB, flock

    cli = argparse.ArgumentParser(description='LASLOG 本机操作；无需 LASDeploy 仓库。')
    commands = cli.add_subparsers(dest='action', required=True)
    for action in ACTIONS:
        commands.add_parser(action)
    commands.add_parser('install-ledger').add_argument('--confirm', required=True, choices=['clean-install'])
    action = cli.parse_args().action
    root = Path(__file__).resolve().parent
    os.umask(0o077)
    try:
        settings = read_json(root / 'website.json')
        check_account(settings['uid'], settings['gid'])
        if action == 'health':
            p3_command(root, 'health')
            return 0
        with (root / '.operator.lock').open('a') as lock:
            try:
                flock(lock, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                raise OperatorError('另一网站部署操作正在运行，请勿并行执行。') from None
            validate_paths(root, settings)
            if action == 'load-image':
                archive = root / 'laslog-image.tar.gz'
                need(file_digest(archive) == settings['archive_sha256'], '本机镜像归档摘要变化，拒绝导入。')
                current = check_compose(root, settings, bundled(root))
                docker(('image', 'load', '-i', str(archive)))
                runtime_id = docker(('image', 'inspect', settings['image_tag'], '--format', '{{.Id}}'), capture=True).strip()
                need(runtime_id in (settings['image_id'], settings['oci_id']), '本机加载的镜像不属于已核验的发行归档。')
                check_image(settings, runtime_id)
                if runtime_id != current:
                    temporary = root / '.compose.env.new'
                    with temporary.open('x', encoding='utf-8') as stream:
                        stream.write(compose_settings(root, settings, runtime_id))
                    temporary.replace(root / 'compose.env')
            elif action == 'publish-static':
                publish(root, settings)
            elif action == 'install-ledger':
                install_ledger(root, settings)
            else:
                prepare_or_start(root, settings, start=action == 'start')
        return 0
    except OperatorError as error:
        print(f'失败：{error}', file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, configparser.Error, BadZipFile):
        print('失败：无法读取私有配置或捆绑制品，请检查权限、格式和输入文件。', file=sys.stderr)
    except bundled(root).Blocked:
        print('失败：捆绑 LASLOG 的输入校验不通过，请核对 P3 运行手册。', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
